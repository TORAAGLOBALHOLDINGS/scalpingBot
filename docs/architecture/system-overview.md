# System Overview & Domain Isolation Architecture

Scalper is architected as a **modular, strictly bounded quantitative trading and MLOps platform**. Rather than running market data ingestion, strategy inference, risk checks, options chains, and heavy ML training inside a single monolithic web worker, Scalper splits concerns across **four independent Python runtime processes**, a **Next.js 15 UI**, a **Caddy TLS edge**, **PostgreSQL 16 + TimescaleDB**, and **Redis 7.4**.

---

## 1. Runtime Process Topology

| Process / Service | Entrypoint | Exposed Port | Responsibilities |
|---|---|---|---|
| **`scalper-api`** | `uvicorn scalper.api.main:app` | `:8000` (HTTP + `/metrics`) | Stateless FastAPI control plane: cookie JWT auth, CSRF, TOTP MFA, REST endpoints (`/api/*`), Server-Sent Events (`/api/stream`, `/api/options/stream`), synchronous pre-trade order previews |
| **`scalper-engine`** | `python -m scalper.engine` | `:9101` (`/metrics`) | Dedicated Scalping runtime: Coinbase Public & Private `user` WebSockets, Alpaca Equities feed, MT5 Gold HTTPS polling feed, `BotSupervisor` (distributed Redis symbol leases), 5 scalping strategies, passive `post_only` maker BUY re-pegging, 18-check `RiskEngine`, 30s self-healing paper reconciler & live `ExchangeReconciler` |
| **`scalper-options-engine`** | `python -m scalper.options.engine` | `:9103` (`/metrics`) | Dedicated Options runtime: `PersistentDxlinkStreamer` (OPRA quotes, Greeks, 5m bars), `PersistentAccountStreamer`, 4 versioned options strategies, cross-strategy signal ranker, 13-check `OptionsRiskEngine`, connected sandbox broker routing, RTH-gated automated exit evaluator, `OptionsReconciler`, and `16:05 ET` Post-Close RTH Digest |
| **`scalper-worker`** | `python -m scalper.worker` | `:9102` (`/metrics`) | Asynchronous background worker: Studio walk-forward ML training & HPO jobs (`worker:jobs`), optional candle-close AI agent & journal review sweeps (`scalper.agents.scheduler`), 15-minute diurnal PSI drift sweeps, 1m candle gap detection & REST repair, AI triple-barrier outcome scoring, TimescaleDB retention |
| **`scalper-frontend`** | `node server.js` (Next.js 15 standalone) | `:3000` | React 19 / TypeScript workspace rendering all 5 operational domains with contextual breadcrumbs, 4-stage Options workflow bar, 3-Vault Hub, live SSE streaming, and TradingView Lightweight Charts |
| **`mt5-bridge`** *(opt-in `--profile mt5`)* | `/usr/local/bin/entrypoint.sh` | `127.0.0.1:6080` (`noVNC`), `:8443` (SAN-TLS) | Self-hosted MetaTrader 5 Desktop UI (`Xvfb` + `Wine` + `x11vnc` + `noVNC`) + Wine IPC worker + SAN-TLS FastAPI Bridge Host sharing a read-only CA cert volume (`mt5_bridge_tls`) with `api`/`engine`/`worker` (`v0.9.0`) |
| **`caddy`** *(prod)* | `caddy run` | `:80`, `:443` | Automatic Let's Encrypt TLS, strict security headers (`CSP`, `HSTS`, `X-Frame-Options`), unbuffered SSE proxy, and public `/metrics` block (`HTTP 403`) |

---

## 2. Four-Layer Domain Isolation Firewall

A foundational architectural requirement of Scalper is that the **Options Day-Trading Module (`scalper.options`)** and the **Multi-Asset Scalping Module** cannot destabilize, mutate, or cross-contaminate one another—and that **AI/ML & Generative AI subsystems hold zero order-execution authority**.

```mermaid
flowchart LR
  subgraph SCALP["Bounded Context A: Multi-Asset Scalping"]
    S1["scalper.strategies / indicators"]
    S2["scalper.risk (18-Check RiskEngine)"]
    S3["scalper.execution / paper / engine"]
    S4["scalper.exchanges (Coinbase, Alpaca)"]
    S5["scalper.studio / ml"]
  end

  subgraph SHARED["Permitted Shared Infrastructure Only"]
    C1["scalper.core (Settings, Async DB Pool, Redis, Structlog)"]
    C2["scalper.security (KeyRing AES-256-GCM, Auth Cookies, CSRF, TOTP)"]
    C3["scalper.db.models.identity & audit (Users, Sessions, AuditLog)"]
  end

  subgraph OPT["Bounded Context B: Options Day-Trading (scalper.options)"]
    O1["options.brokers (tastytrade, Tradier, IBKR)"]
    O2["options.marketdata / selection / strategies"]
    O3["options.risk (13-Check OptionsRiskEngine & Exits)"]
    O4["options.oms / paper (Order State Machine & Reconciler)"]
    O5["options.research (Purged RTH ML, PSI Monitor, GenAI)"]
  end

  SCALP --> SHARED
  OPT --> SHARED
  O5 -. "READ-ONLY ADVISORY<br/>(AST Firewall blocks oms/paper/brokers)" .-> O2
```

### Invariant 1 — Compile/CI AST Import Firewall (`test_options_domain_boundary.py`)
On every test run, `backend/tests/unit/test_options_domain_boundary.py` parses the Python Abstract Syntax Tree (`ast`) of **every** `.py` file across `backend/src/scalper/`:

- Modules inside `scalper/options/` are **forbidden** from importing `scalper.strategies`, `scalper.risk`, `scalper.execution`, `scalper.paper`, `scalper.engine`, `scalper.backtest`, `scalper.exchanges`, `scalper.instruments`, `scalper.ml`, `scalper.studio`, `scalper.marketdata`, `scalper.indicators`, `scalper.accounting`, `scalper.worker`, `scalper.agents`, `scalper.domain`, or any scalping/studio ORM model.
- Conversely, all scalping, worker, and Studio packages are **forbidden** from importing `scalper.options` or `scalper.agents`. `scalper.ai_providers` is independent of both trading domains, while `scalper.agents` sits strictly above them as an advisory & 3-mode approval orchestration layer (`0019`–`0021`).

### Invariant 2 — ML & GenAI Zero-Order-Authority Firewall (`test_options_m8_research_genai.py`)
- `scalper/options/research/` is AST-verified to have **zero** import path to `scalper.options.oms`, `scalper.options.paper`, or `scalper.options.brokers`.
- Similarly, in Scalping & AI Trading Studio, custom Python code runs in an isolated `python -I` subprocess with `env={"PYTHONHASHSEED": "0"}`, `RLIMIT_FSIZE=0`, and zero network/DB access.
- Every ML score or GenAI suggestion is strictly an upstream filter or read-only explanation; every order must still pass the deterministic `RiskEngine` (18 checks) or `OptionsRiskEngine` (13 checks).

### Invariant 3 — Disjoint Database Tables & Redis Keyspaces
- **PostgreSQL / TimescaleDB**: Options trading uses **27 dedicated `options_*` tables** added in migrations `0014`–`0018`. Zero rows in `bots`, `bot_configs`, `orders`, `positions`, `trades`, `kill_switches`, or `candles` are shared with options trading. Rolling back `alembic downgrade 0013` cleanly removes the entire Options schema without touching a single scalping record.
- **Redis Keyspace Partitioning**:

| Key Prefix | Owner Domain | Purpose |
|---|---|---|
| `md:ticker:*`, `md:book:*`, `md:candle:*` | Scalping (`scalper-engine`) | Sub-second spot ticker, L2 order book, and streaming candle snapshots |
| `lease:bot:*`, `engine:heartbeat` | Scalping (`scalper-engine`) | Active/standby distributed bot ownership leases and engine liveness |
| `worker:jobs` | Studio / Maintenance (`scalper-worker`) | Async experiment/HPO/retrain wake-up queue |
| `options:md:quote:*`, `options:md:underlying:*` | Options (`scalper-options-engine`) | Real-time DXLink/broker two-sided option quotes, Greeks, and underlying snapshots |
| `options:reconcile:wakeup`, `options:streamer:*` | Options (`scalper-options-engine`) | Account Streamer push notifications & reconciler health telemetry |
| `options:ml:health:*`, `options:digest:*` | Options (`scalper-options-engine`) | Cached RTH PSI/Brier drift posture and 14-session `16:05 ET` Post-Close Digest store |
| `rl:*`, `sse:conn:*` | Shared Edge (`scalper-api`) | Sliding-window HTTP rate limiters and per-user concurrent SSE connection caps |

### Invariant 4 — Exact Fixed-Point `Decimal` Accounting
IEEE-754 binary floating-point numbers (`float`) are never used for financial state:

- All prices, contract multipliers, quantities, cash balances, `T+1` settled funds, commissions, clearing fees, Greeks, and P&L columns are typed as Python `Decimal` and persisted as `NUMERIC(38, 18)` (or `NUMERIC(20, 8)` / `NUMERIC(24, 8)` in domain-specific options columns).
- API schemas serialize monetary fields as exact decimal strings (`DecimalStr`) to prevent JavaScript `Number` precision loss in the browser.

---

## 3. Container Network Segmentation & Security Posture

In production (`docker-compose.yml` + `docker-compose.prod.yml`), containers are partitioned across three Docker networks:

1. **`edge`**: Connects `caddy` exclusively to `frontend:3000` and `api:8000` (with `/metrics` blocked at `caddy`).
2. **`internal` (`internal: true` — zero outbound internet routing)**: Isolates `postgres`, `redis`, `prometheus`, `alertmanager`, and `grafana`. Even if an internal data container were compromised, the Docker bridge drops any egress packet.
3. **`egress`**: Granted only to processes requiring outbound TLS connections (`api`, `engine`, `options-engine`, `worker`, `caddy`) to reach Coinbase, Alpaca, tastytrade, Tradier, Interactive Brokers, and SMTP servers.

Every Python application container runs as unprivileged user `scalper` (`UID 10001`), with `read_only: true` root filesystems, `cap_drop: [ALL]`, and `security_opt: ["no-new-privileges:true"]`.
