# Scalper — AI-assisted BTC/USDT Scalping Platform

> **Risk disclosure:** Cryptocurrency trading carries substantial risk of loss. This software
> does **not** guarantee profits. All paper-trading and backtest results are **hypothetical**
> and do not reflect real execution. Live trading is disabled by default.

Status: **Phase 3b complete** (scaffolding, database, auth, Coinbase Advanced Trade account connection).
Exchange decision: [ADR-001](docs/adr/ADR-001-exchange-selection.md). See
[docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and [docs/phases/](docs/phases/).

## Layout

```
backend/     Python 3.12 package `scalper` (FastAPI api; engine + worker in later phases)
frontend/    Next.js dashboard (Phase 9)
infra/       Caddy / Prometheus / Grafana configs (Phase 10)
env/         Environment templates: local, paper, sandbox, production
docs/        Architecture, plan, per-phase reports
```

## Backend quick start (no Docker)

```bash
cd backend
uv sync                                   # installs Python 3.12 deps from uv.lock
scripts/dev-postgres.sh start             # throwaway Postgres on :55432 (Homebrew postgresql@15)
export SCALPER_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper
uv run alembic upgrade head
uv run uvicorn scalper.api.main:app --reload
curl localhost:8000/health/live
```

## Exchange

Coinbase Advanced Trade, BTC-USD spot. Users connect a CDP API key with **View + Trade** only.
Keys that can transfer funds are refused, which is verified through Coinbase's `key_permissions` endpoint.
Rollout: `paper` → `sandbox` (orders validated by Coinbase, never placed) → `live` (explicit opt-in).
No custody, deposits, wallet keys or withdrawals.

## Tests

```bash
cd backend
uv run pytest                                            # unit tests (integration auto-skipped)
TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper_test \
  uv run pytest                                          # + integration (DB is wiped!)
uv run ruff check src tests alembic && uv run mypy
COINBASE_CONTRACT_TESTS=1 uv run pytest tests/contract   # real Coinbase endpoints (network)
```

## Docker (requires Docker Desktop / OrbStack / Colima)

```bash
cp .env.example .env              # set POSTGRES_PASSWORD, REDIS_PASSWORD (URL-safe chars)
cp env/local.env.example env/local.env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```
