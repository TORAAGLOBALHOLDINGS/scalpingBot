# CLI Utilities & Automated Test Suite

Scalper includes a zero-dependency **Docker / Podman Compose Deployment CLI (`./scripts/scalper-deploy.sh` & `Makefile`)** alongside Python command-line tools for historical candle backfilling, data-gap repair, walk-forward model training, bulk OPRA options quote ingestion, and verified PostgreSQL backups, backed by **700+ automated unit, integration, contract, and UI tests**.

---

## 0. Docker / Podman Compose Deployment CLI (`scripts/scalper-deploy.sh` & `Makefile`)

`./scripts/scalper-deploy.sh` auto-detects `docker compose` or `podman compose` and accepts global flags `--env dev|prod`, `--mt5`, `--runtime auto|docker|podman`, `--low-mem`, and `--dry-run`:

| Subcommand | `Makefile` Target | Purpose |
|---|---|---|
| `init [--domain <fqdn>] [--force]` | `make init` / `make init-mt5` / `make init-prod` | Generates `0600` `.env` + `env/{local,production}.env` with fresh secrets & 32-byte AES master key (`live` flags forced `false`) |
| `preflight` | `make preflight` / `make preflight-prod` | Validates secrets, 32-byte Base64 master key, MT5 credentials, `vm.overcommit_memory`, and `compose config -q` |
| `up [--no-build] [svc...]` | `make up` / `make up-mt5` / `make prod-up` | Runs `preflight`, builds images (sequentially with `--low-mem`), and launches the stack detached |
| `build [--no-cache] [svc...]` | `make build` / `make build-low-mem` | Rebuilds service images (`--low-mem` builds one service at a time for `<= 4 GB` hosts/VMs) |
| `restart [svc...]` | `make restart` | Restarts stateless services while preserving stateful Postgres, Redis, and MT5 terminal logins |
| `migrate [revision]` | `make migrate` | Runs `alembic upgrade <revision>` (`head` by default) via the hardened `migrate` service |
| `upgrade [--skip-backup]` | `make prod-upgrade` | Runs `preflight`, pre-upgrade DB + ML backup, image build, Alembic migration, rolling reload, and `health` |
| `status` / `health` / `logs` | `make status` / `make health` / `make logs` | Displays master-switch posture + `compose ps`, probes all services/engines, or tails container logs |
| `cli <args...>` | `make cli ARGS="..."` | Executes `python -m scalper.cli <args...>` inside the running `api` container |
| `import-options-quotes <file>` | — | Streams a `> 2 MB` host OPRA/vendor quote archive into `api:/tmp` and runs `scalper.options.backtest.importer` |
| `backup` / `restore <file> --confirm` | `make backup` | Performs verified `pg_dump -Fc` / `pg_restore` + `.sha256` checksum verification directly over the internal compose `postgres` container |
| `down [--volumes --confirm-wipe]` | `make down` | Stops stack gracefully; blocks persistent volume deletion unless `--volumes --confirm-wipe` are both specified |

---

## 1. Scalping & Market-Data CLI (`python -m scalper.cli`)

Run inside `backend/` via `uv run python -m scalper.cli <command>` or inside the running API container via `podman exec -it scalper-api-1 python -m scalper.cli <command>`:

| Subcommand | Example Invocation | Purpose |
|---|---|---|
| `backfill` | `python -m scalper.cli backfill --symbol BTC/USD --interval 1m --days 30` | Downloads historical spot OHLCV bars from Coinbase/Alpaca into TimescaleDB `candles` |
| `find-gaps` | `python -m scalper.cli find-gaps --symbol BTC/USD --hours 24` | Audits `candles` for missing contiguous timestamps and logs open `data_gaps` |
| `repair-gaps` | `python -m scalper.cli repair-gaps --symbol BTC/USD --hours 24` | Re-fetches missing intervals via venue REST and closes repaired `data_gaps` |
| `backtest` | `python -m scalper.cli backtest --days 7 --maker-rate 0.0005 --taker-rate 0.0010` | Runs a chronological net-after-cost scalping backtest from stored candles |
| `train-model` | `python -m scalper.cli train-model --days 30 --algorithm xgboost --calibration auto` | Trains a purged walk-forward triple-barrier meta-label classifier and writes a SHA-256 pure-JSON artifact |

---

## 2. Bulk Historical Options Chain Importer (`scalper.options.backtest.importer`)

For multi-day OPRA or vendor historical option chain archives exceeding the 2 MB browser upload threshold:

```bash
# Bare-metal:
cd backend
uv run python -m scalper.options.backtest.importer \
  --file /path/to/opra_quotes.csv \
  --format csv \
  --source opra_csv

# Containerized:
podman exec -i scalper-api-1 python -m scalper.options.backtest.importer \
  --file /tmp/opra_quotes.csv \
  --format csv \
  --source opra_csv
```

- **Supported Formats**: `csv`, `jsonl`, `json`.
- **Required Columns**: `occ_symbol` (or underlying/expiry/right/strike components), `ts` (ISO-8601 UTC), `bid`, `ask`.
- **Optional Enrichment Columns**: `delta`, `gamma`, `theta`, `vega`, `implied_volatility`, `volume`, `open_interest`, `underlying_price`.
- **Quality Gate**: Automatically rejects crossed quotes (`ask < bid`), zero/negative asks, or `last`-only rows so `qualified_historical_chains` backtests remain strictly two-sided.

---

## 3. Database Backup & Disaster-Recovery Scripts (`scripts/`)

| Script | Invocation | Verification Performed |
|---|---|---|
| `scripts/backup-postgres.sh` | `PGURL="postgresql://..." BACKUP_DIR="/var/backups/scalper" ./scripts/backup-postgres.sh` | Enforces `umask 077`, runs `pg_dump -Fc -Z 6`, verifies archive catalog via `pg_restore --list`, emits `.sha256` manifest, prunes old dumps |
| `scripts/restore-postgres.sh` | `CONFIRM_RESTORE=YES TARGET_PGURL="postgresql://..." ./scripts/restore-postgres.sh <dump>` | Verifies `.sha256` digest and `pg_restore --list` TOC integrity before restoring cleanly into target DB |

---

## 4. Automated Quality, Boundary & Regression Test Suite

### Backend Formatting, Linting & Strict Static Typing (`backend/`)

```bash
cd backend
uv run ruff format --check src tests alembic
uv run ruff check src tests alembic
uv run mypy
```

- **Ruff Rules Enabled**: `E`, `F`, `W`, `I`, `B`, `UP`, `S` (Bandit security checks), `ASYNC`, `DTZ` (timezone-aware datetimes mandatory), `RUF`.
- **Mypy Configuration**: `strict = true` with `pydantic.mypy` plugin across all `scalper.*` packages.

### Backend Unit, AST Firewall & Integration Tests (`pytest`)

```bash
# Fast Unit & AST Boundary Suite (515+ unit tests, no external network required)
cd backend
uv run pytest tests/unit -q

# Key Architectural Guardrail Suites:
uv run pytest \
  tests/unit/test_options_domain_boundary.py \
  tests/unit/test_options_m5_oms_paper.py \
  tests/unit/test_options_m8_research_genai.py \
  tests/unit/test_paper_execution.py \
  tests/unit/test_mt5_bridge_server.py \
  tests/unit/test_high_beta_breakout.py -q

# Full PostgreSQL 16 + TimescaleDB Integration & Alembic Downgrade/Upgrade Suite
TEST_DATABASE_URL="postgresql+asyncpg://scalper:scalper@localhost:5434/scalper_options_test" \
  uv run pytest -q

# Opt-In Live Venue Contract Tests
COINBASE_CONTRACT_TESTS=1 uv run pytest tests/contract -q
```

### Frontend TypeScript, Vitest & Build Verification (`frontend/`)

```bash
cd frontend
pnpm typecheck
pnpm test
pnpm build
pnpm audit
```

### Documentation Strict Link & Build Verification

```bash
mkdocs build --strict
```
