# Scalper — Non-Custodial AI-Assisted BTC/USD Spot Scalping Platform

> **Risk disclosure:** Cryptocurrency trading carries substantial risk of loss. This software
> does **not** guarantee profits. All paper-trading, Coinbase sandbox order-preview, and backtest
> results are **hypothetical** and do not reflect real exchange execution. Live trading is
> **disabled by default** (`SCALPER_LIVE_TRADING_ENABLED=false`).

Status: **All 10 phases complete** (architecture, PostgreSQL/Timescale schema & migrations, Argon2id/cookie/CSRF/TOTP auth & AES-256-GCM credential encryption, Coinbase Advanced Trade `BTC/USD` spot adapter, live WebSocket market-data engine, `EmaScalper` & synchronous 18-check `RiskEngine` + kill switch, paper trading & net-after-cost backtester, calibrated pure-JSON AI probability filter, Coinbase sandbox preview & triple-gated live execution/reconciliation, Next.js 15 dark real-time dashboard, and hardened Docker/Caddy/Prometheus/Grafana/CI/runbook deployment).

- Exchange architecture decision: [docs/adr/ADR-001-exchange-selection.md](docs/adr/ADR-001-exchange-selection.md)
- Master plan & phase reports: [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md), [docs/phases/](docs/phases/)
- Operations, security & runbooks:
  - [Deployment Guide](docs/operations/DEPLOYMENT.md)
  - [Security & Key Rotation](docs/operations/SECURITY_AND_KEY_ROTATION.md)
  - [Backup & Disaster Recovery](docs/operations/BACKUP_AND_RECOVERY.md)
  - [Incident Runbooks & Live Go-Live Checklist](docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md)

## Repository Layout

```
backend/     Python 3.12 package `scalper` (FastAPI api + live engine + maintenance worker + CLI)
frontend/    Next.js 15 + React 19 + TypeScript + Tailwind + TradingView Lightweight Charts UI
infra/       Caddy TLS edge proxy, Prometheus scrape/alert configs, Grafana provisioned dashboards
scripts/     SHA-256-verified PostgreSQL backup & single-transaction restore scripts
env/         Stage templates: local, paper, sandbox, testnet, production (all live_trading=false)
docs/        ADR-001, implementation plan, Phase 1–10 reports, and production operations runbooks
```

## Non-Custodial & Rollout Model

Coinbase Advanced Trade (`BTC/USD` spot). Users retain 100% custody of funds on Coinbase and connect restricted CDP API keys with **View + Trade** permissions only — `key_permissions` is verified on connect, re-validation, and live preflight so any key with `can_transfer == true` is rejected. No wallets, seed phrases, deposits, or withdrawals exist.

Rollout progression:
1. **`paper`** — Live Coinbase market data + L2 order-book-walking simulated fills (**HYPOTHETICAL**).
2. **`sandbox`** — Live Coinbase market data + real `POST /api/v3/brokerage/orders/preview` validation + simulated fills (**HYPOTHETICAL**).
3. **`live`** — Triple-gated (`SCALPER_LIVE_TRADING_ENABLED=true` in `production` + 8-check live preflight + `"I UNDERSTAND LIVE TRADING RISKS"` confirmation), treating Coinbase REST + private `user` WebSocket as the authoritative source of truth.

## Local Quick Start (without Docker)

### 1. Backend API, Engine & Worker

```bash
cd backend
uv sync                                   # installs locked Python 3.12 dependencies
scripts/dev-postgres.sh start             # local Postgres 15 on localhost:55432
export SCALPER_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper
uv run alembic upgrade head

# Terminal 1 — FastAPI REST + SSE server (:8000)
uv run uvicorn scalper.api.main:app --reload

# Terminal 2 — Live Coinbase market-data + strategy/risk/execution engine (:9101/metrics)
uv run python -m scalper.engine

# Terminal 3 — Scheduled maintenance worker: outcome scoring, gap repair, retention (:9102/metrics)
uv run python -m scalper.worker
```

### 2. CLI Research & Training Tools

```bash
cd backend
uv run python -m scalper.cli backfill --days 30       # historical 1m candles from Coinbase REST
uv run python -m scalper.cli find-gaps --hours 24
uv run python -m scalper.cli signal-preview --days 7  # hypothetical ema_scalper signal scan
uv run python -m scalper.cli backtest --days 7        # hypothetical net-of-cost OHLCV backtest
uv run python -m scalper.cli train-model --days 30    # train, calibrate & gate pure-JSON ML filter
```

### 3. Next.js Dark Trading Dashboard

```bash
cd frontend
pnpm install
pnpm dev                                  # http://localhost:3000 (proxies /api/* to :8000)
```

## Automated Verification & Security Scans

```bash
# Backend
cd backend
TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper_test uv run pytest
uv run ruff check src tests alembic && uv run ruff format --check src tests alembic/env.py
uv run mypy
COINBASE_CONTRACT_TESTS=1 uv run pytest tests/contract

# Frontend
cd ../frontend
pnpm typecheck && pnpm test && pnpm build && pnpm audit
```

## Docker Compose Deployment

```bash
# Local development stack (Postgres/Timescale, Redis, API, Engine, Worker, Frontend, Mailpit)
cp .env.example .env
cp env/local.env.example env/local.env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build

# Hardened production stack (+ Caddy auto-TLS, Prometheus alerts, Grafana on 127.0.0.1:3001)
# Follow docs/operations/DEPLOYMENT.md first!
SCALPER_ENV_FILE=env/production.env \
  docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```
