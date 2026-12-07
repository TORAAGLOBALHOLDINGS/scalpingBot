# Phase 2 — Project Scaffolding & Database

Status: **complete**. Date: 2026-12-06.

## What was built

| Area | Files | Notes |
|---|---|---|
| Python project | `backend/pyproject.toml`, `uv.lock`, `.python-version` | Python 3.12 pinned; uv-managed; ruff + mypy `--strict` configured |
| Config | `src/scalper/core/config.py` | pydantic-settings, `SCALPER_` prefix. **Live trading off by default, refused outside `production`**. Production refuses placeholder/short secrets and insecure cookies. |
| Logging | `core/logging.py` | structlog JSON, recursive redaction of secrets/tokens/passwords |
| IDs | `core/ids.py` | Monotonic UUIDv7; deterministic `clientOrderId` ⇄ internal order id (Binance-compatible, 28 chars) |
| Money | `core/money.py` | `to_decimal` rejects floats/NaN/Inf; DB quantization (half-even, 18 dp); `floor_to_step` for lot/tick sizes |
| DB engine | `core/db.py` | Async SQLAlchemy 2.x + asyncpg, UTC session timezone |
| Domain | `domain/enums.py`, `domain/order_state.py` | All enums; pure order state machine with allowed-transition table |
| ORM models | `db/base.py`, `db/models/*.py` | **27 tables** (see plan §5). `NUMERIC(38,18)` for every monetary/quantity column; `timestamptz` everywhere; enums stored as VARCHAR + CHECK |
| Migrations | `alembic/versions/0001_initial_schema.py`, `0002_timescale_audit_seed.py` | 0001 = schema. 0002 = Timescale hypertables + compression/retention (only if extension present), **append-only trigger on `audit_logs`**, seeds the built-in `ema_scalper` strategy (disabled until Phase 5) |
| API | `api/main.py`, `api/middleware.py`, `api/routers/health.py` | `/health/live`, `/health/ready` (DB + Redis, 2 s timeout, no error detail leakage), `/metrics` (Prometheus). Request-ID sanitization, security headers, CORS allowlist, docs disabled in production |
| Docker | `backend/Dockerfile`, `docker-compose.yml`, `docker-compose.dev.yml` | Multi-stage, non-root uid 10001, read-only FS, `cap_drop: ALL`, `no-new-privileges`. Services: timescaledb, redis (AOF + password), one-shot `migrate`, `api`, mailpit (dev) |
| Env templates | `.env.example`, `env/{local,testnet,paper,production}.env.example` | Secrets left blank for non-local envs |
| CI | `.github/workflows/backend.yml`, `security.yml` | ruff, format check, mypy, pytest with a TimescaleDB service, pip-audit, image build + Trivy scan, gitleaks |
| Dev tooling | `backend/scripts/dev-postgres.sh` | Throwaway local Postgres (no Docker) for integration tests |

## DB invariants enforced by the schema (and tested)
- Lowercase, unique emails.
- A `live` bot cannot exist without `live_confirmed_at`. Non-paper bots require an exchange account.
- Bot config ranges: capital %, TP/SL, AI confidence ∈ [0, 1], positive daily-loss limit, trades/day ≥ 1, etc.
- Orders: `0 ≤ filled_qty ≤ quantity`, limit orders need a price, unique `client_order_id`, unique `(account, exchange_order_id)`, optimistic locking (`row_version`).
- Fills are idempotent: unique `(order_id, exchange_trade_id)`.
- One non-closed position per bot + symbol.
- At most one active kill switch per scope target. Scope/scope_id consistency.
- At most one `active` model version per model name.
- OHLC sanity checks on candles. Order book cannot be crossed.
- `backtest_runs.hypothetical` must be true.
- `audit_logs` rejects UPDATE/DELETE.

## Test results

```
ruff check ......... All checks passed
mypy --strict ...... no issues found in 25 source files
pytest ............. 89 passed (62 unit + 27 integration against PostgreSQL 15)
alembic check ...... No new upgrade operations detected (models == migrations)
downgrade base → upgrade head cycle ... OK
pip-audit .......... No known vulnerabilities found
```

## Not verified / incomplete (deliberately)
- **Docker images and compose stack have not been built or run locally**, because Docker isn't installed on this machine. YAML is syntax-checked, and CI builds the image. ⚠️ Run `docker compose ... up --build` once Docker is installed.
- **TimescaleDB path is untested locally.** The local Postgres has no Timescale extension, so migration 0002 took the plain-table branch. CI uses the TimescaleDB image and will exercise the hypertable branch.
- Redis readiness was tested only with fakes (Redis isn't installed locally).
- No `engine` or `worker` entrypoints yet. They are added in Phases 4–6, and no placeholder services were created.
- Production overlay (Caddy, Prometheus, Grafana) is deferred to Phase 10.
- Redis/Postgres passwords placed in URLs must be URL-safe. This is documented; a URL-encoding helper is planned.

## Next: Phase 3 — Authentication & exchange integration
Argon2id hashing, rotating refresh sessions with reuse detection, CSRF, rate limiting, email verification/reset, TOTP MFA, RBAC, AES-GCM envelope encryption of API credentials, Binance testnet connect/validate (reject keys with withdrawals enabled), balances, disconnect/revoke, and audit logging.
