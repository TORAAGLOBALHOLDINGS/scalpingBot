# Risk Disclosure & Simulation Limitations

> **Important Notice**: Scalper is non-custodial algorithmic trading software. It does **not** provide personalized financial, investment, tax, or legal advice. Automated cryptocurrency trading carries substantial risk of capital loss.

---

## 1. Spot Cryptocurrency Trading Risk

1. **Substantial Risk of Loss**: Bitcoin (`BTC/USD`) and other digital assets exhibit extreme volatility, sudden liquidity gaps, flash crashes, and 24/7 market regime shifts. You should never allocate capital that you cannot afford to lose in full.
2. **Fee & Slippage Erosion**: Short-horizon scalping strategies execute frequently. Exchange maker/taker fees, bid-ask spread, and adverse market-order slippage compound rapidly and can produce net losses even when gross win rates appear positive.
3. **Stop-Loss Execution Is Not Guaranteed**: Stop-loss exits submit spot orders once triggered by market data. During sharp downward gaps, exchange matching delays, or WebSocket outages, realized exit fills can occur significantly worse than the configured stop price.

---

## 2. Hypothetical & Simulated Performance Disclaimer

Results produced in **Paper Trading**, **Coinbase Sandbox Order-Preview**, and **Historical Backtesting** are **HYPOTHETICAL**:

- **Paper & Backtest Fills**: Simulated fills rely on local order-book snapshots, historical OHLCV bars, and parameterized spread/slippage assumptions. They cannot model queue priority, hidden liquidity, latency jitter, or market impact.
- **Sandbox Order-Preview**: Coinbase Advanced Trade's `/orders/preview` endpoint validates payload permissions, precision, and fee tiers against your API key without resting or matching real orders on the live exchange book.
- **No Guarantee of Future Results**: Past performance—whether hypothetical or live—does not predict or guarantee future trading returns.

---

## 3. AI / Machine Learning Signal Filter Limitations

1. **Decision-Support Filter Only**: The ML component estimates a calibrated triple-barrier probability from historical technical and microstructure features to filter candidate strategy entries. It does **not** bypass deterministic risk limits and cannot foresee exogenous news, regulatory shocks, or order-book spoofing.
2. **Concept Drift**: Market microstructure evolves continuously. Models trained on historical windows can degrade out-of-sample despite purged walk-forward validation and fee-adjusted labeling.

---

## 4. Non-Custodial API Key Security Model

1. **No Custody of Funds or Private Keys**: Scalper never requests wallet seed phrases, on-chain private keys, or withdrawal permissions. Users retain sole custody of their exchange accounts.
2. **Least-Privilege API Keys Required**: Connect only exchange API keys scoped strictly to **View** and **Trade** on a dedicated trading portfolio. Keys with **Transfer / Withdrawal** permissions enabled are rejected by validation.
3. **Shared-Account Contention**: Manual trades or external bots operating on the same exchange portfolio can alter balances outside the bot's local ledger and trigger automatic balance-drift halts.

---

## 5. Software, Network & Exchange Availability Risk

Automated execution depends on continuous internet connectivity, exchange REST/WebSocket availability, clock synchronization, database/cache health, and host uptime. While Scalper implements pre-trade risk gates, idempotent `client_order_id` reconciliation, kill switches, and active/standby Redis lease failover, **no software system can eliminate execution risk during exchange outages or infrastructure failures**. Always maintain direct access to your exchange account to manually cancel orders or flatten positions in an emergency.
