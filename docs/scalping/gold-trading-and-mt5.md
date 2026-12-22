# Spot Gold (`XAU/USD`) Trading & MetaTrader 5 Bridge

Scalper supports multi-timeframe **Spot Gold (`XAU/USD`)** day trading, session scalping, Smart Money Concepts (`BOS`, `CHoCH`, liquidity sweeps, supply/demand zones), and non-custodial execution via an **SSRF-hardened MetaTrader 5 (`mt5`) HTTPS Bridge**.

---

## 1. Instrument & Market Schedule (`mt5:XAU/USD`)

| Attribute | Value |
| --- | --- |
| **Instrument ID** | `mt5:XAU/USD` |
| **Canonical Symbol / MT5 Symbol** | `XAU/USD` / `XAUUSD` |
| **Asset Class / Type** | `commodity` / `commodity_spot` |
| **Tick Size / Minimum Lot Step** | `0.01` USD / `0.01` lot |
| **Minimum Notional** | `$10.00` USD |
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

## 3. Built-In `gold_intraday` Strategy (`v1`)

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

## 4. MetaTrader 5 (`mt5`) HTTPS Bridge Architecture

Because MetaQuotes' Python `MetaTrader5` C-extension only runs on Windows (`win_amd64`) talking over local IPC to `terminal64.exe`, Scalper's Linux container stack connects to an isolated Windows MT5 Bridge service over authenticated HTTPS + WebSocket (`scalper.exchanges.mt5`):

- **Encrypted Credentials**: `api_key` (`https://your-bridge-host|<mt5_account_login>`) and `api_secret` (Bearer token) are envelope-encrypted at rest via `KeyRing` (AES-256-GCM).
- **SSRF Protection**: Blocks embedded `user:pass@host` URLs, non-HTTP(S) schemes, cloud metadata endpoints (`169.254.169.254`, `metadata.google.internal`), link-local/unspecified IPs, and private RFC-1918 addresses in production.
- **Write-Ahead OMS Safety**: `POST /v1/orders` is never retried automatically on timeout; uncertain submissions transition to `OrderState.UNKNOWN` and reconcile deterministically by `client_order_id`. Submission returns `OrderState.ACCEPTED` with `fills=()` until fills are confirmed by `get_order`.
