# Scalping Strategies, Indicators & Regime Filters

All built-in scalping strategies implement a pure, deterministic, causal evaluation interface (`scalper.strategies.base`) shared identically across **Live Trading**, **Sandbox Order-Preview**, **Paper Simulation**, and **Historical Backtesting**.

---

## 1. Causal Technical & Microstructure Feature Vector (`scalper.strategies.features`)

On every closed candle (and intra-bar tick check for risk exits), the engine computes strictly causal features with zero look-ahead:

| Feature / Indicator | Default Window | Purpose |
|---|---|---|
| `ema_fast` / `ema_slow` | `9` / `21` bars | Short-horizon directional alignment and crossover momentum |
| **`ema_trend` & `ema_slow_prev`** (`v0.7.7`) | `50` bars + 3-bar slope | Macro trend regime filter preventing counter-trend knife-catching during multi-hour selloffs |
| `rsi` | `14` bars (Wilder) | Momentum strength & overbought/oversold exhaustion guard |
| `atr` & `atr_pct` | `14` bars (Wilder) | Volatility-scaled dynamic stops, targets, and minimum-movement floor |
| `vwap` | Rolling `60` bars | Volume-weighted institutional fair-value anchor |
| `volume_ratio` (`RVOL`) | `20` bars | Participation surge confirmation (`current_vol / mean_vol_20`) |
| `spread_bps` & `book_imbalance` | Live L2 snapshot | Order-book microstructure gate (`(bid_depth - ask_depth) / total_depth`) |
| **`recent_candles`** (`v0.10.0`) | Bounded `history_window` (`120`–`300` bars) | Strictly causal `deque[Candle]` history window powering multi-timeframe SMC structure, Bollinger-Keltner squeeze memory, and post-entry excursion trailing |

---

## 2. Built-In Scalping Strategy Catalog

### A. `ema_scalper` — Microstructure & Cost-Gated Trend Scalper
- **Target Assets**: `BTC/USD`, `ETH/USD`, `SOL/USD` (`1m` / `5m`).
- **Entry Logic**:
  1. `ema_fast > ema_slow` and price >= rolling `vwap`.
  2. **Macro Regime Gate (`v0.7.7`)**: When `require_macro_uptrend = true` (default), requires `close >= ema_trend (EMA 50)` and rising `ema_slow` (`ema_slow > ema_slow_prev`) so brief dead-cat bounces inside macro downtrends are skipped (`NoTradeReason.TREND_MISALIGNED`).
  3. `rsi` inside `[rsi_min, rsi_max]` (avoids chasing exhausted vertical spikes).
  4. `atr_pct >= min_atr_pct` and `volume_ratio >= min_volume_ratio`.
  5. Live L2 `book_imbalance >= min_book_imbalance` (when L2 book available).
  6. **Mandatory Net-Edge Gate**: Expected take-profit bps must exceed `1.5x` estimated round-trip fees + live spread + slippage (`NoTradeReason.EDGE_BELOW_COSTS` otherwise).

### B. `crypto_momentum` — Multi-Pair Volume Expansion Breakout
- **Target Assets**: Liquid 24/7 crypto spot pairs (`BTC/USD`, `ETH/USD`, `SOL/USD`) on `5m` / `15m` horizons.
- **Entry Logic**:
  - Combines multi-bar rate-of-change (`ROC`), `EMA 9/21/50` macro trend alignment (`require_macro_uptrend` + `require_rising_slow_ema`), `VWAP` reclaim/hold, and `RVOL` expansion (`>= 1.25x`) with wider ATR-proportional targets designed to comfortably clear exchange maker/taker fee tiers.

### C. `high_beta_breakout` (`v0.7.6` / `v0.7.7`) — High-Conviction Volatility Surge Engine
- **Target Assets**: High-beta crypto spot pairs (`SOL/USD`, `ETH/USD`, `BTC/USD`).
- **Entry Logic**:
  - Isolates top-decile range-expansion candles breaking above trailing `N`-bar resistance with surging `RVOL`, positive L2 order-book pressure, and `EMA 50` macro uptrend confirmation.
  - Pairs tight structural invalidation stops with asymmetric multi-ATR reward targets and an aggressive breakeven stop ratchet.

### D. `equity_session_momentum` — U.S. Equities RTH Session Momentum
- **Target Assets**: U.S. Equities (`SPY`, `QQQ`, `AAPL`, `NVDA`, `MSFT`) via Alpaca Markets.
- **Entry & Session Logic**:
  - Evaluates exclusively inside U.S. Regular Trading Hours (`09:30–16:00 ET`), skipping opening-auction noise, enforcing `VWAP` + `EMA` trend alignment, and flattening intraday positions ahead of the `16:00 ET` close (`NoTradeReason.MARKET_CLOSED` outside session).

### E. `smc_pro_v3` (`v0.10.0`) — SMC Pro v3.3 Institutional Confluence Framework
- **Target Assets**: Spot Gold (`mt5:XAU/USD`) and Spot FX (`COMMODITY_SPOT`, `FOREX_SPOT`) on `5m` / `1m` bars.
- **Entry & Exit Logic**:
  - Evaluates a 5-slot causal MTF confluence matrix (`5m`, `15m`, `1h`, `4h`, `1d`), confirmed `L`-bar swing pivots, Inducement (`IDM`) sweeps, `BOS`/`CHoCH` body-displacement strength, Cumulative Delta Volume & absorption divergence, Order Blocks (`50%` CE) & Breaker Blocks, Fair Value Gaps (`FVG`), Buy/Sell-Side Liquidity Pools, and Discount/Premium/`OTE` dealing ranges.
  - Adapts factor weights across a 5-state Market Regime classifier (`Trending`, `Ranging`, `Volatile`, `Expansion`, `Compression`), enforces `America/New_York` London/NY sessions & ICT Silver Bullet windows (`03:00–04:00`, `10:00–11:00`, `14:00–15:00` ET), grades setups (`A+`, `A`, `B`, `C`, `Avoid`), filters overhead high-volume Liquidity Walls, and manages exits with ATR stops, post-`TP1` Breakeven Lock, and ATR trailing stops.

### F. `gold_velocity_scalper` (`v0.10.0`) — Gold Velocity & Squeeze Impulse Scalper
- **Target Assets**: Spot Gold (`mt5:XAU/USD`) and Spot FX on `1m` / `5m` bars.
- **Entry & Exit Logic**:
  - Combines three selectable or `hybrid` causal micro-scalp triggers: **Bollinger-Keltner Volatility Squeeze Ignition** (`squeeze_breakout`), **Fast-EMA / VWAP Support-Pocket Pullback** (`vwap_pullback`), and **Compressed Micro-Box Range Breakout** (`range_box_breakout`) inside configurable `America/New_York` killzones (`london_ny`, `killzones_only`, `any_open`).
  - Uses small-account dollar-bounded ATR stops (`[min_sl_usd, max_sl_usd]` per troy oz), `>= rr_ratio` take-profit targets, a fast Breakeven + Fee Shield (`breakeven_trigger_r`), Velocity Chandelier ATR trailing (`trail_activate_r`), and bearish momentum-reversal protection.

### G. `gold_intraday` — Multi-Session 8-Setup Spot Gold Engine
- **Target Assets**: Spot Gold (`mt5:XAU/USD`) across `1m`–`1h` bars.
- **Entry Logic**:
  - Supports 8 configurable setup styles (`ema_trend_following`, `breakout_retest`, `momentum_scalping`, `liquidity_sweep_reversal`, `support_resistance_reversal`, `vwap_mean_reversion`, `london_session_breakout`, `ny_session_breakout`) on 24/5 metals hours.

---

## 3. Execution Optimizations Introduced in `v0.7.7`

### Automatic Breakeven Stop Ratchet (`breakeven_trigger_pct` & `breakeven_offset_pct`)
Implemented uniformly across `BaseBotRunner` (Paper & Sandbox), `LiveBotRunner` (Live), and the historical `BacktestEngine`:

- Once an open long position's peak unrealized gain reaches **`breakeven_trigger_pct`** (default `0.45%` — roughly halfway to take-profit, configurable per `BotConfig` or `0` to disable), the runner automatically ratchets the dynamic stop floor up to:
  \[
  P_{\text{stop, ratcheted}} = \max\!\left(P_{\text{stop}}, \; P_{\text{entry}} \times \left(1 + \frac{\text{breakeven\_offset\_pct}}{100}\right)\right)
  \]
- Default `breakeven_offset_pct = 0.14%` locks in round-trip maker fee coverage so winning breakouts that stall before full take-profit cannot round-trip into full `-stop_loss_pct` stop-outs.

### Post-Only Maker Entry Default in AI Trading Studio (`deployments.py`)
- Studio deployments now default `entry_order_type` to **`maker`** (post-only limit at best bid/join) rather than crossing the spread as a taker, cutting entry fee + half-spread drag by `50%+` on Coinbase spot tiers.

---

## 4. 1-Year (`366`-Day) Multi-Multiplier & Leveraged-Margin Backtesting (`v0.10.0`)

- **366-Day Historical Horizon & On-Demand MT5 Auto-Backfill (`scalper.backtest.service`)**: `/api/backtests` and `/dashboard/bots` (`7D`, `30D`, `90D`, `1Y (365D)` presets) support up to `366` days per simulation, automatically hydrating missing `mt5:XAU/USD` `1m`/`5m` historical bars from `mt5-bridge` in paginated chunks before execution.
- **Exact `contract_multiplier` & Margin Accounting (`scalper.backtest.engine.run_backtest`)**: Applies `InstrumentRegistry` `contract_multiplier` (`100` troy oz/lot for `XAU/USD`, `1` for spot crypto/equities) and `initial_margin_rate` (`5%` for Gold) across locked cash margin, fees, slippage, mark-to-market unrealized equity, and closed round-trip dollar P&L (`starting_equity + net_pnl == ending_equity`).
