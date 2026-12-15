# Options Trading Module — Architecture & Domain Specification

## 1. Architectural Separation & Isolation Invariants

The Options Trading Module (`scalper.options`) operates as an independent bounded context inside the repository alongside the existing Scalping system:

```mermaid
flowchart TB
  subgraph UI["Next.js Frontend (5 Top-Level Domains)"]
    SC_UI["Scalping Trading (/dashboard/*)"]
    OPT_UI["OPTIONS TRADING (/dashboard/options/* — 15 pages)"]
    ML_UI["AI/ML Research Lab (/dashboard/studio, /ai)"]
    MI_UI["Market Intelligence (/dashboard/instruments)"]
    ADM_UI["System Administration (/dashboard/settings, /admin)"]
  end

  subgraph API["FastAPI Backend"]
    SC_API["Scalping Routers (/api/bots, /orders, /risk, /exchanges)"]
    OPT_API["Options Router (/api/options/*)"]
    SHARED["Shared Infra Only: Auth/MFA/CSRF, KeyRing AES-256-GCM, AuditLog, Structlog, DB Pool"]
  end

  subgraph OPT_DOMAIN["scalper.options (AST-Enforced Boundary)"]
    BRK["brokers/ BrokerAdapter + tastytrade / Tradier / IBKR"]
    MD["marketdata/ QuoteCache, Freshness, Scanner, Enriched Chains"]
    SEL["selection/ 6-Factor Contract Selector + Empirical Weight Calibrator"]
    RISK["risk/ 13-Check OptionsRiskEngine + Exit Evaluator + Kill Switch"]
    OMS["oms/ State Machine, Preview HMAC, Idempotency, Reconciler"]
    PAPER["paper/ Isolated Paper Account, Bid/Ask Fills, T+1 Settlement"]
    STRAT["strategies/ VWAP Retest, ORB, Momentum Pullback, Trend Cont."]
    BT["backtest/ Anti-Lookahead Engine + Data-Quality Labeling + Walk-Forward Tournament"]
    RES["research/ Purged Walk-Forward ML + PSI/Brier Drift Fallback + Grounded GenAI"]
  end

  SC_ENG["scalper-engine (:9101) — Crypto/Equity Scalping"]
  OPT_ENG["scalper-options-engine (:9103) — Options Engine"]
  PG[("PostgreSQL / TimescaleDB: 26 options_* tables (0014–0017)")]

  OPT_UI --> OPT_API --> OPT_DOMAIN
  OPT_API --> SHARED
  OPT_ENG --> OPT_DOMAIN
  OPT_DOMAIN --> PG
  SC_UI --> SC_API --> SC_ENG
```

### Enforced Boundaries
1. **Compile/CI AST Import Boundary (`tests/unit/test_options_domain_boundary.py`)**: Every `.py` module under `scalper/options/` is parsed via Python `ast` on every test run and forbidden from importing `scalper.{strategies,risk,execution,paper,engine,backtest,exchanges,instruments,ml,studio,marketdata,indicators,accounting,worker}`, `scalper.domain`, or non-identity ORM models. Bidirectional checks simultaneously prevent scalping packages from importing `scalper.options`.
2. **ML & GenAI Zero-Order-Authority Boundary (`tests/unit/test_options_m8_research_genai.py`)**: `scalper/options/research/` has zero import path to `scalper.options.oms`, `scalper.options.paper`, or `scalper.options.brokers`.
3. **Database Isolation (`0014`–`0017`)**: All 26 options tables are prefixed `options_*`; zero existing scalping tables were modified or reused for options balances, positions, orders, strategies, or kill switches.
4. **Runtime Process Isolation**: `options-engine` (`python -m scalper.options.engine`, metrics `:9103`) runs in its own hardened container independent of `engine` (`:9101`).

---

## 2. Database Schema (`0014`–`0017`, 26 Additive Tables)

| Migration | Tables |
|---|---|
| `0014_options_core` | `options_brokerage_accounts`, `options_brokerage_credentials`, `options_account_snapshots`, `options_risk_profiles`, `options_kill_switches`, `options_watchlist_items` |
| `0015_options_market` | `options_instruments`, `options_contracts`, `options_market_quotes` (TimescaleDB hypertable, 1-day chunks, compression + retention) |
| `0016_options_trading` | `options_paper_accounts`, `options_strategies`, `options_strategy_versions`, `options_signals`, `options_orders`, `options_order_events`, `options_fills`, `options_positions`, `options_trades`, `options_risk_events`, `options_trade_journals`, `options_performance_snapshots` |
| `0017_options_research` | `options_backtest_runs`, `options_backtest_results`, `options_ml_experiments`, `options_ml_models`, `options_model_deployments` |

---

## 3. Multi-Broker Integrations (`tastytrade`, `Tradier` & `Interactive Brokers`)

### 3.1 tastytrade (`scalper.options.brokers.tastytrade`)
- **Authentication**: OAuth2 Personal Grant / Refresh-Token flow (`POST /oauth/token`) with envelope-encrypted `client_id`, `client_secret`, and `refresh_token` via `KeyRing` (AES-256-GCM wrapped per-record data keys) and automatic rotated refresh-token persistence.
- **REST Endpoints**:
  - `GET /customers/me/accounts`, `GET /accounts/{acct}/balances`, `GET /accounts/{acct}/positions`, `GET /accounts/{acct}/transactions`
  - `GET /option-chains/{symbol}/nested`, `GET /instruments/equity-options/{symbol}`, `GET /api-quote-tokens`
  - `POST /accounts/{acct}/orders/dry-run` (pre-submission fee & buying-power check)
  - `POST /accounts/{acct}/orders` (single attempt — never retried on timeout), `PUT /accounts/{acct}/orders/{id}`, `DELETE /accounts/{acct}/orders/{id}`, `GET /accounts/{acct}/orders/{id}`, `GET /accounts/{acct}/orders`
- **Persistent DXLink & Account Streamer WebSockets + Redis Quote Bus**: `PersistentDxlinkStreamer` in `options-engine` subscribes to `Quote`, `Trade`, `Summary`, `Greeks`, and `Candle` (`5m`) feeds and publishes sub-second snapshots into Redis (`options:md:*`), while `PersistentAccountStreamer` (`wss://streamer.cert.tastyworks.com` / `wss://streamer.tastyworks.com`) pushes real-time `Order`, `CurrentPosition`, and `AccountBalance` notifications to wake `OptionsReconciler` immediately. **Last-traded option prices are never treated as executable.**

### 3.2 Tradier (`scalper.options.brokers.tradier`)
- **Environments**: Sandbox (`https://api.sandbox.tradier.com/v1`) and Production (`https://api.tradier.com/v1`).
- **Authentication**: Bearer API Access Token (`Authorization: Bearer <token>`, sealed via `KeyRing`), with optional 3-legged OAuth `/oauth/refreshtoken` rotation.
- **REST Endpoints**:
  - `GET /user/profile`, `GET /accounts/{acct}/balances`, `GET /accounts/{acct}/positions`, `GET /accounts/{acct}/history`
  - `GET /markets/options/expirations?strikes=true`, `GET /markets/options/chains?greeks=true` (ORATS Greeks), `GET /markets/quotes?greeks=true`, `GET /markets/timesales?interval=5min`
  - `POST /accounts/{acct}/orders` with `preview=true` (`dry_run_order`) and live single-leg limit `buy_to_open` / `sell_to_close` with `tag={client_order_id}` (never retried on timeout), `PUT /accounts/{acct}/orders/{id}`, `DELETE /accounts/{acct}/orders/{id}`, `GET /accounts/{acct}/orders/{id}`, `GET /accounts/{acct}/orders?includeTags=true`.

### 3.3 Interactive Brokers (`scalper.options.brokers.ibkr`)
- **Environments**: Paper / Sandbox (`DU...` / `DF...` accounts filtered cleanly away from live `U...` accounts in `sandbox` mode) and Production (`U...` accounts) via IBKR Web API (`https://api.ibkr.com/v1/api`) or an SSRF-validated Client Portal Gateway URL (`.../v1/api`).
- **Authentication & Session Bridge**: Bearer Access / Session Token (`Authorization: Bearer <token>`, sealed via `KeyRing`) with optional OAuth 2.0 `/oauth2/api/v1/token` refresh rotation, `/iserver/auth/status` + `/iserver/auth/ssodh/init` brokerage session priming, and `/tickle` WebSocket session tokens.
- **REST Endpoints**:
  - `GET /portfolio/accounts`, `GET /iserver/accounts`, `GET /portfolio/{acct}/summary` (clamping cash-account buying power to `settledcash`), `GET /portfolio/{acct}/positions/0`, `GET /iserver/account/trades`
  - `GET /iserver/secdef/search`, `GET /iserver/secdef/strikes`, `GET /iserver/secdef/info` (`conid` <-> canonical 21-char `OccSymbol.padded()` mapping)
  - `GET /iserver/marketdata/snapshot` (2-pass pre-flight handling for fields `84` bid, `86` ask, `31` last, `7308`–`7311` Greeks, `7633` IV%, `7638` open interest — never synthesizing executable quotes from `31` last), `GET /iserver/marketdata/history?bar=5min`
  - `POST /iserver/account/{acct}/orders/whatif` (`dry_run_order` after mandatory snapshot prime), `POST /iserver/account/{acct}/orders` with `cOID={client_order_id}` (single attempt — never retried on timeout; standard precautionary warnings confirmed via `POST /iserver/reply/{id}` while margin-deficit / uncovered-short warnings are hard-rejected), `POST /iserver/account/{acct}/order/{id}`, `DELETE /iserver/account/{acct}/order/{id}`, `GET /iserver/account/order/status/{id}`, `GET /iserver/account/orders`.

---

## 4. 13-Check Deterministic `OptionsRiskEngine` & OMS Safety

Every order preview and submission synchronously evaluates all 13 checks:
1. `kill_switch` (Options-only `options_kill_switches`; reduce-only `sell_to_close` exits remain permitted)
2. `broker_and_mode_auth` (account status + triple live gate)
3. `contract_and_order_eligibility` (long single-leg `call`/`put` `limit` only; blocks naked shorts, multi-leg spreads, market orders, margin borrowing, 0DTE, and disallowed underlyings/DTE)
4. `quote_freshness` (two-sided uncrossed `bid`/`ask` within `max_quote_age_seconds`)
5. `bid_ask_spread` (`spread / mid * 100 <= max_spread_pct`)
6. `premium_ceiling` (`debit <= max_premium_per_trade`)
7. `fee_schedule` (broker dry-run fees or configured commission + clearing fee schedule)
8. `max_possible_loss` (`debit + open_fees + close_fees <= max_loss_per_trade`)
9. `buying_power_and_settled_cash` (enforces T+1 settled cash in cash accounts)
10. `daily_loss_and_streak` (daily realized loss cap & consecutive-loss circuit breaker)
11. `position_and_trade_count_limits` (`max_contracts`, `max_open_positions`, `max_trades_per_day`, and held long quantity on `sell_to_close`)
12. `duplicate_order_guard` (blocks concurrent working order on same `(occ_symbol, action)`)
13. `trading_hours` (enforces configurable entry window and forced EOD exit cutoff)
