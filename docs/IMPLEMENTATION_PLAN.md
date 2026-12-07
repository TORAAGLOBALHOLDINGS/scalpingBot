# Phase 1 — Architecture & Implementation Plan: AI BTC Scalping Platform

> Status: **All 10 phases complete (Phases 1–10); exchange: Coinbase Advanced Trade** ([ADR-001](adr/ADR-001-exchange-selection.md)) — see [phases/](phases/) and [operations/](operations/).
> Simulated or backtested performance produced by this system is **hypothetical**. Nothing here implies or guarantees profit.

---

## 1. Repository Inspection Results

| Item | Finding |
|---|---|
| Repository contents | Only `PROJECT_SPEC.md` (590 lines, same as the master prompt). No code, no git repo. |
| Existing stack / deps | None. Greenfield. |
| Host | macOS, Apple Silicon (arm64) |
| Python | 3.14.4 (default), **3.12** (Homebrew), 3.11 |
| Node | 22.23 with npm, **pnpm** |
| Python tooling | **uv**, poetry |
| PostgreSQL | `psql` client only (libpq). No local server. |
| Docker | **Not installed** |
| Redis | **Not installed** |

**Implications**
- We'll use the stack from the spec as written. There's no existing repo forcing a different choice.
- Pin the backend to **Python 3.12**. On 3.14, wheel support for XGBoost, pandas and asyncpg is not guaranteed.
- Phase 2 needs Docker (Docker Desktop, OrbStack or Colima) for Postgres/Timescale + Redis, and to meet acceptance criterion #14. Until Docker is available, unit tests run against SQLite/in-memory fakes. Integration tests will be marked and skipped.

---

## 2. Key Design Decisions (proposed)

| # | Decision | Rationale |
|---|---|---|
| D1 | **Monorepo**: one Python package (`scalper`) with several entrypoints (api, engine, worker), plus one Next.js app | Shared domain code and models without microservice overhead |
| D2 | **3 Python runtimes**, not 7 microservices: `api`, `engine`, `worker` | Matches "modular but practical". Module boundaries mirror the suggested services, so any one can be split out later. |
| D3 | **Risk engine runs in-process, synchronously, inside the engine**, as a mandatory gate before the execution module | A remote risk service that is down or slow could fail open. In-process, there's no code path from a signal to an order that skips risk. |
| D4 | **One shared market-data feed** per symbol (not one per user), published to Redis Streams and persisted to Timescale | Fewer exchange connections and rate-limit pressure. All bots see the same data. |
| D5 | **Modular exchange adapters** (`scalper.exchanges.base`): `AccountAdapter` (Phase 3), `MarketDataAdapter` (Phase 4), `ExecutionAdapter` (Phase 8), registered via `ExchangeSpec`. Implementations: native `coinbase` adapter, `PaperExchange` (simulated), `BacktestExchange` (historical replay); CCXT-based adapters for secondary exchanges (e.g. Kraken) | Strategy, risk and execution code is the same across backtest, paper and live. That's the main defense against "works in backtest only" bugs. |
| D6 | **Exchange = Coinbase Advanced Trade, BTC-USD spot** ([ADR-001](adr/ADR-001-exchange-selection.md)). Live public market data in every mode. Rollout `paper` → `sandbox` (orders validated by Coinbase `preview`, fills simulated) → `live` | U.S.-accessible in all states; `key_permissions` lets us *verify* transfer permission is off; idempotent `client_order_id`; unlimited 1 m history |
| D16 | **Exchange is the source of truth** for balances, orders and fills. The local ledger is a reconciled mirror: fills arrive from the private WS, are confirmed by REST, and balance snapshots are diffed | Never assume a fill from an API ack. Restart recovery rebuilds from exchange state. |
| D7 | **Write-ahead order intent + deterministic `clientOrderId`** | The order row is committed *before* the network call. `clientOrderId` = internal order UUID (base32). This gives idempotent submission, duplicate prevention and restart recovery through reconciliation. |
| D8 | **Spot, long-only** in the MVP | Spot can't be shorted. Exit = sell the held BTC. |
| D9 | **Decimal everywhere for money**: Python `Decimal`, Postgres `NUMERIC(38,18)`, JSON as strings | Required by the spec. Floats are allowed only inside ML feature/indicator math and never cross into accounting. |
| D10 | **Auth built in-house**: Argon2id, short-lived access JWT in an httpOnly cookie (~10 min), rotating refresh token stored hashed in `user_sessions` with reuse detection, double-submit CSRF token, TOTP MFA | Matches the required `/api/auth/refresh` endpoint, and secrets never live in browser storage |
| D11 | **API credential encryption**: AES-256-GCM envelope encryption. Per-record data key, wrapped by a master key (`CREDENTIALS_MASTER_KEY`, versioned for rotation; KMS-pluggable). | Secrets are decrypted only inside the engine/api process, and only when needed. They're never returned by any endpoint. |
| D12 | **Live trading triple-gated**: (1) global env `LIVE_TRADING_ENABLED=false` by default, (2) per-bot explicit confirmation stored with timestamp, user and IP, (3) automated preflight (`key_permissions`: can_trade ∧ ¬can_transfer, balance, product status, risk config, kill switch off). Connecting a view+trade key is allowed in any deployment (needed for sandbox mode); *placing* real orders is what is gated | Required by spec §10 |
| D13 | **ML = XGBoost / sklearn classifier on triple-barrier labels**, calibrated (isotonic/Platt), registered in a `model_versions` table with artifacts on disk/S3. MLflow is optional and deferred. | Keeps operations simple. The DB registry covers the versioning requirement. |
| D14 | **Live dashboard via SSE** (api reads Redis Streams and fans out) | Simpler than WebSockets for one-way server→client data, and works with cookie auth and proxies |
| D15 | **Caddy** as reverse proxy | Automatic HTTPS. Simpler config than Nginx. |

---

## 3. System Architecture

```mermaid
flowchart LR
    subgraph Client
        WEB["Next.js Dashboard"]
    end
    subgraph Edge
        CADDY["Caddy (TLS, rate limit)"]
    end
    subgraph Python["Python package: scalper"]
        API["api (FastAPI)"]
        subgraph ENGINE["engine (asyncio)"]
            MD["marketdata"]
            STRAT["strategies + ml inference"]
            RISK["risk gate"]
            EXEC["execution / order manager"]
            PAPER["paper exchange"]
            RECON["reconciler"]
        end
        WORKER["worker (scheduler, training, backtests)"]
    end
    PG[("PostgreSQL + TimescaleDB")]
    REDIS[("Redis Streams / cache")]
    EXCH["Coinbase Advanced Trade (REST + WS)"]
    PROM["Prometheus + Grafana"]

    WEB --> CADDY --> API
    API -- SSE --> CADDY
    API <--> PG
    API <--> REDIS
    MD <-- "WS public streams" --> EXCH
    MD --> REDIS
    MD --> PG
    REDIS --> STRAT --> RISK --> EXEC
    EXEC --> PAPER
    EXEC <-- "REST + user-data WS" --> EXCH
    EXEC --> PG
    RECON <--> EXCH
    RECON <--> PG
    WORKER <--> PG
    WORKER <--> REDIS
    API -. metrics .-> PROM
    ENGINE -. metrics .-> PROM
    WORKER -. metrics .-> PROM
```

### Service boundaries

| Runtime | Modules | Responsibilities | Must NOT |
|---|---|---|---|
| **web** (Next.js) | — | UI and the SSE consumer | Hold exchange secrets or talk to exchanges directly |
| **api** (FastAPI) | `api`, `auth`, `exchanges.credentials` | Auth, CRUD, config validation, preflight, kill-switch command, SSE fan-out, reading performance | Place orders. Commands go to the engine via Redis Stream `cmd.*`; the kill switch also writes the DB flag directly. |
| **engine** (asyncio) | `marketdata`, `strategies`, `ml.inference`, `risk`, `execution`, `paper`, `reconcile` | Market ingestion, signal generation, risk gating, order lifecycle, fill tracking, positions, restart recovery | Train models or run backtests (CPU-heavy) |
| **worker** (APScheduler / arq) | `ml.training`, `backtest`, `marketdata.backfill`, jobs | Historical backfill, gap repair, model training/retraining, backtests, daily P&L rollups, retention | Place orders |
| **postgres/timescale** | — | System of record. Hypertables for candles, trades, order-book snapshots. | — |
| **redis** | — | Streams (`md.*`, `signals`, `orders.events`, `cmd.*`), kill-switch cache, rate limits, distributed locks | Be the only copy of trading state (Postgres is authoritative) |

### Trading architecture components (exchange-first)

| Component | Module | Runtime | Source of truth / notes |
|---|---|---|---|
| Market data service | `marketdata` + `exchanges.<x>.ws_public` | engine | Coinbase public WS (`level2`, `market_trades`, `ticker`, `heartbeats`). 1 m candles built from trades, repaired via REST `ONE_MINUTE` |
| Strategy engine | `strategies`, `indicators` | engine | Pure functions of market state; no exchange I/O |
| AI prediction service | `ml.inference` (serving), `ml.training` | engine / worker | Decision-support filter only; cannot size or place orders |
| Risk management service | `risk` | engine (in-process gate) | Uses exchange balances/fee tier + local exposure; final veto before execution |
| Exchange execution adapter | `exchanges.base.ExecutionAdapter` → `exchanges.coinbase`, `paper` | engine | Idempotent `client_order_id`; `preview` in sandbox mode; never auto-retries a POST |
| Order reconciliation service | `execution.reconcile` | engine | **Exchange is truth**: private `user` WS + periodic REST (`orders/historical`, `fills`, `accounts`) diffed against the ledger |
| Trade ledger | `orders`, `order_events`, `order_fills`, `positions`, `trades`, `exchange_balance_snapshots` | Postgres | Append-only events; positions derived from confirmed fills only |
| Performance dashboard | `api` (REST + SSE) → Next.js | api / web | Paper and sandbox results labelled **hypothetical** |

Adding an exchange = implement `AccountAdapter` / `MarketDataAdapter` / `ExecutionAdapter` and register an `ExchangeSpec`. No changes to strategy, risk or execution logic.

### Event streams (Redis Streams, consumer groups)
- `md.ticker.BTC-USD`, `md.candle.1m.BTC-USD`, `md.candle.5m.BTC-USD`, `md.book.BTC-USD`, `md.trades.BTC-USD`, `md.health`
- `cmd.bot` (start/stop/reload), `cmd.killswitch`
- `events.orders`, `events.positions`, `events.signals`, `events.risk` → consumed by api for SSE

---

## 4. Proposed Directory Structure

```
scalpingBot/
├── PROJECT_SPEC.md
├── README.md
├── docker-compose.yml               # base services
├── docker-compose.dev.yml           # hot reload, mailpit, exposed ports
├── docker-compose.prod.yml          # caddy, prometheus, grafana, hardened
├── .env.example                     # + env/ templates below
├── env/
│   ├── local.env.example
│   ├── testnet.env.example
│   ├── paper.env.example
│   └── production.env.example
├── .github/workflows/
│   ├── backend.yml                  # ruff, mypy, pytest, pip-audit
│   ├── frontend.yml                 # lint, typecheck, vitest, build
│   └── security.yml                 # trivy, gitleaks, CodeQL
├── backend/
│   ├── pyproject.toml               # uv-managed, Python 3.12
│   ├── Dockerfile                   # multi-stage, non-root, read-only fs
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── src/scalper/
│   │   ├── core/                    # config (pydantic-settings), logging (structlog), db, redis, crypto, ids, time, metrics
│   │   ├── domain/                  # pure types: Money/Decimal helpers, enums, OrderState machine, value objects
│   │   ├── db/models/               # SQLAlchemy 2.0 ORM models
│   │   ├── db/repositories/
│   │   ├── auth/                    # hashing, tokens, sessions, MFA, RBAC, email
│   │   ├── api/
│   │   │   ├── main.py              # FastAPI app factory
│   │   │   ├── deps.py, middleware.py (CSRF, rate limit, request-id)
│   │   │   ├── routers/             # auth, exchanges, bots, trading, ai, backtests, risk, stream(SSE), health
│   │   │   └── schemas/             # Pydantic request/response models
│   │   ├── exchanges/
│   │   │   ├── base.py              # ExchangeAdapter protocol
│   │   │   ├── ccxt_adapter.py
│   │   │   ├── coinbase/            # native adapter: auth (JWT), REST client, account ops, WS (Phase 4/8)
│   │   │   ├── rules.py             # precision, minNotional, lot size
│   │   │   └── credentials.py       # encrypt/decrypt, validation, permission check
│   │   ├── marketdata/              # ingest, heartbeat, validators, gap detection, backfill, persistence
│   │   ├── indicators/              # EMA, RSI, ATR, VWAP, momentum, volume delta, spread, OBI (pure, vectorized + incremental)
│   │   ├── strategies/
│   │   │   ├── base.py              # Strategy protocol: on_candle/on_book -> Signal | NoTrade(reason)
│   │   │   └── ema_scalper.py       # first strategy
│   │   ├── ml/
│   │   │   ├── features.py          # shared train/inference feature pipeline (parity-tested)
│   │   │   ├── labeling.py          # triple-barrier labels
│   │   │   ├── splits.py            # chronological + purged/embargoed splits
│   │   │   ├── train.py, evaluate.py, calibrate.py
│   │   │   ├── registry.py          # model_versions + artifacts
│   │   │   └── inference.py
│   │   ├── risk/                    # RiskConfig, RiskEngine.check(OrderIntent) -> Approved | Rejected(reasons), kill switch
│   │   ├── execution/               # OrderManager, state machine, fill handler, position keeper, reconciler
│   │   ├── paper/                   # PaperExchange: fee/spread/slippage/latency/partial-fill model
│   │   ├── backtest/                # event-driven replay engine, metrics, reports
│   │   ├── accounting/              # fees, P&L (FIFO), performance aggregation
│   │   ├── engine/                  # runtime, BotSupervisor, per-bot task, command consumer, startup recovery
│   │   ├── worker/                  # scheduler, jobs
│   │   └── events/                  # Redis Streams publisher/consumer helpers
│   └── tests/
│       ├── unit/  integration/  simulation/  security/
│       ├── fixtures/                # recorded real market data (labeled as fixtures)
│       └── conftest.py
├── frontend/
│   ├── package.json                 # Next.js (App Router), TS, Tailwind, shadcn/ui, lightweight-charts
│   ├── Dockerfile
│   ├── src/app/(auth)/…  src/app/(dashboard)/{overview,live,bots,trades,insights,settings}
│   ├── src/components/  src/lib/api.ts  src/lib/sse.ts
│   └── tests/                       # vitest + Testing Library, Playwright e2e
├── infra/
│   ├── caddy/Caddyfile
│   ├── prometheus/prometheus.yml, alerts.yml
│   ├── grafana/provisioning/, dashboards/
│   └── postgres/init.sql            # timescale extension
└── docs/
    ├── ARCHITECTURE.md
    ├── IMPLEMENTATION_PLAN.md       # this document
    ├── RISK_DISCLOSURE.md
    ├── DEPLOYMENT.md, BACKUP_RECOVERY.md, SECURITY.md
    └── phases/PHASE_N.md            # per-phase summary: files, tests, incomplete items
```

---

## 5. Database Schema (initial)

Conventions: UUID v7 primary keys (time-ordered). `created_at` / `updated_at` as `timestamptz`. Money uses `NUMERIC(38,18)`. Enums are Postgres enums or `CHECK` constraints. Soft delete only where audit requires it. Every user-owned table has `user_id` FK + index.

```mermaid
erDiagram
    users ||--o{ user_sessions : has
    users ||--o{ exchange_accounts : owns
    exchange_accounts ||--|| api_credentials : secures
    users ||--o{ bots : owns
    bots ||--o{ bot_configs : versions
    strategies ||--o{ bots : used_by
    exchange_accounts ||--o{ bots : trades_on
    bots ||--o{ strategy_signals : emits
    strategy_signals ||--o| ai_predictions : scored_by
    model_versions ||--o{ ai_predictions : produced
    strategy_signals ||--o{ risk_events : evaluated
    bots ||--o{ orders : places
    strategy_signals ||--o{ orders : triggers
    orders ||--o{ order_fills : filled_by
    bots ||--o{ positions : holds
    positions ||--o{ trades : closes_into
    trades ||--o| trade_performance : measured
    bots ||--o{ paper_sessions : runs
    users ||--o{ backtest_runs : requests
    users ||--o{ audit_logs : actor
```

### Identity & access
| Table | Key columns / constraints |
|---|---|
| `users` | id, email (citext, unique), password_hash, role (`user`/`admin`), email_verified_at, mfa_secret_enc, mfa_enabled, is_active, last_login_at |
| `user_sessions` | id, user_id FK, refresh_token_hash (unique), family_id (reuse detection), user_agent, ip, expires_at, revoked_at, rotated_from_id |
| `email_tokens` | id, user_id, purpose (`verify`/`reset`), token_hash, expires_at, used_at |
| `audit_logs` | id, user_id (nullable), actor_type, action, entity_type, entity_id, ip, metadata JSONB, created_at. Append-only (DB grant: INSERT/SELECT only). |

### Exchange
| Table | Key columns / constraints |
|---|---|
| `exchange_accounts` | id, user_id, exchange (`coinbase`), environment (`production`/`sandbox`), portfolio_uuid, fee_tier JSONB, label, status (`active`/`invalid`/`revoked`), permissions JSONB (last validated), withdraw_enabled bool, last_validated_at. Unique(user_id, exchange, environment, label). |
| `api_credentials` | id, exchange_account_id (unique FK), key_ciphertext, secret_ciphertext, data_key_wrapped, nonce, key_version, key_fingerprint (last 4 chars, for display), revoked_at |

### Bots & strategy
| Table | Key columns / constraints |
|---|---|
| `strategies` | id, code (`ema_scalper_v1`), name, version, params_schema JSONB, is_enabled. Registry of built-in strategies only; no user code. |
| `bots` | id, user_id, exchange_account_id (nullable for paper), strategy_id, symbol, mode (`paper`/`sandbox`/`live`), status (`stopped`/`starting`/`running`/`halted`/`error`), active_config_id, live_confirmed_at, live_confirmed_ip |
| `bot_configs` | id, bot_id, version (unique per bot), strategy_params JSONB, risk params as typed columns: capital_per_trade_pct, max_position_quote, max_open_positions, take_profit_pct, stop_loss_pct, max_daily_loss_quote, max_drawdown_pct, max_spread_bps, max_slippage_bps, min_ai_confidence, max_trades_per_day, loss_streak_cooldown_n, cooldown_minutes. Immutable rows; each change creates a new version. |
| `kill_switches` | id, scope (`global`/`user`/`bot`), scope_id, active, reason, activated_by, activated_at, cleared_at |

### Signals, AI, risk
| Table | Key columns / constraints |
|---|---|
| `strategy_signals` | id, bot_id, config_id, ts, side, signal_type (`entry`/`exit`/`no_trade`), reason_codes text[], features_snapshot JSONB, price_ref, outcome (`acted`/`risk_rejected`/`filtered_by_ai`/`no_trade`) |
| `model_versions` | id, name, version, algo, feature_set_hash, label_spec JSONB (tp/sl/horizon), train/val/test ranges, metrics JSONB (AUC, Brier, logloss, calibration), artifact_uri, artifact_sha256, status (`candidate`/`active`/`retired`). Partial unique index: one `active` per name. |
| `ai_predictions` | id, model_version_id, signal_id, ts, probability, threshold, decision, realized_label (filled in later), realized_at |
| `risk_events` | id, bot_id, signal_id, order_id, check_name, result (`pass`/`reject`/`halt`), detail JSONB, ts |

### Orders, fills, positions, trades
| Table | Key columns / constraints |
|---|---|
| `orders` | id (internal UUID), client_order_id (unique), exchange_order_id (unique per account, nullable until accepted), bot_id, signal_id, mode, symbol, side, type (`market`/`limit`), time_in_force, price, quantity, filled_qty, avg_fill_price, fee_total, fee_asset, state (see state machine), state_reason, submitted_at, accepted_at, last_exchange_update_at, version (optimistic lock). CHECK filled_qty ≤ quantity. |
| `order_events` | id, order_id, from_state, to_state, source (`engine`/`exchange_ws`/`reconciler`), payload JSONB, ts. Full lifecycle trail. |
| `order_fills` | id, order_id, exchange_trade_id (unique per order), price, qty, quote_qty, fee, fee_asset, is_maker, ts |
| `positions` | id, bot_id, symbol, status (`open`/`closing`/`closed`), qty, avg_entry_price, cost_basis_quote, stop_price, take_profit_price, opened_at, closed_at. Partial unique: one open position per bot+symbol in MVP. |
| `trades` | id, bot_id, position_id, entry_order_id, exit_order_id, entry_price, exit_price, qty, entry_time, exit_time, fees_quote, gross_pnl, net_pnl, outcome (`win`/`loss`/`breakeven`), exit_reason (`tp`/`sl`/`signal`/`timeout`/`kill_switch`/`manual`), strategy_code, mode |
| `trade_performance` | bot_id, day, mode, trades, wins, gross_pnl, net_pnl, fees, max_drawdown, equity_end. PK(bot_id, day, mode). |

### Simulation & research
| Table | Key columns / constraints |
|---|---|
| `paper_sessions` | id, bot_id, started_at, ended_at, starting_balances JSONB, balances JSONB, fee_model JSONB, slippage_model JSONB, status |
| `backtest_runs` | id, user_id, strategy_code, config JSONB, model_version_id, data_range, cost_assumptions JSONB, status, metrics JSONB (net profit, win rate, PF, Sharpe, max DD, exposure, trades), equity_curve_uri, error, hypothetical=true (constant) |
| `backtest_trades` | id, backtest_run_id, same shape as trades |

### Market data (Timescale hypertables)
| Table | Key columns / constraints |
|---|---|
| `candles` | exchange, symbol, interval, open_time, open/high/low/close, volume, quote_volume, trade_count, taker_buy_volume, is_closed. PK(exchange, symbol, interval, open_time). Hypertable on open_time, compressed after 7 days. |
| `market_trades` | exchange, symbol, trade_id, ts, price, qty, is_buyer_maker. Retention 30 days. |
| `orderbook_snapshots` | exchange, symbol, ts, best_bid, best_ask, spread_bps, bid_depth_10, ask_depth_10, imbalance, levels JSONB (top N). 1 s sampling, retention 90 days. |
| `data_gaps` | exchange, symbol, interval, gap_start, gap_end, detected_at, repaired_at |

---

## 6. Core Behaviour Specifications

### 6.1 Order state machine

```mermaid
stateDiagram-v2
    [*] --> PENDING_SUBMIT: risk approved, row committed
    PENDING_SUBMIT --> SUBMITTED: request sent
    PENDING_SUBMIT --> REJECTED: local precision/min-notional failure
    SUBMITTED --> ACCEPTED: exchange ack / WS NEW
    SUBMITTED --> REJECTED: exchange reject
    SUBMITTED --> UNKNOWN: timeout / network error
    UNKNOWN --> ACCEPTED: reconciler finds order
    UNKNOWN --> REJECTED: reconciler confirms absent after grace period
    ACCEPTED --> PARTIALLY_FILLED
    ACCEPTED --> FILLED
    ACCEPTED --> CANCELED
    ACCEPTED --> EXPIRED
    PARTIALLY_FILLED --> PARTIALLY_FILLED
    PARTIALLY_FILLED --> FILLED
    PARTIALLY_FILLED --> CANCELED: remainder canceled, fills kept
    FILLED --> [*]
    CANCELED --> [*]
    REJECTED --> [*]
    EXPIRED --> [*]
```

Rules:
- Position quantity changes **only** from `order_fills`, never from the API ack.
- An `UNKNOWN` order blocks new entries for that bot until it's resolved. **Never resubmit** without first querying by `clientOrderId`.
- On startup, the engine loads all non-terminal orders, queries the exchange for each, replays missed fills (`myTrades` since last fill), rebuilds positions, and only then resumes strategies.

### 6.2 Signal → order pipeline (every order)
1. Strategy emits `Signal` or `NoTrade(reason)`. Both are persisted.
2. ML filter (entries only): `p(TP before SL within horizon)`. Persisted to `ai_predictions`. The model can veto or pass; **it cannot size or force an order**.
3. Sizer computes quantity from config (fixed-fraction, never martingale) and applies exchange rules (step size, tick size, minNotional).
4. `RiskEngine.check(intent, account_state)` runs all 10 checks from the spec, plus: kill switch, max open positions, max drawdown, trades/day, loss-streak cooldown, data freshness (stale book → reject), and no unresolved `UNKNOWN` orders. Each failure is written to `risk_events`.
5. Commit order `PENDING_SUBMIT` → submit → track.

### 6.3 Paper execution model (realistic, configurable)
- Market buy fills against the **live ask side of the order book**, walking levels for size (not mid-price), plus configurable extra slippage (bps) and latency (ms).
- Limit orders fill only when the market trades *through* the price (not on touch). Optional queue-position haircut.
- Fees: the account's **actual Coinbase fee tier** (`transaction_summary`), falling back to a conservative configurable default (entry tier). Charged in quote currency.
- Partial fills are simulated when size exceeds visible depth at the limit.

### 6.4 Backtest engine
- Event-driven replay over closed candles. Decisions use only bar *t* data and execute at bar *t+1* open plus spread and slippage.
- Intrabar TP/SL ambiguity (both touched in one bar) → **assume SL hit first** (conservative), or use 1 s / trade data when available.
- Survivorship bias: single fixed pair (BTC-USD), so not material. Documented anyway.
- Metrics: net P&L after costs, win rate, profit factor, expectancy, Sharpe/Sortino (annualized correctly for the bar frequency), max drawdown, exposure time, trade count, average hold. Report labeled **HYPOTHETICAL**.

### 6.5 ML pipeline
- Label: triple barrier. 1 if TP (e.g. +0.25%) hits before SL (−0.20%) within N bars (e.g. 15 × 1 m), 0 otherwise (SL or timeout). Labels are generated only at candidate-signal bars (meta-labeling), so the model learns "is *this signal* worth taking".
- Features: indicator values, returns over several lookbacks, realized volatility, volume z-score, spread, and OBI (order-book features are only available from collected snapshots; see Risk R4).
- Splits: chronological train/val/test with **purging + embargo** of the label horizon to prevent leakage. Walk-forward evaluation.
- Metrics: ROC-AUC, PR-AUC, Brier, log loss, reliability curve, plus *economic* metric (backtest net P&L with vs. without filter).
- Calibration: isotonic (if enough data) or sigmoid on the validation fold.
- Promotion gate: a candidate becomes `active` only if it beats the baseline on the held-out test set and is calibrated (Brier/ECE thresholds). Otherwise the strategy runs **without** the filter, and the UI says so.

---

## 7. Development Milestones

Each phase ends with: tests green, docs updated, and `docs/phases/PHASE_N.md` listing files, test results and incomplete items.

| Phase | Deliverables | Exit criteria / tests |
|---|---|---|
| **1. Inspection & architecture** ✅ | This plan | Plan approved |
| **2. Scaffolding & DB** ✅ | git init, monorepo layout, `pyproject` (uv, py3.12), ruff/mypy/pytest, pydantic-settings config per env, structlog, SQLAlchemy models for **all** tables above, Alembic initial migration, Timescale hypertables, docker-compose (postgres-timescale, redis, mailpit), health endpoint, CI skeleton | `alembic upgrade head` on clean DB; model/constraint tests; Decimal round-trip tests; CI passes |
| **3. Auth & exchange integration** ✅ | Register/login/logout/refresh, email verify, reset, RBAC, TOTP MFA, CSRF, rate limit; credential encryption; exchange connect + permission validation (reject if transfer/withdraw enabled) — re-targeted to Coinbase in Phase 3b; balances; disconnect/revoke; audit logs | Security tests (authz, token reuse, no secret in any response, rate limit); encryption round-trip + tamper tests; testnet integration test (skipped without keys) |
| **3b. Exchange pivot** ✅ | ADR-001 (Coinbase vs Kraken), adapter framework + registry, native Coinbase account adapter (JWT auth, key permissions, balances, fee tier, product rules), sandbox/production environments, balance snapshots | Signer verified with public key; adapter tests via mocked HTTP; permission policy; API tests; static-sandbox contract test (opt-in) |
| **4. Market data engine** ✅ | Coinbase WS ingest (heartbeats, level2, market_trades, ticker; 1m/5m candles built from trades), reconnection with backoff + jitter, heartbeat/staleness, validation, gap detection + REST backfill, persistence, Redis publish, historical backfill CLI | Reconnection simulation test (fake WS server), gap-repair test, validator unit tests, live smoke test |
| **5. Strategy & risk engine** ✅ | Indicators (vectorized + incremental, cross-checked), `ema_scalper_v1` with explicit no-trade rules, sizer, exchange rules, RiskEngine with all checks, kill switch (global/user/bot), `/api/risk/*` | Indicator correctness vs reference values; incremental == batch; every risk rule has pass + reject tests; property tests (no size increase after loss) |
| **6. Paper trading & backtesting** ✅ | PaperExchange, OrderManager + state machine, fill/position/P&L accounting (FIFO, Decimal), paper sessions, backtest engine + metrics, engine runtime + restart recovery for paper bots, `/api/bots`, `/api/trades`, `/api/orders`, `/api/positions`, `/api/performance`, `/api/backtests` | Simulation tests: partial fills, fees/slippage math, restart mid-position, kill switch mid-run; backtest determinism & anti-leakage; hand-verified P&L cases |
| **7. AI model** ✅ | Feature pipeline (train/inference parity), labeling, purged splits, XGBoost + calibration, pure-JSON SHA-256 registry, evaluation & promotion gate, inference in engine/backtest, prediction outcome logging, `/api/ai/*` | Leakage tests (shuffled-future features must not help; label uses only future-of-t, features only past-of-t); parity test; calibration metrics stored |
| **8. Order execution (sandbox → live)** ✅ | Coinbase `ExecutionAdapter`: preview (sandbox mode), create/cancel with `client_order_id`, private `user` WS for fills, idempotent submit, cancel, UNKNOWN grace-period handling, `ExchangeReconciler` + balance drift HALT, `/preflight` & `/confirm-live` triple-gated live mode (off by default) | Simulation: API timeout → UNKNOWN → reconcile; duplicate prevention; exchange downtime; balance drift halt; contract tests against Coinbase static sandbox |
| **9. Dashboard** ✅ | Next.js app: auth pages, Overview, Live (lightweight-charts + SSE), Bot Config, Trade History, AI Insights, Settings; hypothetical labels on paper/backtest | Vitest component & security tests, FastAPI `/api/stream` SSE PostgreSQL integration tests, offline standalone build |
| **10. Hardening & deployment** ✅ | Prod compose, Caddy TLS, non-root/read-only containers, Prometheus metrics + 9 safety alerts, Grafana dashboards, scheduled `scalper.worker`, backups (`pg_dump` + SHA-256 + verified restore drill), gitleaks/trivy/CodeQL/pip-audit/pnpm-audit in CI, `docs/operations/*` runbooks & live checklist | Full acceptance checklist (§12 of spec) walked through and recorded in `docs/phases/PHASE_10.md` |

Phase 6 comes before Phase 8 on purpose: the paper-trading path uses the same OrderManager, so live execution only adds an adapter and reconciliation on top of proven logic.

---

## 8. Risks & Unresolved Design Decisions

> [!NOTE]
> **R1 — Exchange access: resolved** by [ADR-001](adr/ADR-001-exchange-selection.md) → Coinbase Advanced Trade (all U.S. states).

> [!IMPORTANT]
> **R2 — Regulatory exposure.** A SaaS that executes trades on customers' accounts with automated strategies may be regulated in some jurisdictions (e.g. investment adviser / CTA questions in the US). This is not legal advice. Get legal review before onboarding third-party users. The MVP will include risk disclosures and avoid any profit claims.

| # | Risk | Mitigation |
|---|---|---|
| R3 | **Costs dominate scalping.** At 0.10% taker each way (0.20% round trip) plus spread and slippage, a 0.25% TP leaves very little edge. Many configs will be net-negative. | Backtests always report net after costs. The UI shows cost per trade versus TP. Default params are chosen from honest walk-forward results, and the plan accepts that the honest answer may be "no edge". Support maker (limit) entries to cut fees. |
| R4 | **No historical order-book data** for free. OBI/spread features can't be backtested from OHLCV. | Start collecting snapshots in Phase 4. v1 model uses OHLCV-derived features only. OBI/spread are used as live *risk/no-trade filters* until enough history exists, then added to v2 features. |
| R5 | **Coinbase has no matching-engine sandbox** (static mock only) | `sandbox` mode validates real orders via `preview` while simulating fills. Static sandbox used for CI contract tests. First live runs use minimum sizes. |
| R11 | **Coinbase entry-tier fees are high** (≈0.6–1.2 % taker) | Actual fee tier is fetched from the API and drives paper, backtest and risk. Maker-first entries. Expect many configs to be net-negative. |
| R6 | Docker / Redis not installed locally | Install Docker Desktop or OrbStack before Phase 2 integration tests. |
| R7 | Python 3.14 is the system default | Pin 3.12 via uv (`.python-version`). |
| R8 | Multi-user engine scaling (one asyncio process with many bots and per-user user-data streams) | Fine for MVP (tens of bots). The `BotSupervisor` is shardable by user_id hash later. |
| R9 | Clock skew breaks signed requests | Sync time offset via exchange server time; alert on drift. |
| R10 | Email delivery | Mailpit in dev. SMTP provider (SES/Postmark/Resend) in prod, configured via env. |

### Decisions needing confirmation

> Working assumptions until confirmed (Phase 2 was built on these; all are reversible):
> ~~Binance Spot Testnet~~ → Coinbase Advanced Trade (ADR-001) · single Linux VPS with Docker Compose ·
> multi-user schema, single-operator first · uv + pnpm · `arq` for background jobs.
1. ~~Exchange / region~~ — resolved: Coinbase Advanced Trade, BTC-USD.
2. **Deployment target**: single Linux VPS with Docker Compose (assumed), or a specific cloud?
3. **Multi-tenant SaaS from day one**, or single-operator first (you as the only user, with multi-user schema ready)? This affects email/MFA priority and billing (billing is out of scope unless requested).
4. **Package manager**: uv (Python) + pnpm (frontend). Both are installed.
5. **Background jobs**: `arq` (async, Redis-based) proposed over Celery for simplicity.

---

## 9. Explicitly Out of Scope for MVP
- Custodial wallets, deposits, withdrawals
- Futures/margin/shorting
- User-supplied strategy code
- LLM-based price prediction
- Billing/subscriptions
- Pairs other than BTC-USD (schema supports them)
- Custody, deposits, wallet signing, seed phrases, withdrawals or transfers of any kind
- Live (mainnet) trading enabled by default (it's built but gated, off by default)
