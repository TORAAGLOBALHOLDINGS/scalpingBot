# Installation & Quick Start

Scalper supports two primary development and evaluation modes:

1. **Containerized 11-Service Stack (Recommended)** via **Podman Compose** or **Docker Compose** — runs the full production-equivalent topology locally including TimescaleDB, Redis, FastAPI, Scalping Engine, Options Engine, Background Worker, Next.js Frontend, Prometheus, Alertmanager, Grafana, and Mailpit.
2. **Bare-Metal Local Development** via **`uv`** (Python `3.12`) and **`pnpm`** (Node `22+`) — ideal for rapid unit-test iteration and IDE debugging.

---

## 1. Prerequisites

| Dependency | Container Mode | Bare-Metal Mode | Notes |
|---|---|---|---|
| **Podman `>= 5.x`** or **Docker `>= 26.x`** | Required | Used for local Postgres/Redis | Minimum 4 vCPU / 6 GB RAM recommended for the full 11-container stack |
| **Python `3.12.x`** + **`uv`** | Optional | Required | `requires-python = ">=3.12,<3.13"` |
| **Node.js `>= 22.x`** + **`pnpm`** | Optional | Required | Frontend standalone Next.js 15 build & Vitest suite |
| **MkDocs (`mkdocs-material`)** | Optional | Optional | Required only to build or preview this documentation site locally |
| **System Clock Sync (NTP)** | Mandatory for Venues | Mandatory for Venues | Skew `> 30s` causes Coinbase CDP ES256 JWT and OAuth2 token rejections |

---

## 2. Option A — Full 11-Container Stack (Podman / Docker Compose)

### Step 1: Initialize Environment Files

From the repository root:

```bash
cp .env.example .env
cp env/local.env.example env/local.env
```

Edit `.env` and replace placeholder passwords with strong random alphanumeric strings (`openssl rand -hex 24`):

- `POSTGRES_PASSWORD`
- `REDIS_PASSWORD`
- `GRAFANA_ADMIN_PASSWORD`

!!! danger "Never Commit Secrets or Brokerage Tokens"
    - `.gitignore` and `.gitleaks.toml` block `.env` and `env/*.env`.
    - **Never** paste Coinbase, Alpaca, tastytrade, Tradier, or Interactive Brokers API credentials into `.env` files. All venue credentials are entered exclusively through the web UI and encrypted at rest in PostgreSQL using `KeyRing` (AES-256-GCM).

### Step 2: Build and Start All Services

=== "Podman Compose"

    ```bash
    podman machine start   # macOS / Windows only, if VM is stopped
    podman compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
    ```

=== "Docker Compose"

    ```bash
    docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
    ```

During startup, the one-shot `migrate` service automatically runs `alembic upgrade head` (migrations `0001` through `0018`) before `api`, `engine`, `worker`, and `options-engine` launch.

### Step 3: Verify Service Health & Local Endpoints

```bash
# 1. Core API + TimescaleDB + Redis readiness
curl -fsS http://localhost:8000/health/ready

# 2. Options Trading subsystem health (DXLink, Account Streamer, Reconciler, Market Session)
curl -fsS http://localhost:8000/api/options/health
```

| Service | Container | Local URL / Port | Purpose |
|---|---|---|---|
| **Next.js Web UI** | `scalper-frontend-1` | `http://localhost:3000` | Main 5-domain trading, options, and MLOps interface |
| **FastAPI Backend** | `scalper-api-1` | `http://localhost:8000` | REST endpoints, `/api/stream` & `/api/options/stream` SSE |
| **Swagger / OpenAPI** | `scalper-api-1` | `http://localhost:8000/api/docs` | Interactive REST schema explorer (disabled in `production`) |
| **Mailpit Web UI** | `scalper-mailpit-1` | `http://localhost:8025` | Local email inbox (verification links, MFA notices, `16:05 ET` Options RTH Digests) |
| **Grafana** | `scalper-grafana-1` | `http://localhost:3001` | 3 pre-provisioned dashboards (Scalping, Studio MLOps, 12-panel Options) |
| **Prometheus** | `scalper-prometheus-1` | `http://localhost:9090` | Metrics explorer & 21 automated safety/drift alert rules |
| **Alertmanager** | `scalper-alertmanager-1` | `http://localhost:9093` | Alert routing and silence management |
| **TimescaleDB (PG 16)** | `scalper-postgres-1` | `127.0.0.1:5434` (`-> 5432`) | Relational ledger & compressed OHLCV/option-quote hypertables |
| **Redis 7.4** | `scalper-redis-1` | `127.0.0.1:6379` | Streaming market cache, rate limiters, worker job queue |
| **Scalping Engine** | `scalper-engine-1` | internal `:9101/metrics` | Crypto/Equities market feeds, 4 scalping strategies, 18-check `RiskEngine` |
| **Maintenance Worker** | `scalper-worker-1` | internal `:9102/metrics` | Studio async training/HPO, 15m PSI drift sweeps, gap repair, retention |
| **Options Engine** | `scalper-options-engine-1` | internal `:9103/metrics` | DXLink & Account Streamers, 4 options strategies, 13-check `OptionsRiskEngine`, `16:05 ET` Digest |

---

## 3. Option B — Bare-Metal Local Development (`uv` + `pnpm`)

### Step 1: Sync Backend Dependencies & Migrate Database

```bash
cd backend
uv sync --all-extras --group dev --group docs

# Ensure PostgreSQL 16 (with TimescaleDB) and Redis 7 are running, then export DSNs:
export SCALPER_DATABASE_URL="postgresql+asyncpg://scalper:scalper@127.0.0.1:5434/scalper"
export SCALPER_REDIS_URL="redis://127.0.0.1:6379/0"

uv run alembic upgrade head
```

### Step 2: Launch Backend Runtimes (Separate Terminals)

```bash
# Terminal 1 — FastAPI Control Plane (:8000)
uv run uvicorn scalper.api.main:app --reload --port 8000

# Terminal 2 — Scalping Trading Engine (:9101 metrics)
uv run python -m scalper.engine

# Terminal 3 — Options Day-Trading Engine (:9103 metrics)
uv run python -m scalper.options.engine

# Terminal 4 — Async MLOps & Maintenance Worker (:9102 metrics)
uv run python -m scalper.worker
```

### Step 3: Launch Next.js Frontend

```bash
cd ../frontend
pnpm install
pnpm dev   # http://localhost:3000
```

---

## 4. Building & Serving Documentation Locally

With `mkdocs-material` installed (either globally via Homebrew/pipx or via `uv sync --group docs`):

```bash
# Live-reload documentation server on port 8001 (avoids conflict with FastAPI :8000)
mkdocs serve -a 127.0.0.1:8001

# Strict CI build (fails on any broken internal link or missing page)
mkdocs build --strict
```
