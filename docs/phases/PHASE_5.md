# Phase 5 — Strategy and Risk Engine

Status: **complete** (see "Not verified / limitations" below). Date: 2026-12-07.

> **Hypothetical performance notice:** All signal-preview outputs and simulated metrics are **hypothetical** and do not represent real trading execution or guarantee future results.

## Architecture

```mermaid
flowchart LR
    MD["Closed 1m/5m Candles + Live OrderBook + FeedHealth"] --> FE["FeatureEngine<br/>incremental indicators · monotonic ts"]
    FE --> CTX["MarketContext"]
    CTX --> STRAT["EmaScalper v1<br/>entry · exit · explicit NoTradeReason"]
    STRAT -- "EntrySignal / ExitSignal" --> SIZE["Sizer + Exchange Rules<br/>fixed-fractional · lot/tick rounding"]
    SIZE --> INTENT["OrderIntent"]
    INTENT --> RISK["RiskEngine (in-process, synchronous)<br/>18 pre-trade checks + KillSwitchState"]
    RISK -- "approved / rejected / halt" --> REC["record_decision → risk_events"]
    KS["POST /api/risk/kill-switch<br/>global · user · bot"] --> DB[("PostgreSQL<br/>kill_switches · bots · bot_configs · risk_events")]
    CFG["PATCH /api/risk/config<br/>immutable BotConfig versions"] --> DB
```

## Components delivered

### 1. Indicators (`scalper.indicators`)
- **Batch (`indicators/batch.py`) & Incremental (`indicators/incremental.py`):**
  - `ema` / `Ema` (SMA-seeded exponential moving average, default periods 9 and 21).
  - `rsi` / `Rsi` (Wilder's smoothed RSI, default period 14).
  - `atr` / `Atr` (Wilder's true-range smoothing, default period 14).
  - `rolling_vwap` / `RollingVwap` (typical-price × volume rolling window, default 60 bars).
  - `momentum` / `Momentum` (rate of change over `N` bars), `volume_ratio` / `VolumeRatio` (current bar volume vs. trailing mean excluding current bar), and `realized_volatility` (annualized log-return stdev).
- **Parity guarantee:** Incremental `O(1)` updates are cross-checked bar-by-bar against batch implementations over 500-bar random walks to within `1e-11` relative tolerance, and Wilder RSI is verified against naive reference definitions (`rel=1e-12`) and published StockCharts tables.

### 2. Cost, Fee & P&L Accounting (`scalper.accounting`) and Exchange Rules (`scalper.exchanges.rules`)
- **`FeeModel` (`accounting/fees.py`):** Resolves maker/taker rates from Coinbase `transaction_summary.fee_tier` (`Decimal`), falling back to conservative Coinbase entry-tier rates (`0.60%` maker / `1.20%` taker) when unknown. Computes exact round-trip cost (entry fee + exit fee + spread + 2 × expected slippage).
- **Exact `Decimal` P&L (`accounting/pnl.py`):** `Fill`, `RoundTripResult`, `long_round_trip`, and `unrealized_long` reject `float` inputs outright.
- **Product rule enforcement (`exchanges/rules.py`):** `round_quantity` (floors to `base_increment`), `round_limit_price` (floors buy limits, ceils sell limits to `price_increment`), and `validate_order` (`trading_enabled`, base min/max size, quote min/max notional, exact step alignment).

### 3. Modular Strategy Engine (`scalper.strategies`)
- **`FeatureEngine` (`strategies/features.py`):** Consumes closed candles in strictly increasing `open_time` order (raises `ValueError` on out-of-order or duplicate timestamps to prevent look-ahead bias) and combines indicator state with `BookTop` and `FeedHealth` into an immutable `MarketContext`.
- **`EmaScalper` (`strategies/ema_scalper.py`):**
  - Validated `EmaScalperParams` (Pydantic `extra="forbid"`, JSON Schema seeded into `strategies.params_schema` by migration `0006`). No user-supplied code is ever executed.
  - **Long entry conditions:** live feed, complete candle, fresh order book, warmup complete, spread ≤ `max_spread_bps`, ATR/price within `[min_atr_pct, max_atr_pct]`, `EMA_fast > EMA_slow`, `close >= EMA_fast`, `close >= VWAP`, `RSI` within `[rsi_entry_min, rsi_entry_max]`, `momentum > min_momentum`, `volume_ratio >= min_volume_ratio`, `order_book_imbalance >= min_book_imbalance`, and **fee-aware edge check** (`take_profit_pct >= min_edge_multiple * round_trip_cost_pct`).
  - **Explicit no-trade outcomes:** Returns all violated `NoTradeReason` codes (`DATA_NOT_LIVE`, `DATA_INCOMPLETE`, `INSUFFICIENT_HISTORY`, `SPREAD_TOO_WIDE`, `VOLATILITY_TOO_LOW`, `VOLATILITY_TOO_HIGH`, `TREND_NOT_UP`, `PRICE_BELOW_FAST_EMA`, `BELOW_VWAP`, `RSI_OUT_OF_RANGE`, `MOMENTUM_WEAK`, `VOLUME_WEAK`, `BOOK_IMBALANCE_WEAK`, `EDGE_BELOW_COSTS`).
  - **Exit rules (priority order):** `STOP_LOSS` (`bid <= stop_price`) → `TAKE_PROFIT` (`bid >= take_profit_price`) → `TIMEOUT` (`held >= max_hold`) → `SIGNAL` (`EMA_fast < EMA_slow` or `RSI >= rsi_exit_above`). Stop/TP Checks run even if indicator history is temporarily unavailable so protective exits are never blocked.
- **Registry & hypothetical preview (`strategies/registry.py`, `strategies/preview.py`, `cli.py`):**
  - Built-in registry mapping `("ema_scalper", 1)` to `StrategySpec`.
  - CLI command `python -m scalper.cli signal-preview --days 7` replays stored candles chronologically and prints signal frequency and no-trade reason breakdown (labeled hypothetical).

### 4. Risk Management Engine & Kill Switch (`scalper.risk`, `scalper.api.routers.risk`)
- **Fixed-fractional sizing (`risk/sizing.py`):** `size_entry` allocates `min(equity * capital_per_trade_pct / 100, max_position_quote, max_exposure - current_exposure, available_quote / (1 + fee_rate + slippage))` and floors to `base_increment`. **Never increases position size after losses** (verified by property tests across loss streaks).
- **Order-book slippage estimator (`estimate_market_fill`):** Walks live bid/ask depth levels to compute VWAP execution price and exact slippage in basis points; fails if visible book depth cannot fill the order.
- **Synchronous `RiskEngine` (`risk/engine.py`):** Evaluates 18 named checks on every `OrderIntent` without short-circuiting so operators see every failing rule:
  1. `kill_switch` (`global`, `user`, `bot`)
  2. `data_freshness` (live feed + non-stale order book)
  3. `product_status` (`trading_enabled`, positive quantity/price)
  4. `unresolved_orders` (blocks new entries when any order is `UNKNOWN`/`PENDING_SUBMIT`/`SUBMITTED`)
  5. `strategy_signal`
  6. `ai_confidence` (entries only; **fails closed** if `use_ai_filter=true` and no active model or probability < `min_ai_confidence`)
  7. `account_balance`
  8. `available_capital` (notional + worst-case fee + slippage buffer ≤ `available_quote`)
  9. `exposure` (`open_positions < max_open_positions` and total exposure cap)
  10. `position_size` (`notional <= max_position_quote`)
  11. `fees` (sane fee rate and affordable quote fee)
  12. `spread` (`spread_bps <= max_spread_bps`)
  13. `slippage` (book-walk slippage ≤ `max_slippage_bps` for market entries)
  14. `daily_loss` (realized + negative unrealized today vs. `max_daily_loss_quote`; triggers `HALT`)
  15. `max_drawdown` (`(peak_equity - equity) / peak_equity` vs. `max_drawdown_pct`; triggers `HALT`)
  16. `trades_per_day`
  17. `loss_cooldown` (`consecutive_losses >= loss_streak_cooldown_n` within `cooldown`)
  18. `exchange_rules` (Coinbase increment and min/max size/notional validation)
  - **Reduce-only exit safety:** `IntentPurpose.EXIT` sells bypass entry-only blockers (kill switch, daily loss, drawdown, AI filter, spread/slippage caps, trade count, cooldown) so open positions can always be closed or flattened, while still validating held base balance (`available_base >= qty`), positive price, and exchange lot rules.
- **Kill switch & API (`risk/kill_switch.py`, `risk/recorder.py`, `api/routers/risk.py`):**
  - `GET /api/risk/status`: active kill switches, bot statuses, `trading_blocked` flag, and recent `risk_events`.
  - `POST /api/risk/kill-switch`: activates or clears `user`, `bot` (ownership-verified), or `global` (admin-only) switches; immediately flips affected `RUNNING`/`STARTING` bots to `HALTED` and writes `AuditLog` entries. Clearing a switch never auto-restarts halted bots.
  - `PATCH /api/risk/config`: validates risk parameters, inserts a new immutable `BotConfig` version (`version = prev + 1`), updates `bot.active_config_id`, and records a `risk_config_updated` audit log entry.

## Files created or modified

- **Created:**
  - `backend/src/scalper/indicators/__init__.py`, `batch.py`, `incremental.py`
  - `backend/src/scalper/accounting/__init__.py`, `fees.py`, `pnl.py`
  - `backend/src/scalper/exchanges/rules.py`
  - `backend/src/scalper/strategies/__init__.py`, `base.py`, `features.py`, `ema_scalper.py`, `registry.py`, `preview.py`
  - `backend/src/scalper/risk/__init__.py`, `models.py`, `sizing.py`, `engine.py`, `kill_switch.py`, `recorder.py`
  - `backend/src/scalper/api/routers/risk.py`
  - `backend/alembic/versions/20261207_0006_strategy_params_schema.py`
  - `backend/tests/trading_helpers.py`
  - `backend/tests/unit/test_indicators.py`, `test_accounting_rules.py`, `test_strategy.py`, `test_risk.py`
  - `backend/tests/integration/test_risk_api.py`
- **Modified:**
  - `backend/src/scalper/api/main.py` (mounted `/api/risk` router)
  - `backend/src/scalper/cli.py` (added `signal-preview` subcommand)

## Real-data signal preview (7 days of Coinbase BTC-USD 1m candles)

Backfilled 10,073 real 1-minute `BTC/USD` candles from Coinbase REST (`10,014` post-warmup bars) and ran `python -m scalper.cli signal-preview --days 7`:
- **Default Coinbase entry-tier fees (`0.60%` maker / `1.20%` taker, `0.60%` TP):** `0` entries (`EDGE_BELOW_COSTS` triggered on 100% of bars because a `2.4%+` taker round-trip cost exceeds a `0.60%` target). This confirms the fee-aware filter prevents fee-churning setups out of the box.
- **High-volume / low-fee tier (`0.00%` maker / `0.05%` taker, `0.30%` TP, `0.20%` SL):** `742` hypothetical entry signals (`7.41%` of post-warmup bars), with the remaining `92.59%` filtered out by trend, VWAP, momentum, volume ratio, RSI band, and ATR volatility regime rules.

## Test and quality results

```
ruff check ................. All checks passed
ruff format --check ........ 137 files already formatted
mypy --strict .............. Success: no issues found in 99 source/test files
alembic check .............. No new upgrade operations detected (0005 <-> 0006 downgrade/upgrade verified)
pytest ..................... 402 passed, 5 skipped in 9.92s (302 unit + 100 PostgreSQL integration)
pip-audit .................. No known vulnerabilities found
```

## Not verified / limitations

- **Strategy row remains `is_enabled = false` in PostgreSQL:** Migration `0006` populates `ema_scalper`'s `params_schema` and description, but keeps `is_enabled = false` until Phase 6 wires the paper execution loop, order state machine, and position ledger.
- **AI filter fails closed until Phase 7:** `BotConfig.use_ai_filter` defaults to `true`, and `RiskEngine` deliberately rejects entries when `use_ai_filter=true` and `ai_model_available=false`. Paper bots and backtests in Phase 6 will run with `use_ai_filter=false` until Phase 7 trains, calibrates, and registers an active model.
- **Preview uses synthetic tight top-of-book when historical L2 snapshots are absent:** Coinbase REST provides historical OHLCV candles without historical L2 order books; `signal-preview` evaluates candle-based indicators and fees accurately, while live order-book spread/imbalance/slippage gates act on real `OrderBook` state during live/paper streaming (collected in `orderbook_snapshots`).
- **Bot CRUD endpoints (`/api/bots`) arrive in Phase 6:** `PATCH /api/risk/config` and `POST /api/risk/kill-switch` already manage `Bot` and immutable `BotConfig` records in PostgreSQL; user-facing bot creation/start/stop endpoints are part of Phase 6.

## Next: Phase 6 — Paper Trading and Backtesting
`OrderManager` and write-ahead order state machine, `PaperExchange` walking the live order book with fees/spread/slippage/partial fills, FIFO position and trade ledger (`Decimal`), historical event-driven backtesting engine with net-after-cost metrics (labeled hypothetical), restart recovery for paper bots, and `/api/bots`, `/api/orders`, `/api/positions`, `/api/trades`, `/api/performance`, and `/api/backtests`.
