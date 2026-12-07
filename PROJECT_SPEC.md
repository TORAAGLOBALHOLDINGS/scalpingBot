# Master Implementation Prompt: AI BTC Scalping Bot SaaS

## 1. Project Overview

Act as a senior software architect, quantitative developer, AI/ML engineer, cybersecurity engineer, and full-stack SaaS developer.

Build a production-oriented AI-powered Bitcoin scalping platform inspired by the functionality of AIScalpingBot (https://aiscalpingbot.com/).

The application will allow users to connect their cryptocurrency exchange accounts, monitor BTC markets, configure automated scalping strategies, execute trades, and track performance through a modern web dashboard.

The initial version must support BTC/USDT spot trading through a single exchange, with an architecture that can support additional exchanges, trading pairs, and strategies in the future.

The platform must prioritize security, reliable execution, risk management, transparency, and realistic trading performance.

Do not promise or imply guaranteed profits.

## 2. Core Product Requirements

Implement the following features:

### User Authentication
- User registration and login.
- Secure session management.
- Email verification.
- Password reset.
- Role-based access control.
- Optional MFA.
- User profile and account settings.

### Exchange Account Integration
- Allow users to connect a supported cryptocurrency exchange account using API credentials.
- Start with Binance Spot Testnet or another exchange's official sandbox, depending on availability.
- Use CCXT where appropriate for exchange connectivity.
- Support API credential validation.
- Display available balances and trading account status.
- Require API keys with trading permissions only.
- Explicitly instruct users to disable withdrawal permissions.
- Encrypt API credentials at rest.
- Never expose API secrets to the frontend.
- Provide a disconnect and credential-revocation workflow.

Do not implement a custodial wallet or accept customer deposits in the MVP.

### BTC Market Data
Implement real-time market data ingestion using exchange WebSocket APIs.

Collect:
- BTC/USDT ticker price.
- OHLCV candles.
- Recent trades.
- Bid and ask prices.
- Order book depth.
- Trading volume.
- Spread.
- Market volatility.

Support configurable candle intervals, including 1-minute and 5-minute intervals.

Implement:
- Automatic WebSocket reconnection.
- Heartbeat monitoring.
- Data validation.
- Missing-data detection.
- Historical market data storage.
- Rate-limit handling.

### AI Scalping Strategy Engine

Implement a modular trading strategy engine.

The first strategy should be a BTC/USDT spot scalping strategy using technical indicators and an optional machine-learning probability filter.

Initial indicators:
- EMA 9.
- EMA 21.
- RSI 14.
- ATR 14.
- VWAP.
- Short-term momentum.
- Volume changes.
- Bid-ask spread.
- Order-book imbalance.

The strategy must identify:
- Potential long entry opportunities.
- Exit opportunities.
- Stop-loss conditions.
- Take-profit conditions.
- No-trade conditions.

The strategy must not assume that every market movement is tradable.

### AI/ML Model

Implement an ML model that estimates the probability of a trade reaching its take-profit target before reaching its stop-loss within a defined time horizon.

Use Python and scikit-learn or XGBoost for the initial implementation.

The model should:
- Use engineered market features.
- Train on historical market data.
- Avoid future data leakage.
- Support chronological train, validation, and test splits.
- Include model evaluation metrics.
- Support probability calibration.
- Store model version information.
- Support model retraining.
- Log predictions and outcomes.

The AI model must act as a decision-support filter rather than having unrestricted control over order execution.

Do not use an LLM to predict individual BTC price movements directly.

### Risk Management Engine

Implement a dedicated risk management module.

Configurable controls:
- Maximum capital allocation per trade.
- Maximum open positions.
- Maximum daily loss.
- Maximum drawdown.
- Maximum spread.
- Maximum slippage.
- Maximum position size.
- Minimum AI confidence.
- Cooldown after consecutive losses.
- Maximum number of trades per day.

Before every order, validate:
1. Account balance.
2. Available trading capital.
3. Current exposure.
4. Position size.
5. Trading fees.
6. Expected slippage.
7. Strategy signal.
8. AI confidence.
9. Daily loss limit.
10. Exchange trading rules.

Reject any trade that violates a risk rule.

Implement an emergency kill switch that stops new orders immediately.

Do not automatically increase position size after losses.

### Order Execution Engine

Implement a reliable exchange execution service.

Support:
- Market orders where appropriate.
- Limit orders.
- Order cancellation.
- Order status tracking.
- Partial fill handling.
- Order rejection handling.
- Duplicate order prevention.
- Exchange precision and minimum order requirements.
- Idempotent order submission.
- Order reconciliation.

Every order must have a unique internal identifier.

The system must distinguish between:
- Strategy signal.
- Order submitted.
- Order accepted.
- Order partially filled.
- Order fully filled.
- Order canceled.
- Order rejected.

Never assume an order was filled simply because the API request succeeded.

The system must recover safely after a process restart.

## 3. Paper Trading and Backtesting

Implement paper trading before live trading.

Paper trading must:
- Use real-time market data.
- Simulate order execution.
- Account for fees.
- Account for spread.
- Simulate configurable slippage.
- Track hypothetical balances.
- Track open positions.
- Record every simulated trade.

Implement a historical backtesting engine.

Backtesting must include:
- Historical OHLCV data.
- Trading fees.
- Slippage.
- Spread assumptions.
- Position sizing.
- Stop-loss and take-profit execution.
- Chronological testing.
- Maximum drawdown.
- Win rate.
- Profit factor.
- Sharpe ratio where appropriate.
- Net profit after costs.

Prevent look-ahead bias and survivorship bias.

Clearly label simulated performance as hypothetical.

## 4. Dashboard and User Interface

Build a modern, responsive trading dashboard using Next.js and React.

Use a clean dark trading interface inspired by professional cryptocurrency platforms.

Dashboard pages:

### Overview
- Total account balance.
- Available BTC and USDT.
- Bot status.
- Daily P&L.
- Total P&L.
- Win rate.
- Number of trades.
- Current drawdown.

### Live Trading
- BTC/USDT live chart.
- Current price.
- Bid and ask.
- Spread.
- Volume.
- Active trading signal.
- AI probability score.
- Current position.
- Open orders.

### Bot Configuration
Allow users to configure:
- Trading pair.
- Strategy.
- Trading mode.
- Capital allocation.
- Take-profit percentage.
- Stop-loss percentage.
- AI confidence threshold.
- Daily loss limit.
- Maximum trades per day.

### Trade History
Display:
- Trade ID.
- Entry price.
- Exit price.
- Position size.
- Entry time.
- Exit time.
- Fees.
- Gross P&L.
- Net P&L.
- Strategy.
- Trade outcome.

### AI Insights
Display:
- Current market regime.
- Model confidence.
- Market volatility.
- Recent prediction accuracy.
- Strategy performance.
- Risk warnings.

### Settings
- Exchange connection.
- API credential management.
- Security settings.
- Notification settings.
- Account preferences.

## 5. Technical Architecture

Use the following stack unless the existing repository requires a justified alternative.

### Frontend
- Next.js.
- TypeScript.
- React.
- Tailwind CSS.
- shadcn/ui.
- TradingView Lightweight Charts.

### Backend API
- Python.
- FastAPI.
- Pydantic.
- SQLAlchemy or SQLModel.

### Trading Engine
- Python asyncio.
- CCXT.
- Exchange WebSocket clients.
- Modular strategy architecture.

### Database
- PostgreSQL.
- TimescaleDB where useful for market data.
- Alembic migrations.

### Messaging and Caching
- Redis.
- Redis Streams or another reliable event-processing mechanism.

### AI/ML
- Pandas.
- NumPy.
- scikit-learn.
- XGBoost.
- MLflow or an equivalent model registry if needed.

### Infrastructure
- Docker.
- Docker Compose.
- Caddy or Nginx.
- GitHub Actions.
- Prometheus.
- Grafana.
- Structured application logging.

Design the system as modular services.

Suggested services:
- frontend.
- backend-api.
- market-data-service.
- strategy-service.
- ai-model-service.
- execution-service.
- risk-service.
- scheduler.
- PostgreSQL.
- Redis.

Avoid unnecessary microservices in the first version. Keep the architecture modular but practical to operate.

## 6. Database Design

Create database models and migrations for:

- Users.
- User sessions.
- Exchange accounts.
- Encrypted API credentials.
- Trading bots.
- Bot configurations.
- Strategies.
- Strategy signals.
- AI predictions.
- Orders.
- Order fills.
- Positions.
- Trades.
- Trade performance.
- Risk events.
- Audit logs.
- Market data.
- Model versions.
- Backtest results.
- Paper trading sessions.

Use appropriate indexes, foreign keys, constraints, timestamps, and decimal precision for financial values.

Do not use floating-point arithmetic for financial accounting.

Use Decimal or database NUMERIC types for prices, balances, fees, and P&L.

## 7. Security Requirements

Implement:
- Secure password hashing.
- HTTPS.
- Secure cookies.
- CSRF protection where applicable.
- Rate limiting.
- Input validation.
- SQL injection prevention.
- Secret management.
- API credential encryption.
- Audit logging.
- Least-privilege permissions.
- Dependency vulnerability scanning.
- Secure Docker configurations.

Never:
- Commit API credentials.
- Store exchange secrets in frontend local storage.
- Expose private keys to the browser.
- Allow unrestricted withdrawals.
- Allow an AI model to bypass risk controls.
- Allow arbitrary user-supplied code to execute inside the trading engine.

## 8. API Design

Create REST API endpoints for:

Authentication:
- POST /api/auth/register
- POST /api/auth/login
- POST /api/auth/logout
- POST /api/auth/refresh

Exchange:
- POST /api/exchanges/connect
- GET /api/exchanges
- GET /api/exchanges/{id}/balances
- DELETE /api/exchanges/{id}

Bots:
- POST /api/bots
- GET /api/bots
- GET /api/bots/{id}
- PATCH /api/bots/{id}
- POST /api/bots/{id}/start
- POST /api/bots/{id}/stop

Trading:
- GET /api/trades
- GET /api/orders
- GET /api/positions
- GET /api/performance

AI:
- GET /api/ai/predictions
- GET /api/ai/model-status
- POST /api/ai/retrain

Backtesting:
- POST /api/backtests
- GET /api/backtests
- GET /api/backtests/{id}

Risk:
- GET /api/risk/status
- PATCH /api/risk/config
- POST /api/risk/kill-switch

Use WebSockets or Server-Sent Events for live dashboard updates.

## 9. Testing Requirements

Implement automated tests.

### Unit Tests
- Indicator calculations.
- Strategy signals.
- Position sizing.
- Risk checks.
- Fee calculations.
- P&L calculations.
- AI feature engineering.

### Integration Tests
- Exchange API connectivity.
- Order lifecycle.
- Database persistence.
- Credential encryption.
- WebSocket reconnection.
- Risk engine integration.

### Simulation Tests
- Paper trading.
- Historical backtesting.
- Partial fills.
- Exchange downtime.
- API timeout.
- Duplicate order prevention.
- Process restart recovery.

### Security Tests
- Authentication.
- Authorization.
- API credential exposure.
- Rate limiting.
- Input validation.

Use pytest for backend testing and appropriate frontend testing tools.

## 10. Deployment

Provide:
- Dockerfiles.
- Docker Compose configuration.
- Environment variable templates.
- Database migrations.
- Production deployment documentation.
- Backup and recovery procedures.
- Monitoring configuration.
- Health checks.
- Logging configuration.
- CI/CD pipeline.

The application must support deployment to a Linux VPS or cloud environment.

Provide separate configurations for:
- Local development.
- Testnet.
- Paper trading.
- Production.

Never enable live trading by default.

Live trading must require explicit user confirmation and successful preflight checks.

## 11. Implementation Workflow

Do not attempt to implement the entire system in a single unstructured code generation step.

Follow this workflow:

Phase 1: Repository inspection and architecture.
Phase 2: Project scaffolding and database.
Phase 3: Authentication and exchange integration.
Phase 4: Market data engine.
Phase 5: Strategy and risk engine.
Phase 6: Paper trading and backtesting.
Phase 7: AI model.
Phase 8: Order execution.
Phase 9: Dashboard.
Phase 10: Security hardening and deployment.

At the beginning:
1. Inspect the repository.
2. Identify existing code and dependencies.
3. Create an implementation plan.
4. Define the directory structure.
5. Identify risks and unresolved design decisions.
6. Start implementing the first phase.

After each phase:
- Run tests.
- Fix errors.
- Update documentation.
- Summarize files created or changed.
- Identify incomplete functionality.
- Proceed to the next phase.

Do not generate placeholder implementations for critical trading functionality.

If a feature cannot be implemented safely, document the limitation and leave it disabled rather than pretending it works.

## 12. Acceptance Criteria

The MVP is considered complete when:

1. A user can register and securely log in.
2. A user can connect an exchange test account.
3. The system receives live BTC/USDT market data.
4. The strategy engine generates trading signals.
5. The AI model produces validated probability estimates.
6. Risk controls approve or reject every trade.
7. Paper trading executes and records simulated trades.
8. Backtesting produces realistic net performance metrics.
9. The dashboard displays live market and trading information.
10. The execution engine handles order lifecycle events correctly.
11. The emergency stop prevents new orders.
12. The system can restart without losing trading state.
13. Automated tests pass.
14. Docker deployment works.
15. Live trading remains disabled until explicitly enabled.

Begin by inspecting the repository and producing the architecture and implementation plan. Then implement the project incrementally, starting with the backend foundation and paper-trading infrastructure.








Start with Phase 1 only. Inspect the existing repository, identify the current stack, and create a detailed implementation plan with the proposed directory structure, database schema, service boundaries, and development milestones.

Do not generate the entire application at once. Implement each phase completely, run the relevant tests, and resolve errors before proceeding.

Prioritize a working paper-trading system with realistic fees, slippage, risk controls, and trade reconciliation before implementing live trading.

Do not use mock data in production features unless the feature is explicitly marked as a demo. Clearly identify any incomplete functionality.





### Exchange-First Trading Architecture

The application must use a cryptocurrency exchange API as its primary trading and execution interface.

Do not implement direct wallet signing or custodial BTC deposits in the MVP.

Initial requirements:
- Support one U.S.-accessible exchange.
- Evaluate Coinbase Advanced Trade and Kraken.
- Use the exchange's official API documentation.
- Support BTC/USD or BTC/USDT spot trading, depending on account and exchange availability.
- Use exchange REST APIs for account operations and order management.
- Use WebSockets for real-time market data and private order/fill updates.
- Use CCXT where appropriate, but implement exchange-specific adapters for unsupported or critical functionality.

User account model:
- Users retain control of their exchange accounts.
- Users connect restricted API credentials.
- API credentials are encrypted server-side.
- API secrets must never be sent to the frontend.
- Withdrawal and transfer permissions must remain disabled.
- Support API key revocation and account disconnection.

Trading architecture:
- Market data service.
- Strategy engine.
- AI prediction service.
- Risk management service.
- Exchange execution adapter.
- Order reconciliation service.
- Trade ledger.
- Performance dashboard.

The execution service must treat the exchange as the source of truth for balances, orders, and fills.

Implement paper trading first, then exchange sandbox trading, and finally optional live trading after explicit user approval.

Do not implement customer fund custody, wallet seed phrase collection, or automatic withdrawals in the MVP.

Design the exchange integration as a modular adapter so additional exchanges can be added without rewriting the strategy engine.

