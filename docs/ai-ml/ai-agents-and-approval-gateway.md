# AI Trading Agents & 3-Mode Trade Approval Gateway

Scalper inserts a modular, event-driven **AI Trading Agent** layer (`scalper.agents`) between deterministic market-data/strategy signals and the independent Risk Management Engine & Trade Approval Gateway.

---

## 1. Safety & Domain-Boundary Architecture

```mermaid
flowchart TD
    MD["Market Data & Multi-TF Candles (1m-1d)"] --> IND["Programmatic Indicators & SMC Structure"]
    IND --> STRAT["Deterministic Strategies (gold_intraday / Options)"]
    STRAT --> CTX["MarketContextBuilder (Zero Credentials / Zero PII)"]
    CTX --> ORCH["Versioned 5-Agent Orchestrator (OpenAI / Gemini)"]
    ORCH --> RISK["Independent Deterministic Risk Validator"]
    RISK -->|PASS| GW["3-Mode Trade Approval Gateway"]
    RISK -->|FAIL| REJ["Risk Rejected (Never Executed)"]
    GW --> MODE_A["Mode A: Analysis Only (No Orders)"]
    GW --> MODE_B["Mode B: Paper Trading (OrderManager + PaperExchange)"]
    GW --> MODE_C["Mode C: Controlled Live (Disabled by Default)"]
```

- **Strict Domain Separation**: `scalper.agents` sits outside `SCALPING_PACKAGES` and `scalper.options`, preserving the AST-verified isolation between Gold/Spot scalping and Options trading (`test_options_domain_boundary.py`).
- **Non-Signal Failure Policy**: Provider timeouts, HTTP 429/5xx errors, or malformed JSON responses record a failed `AIAgentRun` and **never** synthesize a trade signal.
- **Uncalibrated Confidence Notice**: LLM confidence scores in `[0.0, 1.0]` are qualitative heuristics and are never treated as calibrated probabilities of profit.

---

## 2. The 5 Specialized Versioned Agents

Every agent (`ai_agents` + immutable `ai_agent_versions`) tracks its provider, model, operating mode, supported instruments/timeframes, system prompt, analysis frequency cooldown, and daily USD API budget:

1. **`gold_day_trading`**: Evaluates `XAU/USD` multi-timeframe SMC structure, session liquidity, spread, and `gold_intraday` setups to emit validated `TradeDecisionOutput` proposals.
2. **`options_trading`**: Evaluates single-leg long Call/Put candidates strictly within the deterministic `ContractSelector` whitelist (automatically returning `NO_TRADE` when zero contracts satisfy `$100` small-account or buying-power constraints).
3. **`market_intelligence`**: Produces structured `MarketAnalysisOutput` regime, volatility, and key pivot commentary without fabricating economic calendar releases.
4. **`strategy_evaluation`**: Assesses deterministic strategy signal quality against higher-timeframe regime and chop/spread conditions.
5. **`trade_review`**: Generates post-trade coaching (`AITradeReview`) across entry validity, regime accuracy, stop/exit discipline, MFE/MAE, and slippage without mutating live strategy parameters.

---

## 3. Independent Deterministic Risk Validator & 3 Operating Modes

Before any `BUY` or `SELL` proposal can enter the approval queue—and **again immediately prior to order submission** when a user clicks **Approve**—`AgentTradeRiskValidator` verifies:

1. Schema geometry (`stop_loss < entry < take_profit` for `BUY`) and `now < expires_at`.
2. Emergency Kill Switch state (`global` and `user` scopes).
3. Quote freshness (`data_freshness_seconds <= max_data_age_seconds`) and live price drift (`<= max_entry_price_drift_pct`).
4. 24/5 trading hours, allowed session filters, and high-impact macro blackout windows.
5. Bid/ask spread ceiling (`spread_bps <= max_spread_bps`).
6. Deterministic Risk-to-Reward floor (`actual_rr >= min_risk_reward_ratio`).
7. Deterministic lot-stepped position sizing capped by `% equity risk`, `max_risk_per_trade_usd`, `remaining_daily_risk_budget_usd`, `available_buying_power_usd`, and instrument/strategy exposure caps.
8. Daily loss, 7-day weekly loss, max drawdown %, max daily trades, consecutive loss streak, post-loss cooldown, and duplicate open position/order guards.

Stricter global account limits (`PUT /api/ai/risk-profile`) always override per-agent risk settings.

---

## 4. REST API Endpoints

| Method & Path | Description |
| --- | --- |
| `GET /api/ai/agents` | List agents and supported types/modes/timeframes/setups |
| `POST /api/ai/agents` | Create a versioned AI agent (`v1`) |
| `PUT /api/ai/agents/{id}` | Update agent and snapshot immutable `AIAgentVersion` |
| `POST /api/ai/agents/{id}/duplicate` | Clone agent safely (starts disabled, non-live) |
| `POST /api/ai/agents/{id}/enable` / `disable` | Toggle automated event triggers |
| `POST /api/ai/agents/{id}/analyze` | Execute manual or event-driven analysis |
| `GET /api/ai/agents/{id}/runs` / `versions` | Inspect execution logs, token costs, and version history |
| `GET` / `PUT /api/ai/risk-profile` | View or update global deterministic agent risk limits |
| `GET /api/trading/decisions` | List structured AI trade proposals & risk assessments |
| `POST /api/trading/decisions/{id}/validate` | Re-run live quote & deterministic risk validation |
| `POST /api/trading/decisions/{id}/approve` | Revalidate freshness/drift/risk and submit Paper/Live order |
| `POST /api/trading/decisions/{id}/reject` / `cancel` | Reject or cancel a pending proposal |
| `GET /api/gold/overview` | Multi-timeframe `XAU/USD` candles, indicators, SMC structure & signals |
