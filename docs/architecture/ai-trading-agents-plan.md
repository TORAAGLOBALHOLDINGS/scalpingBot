# AI Trading Agents, Gold (`XAU/USD`) & Multi-Provider LLM Architecture

This document records the architecture audit, domain-isolation strategy, and 8-phase PR-gated roadmap for extending Scalper with **Provider-Agnostic LLM Integrations (`OpenAI` & `Google Gemini`)**, **Five Specialized AI Trading Agents**, **Gold (`XAU/USD`) Intraday Trading & MT5 Bridge Support**, and **Controlled Trade Approval Gateways**.

---

## 1. Domain Isolation & Reuse Matrix

Scalper preserves complete backward compatibility across existing Crypto Spot, U.S. Equities, and the 27-table Options Day-Trading Module (`scalper.options`) by introducing two top-level additive packages:

- **`scalper.ai_providers`**: Provider-agnostic LLM protocol (`AIProvider`), `OpenAIProvider`, `GeminiProvider`, `KeyRing` AES-256-GCM credential vault, token/USD pricing estimator, RPM & daily/monthly USD spend circuit breakers, and explicit opt-in fallback policy.
- **`scalper.agents`** *(Phases 3–7)*: Event-driven orchestrator for the 5 specialized versioned agents (**Gold Day Trading**, **Options Trading**, **Market Intelligence**, **Strategy Evaluation**, and **Trade Review**) feeding proposals into deterministic risk engines and the Trade Approval Gateway.

Neither `scalper.options` nor `SCALPING_PACKAGES` imports `scalper.ai_providers` or `scalper.agents`, keeping `test_options_domain_boundary.py` 100% green.

---

## 2. End-to-End Agent & Risk Validation Pipeline

```mermaid
flowchart TB
  MD["Market Data & Macro Context<br/>XAU/USD 1m–1d · Coinbase · Alpaca · DXLink OPRA Chains"] --> IND["Programmatic Indicator & Structure Engine<br/>EMA/SMA/RSI/MACD/ATR/VWAP/BB/ADX/Stoch · BOS/CHoCH/Sweeps"]
  IND --> STRAT["Deterministic Strategy Engines<br/>Gold & Spot Strategies | Isolated Options Strategies"]
  IND & STRAT --> CTX["Compact Market & Options Context Builder<br/>(Zero Secrets · Freshness Timestamps · Pre-Filtered Contracts)"]
  CTX --> ORCH["Event-Driven AI Agent Orchestrator<br/>(Never Tick-by-Tick · Deduplicated · Cached · Budget-Gated)"]
  ORCH <--> PROV["AIProvider Layer (OpenAI & Google Gemini)<br/>KeyRing AES-256-GCM Vault + RPM & Daily/Monthly USD Spend Caps"]
  ORCH --> SCHEMA["Strict Pydantic Schema, Geometry & Expiry Validator"]
  SCHEMA --> RISK["Independent Deterministic Risk Engines<br/>Gold/Spot RiskEngine | 13-Check OptionsRiskEngine"]
  RISK --> GATE["Trade Approval Gateway<br/>Analysis Only | Paper Trading | Controlled Live (Pre-Submit Revalidated)"]
  GATE --> EXEC["Venue Adapters & Reconcilers<br/>MT5 Bridge / PaperExchange | tastytrade / Tradier / IBKR / OptionsPaperBroker"]
  EXEC --> JRN["Automated MFE/MAE Trade Journal & Post-Trade AI Review"]
```

---

## 3. Eight-Phase PR-Gated Delivery Plan

1. **Phases 1 & 2 (`PR #1` — Implemented)**: Migration `0019_ai_providers_and_agents`, `KeyRing`-encrypted `ai_provider_credentials` + GDPR crypto-shredding, `OpenAIProvider` & `GeminiProvider`, strict Pydantic decision schemas, RPM & daily/monthly USD spend guards, `/api/ai/providers/*` REST API, and **AI Provider Settings** UI (`/dashboard/ai-providers` + Studio tab).
2. **Phases 3 & 4 (`PR #2`)**: `XAU/USD` (`24/5` schedule) instrument, `ADX`/`Stochastic`/Bollinger/MACD/SMC market structure (`BOS`, `CHoCH`, liquidity sweeps, London/NY session breakouts), Linux-compatible `mt5_bridge` REST/WS gateway adapter, `MarketContextBuilder`, Gold Day Trading Agent, `GoldRiskPolicy`, and Trade Approval Gateway (`/api/ai/agents/*`, `/api/trading/decisions/*`).
3. **Phase 5 (`PR #3`)**: Options Trading Agent wired cleanly into `scalper.options` (`SPY`/`QQQ`/`IWM`/`GLD`/`SLV` watchlist, live Greek chains, 6-factor `ContractSelector` pre-filter, `$100` small-account rules, `NO_TRADE` enforcement, `OptionsRiskEngine` + Approval Gateway -> `OptionsOrderManager`).
4. **Phases 6, 7 & 8 (`PR #4`)**: Strategy Laboratory AI vs. Non-AI & Provider-vs-Provider net-after-AI-cost backtest comparisons, automatic MFE/MAE trade journaling + `TradeReviewAgent`, Grafana AI spend/latency panels, and Playwright E2E coverage.
