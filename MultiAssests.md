### Multi-Instrument Trading Architecture and Expansion

Design the application to support multiple financial instruments and asset classes.

The initial production MVP will focus on BTC/USD or BTC/USDT spot trading.

The architecture must allow future expansion into:

- Ethereum spot.
- Solana spot.
- XRP, Litecoin, Dogecoin, and other approved crypto spot markets.
- Gold and other supported commodities.
- U.S. equities.
- Forex currency pairs.
- Cryptocurrency futures.
- Traditional futures and options.

Do not implement every asset class in the initial release.

#### Instrument Registry

Create a centralized instrument registry.

Each instrument must include:

- Instrument ID.
- Symbol.
- Asset class.
- Instrument type.
- Exchange or broker.
- Base currency.
- Quote currency.
- Contract multiplier where applicable.
- Minimum order size.
- Quantity precision.
- Price precision.
- Tick size.
- Lot size.
- Trading hours.
- Margin requirements where applicable.
- Supported order types.
- Trading status.

Instrument metadata must be sourced from the exchange or broker whenever possible.

Do not hardcode exchange trading rules into the strategy engine.

#### Exchange and Broker Adapter Architecture

Create a standardized adapter interface for market data, account information, order execution, and order reconciliation.

Implement the initial crypto exchange adapter.

Design the architecture so additional adapters can be added for:

- Crypto exchanges.
- Securities brokers.
- Forex brokers.
- Futures brokers.

Each adapter must implement the capabilities actually supported by its provider.

Do not assume every broker supports the same order types, market data, or trading operations.

#### Strategy Compatibility

Strategies must declare the instrument types they support.

For example:

- BTC scalping strategy: crypto spot.
- ETH momentum strategy: crypto spot.
- Equity momentum strategy: U.S. stocks.
- Forex session strategy: forex.
- Futures trend strategy: futures.

Do not allow a strategy to run against an incompatible instrument.

The strategy engine must support instrument-specific configuration, market conditions, risk parameters, and trading schedules.

#### Instrument-Specific Risk Management

Implement risk controls appropriate to each asset class.

Crypto spot:
- Capital allocation.
- Spread.
- Slippage.
- Volatility.
- Daily loss limit.

Stocks:
- Market sessions.
- Opening and closing periods.
- Trading halts.
- Position limits.
- Overnight exposure.

Forex:
- Leverage.
- Margin.
- Spread.
- Swap costs.
- Trading sessions.

Futures:
- Contract multiplier.
- Tick value.
- Margin requirements.
- Expiration.
- Contract rollover.

Options:
- Expiration.
- Strike price.
- Greeks where required.
- Premium.
- Assignment and exercise risk.

The risk engine must not use the same position-sizing formula for every asset class.

#### Multi-Instrument Dashboard

Allow users to:

- Browse supported instruments.
- Filter by asset class.
- View instrument details.
- Select an instrument when creating a bot.
- View instrument-specific market data.
- Configure compatible strategies.
- View positions and performance by instrument.
- Compare performance across instruments.

The dashboard must clearly identify the instrument, exchange, account, and trading mode for every bot.

#### Expansion Strategy

Implement multi-instrument support incrementally.

Phase 1:
- BTC spot.
- ETH spot.
- SOL spot.
- Paper trading.

Phase 2:
- Additional crypto spot pairs.
- Multi-instrument portfolio monitoring.

Phase 3:
- U.S. equities through a supported securities broker.

Phase 4:
- Gold and forex through an appropriate broker.

Phase 5:
- Futures and options after implementing contract-aware risk management.

Do not enable live trading for a new instrument until its market data, strategy, execution, risk controls, and backtesting have been independently validated.

The system must support adding a new instrument through configuration and adapter registration without requiring major changes to the core trading engine.