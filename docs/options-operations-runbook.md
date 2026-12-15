# Options Trading Module — Deployment & Operations Runbook

## 1. Environment Variables

All live trading flags default to **`false`**:

| Variable | Default | Purpose |
|---|---|---|
| `SCALPER_LIVE_TRADING_ENABLED` | `false` | Existing Scalping live gate (unchanged) |
| `SCALPER_OPTIONS_LIVE_TRADING_ENABLED` | `false` | Server-level master gate for live Options order submission |
| `SCALPER_CREDENTIALS_MASTER_KEY` | required in prod | Base64 32-byte master key wrapping per-record tastytrade OAuth AES-256-GCM keys |
| `SCALPER_JWT_SECRET` | required in prod | Session JWT & domain-separated Options order-preview HMAC signing |

> **Security Rule**: Never place tastytrade, Tradier, or Interactive Brokers credentials (`client_id`, `client_secret`, access/session tokens, or `refresh_token`) in `.env` files or source control. Enter brokerage credentials exclusively through **Options Trading → Brokerage Settings**, which encrypts them at rest via `KeyRing`.

---

## 2. Container Stack & Deployment

### Local Development (Podman / Docker Compose)
```bash
podman compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

### Production Deployment
```bash
SCALPER_ENV_FILE=env/production.env \
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

Services relating to Options Trading:
- `migrate`: Applies additive Alembic migrations `0014` → `0017`.
- `api` (`:8000`): Serves `/api/options/*` endpoints with authentication, CSRF validation, rate limiting, and `/metrics`.
- `options-engine` (`:9103`): Dedicated background runtime (`python -m scalper.options.engine`) managing intraday DXLink refreshes, automated paper strategy evaluation, exit rule evaluation, and paper working-order fills/expirations.
- `frontend` (`:3000`): Serves all 15 Options Trading pages under `/dashboard/options/*`.
- `prometheus` (`:9090`) & `grafana` (`:3001`): Scrapes `options-engine:9103` and provisions the **Scalper — Options Trading & Risk Engine** dashboard (`uid: scalper-options-trading`).

---

## 3. Health Checks & Monitoring

- **Options API Health**: `GET /api/options/health`
  - Reports `status`, `options_live_trading_enabled`, `scalping_live_trading_enabled`, `market_status`, `cached_option_quotes`, `last_dxlink_event_at`, `account_streamer_up`, `subscribed_accounts`, `last_reconciled_at`, `position_discrepancies_count`, and `unresolved_unknown_orders_count`.
- **Options Engine Health**: `http://127.0.0.1:9103/metrics` (`scalper_options_engine_up == 1`, `scalper_options_dxlink_streamer_up`, `scalper_options_account_streamer_up`).
- **Prometheus Alerts (`infra/prometheus/alerts.yml` → `scalper_options_trading`)**:
  - `OptionsEngineDown`: Fires if `options-engine:9103` is unreachable for >1 minute.
  - `OptionsRiskHaltTriggered`: Fires whenever `OptionsRiskEngine` emits a `HALT` decision.
  - `OptionsBrokerErrorSpike`: Fires if tastytrade REST timeouts or 5xx responses exceed 3 in 5 minutes.
  - `OptionsPositionDiscrepancyDetected`: Fires (`critical`) if `scalper_options_position_discrepancies > 0` for >1 minute.
  - `OptionsUnresolvedUnknownOrder`: Fires (`warning`) if `scalper_options_unresolved_unknown_orders > 0` for >2 minutes.
  - `OptionsMlDriftRuleOnlyFallbackActive`: Fires (`warning`) if `scalper_options_ml_fallback_active == 1` for >2 minutes when a deployed Options ML model breaches feature PSI (`> 0.25`), prediction PSI (`> 0.25`), or Brier calibration thresholds and `options-engine` automatically falls back to deterministic rule-only signal quality.
  - `OptionsMlBrierCalibrationDegraded`: Fires (`warning`) if `scalper_options_ml_realized_brier > 0.28` for >5 minutes.

---

## 4. Incident Response Procedures

### A. Emergency Halt (Options Kill Switch)
1. Click **Options Kill Switch** on `/dashboard/options` (or `POST /api/options/kill-switch`).
2. Effect: Immediately blocks all new `buy_to_open` options orders while keeping `sell_to_close` exits and **Emergency Close All** (`/dashboard/options/positions`) operational. Scalping bots are completely unaffected.

### B. Handling `UNKNOWN` Orders After Network Timeout
1. If a network timeout occurs during `POST /accounts/{acct}/orders`, the order transitions to `unknown` and is **never automatically retried**.
2. Navigate to **Options Trading → Orders** and click **Reconcile Broker** (`POST /api/options/orders/reconcile`).
3. `OptionsReconciler` queries tastytrade orders, matches `broker_order_id` or `source` (`client_order_id`), transitions the order to its authoritative broker status, and reports any position discrepancies.

### C. Enabling or Disabling Live Options Execution
Live execution requires passing the **8-Gate Micro-Live Readiness Scorecard** (`GET /api/options/readiness`, displayed on **Options Overview** and **Brokerage Settings**):
1. **RTH Paper Soak Gates**: `>= 20` completed paper options trades, positive post-fee net expectancy with profit factor `>= 1.15`, worst daily paper loss within `-max_daily_loss` (default `-$7.00`) with `0` active Options Kill Switches, and `empirically_validated` 6-factor contract scoring weights.
2. **Operational & Security Gates**: `0` unresolved `UNKNOWN` orders and `0` position discrepancies, TOTP MFA enabled (`mfa_enabled = true`), a validated **`production`** brokerage account (sandbox accounts are hard-blocked from live real-money mode) with settled cash `>= max_premium_per_trade`, and server environment `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true`.
3. **Explicit Ceremony**: Typing `I AUTHORIZE LIVE OPTIONS ORDERS` and confirming on **Options Trading → Brokerage Settings**.
To immediately disarm live mode at any time, click **Revert to PAPER Mode** (`POST /api/options/brokers/{id}/disable-live`), which also disables any live-enabled options strategies.

---

## 5. Safe Database Rollback Procedure

Because migrations `0014`–`0017` are 100% additive and touch zero scalping tables, rolling back the Options schema leaves all scalping data intact:

```bash
# 1. Stop options-engine
docker compose stop options-engine

# 2. Downgrade Options migrations back to 0013 (pre-Options head)
docker compose run --rm migrate alembic downgrade 0013
```

---

## 6. Historical Options Chain Backfills & Daily 16:05 ET Performance Rollup

### A. Bulk Historical Chain Importer (`qualified_historical_chains` Backtests)
To import multi-day historical two-sided option quote/Greek archives (CSV, JSONL, or JSON) larger than the 2 MB UI limit:

```bash
podman exec -i scalper-api-1 /app/.venv/bin/python -m scalper.options.backtest.importer \
  --file /tmp/opra_quotes.csv --format csv --source opra_csv
```

Required columns: `occ_symbol`, `ts`, `bid`, `ask` (optional: `delta`, `gamma`, `theta`, `vega`, `implied_volatility`, `volume`, `open_interest`, `underlying_price`). Crossed (`ask < bid`) or `last`-only rows are automatically rejected.

### B. Automated Post-Market Performance Rollup
`options-engine` automatically persists an idempotent daily `options_performance_snapshots` record 5 minutes after market close (`16:05 ET` regular session, or `13:05 ET` on NYSE/OPRA early-close sessions). Snapshots can also be triggered on demand from **Options Trading → Performance Analytics** (`POST /api/options/performance/rollup`).

### C. Empirical Contract-Scoring Weight Calibration (§6)
To calibrate the 6-factor `ContractScoringWeights` against archived multi-strike chain snapshots in `options_market_quotes` using a chronological 70% Train / 30% Out-of-Sample split (with anti-lottery bounds `delta_suitability >= 10%` and `affordability <= 25%`):
- Click **Calibrate on Historical Chains** on **Options Trading → Contract Analysis** (`POST /api/options/selection/weights/calibrate`).
- Manual weight edits (`PUT /api/options/selection/weights`) automatically reset `empirically_validated` back to `false` to preserve provenance honesty.

### D. Multi-Strategy Walk-Forward Tournament & Fee-Aware Optimizer (§5 & §9)
To evaluate parameter + exit-rule candidates across all 4 canonical strategies (`vwap_breakout_retest`, `opening_range_breakout`, `momentum_pullback`, `trend_continuation`) using a chronological 70% Train / 30% Out-of-Sample purged split net of round-trip commissions and clearing fees:
- Click **Run 4-Strategy Walk-Forward Tournament** on **Options Trading → Backtesting** (`POST /api/options/backtests/tournament`).
- Promote a validated variant via **Promote to PAPER** (`POST /api/options/strategies/{id}/promote-paper`), which creates a new immutable `OptionsStrategyVersion` enabled in `PAPER` mode while keeping `enabled_live = false`.

### E. Options ML Signal Drift (PSI), Brier Calibration & Automatic Rule-Only Fallback (§10)
`options-engine` continuously monitors paper-deployed Options ML models via `scalper.options.research.monitoring`:
- Computes 5-bin Population Stability Index (PSI) across causal intraday 5m features (`max_feature_psi <= 0.25`) and predicted probability distributions (`prediction_psi <= 0.25`), plus realized Brier calibration (`realized_brier <= min(0.28, oos_brier_baseline + 0.06)`).
- Whenever drift or Brier degradation breaches thresholds, `options-engine` sets `scalper_options_ml_fallback_active = 1`, records `ml_status = "fallback_rules_only"` on emitted `options_signals`, and bypasses ML vetoing/blending in favor of deterministic rule-only signal quality while keeping `OptionsRiskEngine` 100% active.
- Operators can inspect or trigger an immediate re-evaluation on **Options Trading → AI/ML Research** (`GET /api/options/research/monitoring?refresh_live_bars=true`).

### F. 5-Minute Bar Signal Deduplication, Pre-Chain Portfolio Short-Circuit & Paper-Soak Trade Allowance (§5 & §7)
- **5m Candle Signal Deduplication**: `options-engine` deduplicates strategy signals by `(strategy_id, underlying_symbol, direction, bar_ts)` so 15-second engine ticks evaluate each new 5m candle once per strategy/underlying/direction without flooding `options_signals` or execution funnel metrics.
- **Pre-Chain Portfolio Short-Circuit**: When `kill_switch_active`, `daily_realized_pnl <= -max_daily_loss`, `consecutive_losses >= max_consecutive_losses`, `open_positions_count >= max_open_positions`, or `trades_today >= effective_max_trades_per_day`, `options-engine` short-circuits before live chain exploration and records an auditable `OptionsSignal` with `outcome = "portfolio_limit_reached"` and `portfolio_block_reason`.
- **Optional Paper-Soak Daily Trade Allowance (`max_paper_trades_per_day`)**: Operators can configure an optional paper-only daily trade cap on **Options Trading → Account & Risk Config** (`PUT /api/options/risk-profile`) to accelerate the 20-trade RTH Paper Soak while keeping `LIVE` mode strictly locked to `max_trades_per_day` (default `1`).

### G. Automated 16:05 ET Post-Close RTH Readiness & Qualified Walk-Forward Digest (§9, §10 & §15)
At `16:05 ET` (`13:05 ET` on early-close sessions), `options-engine` automatically executes `run_options_post_close_digest` (`scalper_options_post_close_digests_total`):
1. Rolls up `options_performance_snapshots` for the completed RTH session.
2. Re-calibrates the 6-factor `ContractScoringWeights` across archived RTH multi-strike chains.
3. Evaluates active Options ML PSI & realized Brier calibration health.
4. Runs the 4-strategy purged walk-forward tournament across covered RTH chain archives (`qualified_historical_chains`, `is_approximation = false`).
5. Evaluates the 8-Gate Micro-Live Readiness Scorecard, persists the digest (retaining 14 sessions), and sends a plain-text operator summary email via SMTP/Mailpit (zero secrets or tokens).
- Operators can also trigger or inspect digests on demand from **Options Trading → Overview** (`POST /api/options/readiness/digest`, `GET /api/options/readiness/digests`).

### H. Durable Underlying 5m OHLCV+Volume Archive (`0018_options_underlying_bars`) & 12-Panel Grafana Dashboard
- **Persistent 5m Underlying Bars (`options_underlying_bars`)**: `options-engine` and `OptionsMarketAndRiskService.scan_watchlist` durably archive underlying 5m OHLCV + traded volume (`RVOL`) bars into PostgreSQL/TimescaleDB (`scalper_options_underlying_bars_archived_total`, 90-day retention). `OptionsBacktestService` and `OptionsResearchService` automatically merge persisted DB bars with live Redis/in-memory bars so multi-day `qualified_historical_chains` Walk-Forward Tournaments and pure-RTH ML experiments survive container/Redis restarts without flat-volume degradation.
- **Proportional Risk Coherence & Fee-Drag Guard**: `ContractSelector` down-ranks high-fee-drag penny contracts (`round_trip_fees / debit > 8%`), and `GET/PUT /api/options/risk-profile` surfaces a `Coherence Warning` in `max_debit_note` whenever `max_loss_per_trade` silently restricts effective contract debit below 50% of `max_premium_per_trade`.
- **Grafana Operations Dashboard**: Provisioned at `infra/grafana/dashboards/scalper-options-trading.json` (`uid: scalper-options-trading`, 12 panels) covering `options-engine` / DXLink / Account Streamer status, position discrepancies & `UNKNOWN` orders, Options ML PSI/Brier/Rule-Only Fallback, 5m Signal-to-Order Funnel, 13-Check Rejections, Automated Exits, and `16:05 ET` Post-Close Digests.

### I. Non-Destructive Paper Capital Sync & Champion/Challenger Pure-RTH ML Retraining (§9 & §10)
- **Non-Destructive Paper Capital Sync**: Updating `starting_capital` on `PUT /api/options/risk-profile` automatically applies the capital delta (`new_starting_capital - acct.starting_capital`) across `options_paper_accounts` (`starting_capital`, `cash_balance`, and `settled_cash`) while preserving closed trade history, realized P&L, fees paid, and unsettled `T+1` proceeds.
- **Champion vs. Challenger Pure-RTH ML Auto-Retraining**: Operators can trigger multi-algorithm purged walk-forward retraining (`logistic_regression`, `random_forest`, `lightgbm`, `xgboost`) on **Options Trading → AI/ML Research** (`POST /api/options/research/retrain-challenger`). Challengers promote to **`PAPER` mode only** when `validated = true` and OOS Brier strictly beats the incumbent Paper Champion by `min_brier_improvement` (or self-heals a Champion in `fallback_rules_only` during the `16:05 ET` post-close digest). `LIVE` deployment always requires explicit manual confirmation.
