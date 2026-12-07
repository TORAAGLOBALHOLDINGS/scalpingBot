# Phase 6 — Paper Trading and Backtesting

Status: **complete** (see "Not verified / limitations" below). Date: 2026-12-07.

> **Hypothetical performance notice:** All paper-trading sessions, simulated fills, and historical backtest runs are **HYPOTHETICAL**. Simulated performance has inherent limitations, does not reflect real exchange execution, and never implies or guarantees future profits.

## Architecture

```mermaid
flowchart LR
    subgraph Engine["Engine Runtime (Paper Mode)"]
        MD["MarketDataService<br/>live L2 OrderBook · TradeEvents · 1m/5m Candles"] --> SUP["BotSupervisor"]
        SUP --> RUN["PaperBotRunner"]
        RUN --> FE["FeatureEngine → EmaScalper"]
        FE --> RISK["RiskEngine + KillSwitch"]
        RISK --> OM["OrderManager<br/>write-ahead PENDING_SUBMIT · client_order_id"]
        OM <--> PE["PaperExchange + PaperWallet<br/>L2 book walk · spread · slippage · fees · holds"]
        OM --> LEDGER["Confirmed-Fill Ledger<br/>order_fills → positions → trades → trade_performance"]
    end

    subgraph Backtest["Historical Backtesting Engine"]
        CANDLES[("PostgreSQL candles")] --> BT["run_backtest (event-driven)<br/>bar t close → bar t+1 open · SL-first intrabar tie"]
        BT --> BTM["BacktestMetrics + EquityCurve<br/>net after fees/spread/slippage · HYPOTHETICAL"]
        BTM --> BTDB[("backtest_runs · backtest_trades")]
    end
```

## Components delivered

### 1. Order State Machine, Write-Ahead `OrderManager`, and Confirmed-Fill Trade Ledger (`scalper.execution`)
- **`ExecutionAdapter` contract (`exchanges/base.py`):** Shared exchange-agnostic protocol (`submit_order`, `cancel_order`, `get_order`) plus `ExchangeOrderRequest`, `ExchangeFill`, and `ExchangeOrderUpdate`, allowing `PaperExchange` (Phase 6) and `CoinbaseExecutionAdapter` (Phase 8) to use the exact same `OrderManager`.
- **State machine (`execution/state_machine.py`):**
  - Enforces valid transitions: `None -> PENDING_SUBMIT -> {SUBMITTED, REJECTED, CANCELED}`, `SUBMITTED -> {ACCEPTED, PARTIALLY_FILLED, FILLED, REJECTED, CANCELED, EXPIRED, UNKNOWN}`, `UNKNOWN -> {ACCEPTED, PARTIALLY_FILLED, FILLED, REJECTED, CANCELED, EXPIRED}`, `ACCEPTED / PARTIALLY_FILLED -> {PARTIALLY_FILLED, FILLED, CANCELED, EXPIRED}`.
  - Encodes exit reason inside `Order.purpose` (`"entry"` vs `"exit:<reason>"`) so exit provenance survives mid-flight process restarts.
- **Write-ahead `OrderManager` (`execution/order_manager.py`):**
  - Generates UUIDv7 internal order IDs and deterministic 28-char base32 `client_order_id` (`sc...`) and **commits `PENDING_SUBMIT` before any external/adapter call**.
  - **Never assumes an order filled from an API acknowledgment:** Positions are mutated *only* from persisted `OrderFill` rows (idempotent by `(order_id, exchange_trade_id)`). Even if an adapter reports `FILLED` with zero fills, `OrderManager` downgrades the state to `ACCEPTED` and creates zero `Position` rows.
  - **Duplicate order prevention:** Blocks concurrent entry orders, orders while an `UNKNOWN` / `PENDING_SUBMIT` / `SUBMITTED` order is unresolved, or duplicate exit orders on the same position.
  - **Timeout / uncertainty handling & crash reconciliation (`reconcile_open_orders`):** `TimeoutError` / `ExchangeUnavailable` transitions `SUBMITTED -> UNKNOWN` without blind re-submission. On recovery, `reconcile_open_orders` queries the adapter by `client_order_id`, replays missed fills idempotently, aborts pre-submit `PENDING_SUBMIT` orphans, and resolves absent `UNKNOWN` orders to `REJECTED`.
- **Confirmed-fill `Decimal` ledger (`execution/ledger.py`):**
  - Multi-fill entry accumulation (`avg_entry_price`, `cost_basis_quote`, `entry_fees_quote`), multi-fill / partial-cancel exit tracking (`OPEN <-> CLOSING -> CLOSED`), exact `long_round_trip` `Trade` creation, daily `TradePerformance` roll-ups, and `ledger_account_stats` for `RiskEngine`.

### 2. `PaperExchange`, `PaperSession`, `PaperBotRunner`, and `BotSupervisor` (`scalper.paper`)
- **`PaperWallet` & `PaperSession` (`paper/session.py`):** Exact `Decimal` balance and order-hold accounting serialized as fixed-point strings in `paper_sessions.balances` (`hypothetical=true`), refunding unused hold amounts when maker fills incur lower fees than reserved worst-case taker fees.
- **`PaperExchange` (`paper/exchange.py`):**
  - **Market orders:** Walks live L2 `OrderBook` levels (`asks` for BUY, `bids` for SELL), applies configurable `extra_slippage_bps` unfavorably, charges taker fees in quote currency, emits one `ExchangeFill` per book level consumed, and simulates partial fills (canceling unfilled remainder) when size exceeds visible depth or balance.
  - **Limit orders (`GTC`, `IOC`, `FOK`):** Reserves wallet holds upfront, executes marketable slices immediately against the book, and fills resting `GTC` orders as **maker** *only* when public trades or opposite quotes cross **strictly through** the limit price (never optimistically on touch).
  - **Idempotency & restart hydration:** Deduplicates `submit_order` by `client_order_id` and re-hydrates open resting paper orders from PostgreSQL on restart.
- **`PaperBotRunner` & `BotSupervisor` (`paper/runner.py`, `paper/supervisor.py`, `engine/runtime.py`):**
  - Recovers active `PaperSession`, open orders, positions, and indicator warm-up candles on startup.
  - Evaluates protective exits (`STOP_LOSS` / `TAKE_PROFIT`) on live book updates (~4 Hz throttled) and full strategy entry/exit + 18-check `RiskEngine` + kill-switch gates on closed candles, persisting every `StrategySignal` (`ENTRY`, `EXIT`, `NO_TRADE`) and `RiskEvent`.
  - Migration `0007` enables `ema_scalper` v1 in `strategies`.

### 3. Chronological Historical Backtesting Engine (`scalper.backtest`)
- **`run_backtest` (`backtest/engine.py`) & `BacktestMetrics` (`backtest/metrics.py`):**
  - Strictly enforces ascending candle timestamps (`ValueError` on unsorted/duplicate bars).
  - **Zero look-ahead:** Signals decided at bar `t` close execute at **bar `t + 1` open** adjusted for half-spread (`assumed_spread_bps / 2`) and `slippage_bps` (or strict trade-through during bar `t + 1` for maker limit entries).
  - **Conservative intrabar SL/TP simulation:** Evaluates gap-at-open first (gapping below `stop_price` fills at the worse gapped open price minus slippage) and intrabar `[low, high]`; when both SL and TP are touched in the same candle, **`STOP_LOSS` is assumed first**.
  - Reuses the exact `Strategy`, `FeatureEngine`, `size_entry`, `RiskEngine`, `FeeModel`, and `long_round_trip` (`Decimal`) modules used in paper/live trading.
  - Computes net profit after costs, gross P&L, total fees, total slippage, win rate, profit factor, expectancy, average win/loss, average hold duration, bar-by-bar mark-to-market max drawdown (`$` and `%`), annualized Sharpe & Sortino ratios, and exposure `%`, all labeled `hypothetical: true` with explicit disclaimers and survivorship notes.
  - CLI command: `python -m scalper.cli backtest --days 7 ...`.

### 4. REST API Endpoints (`scalper.api.routers`)
- **Bots (`/api/bots` — `api/routers/bots.py`):**
  - `POST /api/bots` (creates bot + validated `BotConfig` v1; blocks live mode with `403 live_trading_disabled`), `GET /api/bots`, `GET /api/bots/{id}`, `PATCH /api/bots/{id}` (immutable `BotConfig` versioning), `POST /api/bots/{id}/start` (checks kill switch & strategy status, initializes/resumes `PaperSession`), `POST /api/bots/{id}/stop` (cancels open orders, releases paper holds).
- **Trading & Performance (`api/routers/trading.py`):**
  - `GET /api/trades`, `GET /api/orders` (with fills), `GET /api/positions`, and `GET /api/performance` (win rate, profit factor, gross/net P&L, fees, daily P&L, drawdown, paper balances, daily roll-up series, `hypothetical: true`), strictly scoped to the authenticated owner.
- **Backtesting (`/api/backtests` — `api/routers/backtests.py`):**
  - `POST /api/backtests` (runs backtest on stored candles, persists `BacktestRun` + `BacktestTrade` rows, returns metrics, sampled equity curve, and trades), `GET /api/backtests`, `GET /api/backtests/{id}`.

## Empirical 7-Day Real-Data Backtest (10,028 Coinbase `BTC/USD` 1m Candles — HYPOTHETICAL)

Ran `python -m scalper.cli backtest --days 7` over `10,028` real 1-minute `BTC/USD` candles (`9,969` evaluated post-warmup bars, `\$10,000` initial equity, `1` bps spread, `2` bps slippage):

| Fee & Entry Configuration | Trades | Win Rate | Gross P&L | Total Fees | Slippage | Net P&L (After Costs) | Max Drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Coinbase entry tier** (`0.60%` maker / `1.20%` taker, `0.60%` TP / `0.35%` SL) | `0` | `0%` | `\$0.00` | `\$0.00` | `\$0.00` | **`\$0.00` (`0.00%`)** | `0.00%` |
| **Low-fee tier, taker entry** (`0.00%` maker / `0.05%` taker, `0.30%` TP / `0.20%` SL) | `219` | `32.88%` | `-\$103.76` | `\$215.51` | `\$86.20` | **`-\$319.27` (`-3.19%`)** | `3.22%` |
| **Low-fee tier, maker entry** (`0.00%` maker / `0.05%` taker, `0.30%` TP / `0.20%` SL, strict trade-through) | `219` | `35.62%` | `-\$73.74` | `\$108.50` | `\$43.41` | **`-\$182.24` (`-1.82%`)** | `1.98%` |

**Takeaways:**
1. At Coinbase's retail entry-tier fees, the fee-aware edge filter (`EDGE_BELOW_COSTS`) prevents `100%` of fee-churning entries.
2. Even at `0`/`5` bps institutional/high-tier fees, unfiltered 1-minute technical signals incur meaningful fee and slippage drag (`-\$319.27` taker vs `-\$182.24` maker), directly motivating Phase 7's calibrated ML meta-labeling filter (`p(TP before SL within horizon)`).

## Files created or modified

- **Created:**
  - `backend/alembic/versions/20261207_0007_enable_ema_scalper.py`
  - `backend/src/scalper/execution/__init__.py`, `state_machine.py`, `ledger.py`, `order_manager.py`
  - `backend/src/scalper/paper/__init__.py`, `session.py`, `exchange.py`, `runner.py`, `supervisor.py`
  - `backend/src/scalper/backtest/__init__.py`, `metrics.py`, `engine.py`, `service.py`
  - `backend/src/scalper/api/routers/bots.py`, `trading.py`, `backtests.py`
  - `backend/tests/unit/test_paper_execution.py`, `test_backtest.py`
  - `backend/tests/integration/test_paper_and_backtest_api.py`
- **Modified:**
  - `backend/src/scalper/exchanges/base.py` (`ExecutionAdapter` protocol + order/fill dataclasses)
  - `backend/src/scalper/exchanges/rules.py` (`default_product_rules`)
  - `backend/src/scalper/strategies/registry.py` (`StrategySpec.validate_params`)
  - `backend/src/scalper/marketdata/service.py` (`MarketListener` hook for `BotSupervisor`)
  - `backend/src/scalper/engine/runtime.py` (`BotSupervisor` startup & product rules loading)
  - `backend/src/scalper/api/main.py` (mounted `bots`, `trading`, and `backtests` routers)
  - `backend/src/scalper/cli.py` (`backtest` subcommand)
  - `backend/tests/integration/test_db_constraints.py`, `test_risk_api.py` (`ema_scalper` `is_enabled` assertion updated for `0007`)

## Test and quality results

```
ruff check ................. All checks passed
ruff format --check ........ 157 files already formatted
mypy --strict .............. Success: no issues found in 113 source/test files
alembic check .............. No new upgrade operations detected (0006 <-> 0007 downgrade/upgrade verified)
pytest ..................... 419 passed, 5 skipped in 11.57s (315 unit + 104 PostgreSQL integration)
pip-audit .................. No known vulnerabilities found
```

## Not verified / limitations

- **Backtests execute synchronously inside `POST /api/backtests`:** A 7-day (`~10k` 1m bar) backtest completes in `< 0.5 s` in-process; multi-month/year runs or background worker queueing (`arq` / worker runtime) will be offloaded when worker jobs are introduced in Phase 7/10.
- **Historical backtests use OHLCV-derived synthetic spread rather than historical L2 order books:** Because Coinbase REST does not provide historical L2 depth, `run_backtest` applies `assumed_spread_bps` + `slippage_bps` with neutral order-book imbalance (`0`), whereas live `PaperExchange` walks the full real-time L2 `OrderBook`.
- **Sandbox (`order/preview`) and live exchange execution remain gated off (`403` / `409`):** Only `TradingMode.PAPER` executes orders in Phase 6; Coinbase `ExecutionAdapter`, private `user` WebSocket fill stream, and periodic exchange reconciliation arrive in Phase 8.
- **AI probability filter not yet active:** `use_ai_filter` defaults to `false` on new paper bots and backtests until Phase 7 builds the purged/embargoed training pipeline, probability calibration, and `model_versions` registry.
- **Live SSE stream fan-out to the browser:** Planned with the Next.js dashboard in Phase 9.

## Next: Phase 7 — AI/ML Probability Filter
Shared train/inference feature pipeline (no future leakage), triple-barrier meta-labeling (`TP` before `SL` within horizon `H`), chronological purged + embargoed train/validation/test splits, scikit-learn / XGBoost classifier with probability calibration (Platt/isotonic), evaluation & economic promotion gate, `model_versions` registry + `ai_predictions` outcome logging, engine inference hook, and `/api/ai/predictions`, `/api/ai/model-status`, and `POST /api/ai/retrain`.
