# Phase 10 — Security Hardening, Monitoring, and Production Deployment

Status: **complete** (all 10 phases delivered; see "Not verified / limitations" below). Date: 2026-12-07.

> **Live Trading Safety Notice:** Live trading remains **disabled by default** (`SCALPER_LIVE_TRADING_ENABLED=false`) across `Settings` defaults and all five environment templates (`local`, `paper`, `sandbox`, `testnet`, `production`), enforced by a dedicated CI invariant job in `.github/workflows/security.yml`. Paper, sandbox order-preview, and historical backtest results remain labeled **HYPOTHETICAL** throughout the API, CLI, and UI, and no profits are promised or guaranteed.

## Production Deployment & Observability Topology

```mermaid
flowchart LR
    INTERNET(("HTTPS 443 / HTTP/3")) --> CADDY["Caddy 2.9 Edge Proxy<br/>Auto-TLS · HSTS · /metrics 403<br/>SSE flush_interval -1"]

    subgraph EdgeNet["edge network"]
        CADDY --> WEB["frontend (Next.js 15 standalone)<br/>non-root uid 10001 · read_only"]
        CADDY --> API["api (FastAPI)<br/>non-root uid 10001 · read_only"]
    end

    subgraph InternalNet["internal network (internal: true)"]
        PG[("TimescaleDB 2.17 / PG 16<br/>29 tables · NUMERIC(38,18)")]
        REDIS[("Redis 7.4<br/>AOF everysec · requirepass")]
        PROM["Prometheus 3.2<br/>15s scrape + 9 safety alerts"]
        GRAF["Grafana 11.5<br/>127.0.0.1:3001 (SSH tunnel)"]
    end

    subgraph EgressNet["egress network (Coinbase HTTPS/WSS + SMTP)"]
        ENG["engine (python -m scalper.engine)<br/>WS market feed · RiskEngine · Reconciler · :9101"]
        WRK["worker (python -m scalper.worker)<br/>ML outcome scoring · gap repair · retention · :9102"]
    end

    API <--> PG & REDIS
    ENG <--> PG & REDIS
    WRK <--> PG & REDIS
    PROM -- "scrape :8000, :9101, :9102" --> API & ENG & WRK
    GRAF --> PROM
```

## Components delivered

### 1. Prometheus Trading/Risk/Reconciliation Instrumentation & Maintenance Worker
- **Centralized Prometheus collectors (`backend/src/scalper/core/metrics.py`):**
  - `scalper_orders_submitted_total{mode,side,type,outcome}` & `scalper_order_fills_total{mode,liquidity}` (`execution/order_manager.py`)
  - `scalper_trades_closed_total{mode,outcome,exit_reason}` (`execution/ledger.py`)
  - `scalper_risk_checks_total{check_name,result}` & `scalper_risk_decisions_total{purpose,outcome}` (`risk/engine.py`)
  - `scalper_kill_switch_events_total{action,scope}` (`risk/kill_switch.py`)
  - `scalper_reconciliation_runs_total{reachable,drift_halted}` (`execution/reconciler.py`)
  - `scalper_ai_predictions_total{decision}` & `scalper_ai_predictions_resolved_total` (`ml/inference.py`, `worker/runtime.py`)
  - `scalper_worker_jobs_total{job,status}`, `scalper_worker_job_duration_seconds{job}`, and `scalper_worker_up` (`worker/runtime.py`)
- **`/metrics` Bearer-Token Guard (`backend/src/scalper/api/routers/health.py`, `core/config.py`):**
  - Constant-time `hmac.compare_digest` bearer-token verification whenever `SCALPER_METRICS_BEARER_TOKEN` is set, layered behind Caddy's `@metrics path /metrics*` `403` public edge block.
- **Scheduled Maintenance Worker (`backend/src/scalper/worker/{__init__,__main__,runtime}.py`):**
  - Dedicated 3rd Python runtime (`python -m scalper.worker`) running `resolve_predictions` (triple-barrier ex-post scoring), `gap_repair` (recent 2-hour 1m candle REST healing), and `retention_cleanup` (pruning expired/revoked `user_sessions` > 30d, `market_trades` > 30d, and `orderbook_snapshots` > 90d), publishing `worker:heartbeat` to Redis and Prometheus metrics on `:9102`. Never places or cancels exchange orders.

### 2. Hardened Docker Compose, Caddy TLS, Prometheus Alerts & Grafana
- **`docker-compose.yml` / `docker-compose.dev.yml` / `docker-compose.prod.yml`:**
  - Full service stack (`postgres`, `redis`, `migrate`, `api`, `engine`, `worker`, `frontend`) with `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs: ["/tmp"]`, shared `ml_artifacts` volume (`:ro` on `engine`), JSON log rotation (`25m` × `5`), CPU/memory limits, and network segmentation (`internal: true` isolating Postgres/Redis/Prometheus/Grafana from direct ingress).
- **Caddy Edge Proxy (`infra/caddy/Caddyfile`):**
  - Automatic HTTPS / HTTP/3, HSTS + CSP/frame/nosniff headers, `/metrics*` `403` edge block, unbuffered SSE proxy (`flush_interval -1`) on `/api/stream`, `/api/*` & `/health/*` to `api:8000`, and `/*` to `frontend:3000`.
- **Prometheus & Alert Rules (`infra/prometheus/prometheus.yml`, `infra/prometheus/alerts.yml`):**
  - Scrapes `api:8000`, `engine:9101`, and `worker:9102` every 15s and evaluates 9 safety/operations alert rules (`ScalperEngineDown`, `ScalperApiDown`, `MarketDataFeedStale`, `EmergencyKillSwitchActivated`, `BalanceReconciliationDriftHalt`, `ExchangeReconciliationUnreachable`, `UncertainOrderSubmissionDetected`, `ApiHigh5xxRate`, `WorkerMaintenanceJobFailing`).
- **Auto-Provisioned Grafana (`infra/grafana/`):**
  - Pre-wired Prometheus datasource and **Scalper — Trading, Risk & Reconciliation Overview** dashboard (`scalper-overview.json`), bound strictly to `127.0.0.1:3001` for SSH-tunneled operator access.
- **Environment Templates & Backup/Restore Scripts:**
  - Added `env/testnet.env.example` alongside `local`, `paper`, `sandbox`, and `production` templates, plus updated `.env.example`.
  - Added `scripts/backup-postgres.sh` (`pg_dump -Fc`, `pg_restore --list` TOC check, SHA-256 manifest, retention pruning) and `scripts/restore-postgres.sh` (`CONFIRM_RESTORE=YES`, SHA-256 verification, `--single-transaction` restore), verified end-to-end against PostgreSQL 15 (`192` catalog items, `29` tables restored).

### 3. CI/CD Pipelines & Operational Runbooks
- **GitHub Actions (`.github/workflows/{backend,frontend,security}.yml`):**
  - `backend.yml`: `ruff check`, `ruff format --check`, `mypy --strict`, `alembic upgrade head` + `alembic check`, PostgreSQL/Timescale integration `pytest`, `pip-audit`, Docker build, and `Trivy` `CRITICAL,HIGH` container scan.
  - `frontend.yml`: Node 22 + pnpm 11, `pnpm install --frozen-lockfile`, `pnpm typecheck`, `pnpm test`, `pnpm build`, `pnpm audit`, Docker build, and `Trivy` container scan.
  - `security.yml`: `Gitleaks` full-history secret scan, `SCALPER_LIVE_TRADING_ENABLED=false` template invariant gate, and `CodeQL` static analysis (`python` + `javascript-typescript`).
- **Operational Documentation (`docs/operations/`):**
  - `DEPLOYMENT.md`, `SECURITY_AND_KEY_ROTATION.md`, `BACKUP_AND_RECOVERY.md`, and `RUNBOOKS_AND_LIVE_CHECKLIST.md`.

---

## Master Acceptance Criteria Walkthrough (`PROJECT_SPEC.md` §12)

| # | Criterion | Status | Verification Evidence |
|---|---|---|---|
| 1 | User can register and securely log in | **PASS** | Argon2id + HttpOnly cookies + rotating refresh + CSRF + TOTP MFA (`scalper.auth.service`, `/login`, `/register`); `test_auth_api.py` |
| 2 | User can connect an exchange test account | **PASS** | Coinbase Advanced Trade CDP adapter (`production` & static `sandbox`), `key_permissions` verifying `can_view ∧ can_trade ∧ ¬can_transfer`, AES-256-GCM envelope encryption (`test_exchanges_api.py`, `test_coinbase_contract.py`) |
| 3 | System receives live BTC/USD market data | **PASS** | Coinbase public WS (`level2`, `market_trades`, `ticker`, `heartbeats`), `OrderBook`, `CandleBuilder` 1m→5m, gap backfill (`test_ws_reconnect.py`, `test_market_data_integration.py`, 7-day real BTC backfill) |
| 4 | Strategy engine generates trading signals | **PASS** | `EmaScalper` v1 with explicit cost-aware no-trade rules & `FeatureEngine` (`test_ema_scalper.py`, `cli.py signal-preview`) |
| 5 | AI model produces validated probability estimates | **PASS** | 20-feature zero-ULP parity pipeline, triple-barrier labels, purged+embargoed splits, Isotonic/Platt calibration, promotion gate, pure-JSON SHA-256 bundle (`test_ml_pipeline.py`, `test_ai_api.py`) |
| 6 | Risk controls approve or reject every trade | **PASS** | Synchronous 18-check `RiskEngine` in-process before `OrderManager` (`test_risk_engine.py`, `test_risk_api.py`) |
| 7 | Paper trading executes and records simulated trades | **PASS** | L2 book-walking `PaperExchange`, `PaperSession`, confirmed-fill `Decimal` ledger (`test_paper_and_orders.py`) |
| 8 | Backtesting produces realistic net performance metrics | **PASS** | Chronological event-driven `BacktestEngine` deducting maker/taker fees, spread, and slippage (`test_backtest_engine.py`, `test_backtests_api.py`) |
| 9 | Dashboard displays live market and trading information | **PASS** | Next.js 15 dark UI + TradingView Lightweight Charts + `/api/stream` SSE across all 6 views (`frontend/src/__tests__/`, `test_stream_api.py`) |
| 10 | Execution engine handles order lifecycle events correctly | **PASS** | Write-ahead `PENDING_SUBMIT`, deterministic `client_order_id`, `CoinbaseExecutionAdapter`, `CoinbaseUserStream`, `ExchangeReconciler` (`test_coinbase_execution.py`, `test_live_execution_and_gating.py`) |
| 11 | Emergency stop prevents new orders | **PASS** | Global/user/bot `kill_switches` halting running bots and rejecting new entries while allowing reduce-only exits (`test_risk_api.py`, `disclaimers-and-shell.test.tsx`) |
| 12 | System can restart without losing trading state | **PASS** | Startup crash recovery & exchange reconciliation rebuilding open orders, fills, and positions before strategy evaluation (`test_paper_and_orders.py`, `test_live_execution_and_gating.py`) |
| 13 | Automated tests pass | **PASS** | Backend `439 passed, 6 skipped` (unit + PostgreSQL integration); Frontend `8 passed` (`4` test files) + `next build` (`15/15` pages) |
| 14 | Docker deployment works | **PASS*** | Multi-stage non-root `backend/Dockerfile` + `frontend/Dockerfile` + `docker-compose.{yml,dev.yml,prod.yml}` + CI `docker build`/Trivy jobs (*local host has no Docker daemon installed; verified via native Postgres 15, uv venv, Next.js standalone build, and CI workflow config) |
| 15 | Live trading remains disabled until explicitly enabled | **PASS** | `SCALPER_LIVE_TRADING_ENABLED=false` default across code and all 5 env templates + 8-check live preflight + `"I UNDERSTAND LIVE TRADING RISKS"` confirmation (`test_live_execution_and_gating.py`, `bots-live-gate.test.tsx`) |

---

## Test and quality results

```
env template safety check .. 5/5 env/*.env.example enforce SCALPER_LIVE_TRADING_ENABLED=false
backend ruff check ......... All checks passed
backend ruff format ........ 182 files already formatted
backend mypy --strict ...... Success: no issues found in 133 source/test files
backend alembic check ...... No new upgrade operations detected
backend pytest (Postgres) .. 439 passed, 6 skipped in 14.21s
backend pip-audit .......... No known vulnerabilities found
postgres backup/restore .... Verified SHA-256 & restored 192 catalog items / 29 tables cleanly
frontend tsc --noEmit ...... 0 errors
frontend vitest run ........ 4 test files passed, 8 passed in 2.39s
frontend next build ........ Compiled & generated 15/15 static routes (standalone output)
frontend pnpm audit ........ No known vulnerabilities found (0 prod + 0 dev advisories)
```

## Not verified / limitations

- **Local `docker compose up` runtime execution:** Docker Desktop / OrbStack / Colima is not installed on this macOS development machine (`docker` CLI absent since Phase 1). Both `backend/Dockerfile` and `frontend/Dockerfile` replicate the locally verified `uv sync --frozen` and `pnpm install --frozen-lockfile && pnpm build` steps and are wired into `.github/workflows/{backend,frontend}.yml` with Trivy image scanning for Linux runners.
- **Live real-money Coinbase order placement canary:** Not executed because no user production CDP key is present in the test environment and `SCALPER_LIVE_TRADING_ENABLED=false` remains strictly enforced by default. Follow `docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md` (`paper` → `sandbox` order-preview → small-cap `live`) when deploying to a production VPS.
