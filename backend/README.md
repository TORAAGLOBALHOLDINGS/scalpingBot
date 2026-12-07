# Scalper Backend (`backend/`)

Python 3.12 package (`scalper`) delivering the FastAPI service (`scalper.api.main:app`), real-time market-data & trading execution engine (`python -m scalper.engine`), background maintenance worker (`python -m scalper.worker`), and research/backtest/ML CLI (`python -m scalper.cli`).

> **Safety Notice:** Financial accounting uses exact `Decimal` / PostgreSQL `NUMERIC(38,18)` serialized as fixed-point strings. ML artifacts use SHA-256-verified pure UTF-8 JSON (zero `pickle`/`joblib`). Live trading is disabled by default (`SCALPER_LIVE_TRADING_ENABLED=false`).

## Runtimes

- **`scalper.api.main:app`** (`:8000`) — Cookie+CSRF Argon2id/JWT/TOTP auth, AES-256-GCM exchange credential management, bot lifecycle & 8-check live preflight, trade/order/position/performance read APIs, backtest & AI registry APIs, `/api/stream` SSE fan-out, `/health/{live,ready}`, and `/metrics`.
- **`python -m scalper.engine`** (`:9101/metrics`) — Coinbase public WebSocket ingestion (`OrderBook`, `CandleBuilder`, `FeedHealth`, `BatchWriter`, `RedisPublisher`, startup `Backfiller`), `BotSupervisor` running `PaperBotRunner` (`paper` & `sandbox` order-preview) and `LiveBotRunner` (Coinbase REST + private `user` WS + 30s `ExchangeReconciler` with balance-drift `HALT`).
- **`python -m scalper.worker`** (`:9102/metrics`) — Scheduled ex-post `AIPrediction` triple-barrier outcome scoring, recent 1m candle gap repair, and data retention cleanup (`user_sessions`, `market_trades`, `orderbook_snapshots`). Never places or cancels orders.

## Development & Tests

```bash
uv sync
scripts/dev-postgres.sh start
TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper_test uv run pytest -q
uv run ruff check src tests alembic
uv run ruff format --check src tests alembic/env.py
uv run mypy
scripts/dev-postgres.sh stop
```
