# Phase 4 — Market Data Engine (Coinbase Advanced Trade)

Status: **complete** (see "Not verified" below). Date: 2026-12-07.

## Architecture

```mermaid
flowchart LR
    WS["Coinbase public WS<br/>heartbeats · level2 · market_trades · ticker"] --> STREAM["CoinbaseMarketStream<br/>sequence check · staleness · backoff"]
    STREAM --> SVC["MarketDataService"]
    SVC --> BOOK["OrderBook (full depth)"]
    SVC --> CB["CandleBuilder 1m → 5m"]
    SVC --> HEALTH["FeedHealth"]
    SVC --> WRITER["BatchWriter → PostgreSQL"]
    SVC --> PUB["RedisPublisher → Streams/keys"]
    SVC -- "incomplete minutes" --> BF["Backfiller (REST candles)"]
    REST["Coinbase public REST candles"] --> BF --> WRITER
```

## Facts verified against live Coinbase traffic (recorded fixture: `tests/fixtures/coinbase_ws_btcusd.json`)
- `sequence_num` is **per connection, contiguous across all channels**, starting at 0. Any gap triggers a reconnect, which brings fresh snapshots.
- `level2` (channel `l2_data`): one full-depth snapshot (about 37,000 levels for BTC-USD), then absolute-quantity updates. Sides are `bid` / `offer`.
- `market_trades`: a 100-trade snapshot on subscribe, then batches, newest first. `side` is the **maker** side.
- `heartbeats` arrive every second. The WS `candles` channel is 5-minute only, so 1-minute candles are built locally from trades.

## Data-quality model
| Mechanism | Behaviour |
|---|---|
| Reconnect | Exponential backoff with full jitter (0.5 s → 30 s), reset after 60 s of stable connection |
| Gap detection | `sequence_num` jump → reconnect. No message for 5 s → `stale` → reconnect |
| Validation | Envelope, product, price/size > 0, finite decimals, sides, timestamps. 5 invalid messages → reconnect |
| Book integrity | Update before snapshot, negative quantity, or crossed for more than 3 consecutive updates → `request_resync`; deltas are ignored until a fresh snapshot arrives |
| Candle completeness | A 1 m candle is `ws` (complete) only if the feed was healthy for the whole minute. Otherwise it's `ws_partial` and queued for repair. Healthy minutes without trades become `ws_ffill` |
| Exchange clock | Minutes are finalized by the **exchange-time watermark** + 2 s grace, never the local clock |
| Late or duplicate trades | Deduplicated by `trade_id`. Trades arriving after finalization → REST repair |
| REST repair | Incomplete minutes are repaired about 75 s after the minute closes. Gaps are recorded in `data_gaps` with `repaired_at` or `repair_error` |
| Verification | Every 5 min the last 30 min of WS candles are compared with REST. OHLC differences or volume off by more than 0.5 % → overwritten with REST |
| Precedence | REST > complete local > partial. A partial candle can never overwrite a complete one, and nothing overwrites REST except REST |
| Empty minutes in REST | Coinbase omits them. Interior holes are forward-filled (`rest_ffill`); trailing ones are left alone (may not be published yet) |
| DB outage | Writer keeps buffering. Candles are never dropped; trades and book rows are bounded (oldest dropped, counted) and later repaired from REST |
| Redis outage | Publishing fails gracefully (counted, logs throttled); ingestion and persistence continue |

## Outputs
- **PostgreSQL:** `candles` (1m, 5m), `market_trades`, `orderbook_snapshots` (1 s sampling, top-20 levels, spread, depth, imbalance), `data_gaps`.
- **Redis Streams:** `md.trades.BTC-USD`, `md.ticker.*`, `md.book.*` (250 ms throttle), `md.candle.1m.*`, `md.candle.5m.*`, `md.health`. Keys: `md:latest:*`, `md:health:BTC-USD` (TTL 15 s).
- **Metrics** (engine `:9101/metrics`): WS messages, reconnects by reason, invalid payloads, lag, feed live, candles finalized by source, backfilled/repaired candles, DB rows written/dropped, write and publish errors.
- **API:** `GET /api/market/status` (health + latest ticker/book from Redis) and `GET /api/market/candles?interval=1m|5m|15m|1h&limit&before`.
- **Volatility:** rolling 60-minute realized volatility (annualized, from complete 1 m log returns), included in health and candle messages.

## Runtime and operations
- `python -m scalper.engine`: on startup it repairs/backfills the last `SCALPER_MD_STARTUP_BACKFILL_HOURS` (default 24), then streams. On SIGTERM it stops gracefully and does a final DB flush. On an unrecoverable task crash it exits non-zero so the container restarts it.
- Docker Compose: new `engine` service with a metrics-port healthcheck and hardened container.
- CLI: `python -m scalper.cli backfill --days 30`, `find-gaps --hours 24`, `repair-gaps --hours 48`.
- Migration `0005`: string trade ids (Coinbase); `quote_volume`/`trade_count`/`taker_buy_volume` are nullable because REST candles don't report them.
- API decimals are now serialized as **fixed-point strings** (`DecimalStr`), never `1E-8`, with trailing zeros dropped.

## Tests
See "Test results" below. Unit tests use recorded Coinbase traffic and an in-memory WebSocket for reconnection scenarios: sequence gap, stale feed, connect failure, server error, invalid payloads, resync.

## Test results

```
ruff ............... All checks passed
mypy --strict ...... no issues found in 74 source files
pytest ............. 299 passed, 5 skipped (unit + PostgreSQL integration)
  new unit (≈70): parser on recorded live traffic, timestamps, invalid payloads; order book
     (metrics, removal, crossed tolerance, replay of recorded feed); candle builder
     (OHLCV/taker volume, out-of-order trades, dedupe, grace period, ffill, partial on
     disconnect, outage minutes, first minute partial, late trades, watermark monotonic,
     trade-id gap diagnostic); 5 m aggregation; WS stream (subscriptions, healthy signal,
     sequence gap → new connection, stale, connect failure, invalid flood, server error,
     resync, backoff bounds); service (replay, candles/5 m/volatility, book resync,
     disconnect reset, repair scheduling, periodic scan); REST candles (chunking, filtering,
     no auth, sanity checks), forward-fill rules, mismatch rules
  new integration: candle precedence, idempotent trades, missing/partial detection,
     backfill + ffill + 5 m rebuild, open-bucket guard, gap record/repair/failure,
     verification overwrite, batch writer bounded buffer + retention on DB failure,
     market API (auth, engine down, Redis data, unknown symbol, candles)
contract (network) .. 4 passed against LIVE Coinbase: feed reached `live` with
     >1000 levels per side and a sane spread, ≥100 trades, heartbeats; REST 1 m candles
pip-audit .......... No known vulnerabilities found
```

### End-to-end runs (real engine, live Coinbase, local PostgreSQL, Redis deliberately absent)
- **Run 1 (150 s):** startup backfill wrote 181 REST candles, the feed went live in about 1 s, and the engine persisted 4,574 trades and 142 book snapshots (average spread 0.02 bps). There were 0 DB errors and 0 book resyncs; Redis failures were absorbed; shutdown was clean (exit 0).
  - **Finding 1 (fixed):** the minutes between the end of the startup backfill and the moment the stream went live were never queued for repair. → Added a periodic DB scan + repair (every 2 min, 2 h lookback).
  - **Finding 2 (fixed):** for a minute where our trade set was **provably complete** (2,082 trades, contiguous trade ids, volume identical to REST to 8 dp, same close/high), Coinbase's REST candle had a different **open and low**. REST OHLC is not a pure function of the public trade tape. → Verification now treats only **close or volume** differences as missing data. Open/high/low divergence is a diagnostic metric (`scalper_md_rest_ohlc_divergence_total`). Trade-id contiguity is tracked as a diagnostic too.
- **Run 2 (230 s), after the fixes:** the startup hole was detected and repaired. **Zero discontinuities** in the 1 m series (SQL continuity check over 123 consecutive minutes). Partial first minute repaired; all 5 gap records closed successfully; `httpx` request-line logging silenced.

## Not verified / limitations
- **No Redis or TimescaleDB locally.** Redis publishing was tested with an in-memory double and failure-path behaviour only. The Timescale hypertable path runs only in CI's TimescaleDB image.
- **Docker image and engine container haven't been built or run** (Docker isn't installed).
- **Backtest/live OHLC methodology gap:** historical candles come from Coinbase REST, live candles from the trade tape, and their open/low/high can differ slightly (see Finding 2). Phases 6/7 must either use REST-repaired candles consistently for features or build history from trades. To be decided in Phase 6.
- **REST omits empty minutes.** Interior holes are forward-filled as flat candles, which is an assumption (no trades) rather than exchange-confirmed data. They're labeled `rest_ffill`.
- **Single symbol** (BTC-USD) tested. Multi-symbol is supported structurally (one stream per symbol) but untested.
- **Long-duration soak** (hours/days, real disconnects in production) has not been run.
- **`orderbook_snapshots` growth:** 1 row/s ≈ 86k rows/day with top-20 JSON. Retention is 90 days via Timescale; without Timescale there's no automatic retention yet (Phase 10 will add a job).

## Next: Phase 5 — Strategy & risk engine
Indicators (EMA 9/21, RSI 14, ATR 14, VWAP, momentum, volume change, spread, order-book imbalance; vectorised + incremental with cross-checks), `ema_scalper` with explicit no-trade rules, position sizing with Coinbase product rules and fee tier, and the risk engine with all pre-trade checks plus the kill switch.
