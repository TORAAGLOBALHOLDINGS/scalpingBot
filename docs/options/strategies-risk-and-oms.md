# Options Strategies, 13-Check Risk Engine & OMS

This guide details the four canonical options day-trading strategies, the signal-to-order execution funnel, the synchronous **13-Check `OptionsRiskEngine`**, automated intraday exits, and the Options Order Management System (`scalper.options.oms`).

---

## 1. Independent Options Strategy Engine (`scalper.options.strategies`)

Every options strategy maintains immutable `OptionsStrategyVersion` revisions (`v1`, `v2`, …), independent timeframes (`1m`, `5m`, `15m`), allowed underlyings, custom exit rules, and isolated `enabled_paper` vs. `enabled_live` flags.

| Strategy Code | Bullish (`CALL`) & Bearish (`PUT`) Setup Conditions |
|---|---|
| **Strategy A: `vwap_breakout_retest`** | **CALL:** Price > `VWAP`, `9 EMA > 20 EMA`, confirmed resistance breakout + controlled retest hold, bullish confirmation body, `RVOL` surge.<br/>**PUT:** Price < `VWAP`, `9 EMA < 20 EMA`, confirmed support breakdown + failed retest rejection, bearish confirmation body, `RVOL` surge. |
| **Strategy B: `opening_range_breakout`** | Builds configurable opening range (`15m` or `30m` institutional ORB), triggers on clean close outside ORH (`CALL`) or ORL (`PUT`) with `RVOL` expansion and optional range-boundary retest. |
| **Strategy C: `momentum_pullback`** | Identifies high-impulse directional thrust (`ROC` + `EMA` spread + `RVOL`) and waits for an orderly low-volume pullback into `9 EMA` / `VWAP` before entering on trend-resumption confirmation. |
| **Strategy D: `trend_continuation`** | Detects sustained RTH trend regimes (`VWAP` slope + `9/20 EMA` alignment + trend-strength score) and enters on volatility-compressed continuation breakouts. |

### Key Cycle & Signal Enhancements (`v0.7.6` – `v0.7.8`)
- **Cross-Strategy Cycle Signal Ranking (`v0.7.6`)**: Rather than executing whichever watchlist symbol happens to iterate first when `max_open_positions == 1`, `options-engine` collects all candidate signals emitted across enabled strategies in the current cycle and ranks them by descending `signal_quality` before selecting contracts.
- **ATR-Buffered Structural Invalidation (`0.25 * ATR(14)`)**: Strategy `invalidation_underlying_price` levels apply a `0.25 * ATR(14)` noise buffer beyond the structural pivot/VWAP so normal 1-tick bid/ask micro-noise does not whipsaw valid entries prematurely.
- **5m Candle Deduplication & Pre-Chain Short-Circuit**: Signals deduplicate by `(strategy_id, underlying_symbol, direction, bar_ts)` and short-circuit with `outcome = "portfolio_limit_reached"` before live chain fetches whenever daily trade caps or open-position caps are full.
- **Experimental Strategy Live Block**: Cloned or custom UI strategies are marked `is_experimental = true` and **cannot** be enabled for `LIVE` trading in code until promoted through walk-forward validation.

---

## 2. 13-Check Deterministic `OptionsRiskEngine` (`scalper.options.risk.engine`)

`OptionsRiskEngine` runs synchronously on every order preview, automated strategy entry, and manual quick-trade submission—even if all strategies and AI models are disabled:

| # | Check | Validation Rule |
|---|---|---|
| 1 | `kill_switch` | Checks `options_kill_switches`; blocks `buy_to_open` while permitting reduce-only `sell_to_close` <= held contracts |
| 2 | `broker_account_status` | Verifies active brokerage connection (and all live authorization flags in `LIVE` mode) |
| 3 | `order_structure` | Enforces `leg_count == 1`, `order_type == limit`, `limit_price > 0`, `use_margin == false`, and `buy_to_open` / `sell_to_close` only (**blocks naked short calls/puts, uncovered selling, multi-leg spreads, market orders, and auto-exercise**) |
| 4 | `contract_eligibility` | Allowed underlying, allowed option right (`call`/`put`), active contract, `min_dte <= DTE <= max_dte`, and **`0DTE` hard block** when `allow_0dte == false` |
| 5 | `quote_freshness` | Two-sided uncrossed quote (`bid > 0`, `ask > 0`, `ask >= bid`) aged `<= max_quote_age_seconds` |
| 6 | `bid_ask_spread` | `(ask - bid) / mid * 100 <= max_spread_pct` |
| 7 | `contract_quantity` | `1 <= quantity <= max_contracts` (and `<= held_long_qty` on `sell_to_close`) |
| 8 | `premium_ceiling` | Total debit (`limit_price * 100 * qty`) `<= max_premium_per_trade` |
| 9 | `estimated_fees` | Broker `dry-run` fee calculation (or configured commission + clearing fee schedule) non-negative and bounded |
| 10 | `max_possible_loss` | Planned stop loss + round-trip fees `<= max_loss_per_trade` (surfaces automatic **Coherence Warning** if `max_loss_per_trade` silently chokes `max_premium_per_trade`) |
| 11 | `available_cash_and_buying_power` | Enforces **`T+1` settled cash** (`settled_cash_only = true` preventing cash-account Good-Faith Violations) and derivative buying power `>= debit + open_fees` |
| 12 | `daily_loss_and_streak` | Verifies `daily_realized_pnl > -max_daily_loss` and **current ET trading day** `consecutive_losses < max_consecutive_losses` (scoped strictly to today's ET session boundary as of `v0.7.6` so prior-day losses never deadlock new trading days) |
| 13 | `position_trade_limits_and_session` | Enforces `max_open_positions`, duplicate `(occ_symbol, action)` working-order prevention, `effective_max_trades_per_day`, and NYSE/OPRA holiday & early-close (`12:45 ET`) session windows |

---

## 3. Automated Intraday Exit Evaluator (`scalper.options.risk.exits`)

Evaluated on every `options-engine` tick across all open positions (`PAPER` and authorized `LIVE`), propagating the exact `exit_reason` (`profit_target`, `stop_loss`, `underlying_invalidation`, `max_hold_time`, `eod_liquidation`, `manual_close`, `emergency_close_all`) onto closed `options_positions` and `options_trades`:

1. **Percentage Profit Target** (`mark_bid >= entry * (1 + profit_target_pct / 100)`)
2. **Percentage Stop Threshold** (`mark_bid <= entry * (1 - stop_loss_pct / 100)` — submits a marketable `sell_to_close` limit order against live `bid`; never presented as a guaranteed fill price)
3. **Underlying Price Invalidation** (spot breaches strategy's `0.25 * ATR`-buffered invalidation level)
4. **Time-Based Max Hold Exit** (`minutes_held >= max_hold_minutes`)
5. **Mandatory End-of-Day & Prior-Session Open Liquidation** (`15:45 ET` regular session / `12:45 ET` early-close when `allow_overnight == false`, plus immediate liquidation at the next market open if a prior-session position remained open across an outage or session boundary as of `v0.9.0`)
6. **Manual 1-Click Close & Emergency Close-All** (`/dashboard/options/positions`)

!!! note "RTH Open-Session Exit Gating & Working-Close Deduplication (`v0.9.0`)"
    Automated `SELL_TO_CLOSE` submissions inside `scalper-options-engine` execute strictly when `session_state == "open"` and automatically skip any position that already has an active working `SELL_TO_CLOSE` order—eliminating off-hours quote-rejection churn and duplicate close attempts.

---

## 4. Options OMS & Real-Time `OptionsReconciler`

- **Lifecycle State Machine**: `pending_submit -> submitted -> accepted -> partially_filled -> filled | canceled | rejected | expired | unknown`.
- **Savepoint-Isolated Submissions & Orphaned `PENDING_SUBMIT` Auto-Recovery (`v0.9.0`)**:
  - `OptionsOrderManager.submit_order` stages new `PENDING_SUBMIT` orders inside a nested SQLAlchemy savepoint (`db.begin_nested()`) and handles `TimeoutError` cleanly on preflight `dry_run_order` across both connected sandbox and live paths—preventing stranded `PENDING_SUBMIT` rows without expiring outer ORM instances.
  - `OptionsPaperBroker.reconcile_resting` automatically cancels any historical orphaned `PENDING_SUBMIT` paper orders (`paper_orphaned_pending_canceled`) so duplicate-working-order checks can never deadlock future entries.
- **Paper-Soak Profile Defaults (`PAPER_SOAK_PROFILE_TUNING`, `v0.9.0`)**: Supports higher-throughput paper evaluation (`max_paper_trades_per_day = 4`, `max_open_positions = 2`, `max_quote_age_seconds = 12`) while keeping `LIVE` mode strictly bound to conservative `max_trades_per_day`.
- **HMAC-Signed Preview Token**: Manual & live submissions require a fresh cryptographic preview token (`POST /api/options/orders/preview`) binding contract, side, quantity, limit price, 13-check verdict, and broker dry-run fees.
- **Dual Event-Driven + 60s Reconciliation**: Combines tastytrade **Account Streamer WebSocket** push events (`Order`, `CurrentPosition`, `AccountBalance`) with 60-second REST reconciliation sweeps (`POST /api/options/orders/reconcile`), automatically resolving `UNKNOWN` orders and raising `OptionsPositionDiscrepancyDetected` if broker vs. local contract counts ever diverge.
