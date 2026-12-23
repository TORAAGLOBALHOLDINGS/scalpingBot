# Developer Guide — Architecture, AI Agents, Domain Isolation & Extension Patterns

This guide covers how to extend, test, and operate the Scalper codebase across its **Scalping & Spot Gold (`XAU/USD`)**, **Isolated Options (`scalper.options`)**, **Provider-Agnostic LLM Layer (`scalper.ai_providers`)**, and **5-Agent Orchestration & Trade Approval Gateway (`scalper.agents`)** packages.

---

## 1. Package Boundaries & AST Compile-Time Domain Firewall

`backend/tests/unit/test_options_domain_boundary.py` parses every Python file in `backend/src/scalper/` via `ast` in CI and enforces strict bidirectional isolation:

- **`SCALPING_PACKAGES`** (`strategies`, `risk`, `execution`, `paper`, `engine`, `backtest`, `exchanges`, `instruments`, `ml`, `studio`, `marketdata`, `indicators`, `accounting`, `worker`) and **`scalper.options`** are **forbidden** from importing one another.
- **`scalper.ai_providers`** (provider-agnostic `OpenAIProvider`, `GeminiProvider`, `KeyRing` vault, RPM & daily/monthly USD budget governance, and Pydantic schemas) has zero dependencies on either `SCALPING_PACKAGES` or `scalper.options`.
- **`scalper.agents`** (`MarketContextBuilder`, `OptionsAgentContextBridge`, `AgentOrchestrator`, `AgentTradeRiskValidator`, `TradeApprovalGateway`, `TradeJournalService`, `AIStrategyComparisonService`, `scheduler`) sits **above** both domains as an orchestration & read/approval bridge. Neither `SCALPING_PACKAGES` nor `scalper.options` may import `scalper.agents`.

---

## 2. Adding a New AI Provider Adapter

All LLM integrations implement `AIProvider` in `backend/src/scalper/ai_providers/base.py`:

1. Subclass or implement `AIProvider` (`name`, `test_connection`, `get_available_models`, `analyze_market`, `evaluate_trade`, `analyze_options`, `review_trade`).
2. Enforce structured JSON output validated through `parse_and_validate_json(..., OutputSchema)` (`extra="forbid"`).
3. Use `request_with_bounded_backoff` and sanitize all exception strings via `sanitize_provider_message` so API keys or bearer tokens never leak into `structlog` or `ai_agent_runs.error_message`.
4. Register per-1M-token rates in `backend/src/scalper/ai_providers/pricing.py` and add the provider slug to `SUPPORTED_AI_PROVIDERS` in `backend/src/scalper/ai_providers/service.py`.

---

## 3. Adding a New Specialized Trading Agent or Venue Adapter

- **New Agent Type**:
  1. Add the slug to `AGENT_TYPES` and `DEFAULT_SYSTEM_PROMPTS` in `backend/src/scalper/agents/orchestrator.py`.
  2. Assemble numerical indicators and market structure programmatically in `MarketContextBuilder` (never ask an LLM to invent indicator values or executable market prices).
  3. Route any actionable proposal through `AgentTradeRiskValidator` (Spot/Gold) or `OptionsRiskEngine` (Options) and persist into `ai_trade_decisions` for `TradeApprovalGateway` confirmation.
- **New Brokerage / Exchange Venue**:
  - Spot / FX / Commodity venues implement `ExchangeSpec` under `backend/src/scalper/exchanges/` (see `exchanges/mt5/` for SSRF-hardened HTTPS bridge patterns, `SCALPER_MT5_BRIDGE_CA_CERT` custom SAN-TLS verification, and `exchanges/mt5/bridge_server.py` + `infra/mt5-bridge/` for the managed `noVNC` Wine IPC bridge container) and register in `exchanges/registry.py`.
  - Options brokerages implement `OptionsBrokerAdapter` under `backend/src/scalper/options/brokers/` (see `tastytrade/`).

---

## 4. Database Migrations & Zero-Drift Verification

1. Add or update SQLAlchemy 2.0 `Mapped[...]` models under `backend/src/scalper/db/models/` (or `scalper/options/persistence/models.py` for `options_*` tables) using `NAMING_CONVENTION` from `scalper/db/base.py`.
2. Create an additive, reversible migration under `backend/alembic/versions/` (`NUMERIC(38,18)` for all monetary/price/quantity columns, `DateTime(timezone=True)` for UTC timestamps).
3. Verify zero schema drift and clean downgrade/upgrade cycles against PostgreSQL 16 + TimescaleDB:
   ```bash
   cd backend
   uv run alembic upgrade head
   uv run alembic check
   uv run pytest tests/integration/test_migrations.py
   ```

---

## 5. Local Verification Matrix Before Opening a Pull Request

Always develop on a `feat/...` or `fix/...` branch and open a Pull Request against `main` (never push directly to `main`):

```bash
# Backend static analysis & unit suite
cd backend
uv run ruff format --check src tests alembic
uv run ruff check src tests alembic
uv run mypy src
uv run pytest -q tests/unit

# Frontend TypeScript, Vitest & Playwright E2E
cd ../frontend
pnpm typecheck
pnpm test -- --maxWorkers=2
pnpm test:e2e

# Documentation strict build
cd ..
mkdocs build --strict
```
