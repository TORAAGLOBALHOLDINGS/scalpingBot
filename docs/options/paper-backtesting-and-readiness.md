# Paper Broker, Qualified Backtesting & 8-Gate Micro-Live Readiness

Scalper provides a high-fidelity options paper trading simulator, an anti-lookahead historical options chain backtester with explicit data-quality labeling, a 4-strategy purged walk-forward tournament, and an automated **8-Gate Micro-Live Readiness Scorecard**.

---

## 1. Isolated Options Paper Broker (`scalper.options.paper.broker`)

`OptionsPaperBroker` maintains its own `options_paper_accounts` ledger completely separate from scalping paper wallets:

- **Two-Sided Bid/Ask Execution Only**:
  - `BUY_TO_OPEN` fills only when `limit_price >= fresh_quote.ask`, applying configurable adverse slippage (bps) and `100x` contract multiplier.
  - `SELL_TO_CLOSE` fills only when `limit_price <= fresh_quote.bid`, accounting for quote size (simulating partial fills when `order.quantity > ask_size / bid_size`).
- **Realistic Fee & `T+1` Settlement Modeling**:
  - Deducts per-contract commissions (e.g., `\$1.00` to open, `\$0.00` to close on tastytrade schedule) plus OCC/regulatory clearing fees on every leg.
  - Tracks **`settled_cash`** separately from **`unsettled_proceeds`**: sale proceeds from closing an option settle on the **next U.S. trading day (`T+1`)**, enforcing cash-account Good-Faith Violation rules identically to real brokerages.
- **Connected Sandbox Broker Mirroring (`v0.7.8`)**:
  - When an active `SANDBOX` brokerage account (such as tastytrade `5WP82027`) is connected, `OptionsOrderManager` pairs local OPRA bid/ask fill simulation with real `dry-run` + `submit_order` execution on the connected sandbox account (`broker_order_id` + `brokerage_account_id`).
- **Non-Destructive Capital Sync**:
  - Editing `starting_capital` on **Account & Risk Config** applies the exact capital delta (`new_capital - old_capital`) to `cash_balance` and `settled_cash` without wiping closed trades, realized P&L, or journal history.

---

## 2. Qualified Historical Chain Backtesting & Walk-Forward Tournament

!!! important "Strict Data-Quality Honesty Policy"
    Underlying OHLCV prices alone **cannot** accurately backtest options strategies because implied volatility surfaces, bid-ask spreads, and skew evolve nonlinearly. Scalper enforces explicit provenance classification on every backtest run (`options_backtest_runs.data_quality` & `is_approximation`).

### Two Explicit Provenance Tiers
1. **`qualified_historical_chains` (`is_approximation = false`)**:
   - Uses real archived 5-minute underlying OHLCV+volume bars (`options_underlying_bars`) paired with real archived two-sided historical option chain snapshots (`options_market_quotes`).
   - Eligible for tournament promotion and institutional performance evaluation.
2. **`approximation_synthetic` (`is_approximation = true`)**:
   - Used only when archived historical option chains are unavailable for the requested date range (synthesizing Black-Scholes-Merton quotes with conservative spread penalties).
   - Permanently badged with warning banners in the UI and stamped `HYPOTHETICAL_APPROXIMATION` in CSV/JSON export headers.

### Anti-Lookahead Causality
- Strategy evaluation on bar `i` sees strictly `bars[:i + 1]`.
- Orders emitted on bar `i` execute against the option chain quote at bar **`i + 1`** (never back-filling at bar `i`'s close), preventing look-ahead bias and unrealistic mid-price fills.

### 4-Strategy Purged Walk-Forward Tournament (`/dashboard/options/backtesting`)
- `POST /api/options/backtests/tournament` evaluates **16 curated parameter & asymmetric exit-rule variants** across all 4 canonical strategies (`vwap_breakout_retest`, `opening_range_breakout`, `momentum_pullback`, `trend_continuation`) using a **70% Train / Embargo Purge / 30% Out-of-Sample** split.
- Ranks winners net of round-trip commissions, clearing fees, and bid/ask spread drag.
- Operators can click **Promote to PAPER** (`POST /api/options/strategies/{id}/promote-paper`), which creates a new immutable `OptionsStrategyVersion` enabled in `PAPER` while keeping `enabled_live = false`.

---

## 3. 8-Gate Micro-Live Readiness Scorecard & `16:05 ET` Post-Close Digest

Displayed on **Options Overview (`/dashboard/options`)** and **Brokerage Settings (`/dashboard/options/brokerage`)** (`GET /api/options/readiness`):

| Gate # | Gate Code | Pass Requirement |
|---|---|---|
| **1** | `paper_trade_sample` | `>= 20` completed RTH paper options round-trip trades |
| **2** | `net_expectancy_after_fees` | Positive net realized P&L after commissions/fees and Profit Factor `>= 1.15` |
| **3** | `daily_loss_discipline` | Worst single-day realized paper loss within `-max_daily_loss` and `0` active Kill Switches |
| **4** | `empirical_weights_calibrated` | 6-factor `ContractScoringWeights.empirically_validated == true` on archived chains |
| **5** | `reconciliation_clean` | `0` broker position discrepancies and `0` unresolved `UNKNOWN` orders |
| **6** | `mfa_enabled` | TOTP Two-Factor Authentication enabled on the operator account |
| **7** | `production_broker_validated` | Connected & validated **`production`** brokerage account (`sandbox` accounts are hard-blocked from real-money `LIVE` mode) with settled cash `>= max_premium_per_trade` |
| **8** | `server_live_flag` | Server env `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true` + typed ceremony `"I AUTHORIZE LIVE OPTIONS ORDERS"` |

### Automated `16:05 ET` (`13:05 ET` Early-Close) Post-Close RTH Digest
Five minutes after each U.S. options session close, `scalper-options-engine` automatically runs `run_options_post_close_digest`:

1. Rolls up daily `options_performance_snapshots` (including small-account fee-drag attribution).
2. Re-calibrates the 6-factor `ContractScoringWeights` across archived RTH chains.
3. Evaluates Options ML PSI & Brier calibration health (auto-triggering a `PAPER` Champion/Challenger retrain if drifted).
4. Executes the 4-strategy purged walk-forward tournament on covered RTH chain archives.
5. Refreshes the 8-Gate Readiness Scorecard, stores a 14-session digest history (`GET /api/options/readiness/digests`), and dispatches a plain-text operator summary email (zero credentials/tokens).
