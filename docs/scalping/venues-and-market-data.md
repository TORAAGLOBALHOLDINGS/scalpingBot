# Venues & Market Data (Coinbase, Alpaca & MetaTrader 5)

Domain 1 (**Multi-Asset Scalping & Spot Trading**) connects non-custodially to **Coinbase Advanced Trade** for 24/7 cryptocurrency spot pairs, **Alpaca Markets** for U.S. Regular Trading Hours (`09:30–16:00 ET`) equities, and **MetaTrader 5 (`mt5-bridge`)** for `24/5` Spot Gold (`XAU/USD`).

---

## 1. Coinbase Advanced Trade Adapter (`scalper.exchanges.coinbase`)

### Authentication & Non-Custodial Key Enforcement
- Authenticates via **Coinbase Developer Platform (CDP) ES256 short-lived JWTs** (`kid` + ECDSA P-256 private key, `exp = 120s`, bound per-request to `"METHOD host/path"`).
- On onboarding (`POST /api/exchanges/connect`), manual re-validation (`POST /api/exchanges/{id}/validate`), and live preflight (`POST /api/bots/{id}/preflight`), Scalper calls `GET /api/v3/brokerage/key_permissions`:
  - **Mandatory:** `can_view == true` and `can_trade == true` (for Sandbox/Live).
  - **Hard Security Rejection:** Any key returning **`can_transfer == true`** is rejected immediately (`422 transfer_permission_prohibited`), prevented from saving or running, and logged to `audit_logs`.

### Streaming Market Data & Private Order Channel
`scalper-engine` maintains two persistent resilient WebSocket connections with exponential backoff + jitter:

1. **Public Market-Data Stream (`wss://advanced-trade-ws.coinbase.com`)**:
   - Subscribes to `heartbeats`, `ticker`, `market_trades`, `candles`, and `level2` across `SCALPER_MD_SYMBOLS` (default `BTC/USD`, `ETH/USD`, `SOL/USD`).
   - Maintains an in-memory sorted Level-2 order book (`sortedcontainers.SortedDict`), publishing best bid/ask, spread (bps), and multi-level depth imbalance into Redis (`md:book:{symbol}`, `md:ticker:{symbol}`) and archiving closed bars to `candles`.
2. **Authenticated Private `user` Stream**:
   - Receives real-time order state transitions and partial/complete fill events for active `LIVE` accounts, updating PostgreSQL idempotently alongside the 30-second REST `ExchangeReconciler`.

### Fee-Tier Discovery & Order Preview (`sandbox` Mode)
- Calls `GET /api/v3/brokerage/transaction_summary` to detect your actual maker and taker bps tier so strategies and backtests evaluate realistic cost gates.
- In **`sandbox` mode**, every candidate entry runs against Coinbase's real `POST /api/v3/brokerage/orders/preview` endpoint—verifying tick/lot precision, minimum notional, balance sufficiency, and fee tier against your live portfolio while simulating fills locally (`PaperExchange`) with zero real orders placed.

---

## 2. Alpaca Markets U.S. Equities Adapter (`scalper.exchanges.alpaca`)

- **Environments**: Supports Paper (`https://paper-api.alpaca.markets`) and Live (`https://api.alpaca.markets`) together with Alpaca Market Data (`IEX` / `SIP` REST & bars).
- **Supported Instruments**: Liquid U.S. ETFs and large-cap equities registered in `InstrumentRegistry` (`SPY`, `QQQ`, `AAPL`, `NVDA`, `MSFT`, and declarative additions via `SCALPER_EXTRA_INSTRUMENTS`).
- **Equities-Specific Safety Rules**:
  - Whole-share / venue lot quantization via `EquitySpotRiskPolicy`.
  - Regular Trading Hours session check (`09:30–16:00 ET`), opening/closing auction buffer awareness, asset `tradable` & `status == active` verification, and regulatory halt blocks.

---

## 3. MetaTrader 5 (`mt5`) Spot Gold Feed & Multi-Chunk IPC Bridge (`v0.9.0` – `v0.10.0`)

- **Auxiliary `mt5:XAU/USD` Runtime in `scalper-engine`**: Whenever managed MT5 Bridge credentials (`SCALPER_MT5_BRIDGE_URL` + `SCALPER_MT5_BRIDGE_TOKEN`) are configured, `scalper-engine` automatically starts an auxiliary `Mt5MarketData` feed, multi-timeframe `Backfiller`, and `BotSupervisor` for `XAU/USD` (`100` troy oz/lot, `0.001` tick size) alongside primary crypto streams.
- **On-Demand Hydration & 16 MiB Multi-Chunk TCP IPC**: `MarketContextBuilder` hydrates missing `1m`–`1d` Gold candles and live bid/ask ticks directly from `mt5-bridge`, while `TcpWineIpcBackend` reassembles multi-chunk TCP responses up to `16 MiB` and `backfill_mt5_candles_range` paginates up to **1 year (`366` days)** of historical `1m`/`5m` Gold bars for backtesting.
- See **[Spot Gold (`XAU/USD`) Trading & MetaTrader 5 Bridge](gold-trading-and-mt5.md)** for full `mt5-bridge` (`noVNC` + SAN-TLS) setup and strategy details.

---

## 4. Historical Backfilling & Automated Gap Repair

Accurate multi-bar indicators (`EMA`, `RSI`, `ATR`, `VWAP`, `ema_trend`) and walk-forward ML datasets require contiguous candle series:

1. **Startup & CLI Backfiller (`scalper.marketdata.backfill`)**:
   - Paginates venue historical candle REST endpoints idempotently (`ON CONFLICT DO NOTHING` / upsert on `(exchange, symbol, interval, open_time)`).
2. **Continuous Gap Detector & Repair Worker (`scalper-worker`)**:
   - Scans `candles` for missing `1m` timestamps, records open intervals in `data_gaps`, fetches missing slices via REST, and marks gaps `repaired` (`scalper_worker_gaps_repaired_total`).
3. **Redis Resilience (`scalper.core.redis`, hardened in `v0.7.7`)**:
   - Shared async Redis clients configure explicit `socket_timeout = 5.0s`, `socket_connect_timeout = 5.0s`, `retry_on_timeout = True`, and `health_check_interval = 30s` so transient network stalls never hang market-data loops or worker heartbeats.
