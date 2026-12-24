# Scalper — Docker / Podman Compose Deployment & Developer Shortcuts
#
# All compose lifecycle targets delegate to `./scripts/scalper-deploy.sh` and support:
#   RUNTIME=auto|docker|podman   (auto-detects Docker Compose or Podman Compose)
#   MT5=0|1                      (set MT5=1 to enable --profile mt5 Managed MT5 Desktop + Gold Bridge)
#   LOW_MEM=0|1                  (set LOW_MEM=1 to build images sequentially on <=4 GB hosts/VMs)
#   SERVICES="..."               (optional service filter for up / build / restart / logs)

SHELL := /usr/bin/env bash
DEPLOY := ./scripts/scalper-deploy.sh
RUNTIME ?= auto
MT5 ?= 0
LOW_MEM ?= 0
DOMAIN ?=
SERVICES ?=
ARGS ?=
TAIL ?= 100

GLOBAL_FLAGS := --runtime $(RUNTIME) $(if $(filter 1 true yes,$(MT5)),--mt5,) $(if $(filter 1 true yes,$(LOW_MEM)),--low-mem,)

.PHONY: help init init-mt5 init-prod preflight preflight-prod \
        up up-mt5 prod-up prod-up-mt5 prod-upgrade \
        build build-low-mem down restart migrate \
        status health logs cli backup test lint docs

help: ## Show available Docker/Podman Compose deployment & developer targets
	@printf "Scalper Deployment & Operations Targets:\n\n"
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@printf "\nVariables: RUNTIME=auto|docker|podman  MT5=0|1  LOW_MEM=0|1  DOMAIN=app.yourdomain.com  SERVICES=\"...\"  ARGS=\"...\"\n"

init: ## Bootstrap local dev `.env` + `env/local.env` (0600 secrets, live trading OFF)
	$(DEPLOY) $(GLOBAL_FLAGS) --env dev init

init-mt5: ## Bootstrap local dev `.env` + `env/local.env` including MT5 Bridge & noVNC secrets
	$(DEPLOY) $(GLOBAL_FLAGS) --env dev --mt5 init

init-prod: ## Bootstrap production `.env` + `env/production.env` (pass DOMAIN=app.yourdomain.com)
	$(DEPLOY) $(GLOBAL_FLAGS) --env prod init $(if $(DOMAIN),--domain $(DOMAIN),)

preflight: ## Validate local dev env files, secrets, runtime, and compose config
	$(DEPLOY) $(GLOBAL_FLAGS) --env dev preflight

preflight-prod: ## Validate production secrets (32-byte AES master key, domain, TLS/Caddy) & compose config
	$(DEPLOY) $(GLOBAL_FLAGS) --env prod preflight

up: ## Build and start local dev stack (`docker-compose.yml` + `docker-compose.dev.yml`)
	$(DEPLOY) $(GLOBAL_FLAGS) --env dev up $(SERVICES)

up-mt5: ## Build and start local dev stack WITH Managed MetaTrader 5 Desktop (`--profile mt5`)
	$(DEPLOY) $(GLOBAL_FLAGS) --env dev --mt5 up $(SERVICES)

prod-up: ## Build and start hardened production stack (`docker-compose.yml` + `docker-compose.prod.yml`)
	$(DEPLOY) $(GLOBAL_FLAGS) --env prod up $(SERVICES)

prod-up-mt5: ## Build and start hardened production stack WITH Managed MT5 Bridge (`--profile mt5`)
	$(DEPLOY) $(GLOBAL_FLAGS) --env prod --mt5 up $(SERVICES)

prod-upgrade: ## Pre-upgrade DB+ML backup, image rebuild, Alembic migration, rolling reload & health check
	$(DEPLOY) $(GLOBAL_FLAGS) --env prod upgrade

build: ## Build container images (pass LOW_MEM=1 for sequential low-memory builds)
	$(DEPLOY) $(GLOBAL_FLAGS) build $(SERVICES)

build-low-mem: ## Build container images sequentially one service at a time (<=4 GB RAM hosts/VMs)
	$(DEPLOY) $(GLOBAL_FLAGS) --low-mem build $(SERVICES)

down: ## Gracefully stop and remove stack containers (preserves persistent volumes)
	$(DEPLOY) $(GLOBAL_FLAGS) down

restart: ## Restart stateless app services (`api`, `engine`, `options-engine`, `worker`, `frontend`)
	$(DEPLOY) $(GLOBAL_FLAGS) restart $(SERVICES)

migrate: ## Run `alembic upgrade head` inside the hardened `migrate` service
	$(DEPLOY) $(GLOBAL_FLAGS) migrate

status: ## Show running container status and live-trading master-switch posture
	$(DEPLOY) $(GLOBAL_FLAGS) status

health: ## Probe readiness across Postgres, Redis, FastAPI, Scalping/Options Engines, Worker & MT5
	$(DEPLOY) $(GLOBAL_FLAGS) health

logs: ## Follow container logs (`make logs SERVICES="engine options-engine" TAIL=100`)
	$(DEPLOY) $(GLOBAL_FLAGS) logs -f --tail $(TAIL) $(SERVICES)

cli: ## Run `scalper.cli` inside `api` (`make cli ARGS="backfill --symbol BTC/USD --days 7"`)
	$(DEPLOY) $(GLOBAL_FLAGS) cli $(ARGS)

backup: ## Create a verified PostgreSQL custom dump + ML artifacts archive + `.sha256` manifest
	$(DEPLOY) $(GLOBAL_FLAGS) backup $(if $(AGE_RECIPIENT),,--allow-unencrypted)

lint: ## Run backend Ruff + strict Mypy and frontend TypeScript checks
	cd backend && uv run ruff check src tests alembic && uv run ruff format --check src tests alembic && uv run mypy
	cd frontend && pnpm typecheck

test: ## Run backend unit test suite and frontend Vitest suite
	cd backend && uv run pytest -q tests/unit
	cd frontend && pnpm test

docs: ## Build MkDocs Material documentation site in `--strict` mode
	mkdocs build --strict
