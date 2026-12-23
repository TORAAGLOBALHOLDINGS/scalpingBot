# Database Schema & Alembic Migrations (`0001`–`0021`)

Scalper uses **PostgreSQL 16 + TimescaleDB** managed via **SQLAlchemy 2.0 Async (`asyncpg`)** and **Alembic**. Every migration is continuously verified in CI for:

- **Zero Schema Drift (`test_no_schema_drift`)**: ORM metadata matches migrated DDL verbatim.
- **Reversible Downgrade/Upgrade Cycles (`test_downgrade_and_upgrade_cycle`)**: Clean rollback and re-application across migration boundaries.

---

## 1. Migration Lineage Overview (`0001`–`0021`)

| Revision | Domain | Summary of Schema Additions |
|---|---|---|
| `0001`–`0009` | Core Identity, Security & BTC/USD Scalping | `users`, `user_sessions`, `email_tokens`, immutable `audit_logs` trigger, `exchange_accounts`, `api_credentials` (`KeyRing` AES-256-GCM), TimescaleDB hypertables (`candles`, `market_trades`, `orderbook_snapshots`, `data_gaps`), `strategies`, `bots`, `bot_configs`, `kill_switches`, `orders`, `order_events`, `order_fills`, `positions`, `trades`, `paper_sessions`, `backtest_runs`, `model_versions`, `ai_predictions`, `risk_events`, `background_jobs` |
| `0010`–`0011` | Multi-Instrument & Multi-Venue Expansion | Venue/asset-class metadata (`asset_class`, `instrument_type`, `exchange`), cross-instrument balance snapshots, Alpaca U.S. Equities support, peak-equity drawdown tracking |
| `0012` | AI Trading Studio (10-Tab MLOps) | 9 tenant-isolated `studio_*` tables (`studio_projects`, `studio_datasets`, `studio_feature_sets`, `studio_strategies`, `studio_experiments`, `studio_registered_models`, `studio_deployments`, `studio_monitoring_alerts`, `studio_genai_conversations`) |
| `0013` | MFA Recovery & Hardening | `mfa_recovery_hashes` single-use recovery code storage, replay-protected `last_totp_step`, additional composite ledger indexes |
| `0014_options_core` | Options Trading — Core & Vault | `options_brokerages`, `options_brokerage_accounts`, `options_brokerage_credentials`, `options_account_snapshots`, `options_risk_profiles`, `options_kill_switches`, `options_watchlist_items` |
| `0015_options_market` | Options Trading — Chains & Quotes | `options_instruments`, `options_contracts` (canonical 21-char OSI `occ_symbol`), `options_market_quotes` (TimescaleDB hypertable) |
| `0016_options_trading` | Options Trading — OMS, Paper & Ledger | `options_paper_accounts`, `options_strategies`, `options_strategy_versions`, `options_signals`, `options_orders`, `options_order_events`, `options_fills`, `options_positions`, `options_trades`, `options_risk_events`, `options_trade_journals`, `options_performance_snapshots` |
| `0017_options_research` | Options Trading — Backtest & ML | `options_backtest_runs`, `options_backtest_results`, `options_ml_experiments`, `options_ml_models`, `options_model_deployments` |
| `0018_options_underlying_bars` | Options Trading — Durable 5m RTH Bars | `options_underlying_bars` (TimescaleDB hypertable archiving intraday underlying OHLCV + traded volume + VWAP bars) |
| `0019_ai_providers_and_agents` | AI Providers Vault & Versioned 5-Agent Orchestrator | `ai_provider_credentials` (`KeyRing` AES-256-GCM), `ai_provider_settings`, `ai_usage_records`, `ai_agents`, `ai_agent_versions`, `ai_agent_runs`, `ai_trade_decisions`, `ai_trade_reviews` |
| `0020_seed_gold_intraday` | Spot Gold (`XAU/USD`) Strategy Seed | Idempotently seeds the 8-setup multi-timeframe `gold_intraday` strategy row into `strategies` |
| `0021_trade_journal_entries` | Cross-Domain Automatic Trade Journal | `trade_journal_entries` unifying closed Spot, Gold, and Options trades with stored-data MFE/MAE excursions, entry slippage (bps), trader notes, and advisory `TradeReviewAgent` linkage |

---

## 2. Shared Identity, Security & Audit Tables

| Table | Primary Key | Key Columns & Constraints |
|---|---|---|
| `users` | `id (UUID)` | Unique case-insensitive `email`, `password_hash` (Argon2id), `role` (`user` \| `admin`), `email_verified_at`, `failed_login_attempts`, `locked_until`, `totp_secret_encrypted`, `mfa_enabled`, `last_totp_step`, `mfa_recovery_hashes` |
| `user_sessions` | `id (UUID)` | `user_id` FK, `refresh_token_sha256` (unique), `family_id` (detects token replay and revokes entire session family), `ip_address`, `user_agent`, `expires_at`, `revoked_at` |
| `email_tokens` | `id (UUID)` | `user_id` FK, `purpose` (`verify_email` \| `reset_password`), `token_sha256`, `expires_at`, `consumed_at` |
| `audit_logs` | `id (UUID)` | Append-only security & trading audit trail (`actor_user_id`, `action`, `resource_type`, `resource_id`, `details JSONB`, `created_at`). Protected by PostgreSQL trigger **`audit_logs_immutable`** blocking all `UPDATE` and `DELETE` statements |

---

## 3. Domain 1 — Scalping & Market-Data Tables

### TimescaleDB Hypertables (Spot & Equities Market Data)

| Hypertable | Partition Key | Chunk / Compression / Retention Policy |
|---|---|---|
| `candles` | `open_time` | `(exchange, symbol, interval, open_time)` unique OHLCV + volume bars; compressed by `(symbol, interval)` |
| `market_trades` | `trade_time` | Raw tick tape for microstructure features & execution audit; automated retention pruning via `scalper-worker` |
| `orderbook_snapshots` | `captured_at` | Best bid/ask, spread (bps), and L2 depth imbalance snapshots |
| `data_gaps` | `id (UUID)` | Tracks detected missing 1m candle intervals and REST backfill repair status |

### Execution, Risk & Accounting Tables

| Table | Purpose |
|---|---|
| `exchange_accounts` & `api_credentials` | Non-custodial Coinbase / Alpaca account metadata (`can_transfer = false` enforced) and per-record AES-256-GCM wrapped DEK + ciphertext (`aad = user_id:account_id`) |
| `bots` & `bot_configs` | Bot lifecycle state (`stopped`, `running`, `halted`) and **immutable** monotonically versioned parameter snapshots (`v1`, `v2`, …) covering strategy params, maker/taker entry mode, breakeven ratchet, AI confidence gate, and risk limits |
| `kill_switches` & `risk_events` | Scoped emergency halts (`global`, `user`, `bot`) and full 18-check pre-trade `ALLOW` / `REJECT` / `HALT` audit records |
| `orders`, `order_events`, `order_fills` | Write-ahead order ledger keyed by deterministic `client_order_id` (unique), full state-transition log, and idempotent venue fill records |
| `positions` & `trades` | Open/closing/closed inventory (`NUMERIC(38,18)`), peak unrealized return (for breakeven stop ratchet), and closed round-trip net-after-fee P&L attribution |
| `model_versions` & `ai_predictions` | Pure-JSON calibrated meta-label model registry (`artifact_sha256`, OOS AUC/Brier/ECE) and live prediction log with ex-post triple-barrier outcome labels |
| `backtest_runs` & `backtest_trades` | Chronological net-after-cost backtest configurations, Sharpe/drawdown/profit-factor metrics, and simulated trade ledgers |

---

## 4. Domain 3 — AI Trading Studio Tables (`0012`, Tenant-Isolated)

All 9 `studio_*` tables enforce `user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`:

```mermaid
erDiagram
    STUDIO_PROJECTS ||--o{ STUDIO_DATASETS : owns
    STUDIO_PROJECTS ||--o{ STUDIO_FEATURE_SETS : owns
    STUDIO_PROJECTS ||--o{ STUDIO_EXPERIMENTS : tracks
    STUDIO_DATASETS ||--o{ STUDIO_EXPERIMENTS : trains_on
    STUDIO_FEATURE_SETS ||--o{ STUDIO_EXPERIMENTS : extracts
    STUDIO_EXPERIMENTS ||--o| STUDIO_REGISTERED_MODELS : registers
    STUDIO_STRATEGIES ||--o{ STUDIO_DEPLOYMENTS : executes
    STUDIO_REGISTERED_MODELS ||--o{ STUDIO_DEPLOYMENTS : powers
    STUDIO_DEPLOYMENTS ||--o| STUDIO_MONITORING_ALERTS : monitors
```

- **`studio_datasets`**: Immutable `(user_id, name, version)` OHLCV snapshots with gap reports and canonical `content_sha256`.
- **`studio_feature_sets`**: Built-in (31 features) + AST-sandboxed Python transforms with forward-perturbation `leakage_report`.
- **`studio_strategies`**: Visual DAG (`graph_spec`), sandboxed Python (`python_code`), unit-test results, and `code_sha256`.
- **`studio_experiments`**: Purged chronological split config, HPO trial logs, `train_metrics`, `val_metrics`, locked OOS `test_metrics` & `trading_metrics`, and pure-JSON `artifact_sha256`.
- **`studio_registered_models`** & **`studio_deployments`**: Lifecycle state machine (`Draft -> Registered -> Approved -> Deployed -> Archived`), `immutable_hash`, 7-gate precheck bindings to execution `Bot`s, and `previous_registered_model_id` atomic rollback pointer.

---

## 5. Domain 2 — Isolated Options Trading Tables (`0014`–`0018`, 27 `options_*` Tables)

Zero foreign keys or queries bridge `options_*` tables to scalping execution tables:

```mermaid
erDiagram
    OPTIONS_BROKERAGE_ACCOUNTS ||--|| OPTIONS_BROKERAGE_CREDENTIALS : encrypts
    OPTIONS_BROKERAGE_ACCOUNTS ||--o{ OPTIONS_ACCOUNT_SNAPSHOTS : snapshots
    OPTIONS_BROKERAGE_ACCOUNTS ||--o{ OPTIONS_ORDERS : routes
    OPTIONS_BROKERAGE_ACCOUNTS ||--o{ OPTIONS_POSITIONS : holds
    OPTIONS_INSTRUMENTS ||--o{ OPTIONS_CONTRACTS : lists
    OPTIONS_CONTRACTS ||--o{ OPTIONS_MARKET_QUOTES : streams
    OPTIONS_STRATEGIES ||--o{ OPTIONS_STRATEGY_VERSIONS : versions
    OPTIONS_STRATEGIES ||--o{ OPTIONS_SIGNALS : emits
    OPTIONS_ORDERS ||--o{ OPTIONS_ORDER_EVENTS : audits
    OPTIONS_ORDERS ||--o{ OPTIONS_FILLS : fills
    OPTIONS_POSITIONS ||--o| OPTIONS_TRADES : closes_into
    OPTIONS_TRADES ||--o| OPTIONS_TRADE_JOURNALS : journals
```

| Subgroup | Tables | Key Architectural Highlights |
|---|---|---|
| **Brokerage & Vault (`0014`)** | `options_brokerages`, `options_brokerage_accounts`, `options_brokerage_credentials`, `options_account_snapshots` | Supports `tastytrade`, `tradier`, and `ibkr` across `sandbox` and `production`; credentials sealed via `KeyRing` with per-account AAD; tracks `live_enabled`, `live_enabled_at`, and `T+1` `settled_cash_estimate` |
| **Risk, Watchlist & Kill Switch (`0014`)** | `options_risk_profiles`, `options_kill_switches`, `options_watchlist_items` | Per-user independent starting capital, debit/loss caps, `max_trades_per_day`, optional `max_paper_trades_per_day`, DTE/0DTE gates, session cutoffs, 6-factor scoring weights (`empirically_validated` flag), and isolated Options Kill Switch |
| **Contracts & Time-Series Hypertables (`0015`, `0018`)** | `options_instruments`, `options_contracts`, `options_market_quotes` *(hypertable)*, `options_underlying_bars` *(hypertable)* | Canonical 21-char padded OSI `occ_symbol` (`SOFI  270108P00013000`); `options_market_quotes` uses 1-day chunks, 2-day compression, 30-day retention; `options_underlying_bars` archives 5m OHLCV + volume + VWAP with 7-day compression and 90-day retention |
| **Strategies & Signal Funnel (`0016`)** | `options_strategies`, `options_strategy_versions`, `options_signals` | 4 canonical + cloned experimental strategies (`is_experimental` hard-blocks live enablement), immutable version history, and full signal funnel attribution (`paper_order_submitted`, `portfolio_limit_reached`, `no_eligible_contract`, `ml_vetoed`, `risk_rejected`, `fallback_rules_only`) |
| **OMS, Paper & Ledger (`0016`)** | `options_paper_accounts`, `options_orders`, `options_order_events`, `options_fills`, `options_positions`, `options_trades`, `options_risk_events`, `options_trade_journals`, `options_performance_snapshots` | Pre-persisted `client_order_id`, connected sandbox/live `brokerage_account_id` + `broker_order_id` (`v0.7.8`), `T+1` paper cash settlement queue, mark-to-bid open positions, exit-reason attribution, trade journal entries, and daily `16:05 ET` rollups |
| **Backtesting & Options ML (`0017`)** | `options_backtest_runs`, `options_backtest_results`, `options_ml_experiments`, `options_ml_models`, `options_model_deployments` | Explicit `data_quality` (`qualified_historical_chains` vs. `approximation_synthetic`) and `is_approximation` flags; pure-JSON purged walk-forward RTH ML models with reference PSI quantiles and Champion/Challenger lineage |

---

## 6. AI Provider Vault, Versioned Agents & Cross-Domain Trade Journal Tables (`0019`–`0021`)

All 9 tables added in migrations `0019`–`0021` enforce per-user tenant ownership (`user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`) and fixed-point `NUMERIC(38, 18)` financial/cost columns:

| Table | Purpose & Key Invariants |
|---|---|
| `ai_provider_credentials` | Per-user `KeyRing` AES-256-GCM encrypted API keys for `openai` and `gemini` (`aad = ai_provider:{user_id}:{provider}`, masked prefix/last-4 display, never decrypted back to the browser) |
| `ai_provider_settings` | Default & opt-in fallback provider/model, `max_tokens_per_request`, `max_requests_per_minute`, `daily_spend_limit_usd`, `monthly_spend_limit_usd`, and `request_timeout_seconds` |
| `ai_usage_records` | Metered `prompt_tokens`, `completion_tokens`, `estimated_cost_usd`, `latency_ms`, and sanitized error codes per LLM invocation |
| `ai_agents` & `ai_agent_versions` | Reusable 5-type AI agent definitions (`gold_day_trading`, `options_trading`, `market_intelligence`, `strategy_evaluation`, `trade_review`), operating mode (`analysis_only`, `paper`, `live`), per-agent budget caps, and immutable version snapshots (`v1`, `v2`, …) |
| `ai_agent_runs` | Execution log capturing trigger type (`manual`, `candle_close`, `trade_close`), compact input context hash, structured output JSON, token usage, and cost |
| `ai_trade_decisions` | Validated structured trade proposals with `expires_at`, independent deterministic risk assessment verdict (`approved` / `rejected` + reasons), and 3-mode approval lifecycle (`pending_approval`, `approved`, `rejected`, `executed`, `expired`) |
| `trade_journal_entries` & `ai_trade_reviews` | Auto-synchronized closed Spot, Gold, and Options trades (`unique (user_id, source_domain, source_trade_id)`) storing stored-bar MFE/MAE, entry slippage (bps), user notes/tags, and read-only advisory post-trade critiques |
