# Scalper — Non-Custodial AI-Assisted BTC/USD Spot Scalping Platform

> **Risk & Non-Custodial Disclosure**
> - **Substantial Risk of Loss:** Cryptocurrency trading—especially short-horizon scalping—carries substantial risk of financial loss. Fees, bid-ask spreads, and slippage can exceed gross price movement. This software does **not** promise, imply, or guarantee profits.
> - **Hypothetical Simulation Results:** All paper-trading, Coinbase sandbox order-preview, and historical backtest results are **HYPOTHETICAL** and do not reflect real exchange execution.
> - **Non-Custodial Architecture:** Funds remain 100% in your own exchange account. Scalper never holds deposits, creates wallets, collects seed phrases, or withdraws funds—and automatically refuses any API key with transfer/withdrawal permission enabled (`can_transfer == true`).
> - **Live Trading Disabled by Default:** Real-money order execution is **OFF** by default (`SCALPER_LIVE_TRADING_ENABLED=false`) across code defaults and every environment template.

---

## Documentation Index

- **[Comprehensive User & Operator Guide](docs/USER_GUIDE.md)** — End-to-end onboarding, all 6 dashboard views, paper/sandbox/live bot setup, backtesting, AI filter training, CLI commands, and troubleshooting FAQ
- **[ADR-001: Exchange Selection (Coinbase Advanced Trade)](docs/adr/ADR-001-exchange-selection.md)** — U.S. exchange evaluation and non-custodial `BTC/USD` spot design
- **[Master Architecture & Implementation Plan](docs/IMPLEMENTATION_PLAN.md)** & **[Phase 1–10 Delivery Reports](docs/phases/)**
- **Production Operations & Security Runbooks:**
  - **[Linux VPS / Cloud Deployment Guide](docs/operations/DEPLOYMENT.md)**
  - **[Security Architecture & Key Rotation](docs/operations/SECURITY_AND_KEY_ROTATION.md)**
  - **[Backup & Verified Disaster Recovery](docs/operations/BACKUP_AND_RECOVERY.md)**
  - **[Incident Runbooks & Triple-Gated Live Go-Live Checklist](docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md)**

---

## Architecture & Key Capabilities

```mermaid
flowchart LR
    WEB["Next.js 15 Dark Dashboard<br/>TradingView Charts + SSE"] --> EDGE["Caddy Auto-TLS / Proxy"]
    EDGE --> API["FastAPI Service (api)<br/>Cookies + CSRF + TOTP + RBAC"]
    ENG["Trading Engine (engine)<br/>WS Market Feed · EmaScalper · ML Filter<br/>18-Check RiskEngine · Reconciler"]
    WRK["Maintenance Worker (worker)<br/>ML Outcome Scoring · Gap Repair · Retention"]
    PG[("TimescaleDB / PostgreSQL 16<br/>29 Tables · Exact NUMERIC(38,18)")]
    REDIS[("Redis 7.4<br/>Live md:* Cache · Rate Limits")]
    CB["Coinbase Advanced Trade<br/>Public WS · REST · Private user WS"]

    API <--> PG & REDIS
    ENG <--> PG & REDIS
    WRK <--> PG & REDIS
    ENG <--> CB
    API --> CB
```

- **Exact Financial Accounting:** Python `Decimal` and PostgreSQL `NUMERIC(38,18)` serialized over JSON as fixed-point strings (`DecimalStr`). Positions and P&L mutate strictly from confirmed fills—never from order submission acknowledgments.
- **Cost-Aware Strategy & Synchronous 18-Check Risk Engine:** Built-in `ema_scalper` v1 (`EMA 9/21`, `RSI 14`, `ATR 14`, rolling `VWAP 60`, momentum, volume ratio, L2 book imbalance, and round-trip fee/spread/slippage edge gate) guarded in-process by `RiskEngine` and global/user/bot **Emergency Kill Switches**.
- **Calibrated Pure-JSON AI Filter:** Cost-aware triple-barrier meta-labeling (`XGBoost` / `LogisticRegression`) with purged + embargoed walk-forward splits, validation-only Isotonic/Platt calibration, an out-of-sample promotion gate, and SHA-256-verified pure UTF-8 JSON model bundles (zero `pickle`/`joblib`).
- **Cookie-Only Session & Envelope Secret Security:** Argon2id passwords, short-lived `HttpOnly` access cookies, rotating SHA-256 refresh sessions with reuse revocation, double-submit CSRF (`X-CSRF-Token`), TOTP 2FA, zero browser `localStorage`/`sessionStorage` secrets, and per-record AES-256-GCM envelope encryption (`KeyRing`).
- **Dark Real-Time Trading Dashboard:** Next.js 15 + React 19 + TypeScript + Tailwind CSS + TradingView Lightweight Charts + cookie-authenticated Server-Sent Events (`/api/stream`) across **Overview**, **Live Trading**, **Bots & Backtest Lab**, **Trade History**, **AI Insights**, and **Settings**.

---

## Repository Layout

```text
backend/     Python 3.12 package `scalper` (FastAPI api + live engine + maintenance worker + CLI)
frontend/    Next.js 15 + React 19 + TypeScript + Tailwind + TradingView Lightweight Charts UI
infra/       Caddy TLS edge proxy, Prometheus scrape & 9 safety alert rules, Grafana dashboards
scripts/     SHA-256-verified PostgreSQL backup & single-transaction restore scripts
env/         Stage templates: local, paper, sandbox, testnet, production (all live_trading=false)
docs/        USER_GUIDE.md, ADR-001, IMPLEMENTATION_PLAN.md, phases/, and operations/ runbooks
```

---

## Three-Stage Rollout Model

1. **Stage 1 — `paper` (Default):** Live Coinbase public WebSocket `BTC/USD` feed + simulated fills walking live Level-2 order-book depth with configurable fees and slippage (**HYPOTHETICAL**; no exchange key required).
2. **Stage 2 — `sandbox` (Coinbase Order Preview):** Connects your restricted **View + Trade** (`¬Transfer`) Coinbase CDP key and validates every signal against Coinbase's real `POST /api/v3/brokerage/orders/preview` endpoint and real fee tier while simulating fills locally (**HYPOTHETICAL**; zero orders placed on Coinbase).
3. **Stage 3 — `live` (Triple-Gated Real Execution):** Disabled by default. Requires (1) `SCALPER_LIVE_TRADING_ENABLED=true` in `SCALPER_APP_ENV=production`, (2) all 8 automated live preflight checks passing (`POST /api/bots/{id}/preflight`), and (3) explicit user confirmation phrase `"I UNDERSTAND LIVE TRADING RISKS"` (`POST /api/bots/{id}/confirm-live`). Treats Coinbase REST + private `user` WebSocket as the source of truth and halts immediately on base-balance reconciliation drift.

---

## Quick Start — Option A: Podman or Docker Compose (Recommended)

```bash
cp .env.example .env              # set URL-safe POSTGRES_PASSWORD and REDIS_PASSWORD
cp env/local.env.example env/local.env

# Start full stack with Podman:
podman compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

# Or with Docker:
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

### Local Development Endpoints

| Service | URL / Host Port | Notes |
|---|---|---|
| **Web Dashboard** | http://localhost:3000 | Next.js 15 UI (proxies `/api/*` to `api:8000`) |
| **FastAPI Health** | http://localhost:8000/health/ready | Verifies TimescaleDB + Redis readiness |
| **OpenAPI / Swagger** | http://localhost:8000/api/docs | Interactive API docs (non-production only) |
| **Mailpit Inbox** | http://localhost:8025 | Local email viewer (`SCALPER_EMAIL_BACKEND=smtp`) |
| **TimescaleDB (PG16)** | `127.0.0.1:5434` (`-> 5432`) | Configurable via `POSTGRES_HOST_PORT` |
| **Redis 7.4** | `127.0.0.1:6379` | Configurable via `REDIS_HOST_PORT` |

See **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** for step-by-step account registration, email verification, 2FA setup, and creating your first paper bot.

---

## Quick Start — Option B: Bare-Metal Local Development (`uv` + `pnpm`)

```bash
# 1. Backend (Python 3.12 via uv)
cd backend
uv sync
scripts/dev-postgres.sh start             # throwaway Postgres 15 on localhost:55432
export SCALPER_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper
uv run alembic upgrade head

uv run uvicorn scalper.api.main:app --reload   # Terminal 1: FastAPI (:8000)
uv run python -m scalper.engine                # Terminal 2: Market-data & bot engine (:9101)
uv run python -m scalper.worker                # Terminal 3: Maintenance worker (:9102)

# 2. Frontend (Node 22 + pnpm 11)
cd ../frontend
pnpm install
pnpm dev                                       # Terminal 4: Dashboard (http://localhost:3000)
```

---

## Research, Backtesting & ML Training CLI

Run via `podman exec -it scalper-worker-1 python -m scalper.cli ...` (or `uv run python -m scalper.cli ...` inside `backend/`):

```bash
python -m scalper.cli backfill --symbol BTC/USD --interval 1m --days 30
python -m scalper.cli find-gaps --symbol BTC/USD --hours 24
python -m scalper.cli repair-gaps --symbol BTC/USD --hours 24
python -m scalper.cli signal-preview --days 7 --maker-rate 0.0005 --taker-rate 0.0010
python -m scalper.cli backtest --days 7 --maker-rate 0.0005 --taker-rate 0.0010 --params '{"entry_liquidity":"maker"}'
python -m scalper.cli train-model --days 30 --algorithm xgboost --calibration auto
```

---

## Automated Tests & Security Audits

```bash
# Backend lint, strict typing, PostgreSQL integration tests, and vulnerability scan
cd backend
uv run ruff check src tests alembic && uv run ruff format --check src tests alembic/env.py
uv run mypy
TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper_test uv run pytest -q
COINBASE_CONTRACT_TESTS=1 uv run pytest tests/contract

# Frontend TypeScript check, Vitest unit/security suites, standalone build, and package audit
cd ../frontend
pnpm typecheck && pnpm test && pnpm build && pnpm audit
```

---

## Production Deployment

Follow **[docs/operations/DEPLOYMENT.md](docs/operations/DEPLOYMENT.md)** and **[docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md](docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md)** before deploying to a Linux VPS or cloud instance:

```bash
SCALPER_ENV_FILE=env/production.env \
  docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```
