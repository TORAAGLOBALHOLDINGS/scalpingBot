# Spot Gold (`XAU/USD`) Trading & MetaTrader 5 Bridge

Scalper supports multi-timeframe **Spot Gold (`XAU/USD`)** day trading, session scalping, Smart Money Concepts (`BOS`, `CHoCH`, liquidity sweeps, supply/demand zones), and non-custodial execution via an **SSRF-hardened MetaTrader 5 (`mt5`) HTTPS Bridge**.

---

## 1. Instrument & Market Schedule (`mt5:XAU/USD`)

| Attribute | Value |
| --- | --- |
| **Instrument ID** | `mt5:XAU/USD` |
| **Canonical Symbol / MT5 Symbol** | `XAU/USD` / `XAUUSD` (auto-resolves `XAUUSDm`, `XAUUSD.m`, `XAUUSD.raw`, `XAUUSD.pro`, `XAUUSD#`, `GOLD`) |
| **Asset Class / Type** | `commodity` / `commodity_spot` |
| **Contract Multiplier** | `100` troy ounces per standard lot (`0.01` lot = `1` troy oz) |
| **Tick Size / Minimum Lot Step** | `0.001` USD (`tick_value = $0.10`) / `0.01` lot |
| **Initial / Maintenance Margin** | `5.0%` (`20x` conservative risk cap; `$500` accounts size `0.01` lot cleanly) / `2.5%` |
| **Minimum Notional** | `$10.00` USD |
| **Compatible Strategies** | `smc_pro_v3`, `gold_velocity_scalper`, `gold_intraday` |
| **Schedule** | 24/5 OTC (`TradingHoursSpec.forex_24_5()` — Sunday 17:00 ET through Friday 17:00 ET) |
| **Live Gate Default** | `live_trading_approved = False` (`SCALPER_LIVE_TRADING_ENABLED=false`) |

### Liquidity Session Classifier (`classify_gold_session`)

- `asian`: `00:00 – 08:00 UTC`
- `london`: `08:00 – 13:00 UTC`
- `london_ny_overlap`: `13:00 – 16:30 UTC`
- `new_york`: `16:30 – 21:00 UTC`
- `rollover_off_hours`: `21:00 – 24:00 UTC`
- `weekend_closed`: Weekend OTC close (automatically classified as `no_trade_condition`)

---

## 2. Multi-Timeframe Indicators & Smart Money Concepts

All indicators and structural price levels are computed deterministically in Python (`scalper.indicators.batch` and `scalper.indicators.market_structure`) across `1m`, `3m`, `5m`, `15m`, `30m`, `1h`, `4h`, and `1d` bars:

- **Programmatic Indicators**: `EMA (9, 21, 50)`, `SMA (20, 50)`, `RSI (14)`, `ATR (14)` & `ATR %`, rolling `VWAP`, `Bollinger Bands (20, 2.0)` (`bandwidth %` & `%B`), `MACD (12, 26, 9)`, Wilder `ADX / +DI / -DI (14)`, `Stochastic (%K 14, %D 3)`, 5-bar `Momentum`, `Volume Ratio (20)`, and `Realized Volatility (20)`.
- **Causal Market Structure (`analyze_market_structure`)**:
  - Confirmed 2-wing causal swing highs & swing lows (zero look-ahead).
  - Nearest support/resistance pivots and ATR-buffered demand/supply zones.
  - Break of Structure (`bullish_bos` / `bearish_bos`), Change of Character (`bullish_choch` / `bearish_choch`), Liquidity Sweeps (`bullish_low_sweep` / `bearish_high_sweep`), and Breakout-Retest detection.
  - **10-State Market Regime**: `bullish_trend`, `bearish_trend`, `sideways_market`, `high_volatility`, `low_volatility`, `breakout`, `pullback`, `consolidation`, `uncertain_market`, `no_trade_condition`.

---

## 3. Built-In Spot Gold Automated Strategies (`v0.8.0` – `v0.10.0`)

Scalper ships **three complementary, deterministic, zero-lookahead Python strategies** for `mt5:XAU/USD`, all deployable in **1 click** onto your connected MT5 Demo/Sandbox account or local Paper wallet from `/dashboard/gold` (`GoldTradingPanel`) and `/dashboard/bots`:

### A. `smc_pro_v3` — SMC Pro v3.3 Institutional Confluence Framework (`v0.10.0`, `scalper.strategies.smc_pro_gold`)

Full institutional Smart Money Concepts framework operating over a causal rolling `history_bars` window (default `300` bars):

- **5-Slot Causal Multi-Timeframe Matrix**: Evaluates `5m`, `15m`, `1h`, `4h`, and `1d` structural trend alignment (`min_htf_bull_count`, default `3 of 5`) using zero-allocation causal bucket rollups.
- **Confirmed Swing Pivots, `IDM` & `BOS` / `CHoCH`**: Confirms `L`-bar swing highs/lows (`last_ph`, `prev_ph`, `last_pl`, `prev_pl`), tracks internal Inducement (`IDM`) sweeps, classifies `BOS` / `CHoCH` body-displacement strength (`strong`, `medium`, `weak`), and tracks Cumulative Delta Volume, `RVOL`, and Absorption Divergence.
- **Order Blocks, Breakers, FVGs & Dealing Range**: Tracks unmitigated Order Blocks with `50%` Consequent Encroachment (`CE`), transitions invalidated OBs into Breaker Blocks (`bull_breaker` / `bear_breaker`), detects ATR-filtered Fair Value Gaps (`FVG`), scores Buy/Sell-Side Liquidity Pool sweeps, and locates price inside Discount, Premium, or Optimal Trade Entry (`OTE`) zones.
- **5-State Adaptive Market Regime, Sessions & ICT Silver Bullet**: Classifies `Trending`, `Ranging`, `Volatile`, `Expansion`, or `Compression` via ATR ratio and Wilder `ADX/DMI`, enforces `America/New_York` London/NY sessions, and applies ICT Silver Bullet boosts during `03:00–04:00`, `10:00–11:00`, and `14:00–15:00` ET.
- **Adaptive Confidence, Composite Grading & Liquidity Walls**: Combines regime-weighted confluence (`0–100`), a 12-factor probability score (`0–100`), volatility-adjusted confidence hurdle, and composite grade (`A+`, `A`, `B`, `C`, `Avoid`), while clustering high-volume pivot **Liquidity Walls** (`wall_vol_mult`, `wall_merge_atr`) to veto entries directly below overhead resistance walls.
- **Risk & Exit Engine**: Dynamic `atr_mult_sl * ATR` stop-loss, configurable single-target (`use_ptp = False` default for `0.01`-lot MT5 accounts) or 3-tier `TP1`/`TP2`/`TP3` blended target, post-`TP1` Breakeven + Fee Lock (`use_be`), and ATR Trailing Stop (`use_trail`).

### B. `gold_velocity_scalper` — High-Frequency Velocity & Squeeze Impulse Scalper (`v0.10.0`, `scalper.strategies.gold_velocity_scalper`)

Engineered for faster `1m` and `5m` Spot Gold scalping with tight dollar-bounded ATR risk and rapid runner protection:

- **Three Selectable or Hybrid Micro-Scalp Triggers (`scalp_mode`)**:
  1. **`squeeze_breakout`**: Detects `20`-bar Bollinger Band (`2.0σ`) compression inside/near the `1.5 ATR` Keltner Channel followed by a high-volume bullish ignition bar breaking the prior bar high above `EMA_fast`, `EMA_slow`, and `VWAP`.
  2. **`vwap_pullback`**: Captures intraday liquidity wicks into the `EMA_fast` / `VWAP` support pocket during an aligned uptrend (`EMA_fast > EMA_slow > EMA_trend`, rising `EMA_slow` slope, non-overbought `RSI <= 76`) that reject upward and close bullishly back above both `EMA_fast` and `VWAP`.
  3. **`range_box_breakout`**: Measures the prior `18`-bar consolidation box (`width <= max_box_atr_mult * ATR`) and triggers on a clean bullish displacement breakout above box resistance.
  4. **`hybrid` (Default)**: Fires when any of the three triggers confirms inside viable spread, volatility, and round-trip fee-edge bounds.
- **Killzone & Session Filtering (`session_filter`)**: Supports `london_ny` (`02:00–16:00 ET`), `killzones_only` (`London Open 02:00–05:00 ET`, `NY/COMEX Open 08:00–11:30 ET`, `NY PM 13:30–15:30 ET`), or `any_open` (`24/5` metals hours).
- **Small-Account Calibrated Stops & Active Profit Protection**: Clamps `sl_atr_mult * ATR` within `[min_sl_usd, max_sl_usd]` per troy ounce (`$1.80–$10.50` risk on `0.01` lot = `1 oz`), pairs with a `>= rr_ratio` take-profit target, locks a **Breakeven + Fee Shield** once peak post-entry excursion reaches `breakeven_trigger_r`, activates a **Velocity Chandelier ATR Trail** at `trail_activate_r`, and exits early on bearish EMA/RSI momentum snaps.

### C. `gold_intraday` — Multi-Session 8-Setup Intraday Strategy (`v1`, `scalper.strategies.gold_intraday`)

Seeded in Alembic migration `0020`, `gold_intraday` supports 8 configurable setup styles (`GoldIntradayParams.setup_style`) with round-trip fee + spread + slippage edge verification:

1. `ema_trend_following`
2. `breakout_retest`
3. `momentum_scalping`
4. `liquidity_sweep_reversal`
5. `support_resistance_reversal`
6. `vwap_mean_reversion`
7. `london_session_breakout`
8. `ny_session_breakout`

---

## 4. Connected MT5 Account Execution, Small-Account Margin Sizing & 1-Year Backtesting (`v0.10.0`)

- **Direct Connected-MT5 Demo/Sandbox Execution (`TradingMode.SANDBOX`)**:
  - When a Gold bot (`exchange = "mt5"`) is deployed in `sandbox` mode and linked to an `ExchangeEnvironment.SANDBOX` MT5 account (e.g., an Exness or MetaQuotes Demo terminal linked via `/dashboard/settings`), `BotSupervisor` routes execution through `LiveBotRunner(..., mode=TradingMode.SANDBOX, broker_sandbox_execution=True)`.
  - Orders submit directly to the connected MT5 terminal (`POST /v1/orders` -> `mt5.order_send`), reconcile confirmed fills immediately into PostgreSQL, and forward stop/cancel/flatten actions directly to MT5—while `ExchangeEnvironment.PRODUCTION` / `TradingMode.LIVE` remains strictly blocked whenever `SCALPER_LIVE_TRADING_ENABLED=false`.
  - `infra/mt5-bridge/wine_mt5_worker.py` automatically negotiates broker-supported `symbol_info.filling_mode` flags (`ORDER_FILLING_IOC`, `ORDER_FILLING_FOK`, `ORDER_FILLING_RETURN`) and attaches open long position tickets (`request["position"]`) on `retail_hedging` accounts so exit `SELL` deals close existing positions rather than opening hedged shorts.
- **`$500` Small-Account Leveraged Margin Sizing (`100 oz/lot`)**:
  - `0.01` lot of `XAU/USD` (`1` troy oz) carries `~$3,600` notional (`~$180` initial margin at `5%` / `20x`). Both `size_forex_spot_instrument` (`scalper.risk.asset_profiles`) and `RiskEngine` Check #4 (`position_size`) evaluate initial margin required (`notional * initial_margin_rate`) against `equity * capital_per_trade_pct / 100`, allowing `$500` MT5 accounts to trade `0.01` lot cleanly while `max_position_quote` caps total gross notional.
- **Auxiliary Live MT5 Engine Feed & 1-Year (`366`-Day) Auto-Backfill Backtesting**:
  - `scalper-engine` runs an auxiliary `mt5:XAU/USD` `MarketDataService`, `Backfiller`, and `BotSupervisor` alongside primary crypto feeds whenever managed MT5 Bridge credentials are configured, while `MarketContextBuilder` hydrates missing multi-timeframe Gold bars and ticks on demand.
  - `/api/backtests` and `/dashboard/bots` support up to **`366` days (`1Y (365D)` preset)** of chronological net-after-cost MT5 Gold backtesting (`backfill_mt5_candles_range` automatically paginates missing historical `1m`/`5m` bars over 16 MiB multi-chunk TCP IPC, and `run_backtest` applies exact `100 oz/lot` `contract_multiplier` and `margin_locked` accounting).

---

## 5. MetaTrader 5 (`mt5`) HTTPS Bridge Architecture

Because MetaQuotes' Python `MetaTrader5` C-extension only runs on Windows (`win_amd64`) talking over local IPC to `terminal64.exe`, Scalper's Linux container stack connects to an isolated MT5 Bridge service over authenticated HTTPS + WebSocket (`scalper.exchanges.mt5`):

- **Encrypted Credentials**: `api_key` (`https://your-bridge-host|<mt5_account_login>`) and `api_secret` (Bearer token) are envelope-encrypted at rest via `KeyRing` (AES-256-GCM).
- **SSRF Protection**: Blocks embedded `user:pass@host` URLs, non-HTTP(S) schemes, cloud metadata endpoints (`169.254.169.254`, `metadata.google.internal`), link-local/unspecified IPs, and private RFC-1918 addresses in production.
- **Write-Ahead OMS Safety**: `POST /v1/orders` is never retried automatically on timeout; uncertain submissions transition to `OrderState.UNKNOWN` and reconcile deterministically by `client_order_id`. Submission returns `OrderState.ACCEPTED` with `fills=()` until fills are confirmed by `get_order`.

---

## 6. Managed `mt5-bridge` Desktop UI (noVNC) + Container Bridge (`--profile mt5`)

Scalper ships a self-contained `mt5-bridge` service (`infra/mt5-bridge/Dockerfile` + `scalper.exchanges.mt5.bridge_server`) so operators can sign into **any MT5 brokerage server** directly through the MetaTrader 5 desktop GUI in their browser and link that session to Spot Gold (`XAU/USD`) bots and the **Gold Day Trading AI Agent** in one click.

### Internal Split-Process Design

1. **Browser MT5 Desktop (`Xvfb` + `openbox` + `x11vnc` + `noVNC` on `127.0.0.1:6080`)**:
   - Runs `terminal64.exe` under 64-bit Wine inside a persistent `/data/wine` volume (preserving broker server certificates and login state across restarts).
   - Protected by mandatory `MT5_VNC_PASSWORD` (`>= 8` characters) and bound strictly to `127.0.0.1` so the VNC desktop is never exposed unauthenticated on public interfaces.
2. **Wine IPC Worker (`infra/mt5-bridge/wine_mt5_worker.py` on container-local `127.0.0.1:18861`)**:
   - Thin Windows Python 3.11 worker importing MetaQuotes' official `MetaTrader5` C-extension, handling broker symbol suffix resolution (`XAUUSD`, `XAUUSD.m`, `XAUUSDm`, `XAUUSD.raw`, `XAUUSD.pro`, `GOLD`), OHLCV candle extraction (`M1`–`D1`), live ticks, and order routing.
3. **Native Linux TLS Bridge (`scalper.exchanges.mt5.bridge_server` on `:8443`)**:
   - Runs FastAPI + Uvicorn on native Linux Python 3.12 with auto-provisioned ECDSA P-256 TLS (`/tls/mt5-bridge-ca.pem`, mounted read-only into `api` and `engine` via `SCALPER_MT5_BRIDGE_CA_CERT`).
   - Enforces constant-time Bearer token auth, `X-MT5-Account` cross-account verification, and persistent SQLite `client_order_id <-> ticket` idempotency (`/data/bridge/bridge_orders.db`).

### Starting & Linking the Container

1. Generate strong secrets in `.env` and `env/local.env` (or `env/production.env`):
   ```bash
   # In .env (for docker compose)
   MT5_BRIDGE_TOKEN=<32+ char random token>
   MT5_VNC_PASSWORD=<strong VNC password>

   # In env/local.env (so api & engine authenticate to mt5-bridge)
   SCALPER_MT5_BRIDGE_URL=https://mt5-bridge:8443
   SCALPER_MT5_BRIDGE_CA_CERT=/tls/mt5-bridge-ca.pem
   SCALPER_MT5_BRIDGE_TOKEN=<same 32+ char random token>
   ```
2. Start the `mt5` Compose profile:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.dev.yml --profile mt5 up -d --build mt5-bridge api engine
   ```
3. Open **`/dashboard/settings`** -> click **MT5 Terminal UI & Gold Bridge** -> click **Open MT5 Terminal UI (noVNC)**.
4. Inside MetaTrader 5, click *File -> Login to Trade Account*, sign into your broker server, ensure `XAUUSD` is visible in Market Watch, and toggle **Algo Trading** green on the top toolbar.
5. Return to `/dashboard/settings`, click **Refresh Terminal Status**, verify your detected account login/server/balance, and click **Link Active MT5 Session** (`POST /api/exchanges/mt5-bridge/link`).

### Operational Notes

- **Native Multi-Arch Runtime (`linux/arm64` Hangover `10.18` + `linux/amd64` WineHQ `10.0`)**: On `x86_64` Linux VPS hosts, `mt5-bridge` runs pinned WineHQ Stable `10.0.0.0` natively. On Apple Silicon (`arm64`) Macs and ARM64 cloud hosts (4 KB kernel pages), `mt5-bridge` runs `Xvfb`, `x11vnc`, `websockify`, and FastAPI natively on `arm64` while executing `terminal64.exe` via **Hangover Wine `10.18`** (`libarm64ecfex.dll` + `wowbox64.dll` PE-level `x86_64 -> arm64` translation)—avoiding `qemu-x86_64-static` CPU saturation and MetaQuotes' anti-debugger popup.
- **VNC Password Length Note (`RFB 3.8`)**: Standard VNC authentication uses the first 8 characters of `MT5_VNC_PASSWORD`.
- **Auto-Redirecting `noVNC` Desktop (`http://127.0.0.1:6080`)**: Opening either `http://127.0.0.1:6080` or the **Open MT5 Terminal UI (noVNC)** button in `/dashboard/settings` automatically redirects into `/vnc.html?autoconnect=true&resize=scale`.
- **Single Account per Terminal Instance**: One `terminal64.exe` instance holds one active MT5 broker login at a time. Multi-account deployments should run one isolated `mt5-bridge` container per MT5 account.
