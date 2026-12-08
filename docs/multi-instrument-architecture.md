# Multi-Instrument Trading Architecture & Incremental Expansion Roadmap

> **Scope & Safety Invariant**: Production live trading remains triple-gated and restricted to independently validated instruments (`BTC/USD` by default via `SCALPER_LIVE_APPROVED_SYMBOLS=["BTC/USD"]`, with `SCALPER_LIVE_TRADING_ENABLED=false` by default). Phase 1 unlocks multi-instrument **Paper Trading**, **Historical Backtesting**, and **Coinbase Sandbox Order-Preview** across `BTC/USD`, `BTC/USDT`, `ETH/USD`, and `SOL/USD`, while establishing the complete multi-asset contracts for equities, commodities, forex, futures, and options.

---

## 1. Architecture Overview

```mermaid
flowchart TD
    UI["Multi-Instrument Dashboard (Next.js)"] --> API["FastAPI Routers (/api/instruments, /api/bots, /api/market, /api/performance)"]
    API --> IR["Centralized InstrumentRegistry"]
    API --> SR["StrategyRegistry (InstrumentType Compatibility)"]
    IR <--> PC["Exchange / Broker ProductCatalog (Authoritative Venue Rules)"]
    SUP["BotSupervisor + Redis Symbol Leases"] --> RUN["BaseBotRunner (Paper / Sandbox / Live)"]
    RUN --> STRAT["Strategy Engine (Schedule & Instrument Params)"]
    RUN --> RISK["Asset-Class RiskEngine + Dispatched PositionSizers"]
    RISK --> OM["OrderManager + ExecutionAdapter"]
    OM --> VENUE["Venue Adapters (Coinbase Crypto -> Securities / FX / Futures Brokers)"]
```

---

## 2. Centralized Instrument Registry (`scalper.instruments`)

Every tradable instrument is represented by an immutable `Instrument` specification in `InstrumentRegistry`:

| Field | Type | Responsibility |
|---|---|---|
| `instrument_id` | `str` | Globally unique venue-qualified ID (`"{exchange}:{symbol}"`, e.g. `coinbase:ETH/USD`) |
| `symbol` / `exchange_symbol` | `str` | Internal normalized symbol (`ETH/USD`) and venue ticker (`ETH-USD`) |
| `asset_class` | `AssetClass` | `crypto`, `equity`, `forex`, `commodity` |
| `instrument_type` | `InstrumentType` | `crypto_spot`, `equity_spot`, `forex_spot`, `commodity_spot`, `crypto_perpetual`, `crypto_future`, `traditional_future`, `option` |
| `exchange` | `str` | Registered exchange or broker ID (`coinbase`, future `alpaca`, `ibkr`, `oanda`) |
| `base_currency` / `quote_currency` | `str` | Settlement asset pair (`BTC`/`USD`, `ETH`/`USD`, `SOL`/`USD`) |
| `contract_multiplier` | `Decimal` | `1` for spot; contract unit size (e.g. `5`, `50`, `100`) for futures/options |
| `min_order_size` / `max_order_size` | `Decimal` | Venue quantity bounds |
| `min_notional` / `max_notional` | `Decimal` | Venue quote-currency notional bounds |
| `quantity_precision` / `price_precision` | `int` | Decimal digits derived from `lot_size` and `tick_size` |
| `tick_size` / `lot_size` | `Decimal` | Minimum price increment and quantity step (`tick_value = tick_size * contract_multiplier`) |
| `trading_hours` | `TradingHoursSpec` | 24/7 UTC (crypto), regular session + open/close auction buffers (US equities), 24/5 (FX/gold) |
| `margin_requirement` | `MarginSpec \| None` | `initial_margin_rate`, `maintenance_margin_rate`, `max_leverage` (`None` for cash spot) |
| `supported_order_types` | `frozenset[OrderType]` | Capability intersection (`market`, `limit`) |
| `trading_status` | `InstrumentTradingStatus` | `online`, `limit_only`, `post_only`, `cancel_only`, `halted`, `offline`, `paper_only` |
| `live_trading_approved` | `bool` | Per-instrument independent validation gate preventing unvalidated live promotion |

### Exchange-Authoritative Hydration & Zero-Code Extensibility
- At engine startup and preflight time, `InstrumentRegistry.hydrate_from_catalog(exchange, catalog)` refreshes `tick_size`, `lot_size`, `min_order_size`, `min_notional`, `supported_order_types`, and `trading_status` directly from the venue's public catalog (`CoinbaseProductCatalog`).
- Operators can register additional instruments declaratively via `SCALPER_EXTRA_INSTRUMENTS` (JSON array) and `SCALPER_MD_SYMBOLS` without modifying core engine code.

---

## 3. Standardized Exchange & Broker Adapter Capabilities (`scalper.exchanges`)

Different asset classes and brokers expose fundamentally different execution and market-data semantics. Each `ExchangeSpec` declares an explicit `AdapterCapabilities` descriptor:

- **`venue_category`**: `crypto_exchange`, `securities_broker`, `forex_broker`, `futures_broker`
- **Supported asset classes & instrument types**
- **Supported order types & time-in-force flags** (`GTC`, `IOC`, `FOK`)
- **Feature flags**: `supports_order_preview`, `supports_ws_market_data`, `supports_ws_order_updates`, `supports_orderbook_l2`, `supports_short_selling`, `supports_margin`

Core services (`OrderManager`, `ExchangeReconciler`, `RiskEngine`) inspect `AdapterCapabilities` and `Instrument.supported_order_types` rather than assuming every venue behaves like a 24/7 crypto CLOB.

---

## 4. Strategy Compatibility & Trading Schedules (`scalper.strategies`)

Every `StrategySpec` declares:
1. `supported_asset_classes: frozenset[AssetClass]`
2. `supported_instrument_types: frozenset[InstrumentType]`
3. `default_params_by_symbol: Mapping[str, dict[str, Any]]` (instrument-calibrated volatility/spread defaults without embedding exchange lot/tick rules in strategy code)

Compatibility is enforced at three layers:
- **Bot Creation & Patching (`POST /api/bots`)**: Rejects incompatible `(strategy_code, instrument)` pairs with `422 strategy_instrument_incompatible`.
- **Historical Backtesting (`POST /api/backtests`)**: Rejects incompatible strategy/instrument backtests with `422 strategy_instrument_incompatible`.
- **Preflight & Live Runtime (`run_preflight`, `BaseBotRunner`)**: Verifies strategy compatibility and trading session hours (`NoTradeReason.MARKET_CLOSED`).

---

## 5. Asset-Class-Specific Risk Controls & Position Sizing (`scalper.risk`)

Position sizing and pre-trade risk checks are dispatched by `InstrumentType` via `scalper.risk.asset_profiles` so spot, equities, FX, futures, and options never share a one-size-fits-all formula:

| Asset Class / Type | Position Sizing Formula | Dedicated Pre-Trade Risk Checks |
|---|---|---|
| **Crypto Spot** (`crypto_spot`) | Fractional fixed-equity allocation bounded by `max_position_quote` and fee-adjusted available cash, floored to `lot_size` | 24/7 freshness, spread bps, L2 book slippage walk, volatility/edge filter, daily loss & max drawdown halts |
| **U.S. Equities** (`equity_spot`) | Integer share/lot sizing (`floor(budget / price / lot_size) * lot_size`) | Regular market session check (`09:30–16:00 ET`), opening/closing auction buffer exclusion, regulatory halt check (`HALTED`), overnight exposure gate, concentration cap |
| **Forex / Spot Commodities** (`forex_spot`, `commodity_spot`) | Pip-risk & margin-bounded unit sizing (`notional / max_leverage <= available_margin`) | 24/5 session window, max leverage & initial margin check, spread gate, rollover/swap cutoff check |
| **Futures** (`crypto_future`, `traditional_future`) | Contract-multiplier integer sizing: `min(margin_contracts, risk_budget / (stop_ticks * tick_value))` where `tick_value = tick_size * contract_multiplier` | Initial & maintenance margin coverage, contract multiplier notional cap, expiration & rollover cutoff window (`days_to_expiry > rollover_cutoff_days`) |
| **Options** (`option`) | Premium-risk contract sizing: `floor(max_premium_risk / (premium * contract_multiplier))` | Expiration / minimum DTE check, strike sanity, long-premium loss cap, assignment/exercise cutoff window, optional delta/theta bounds |

---

## 6. Phased Rollout & Live Validation Gate

| Phase | Scope | Live Gate Policy |
|---|---|---|
| **Phase 1 (Implemented)** | `BTC/USD`, `BTC/USDT`, `ETH/USD`, `SOL/USD` crypto spot + Paper Trading, Backtesting, Sandbox Preview, Multi-Instrument Dashboard | `BTC/USD` eligible when triple-gated; `ETH/USD`, `SOL/USD`, `BTC/USDT` default to `live_trading_approved=False` (Paper/Sandbox/Backtest active) |
| **Phase 2** | Additional approved crypto spot pairs (`XRP/USD`, `LTC/USD`, `DOGE/USD`) via `SCALPER_EXTRA_INSTRUMENTS` + multi-asset portfolio heat | Per-symbol independent backtest + sandbox preview sign-off before adding to `SCALPER_LIVE_APPROVED_SYMBOLS` |
| **Phase 3** | U.S. equities via `SECURITIES_BROKER` adapter (`EquitySpotRiskPolicy`, whole-share sizing, NYSE/NASDAQ session schedule) | Paper/sandbox burn-in across market open/close auctions and halt simulations |
| **Phase 4** | Spot Gold (`XAU/USD`) and major FX pairs (`EUR/USD`, `GBP/USD`, `USD/JPY`) via `FOREX_BROKER` adapter | Leverage, margin, and rollover swap reconciliation sign-off |
| **Phase 5** | Crypto & CME futures + exchange-traded options via `FUTURES_BROKER` adapter (`FuturesRiskPolicy`, `OptionsRiskPolicy`) | Multiplier, margin call, rollover, and assignment/exercise simulation sign-off |
