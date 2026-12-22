# Automatic Trade Journal, Post-Trade AI Reviews & Net-of-AI-Cost Strategy Comparison

Scalper automatically synchronizes completed round-trip trades across **Spot/Crypto**, **Spot Gold (`XAU/USD`)**, and the isolated **Options Trading** domain into `trade_journal_entries`, enriches each entry strictly from stored market data, and supports advisory post-trade evaluation via `TradeReviewAgent` alongside multi-variant **Without-AI vs. AI-Validated vs. Alternative Provider** strategy backtest comparisons.

---

## 1. Automatic Cross-Domain Trade Journaling (`TradeJournalService`)

Whenever `GET /api/journal` or `GET /api/ai/performance` is queried, `TradeJournalService.sync_user_trade_journal` idempotently reconciles closed rows from:

1. **Spot & Gold (`trades` joined with `bots`)**:
   - Classified as `domain = "gold"` for `XAU/USD` and `domain = "spot"` for all other spot/equity pairs.
   - **Maximum Favorable Excursion (`mfe_quote`) & Maximum Adverse Excursion (`mae_quote`)**: Computed strictly from stored `candles` covering `[entry_time, exit_time]`. If no stored candles overlap the holding window, `mfe_quote` and `mae_quote` remain `null` with `data_quality.excursion_source = "unavailable_no_stored_candles"` (never fabricated).
   - **Entry Slippage (`slippage_bps`)**: Signed unfavorable basis-point delta between `Order.expected_price` and `Order.avg_fill_price`.
   - **AI Proposal Attribution**: Automatically links `AITradeDecision` and `AIAgentRun` (recording `agent_id`, `provider`, `model`, `market_regime`, `entry_reasoning`, and `risk_assessment`).
2. **Options (`options_trades`)**:
   - Classified as `domain = "options"` while keeping `scalper.options` storage strictly isolated.
   - **Executable-Bid Excursions**: Computes `mfe_quote` and `mae_quote` strictly from stored `options_market_quotes.bid` rows during `[opened_at, closed_at]` scaled by `contracts * multiplier` (never assuming last-traded or ask quotes are executable).

Traders can attach or update free-text execution notes via `PATCH /api/journal/{entry_id}`, which records a `trade_journal_notes_updated` audit event.

---

## 2. Advisory Post-Trade Coaching (`TradeReviewAgent`)

Triggering `POST /api/journal/{entry_id}/review` invokes the user's `trade_review` `AIAgent` (auto-provisioning a read-only `Post-Trade Review & Coaching Agent` in `analysis_only` mode if none exists yet) over a validated `TradeReviewContext`.

Every `TradeReviewOutput` is validated against a strict Pydantic schema (`extra="forbid"`) and persisted to `ai_trade_reviews`:

- **6 Structured Discipline Booleans**: `entry_valid`, `strategy_followed`, `regime_accurate`, `stop_appropriate`, `exit_appropriate`, and `ai_value_added`.
- **Narrative & Actionable Hypotheses**: `summary`, `contributing_factors`, and `improvement_observations` for future Strategy Laboratory experiments.
- **Hard Non-Mutation Guarantee (`advisory_only = true`)**: Post-trade AI reflections are strictly read-only advisories and **never** automatically modify live or paper bot parameters.

---

## 3. Agent vs. Non-AI Performance & Strategy Comparison

### 3.1 Realized Agent Performance (`GET /api/ai/performance`)

Aggregates realized trading outcomes alongside metered `AIUsageRecord` token and USD API expenditure across every configured `AIAgent` and a `Deterministic Strategies (Without AI Agent)` baseline:

$$\text{Net P\&L After AI Costs} = \text{Realized Trading Net P\&L} - \sum \text{Estimated AI API Cost (USD)}$$

### 3.2 Causal Multi-Variant Backtest Comparison (`POST /api/ai/compare-strategies`)

`AIStrategyComparisonService` evaluates stored historical OHLCV bars side-by-side across:

1. **Existing Strategy Without AI (`baseline_no_ai`)**: Pure deterministic strategy + `RiskEngine` (`$0` AI cost).
2. **Strategy + Causal AI Regime Gate (`strategy_with_ai_validation`)**: Point-in-time EMA/VWAP/RSI/volume regime filter over bars `0..t` (`$0` external API cost).
3. **AI-Enhanced Multi-Regime Strategy (`ai_enhanced_strategy`)**: Strict regime filter paired with asymmetric reward-to-risk geometry.
4. **Configured LLM Agent Variants (`llm_agent_validation`)**: Evaluates up to `max_ai_evaluations` candidate signal bars across selected `AIAgent`s (e.g., **OpenAI** vs. **Google Gemini**), slicing `candles[:t + 1]` causally at `candles[t].close_time`, executing approved entries at `candles[t + 1].open`, and deducting actual metered LLM API costs from net profit. Any signal bar beyond `max_ai_evaluations` defaults to `NO_TRADE` so AI validation is never silently bypassed.

!!! warning "Historical LLM Pretraining Look-Ahead Disclosure"
    Even when market candles and indicators are sliced strictly causally (`bars <= t`, filled at `bar t+1 open`), foundation LLMs trained after the historical window may retain implicit pretraining knowledge of past macro dates or price trajectories. Always prioritize forward **Paper Trading** validation before considering live capital.

---

## 4. UI & Observability

- **UI Routes**: `/dashboard/journal` (**Trade Journal & Reviews** in the main sidebar) and lazy-mounted **Trade Journal & Reviews** / **AI Strategy Comparison** tabs inside `/dashboard/studio`.
- **Prometheus & Grafana**: `infra/grafana/dashboards/scalper-studio-mlops.json` tracks `scalper_ai_provider_requests_total`, `scalper_ai_provider_failures_total`, p95 `scalper_ai_provider_latency_seconds`, `scalper_ai_provider_tokens_total`, and cumulative `scalper_ai_provider_cost_usd_total`, backed by the `AIProviderHighFailureRate` alert in `infra/prometheus/alerts.yml`.
