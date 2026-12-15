# Project: Integrate a Dedicated Options Trading Module into the Existing AI Scalping Bot

## 1. Role and Objective

Act as a principal quantitative trading systems architect, senior full-stack engineer, algorithmic trading specialist, and AI/ML engineer.

Your task is to conduct a comprehensive review of my existing AI scalping bot and implement a fully separated, production-ready Options Trading Module using tastytrade as the initial brokerage integration.

The existing application already supports algorithmic scalping and trading strategies. I want to expand its capabilities to support options day trading without compromising, modifying, or destabilizing the existing trading functionality.

This is not simply an API integration. I want a complete options trading environment with independent:

- Trading dashboard.
- Account configuration.
- Brokerage integration.
- Options market data.
- Options chain analysis.
- Contract selection.
- Trading strategies.
- Risk management.
- Order execution.
- Position management.
- Paper trading.
- Backtesting.
- AI/ML experimentation.
- Performance analytics.
- Trade journaling.

The application should eventually support multiple brokerage integrations, but tastytrade is the initial broker.

## 2. Critical Architectural Requirement: Strict Separation

Before writing code, inspect the entire application and understand its existing architecture.

The new Options Trading Module must be logically, functionally, and operationally separated from the existing scalping functionality.

Create two independent trading environments:

### A. Existing Scalping Environment

Preserve the existing system, including:

- Existing trading instruments.
- Existing strategies and indicators.
- Existing market data integrations.
- Existing AI/ML models.
- Existing execution logic.
- Existing risk management.
- Existing account configuration.
- Existing dashboards.
- Existing trading history.
- Existing deployment configuration.

Do not change existing behavior unless absolutely necessary for shared infrastructure. Any shared infrastructure changes must be backward-compatible.

### B. New Options Trading Environment

Create an independent Options Trading domain with its own:

- Options dashboard.
- Options configuration.
- Options strategies.
- Options market data.
- Options contract scanner.
- Options contract selector.
- Options-specific AI/ML models.
- Options risk management engine.
- Options order execution service.
- Options portfolio management.
- Options performance analytics.
- Options paper trading environment.
- Options backtesting environment.
- Options trade journal.
- tastytrade brokerage integration.

The two environments must not share mutable trading configurations, strategy states, open positions, risk limits, order execution states, or trading balances.

Shared services such as authentication, logging, infrastructure, and general-purpose market data utilities may be reused through clearly defined interfaces.

## 3. Application Navigation and User Interface

Create a dedicated top-level navigation item called:

OPTIONS TRADING

The main navigation should clearly distinguish:

1. Scalping Trading
2. Options Trading
3. AI/ML Research Lab
4. Market Intelligence
5. System Administration

The Options Trading section should have the following pages.

### 3.1 Options Overview Dashboard

Display:

- Connected brokerage.
- Account type.
- Account equity.
- Available cash.
- Available buying power.
- Options positions.
- Daily realized P&L.
- Unrealized P&L.
- Total commissions and fees.
- Daily risk utilization.
- Number of trades.
- Win rate.
- Profit factor.
- Maximum drawdown.
- Active trading mode.
- Market status.
- Data connection status.
- Brokerage connection status.

Clearly distinguish paper trading and live trading.

### 3.2 Options Account Configuration

Allow users to configure:

- Brokerage provider.
- Brokerage account.
- Cash or margin account classification.
- Paper or live environment.
- Starting capital.
- Maximum position allocation.
- Maximum daily loss.
- Maximum number of trades per day.
- Maximum open positions.
- Maximum contract quantity.
- Allowed option types.
- Allowed expiration ranges.
- Allowed underlying instruments.
- Trading hours.
- Commission and fee assumptions.

All settings must be persisted and independently managed from the scalping environment.

### 3.3 Options Market Scanner

Build a scanner for:

- IWM
- SPY
- QQQ

Allow additional symbols to be configured.

Display:

- Underlying price.
- Daily percentage change.
- VWAP.
- 9 EMA.
- 20 EMA.
- Relative volume.
- ATR.
- Market direction.
- Trend strength.
- Support and resistance.
- Breakout signals.
- Market regime.

Allow users to add and remove instruments from their watchlist.

### 3.4 Options Chain Explorer

Build an interactive options chain interface.

Display:

- Underlying price.
- Expiration dates.
- Strike prices.
- Calls and puts.
- Bid.
- Ask.
- Last price.
- Bid/ask spread.
- Volume.
- Open interest.
- Implied volatility.
- Delta.
- Gamma.
- Theta.
- Vega.
- Intrinsic value.
- Extrinsic value.
- Break-even price.
- Days to expiration.

Allow users to filter contracts by:

- Expiration.
- Strike distance.
- Delta.
- Premium.
- Implied volatility.
- Volume.
- Open interest.
- Spread.
- Contract affordability.

Implement automatic contract filtering based on the active options strategy and account risk configuration.

Do not assume that an option's last traded price is an executable price. Use current bid/ask quotes and quote freshness validation.

## 4. Brokerage Integration: tastytrade

Implement tastytrade as a dedicated brokerage adapter.

First inspect the official tastytrade API documentation and identify the currently supported authentication, market data, account, order, and position endpoints.

Official developer resources:

https://developer.tastytrade.com/

The integration should support:

- Authentication.
- Session management.
- Account retrieval.
- Account balances.
- Buying power.
- Options chains.
- Contract details.
- Streaming market data where available.
- Order placement.
- Order modification.
- Order cancellation.
- Order status.
- Position retrieval.
- Transaction history.
- Trade execution history.
- Fees and commissions.

Requirements:

1. Never hardcode API credentials.
2. Store credentials securely.
3. Implement token/session renewal.
4. Handle expired sessions.
5. Implement API rate-limit handling.
6. Implement retries with safe backoff.
7. Validate every order before submission.
8. Prevent duplicate order submissions.
9. Reconcile local orders with brokerage orders.
10. Reconcile local positions with actual brokerage positions.
11. Log every brokerage interaction.
12. Handle partial fills and rejected orders.

Implement a brokerage adapter interface so that additional brokers can be integrated later without changing the options strategy engine.

Potential future adapters include Interactive Brokers and Tradier, subject to their API capabilities and account eligibility.

## 5. Options Trading Strategy Engine

Implement an independent strategy framework.

Initially implement:

### Strategy A: VWAP Breakout and Retest

CALL conditions:

- Underlying price above VWAP.
- 9 EMA above 20 EMA.
- Confirmed resistance breakout.
- Successful resistance retest.
- Bullish candle confirmation.
- Volume confirmation.

PUT conditions:

- Underlying price below VWAP.
- 9 EMA below 20 EMA.
- Confirmed support breakdown.
- Failed support retest.
- Bearish candle confirmation.
- Volume confirmation.

### Strategy B: Opening Range Breakout

Identify the opening range, breakout direction, volume confirmation, and retest.

Allow users to configure the opening-range duration.

### Strategy C: Momentum Pullback

Identify strong directional momentum and wait for a controlled retracement before entering.

### Strategy D: Trend Continuation

Identify an established trend using VWAP, EMA alignment, relative volume, and momentum confirmation.

Every strategy must have independent:

- Parameters.
- Indicators.
- Entry rules.
- Exit rules.
- Timeframes.
- Risk settings.
- Backtesting configuration.
- Performance metrics.

Allow users to enable, disable, clone, edit, and create strategies through the UI.

Do not automatically deploy experimental strategies into live trading.

## 6. Options Contract Selection Engine

Build an independent contract selection engine.

Initial account configuration:

- Starting capital: $100.
- Broker: tastytrade.
- Preferred account: Cash account.
- Trading style: Day trading.
- Risk preference: Moderate.
- Initial instruments: IWM, SPY, QQQ.
- Initial position quantity: One contract maximum.
- Preferred expiration: 14–30 DTE.
- Preferred strikes: ATM or slightly ITM.
- Initial contract premium ceiling: $15.

These values must be editable.

The contract selector should evaluate:

- Premium affordability.
- Bid/ask spread.
- Liquidity.
- Open interest.
- Trading volume.
- Delta.
- Implied volatility.
- Theta decay.
- Days to expiration.
- Underlying trend.
- Strategy signal quality.
- Estimated transaction fees.
- Maximum potential loss.

Use a configurable scoring model to rank contracts.

Example scoring components:

- Liquidity: 20%.
- Bid/ask spread: 20%.
- Strategy alignment: 20%.
- Delta suitability: 15%.
- Affordability: 15%.
- Implied volatility suitability: 10%.

These weights must be configurable and empirically validated.

The system must reject contracts that exceed available buying power or violate account risk rules.

Do not select contracts exclusively based on low premiums.

## 7. Dedicated Options Risk Management Engine

This must be independent from the existing scalping risk engine.

Initial configuration:

Starting capital: $100.

Suggested initial controls:

- Maximum premium allocation: $15.
- Preferred premium allocation: $5–$10.
- Maximum contracts: 1.
- Maximum planned loss per trade: $3–$5 where feasible.
- Maximum daily realized loss: $7.
- Maximum trades per day: 1 during initial live testing.
- Maximum consecutive losses: 2.
- Overnight positions: Disabled.
- 0DTE trading: Disabled.

Implement:

### Pre-trade validation

Before submitting any order, validate:

1. Available cash.
2. Available buying power.
3. Contract premium.
4. Estimated fees.
5. Maximum possible loss.
6. Current daily P&L.
7. Daily loss limit.
8. Maximum open positions.
9. Duplicate orders.
10. Market data freshness.
11. Brokerage account status.
12. Contract eligibility.

### Exit management

Support:

- Percentage-based profit targets.
- Percentage-based stop thresholds.
- Underlying-price invalidation.
- Time-based exits.
- End-of-day liquidation.
- Manual emergency close.

Stops must not be presented as guaranteed execution prices.

Implement an emergency kill switch that immediately disables new automated orders.

Where appropriate, allow existing positions to be managed or closed even when new entries are disabled.

The risk engine must remain active regardless of whether an AI model or trading strategy is enabled.

## 8. Dedicated Options Order Management System

Implement an options-specific order management service.

Support:

- Buy to open.
- Sell to close.
- Limit orders.
- Order cancellation.
- Order modification.
- Partial fills.
- Rejected orders.
- Expired orders.
- Position reconciliation.

Initially prohibit:

- Naked short calls.
- Naked short puts.
- Multi-leg strategies.
- Uncovered options selling.
- Margin borrowing.
- Automatic exercise strategies.

Only long calls and long puts should be enabled initially.

Require explicit user confirmation before enabling live automated execution.

Implement idempotency, order-state tracking, reconciliation, and safe handling of network timeouts.

Never blindly retry an order submission when its execution status is unknown.

## 9. Paper Trading and Backtesting

Implement an independent options paper trading environment.

Paper trading must simulate:

- Options bid/ask prices.
- Bid/ask spread.
- Commissions.
- Clearing fees.
- Slippage.
- Partial fills where practical.
- Expiration.
- Contract multiplier.
- Position valuation.
- Realized and unrealized P&L.

Use historical options data where available.

Do not assume that underlying historical prices alone are sufficient to accurately backtest options strategies.

Where historical options chains are unavailable, clearly label results as approximations and do not present them as realistic options performance.

Allow users to:

- Select historical dates.
- Select instruments.
- Configure expiration filters.
- Configure strategies.
- Run backtests.
- Compare strategy versions.
- Export results.

Display:

- Win rate.
- Average return.
- Average win.
- Average loss.
- Profit factor.
- Maximum drawdown.
- Expectancy.
- Sharpe ratio where appropriate.
- Number of trades.
- Fees.
- Slippage.
- Equity curve.

Prevent look-ahead bias, survivorship bias, and unrealistic fill assumptions.

## 10. AI/ML and Generative AI Integration

Create an independent Options AI Research environment.

Allow users to:

- Create ML experiments.
- Select features.
- Train models.
- Validate models.
- Compare models.
- Register models.
- Deploy models to paper trading.
- Promote validated models to live trading with explicit approval.

Potential model applications:

- Market regime classification.
- Breakout probability estimation.
- Directional movement classification.
- Volatility forecasting.
- Options contract ranking.
- Entry quality scoring.
- Exit optimization.
- Trade anomaly detection.

Candidate algorithms:

- Logistic Regression.
- Random Forest.
- XGBoost.
- LightGBM.
- LSTM where justified.
- Temporal models where justified.

Use proper time-series validation and out-of-sample evaluation.

Do not treat model confidence as the probability of guaranteed profitability.

Generative AI should provide:

- Market summaries.
- Trade explanations.
- Strategy analysis.
- Performance reports.
- Risk warnings.
- Natural-language querying of trading history.

Generative AI must never bypass deterministic risk controls or independently authorize live orders.

## 11. Options Trading Dashboard

Create a dedicated professional trading interface.

Recommended pages:

1. Options Overview.
2. Market Scanner.
3. Options Chain.
4. Contract Analysis.
5. Trading Strategies.
6. Trade Execution.
7. Open Positions.
8. Order Management.
9. Risk Management.
10. Paper Trading.
11. Backtesting.
12. AI/ML Research.
13. Trade Journal.
14. Performance Analytics.
15. Brokerage Settings.

Provide a quick-trade panel showing:

- Selected underlying.
- Selected contract.
- Call or put.
- Strike.
- Expiration.
- Bid/ask.
- Premium.
- Quantity.
- Estimated debit.
- Estimated fees.
- Maximum possible loss.
- Profit target.
- Stop threshold.
- Risk validation status.

Require confirmation before order submission.

## 12. Data Model and Database Separation

Create a distinct options domain schema.

Suggested entities:

- options_brokerages
- options_brokerage_accounts
- options_account_snapshots
- options_instruments
- options_contracts
- options_market_quotes
- options_strategies
- options_strategy_versions
- options_strategy_parameters
- options_signals
- options_orders
- options_order_events
- options_positions
- options_trades
- options_risk_profiles
- options_risk_events
- options_paper_accounts
- options_backtest_runs
- options_backtest_results
- options_ml_experiments
- options_ml_models
- options_model_deployments
- options_trade_journals
- options_performance_snapshots

Use appropriate foreign keys, constraints, indexes, timestamps, and audit trails.

Do not reuse existing scalping tables for options positions or orders.

Where common infrastructure is reused, use separate domain-specific repositories and service interfaces.

## 13. Security and Operational Controls

Implement:

- Secure credential storage.
- Role-based access control.
- Audit logging.
- Encrypted sensitive information.
- Session security.
- API request validation.
- Rate limiting.
- WebSocket authentication.
- Order execution authorization.
- Live trading confirmation.
- Emergency kill switch.
- Broker reconciliation.
- Health checks.
- Monitoring and alerting.

Never expose brokerage credentials or access tokens in frontend code or logs.

## 14. Technology and Architecture Compatibility

First inspect the existing application and preserve its current technology choices.

Do not introduce a new framework or database unnecessarily.

Use the existing:

- Frontend architecture.
- Backend architecture.
- Database.
- Authentication.
- Deployment infrastructure.
- Containerization.
- CI/CD pipelines.
- Logging and monitoring.

Implement modular services with clearly defined interfaces.

The options module must be independently configurable, testable, and deployable without requiring changes to the scalping module.

## 15. Required Implementation Process

Do not begin by immediately writing code.

Follow these phases.

### Phase 1: Full Application Audit

Inspect:

- Project structure.
- Existing architecture.
- Database schema.
- API routes.
- Authentication.
- Existing trading engines.
- Existing brokerage integrations.
- Existing market data providers.
- Existing AI/ML infrastructure.
- Frontend navigation.
- Deployment configuration.

Produce an architecture assessment.

Identify integration points, technical debt, potential conflicts, and risks.

### Phase 2: Architecture and Implementation Plan

Produce:

- Target architecture.
- Domain boundaries.
- Database migration plan.
- API design.
- UI navigation plan.
- Brokerage integration plan.
- Risk engine design.
- Testing strategy.
- Deployment plan.

Identify any external data subscriptions or brokerage permissions required.

### Phase 3: Implementation

Implement the options module incrementally.

Prioritize:

1. Domain separation.
2. Database schema.
3. tastytrade adapter.
4. Options market data.
5. Options chain explorer.
6. Contract selector.
7. Risk engine.
8. Paper trading.
9. Strategy engine.
10. Dashboard.
11. Backtesting.
12. AI/ML research environment.
13. Live order execution.

### Phase 4: Testing

Implement unit, integration, and end-to-end tests.

Specifically test:

- Scalping functionality remains unchanged.
- Options configuration is independent.
- Options balances are isolated.
- Options risk limits cannot be bypassed.
- Invalid contracts are rejected.
- Stale market data prevents new orders.
- Duplicate orders are prevented.
- Partial fills are reconciled.
- Brokerage disconnects are handled.
- Emergency kill switch works.
- Paper trading cannot accidentally submit live orders.
- Live trading requires explicit authorization.

### Phase 5: Deployment

Provide:

- Database migrations.
- Environment variable documentation.
- Container configuration.
- Deployment instructions.
- Health checks.
- Monitoring.
- Rollback procedure.
- Operational documentation.

## 16. Definition of Done

The implementation is complete only when:

1. The existing scalping module works as before.
2. Options trading has its own dedicated UI.
3. Options configurations are independent.
4. tastytrade authentication works.
5. Options account balances can be retrieved.
6. Options chains can be retrieved.
7. Contracts can be analyzed and ranked.
8. The options risk engine validates every order.
9. Paper trading works independently.
10. Options orders can be tracked and reconciled.
11. Options positions and P&L are correctly calculated.
12. Strategy backtesting works with appropriately qualified data.
13. AI/ML experiments are independently managed.
14. Live execution requires explicit authorization.
15. Automated regression tests pass.
16. Complete technical documentation is provided.

## 17. Final Instructions

Be critical and engineering-focused.

Do not assume existing functionality works simply because it exists.

Do not introduce mock implementations into production paths.

Do not claim brokerage integration is complete until it has been tested against the actual supported API and account permissions.

Do not silently replace existing application components.

Do not compromise the existing scalping environment.

Prioritize safety, modularity, correctness, observability, and maintainability.

At the end, provide:

- Summary of completed implementation.
- Architecture diagram.
- Files created and modified.
- Database migrations.
- API endpoints.
- UI pages.
- Brokerage capabilities implemented.
- Tests executed and results.
- Outstanding limitations.
- Deployment instructions.
- Recommended next steps.

**Primary objective: Build a fully independent, professional-grade Options Trading environment inside the existing scalping bot, with tastytrade as its first brokerage integration, while preserving the original scalping system completely.**
