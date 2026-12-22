# Release Changelog (`v0.1.0` – `v0.8.0`)

All notable architectural milestones, risk-engine enhancements, brokerage integrations, and MLOps upgrades across the Scalper platform.

---

## `v0.8.0` — Modular AI Trading Agents, Spot Gold (`XAU/USD`) + MT5 Bridge, Encrypted OpenAI/Gemini Vault & Cross-Domain Trade Journal *(2026-12-22)*
- **Encrypted Multi-Provider LLM Vault & Spend Governance (`scalper.ai_providers`, Migration `0019`)**:
  - Added per-user `KeyRing` (`AES-256-GCM`) encrypted credential lifecycle for **OpenAI** and **Google Gemini** (`ai_provider_credentials`, `ai_provider_settings`, `ai_usage_records`) with GDPR crypto-shredding, dynamic `/models` discovery, strict Pydantic structured JSON output schemas, RPM limits, daily/monthly USD spend caps, explicit opt-in fallback, and Prometheus token/cost/latency metrics (`scalper_ai_provider_*` + `AIProviderHighFailureRate`).
- **Spot Gold (`XAU/USD`), Smart Money Concepts & SSRF-Hardened MT5 HTTPS Bridge (`Migration 0020`)**:
  - Registered `mt5:XAU/USD` (`24/5` schedule), extended candle intervals to `1m/3m/5m/15m/30m/1h/4h/1d`, added `ADX(14)`, `Stochastic(%K/%D)`, full Bollinger Bands, MACD trio, programmatic Smart Money Concepts (`BOS`, `CHoCH`, liquidity sweeps, supply/demand zones, 10-state market regime), 8-setup `gold_intraday` strategy, and `scalper.exchanges.mt5` HTTPS Bridge adapter.
- **Versioned 5-Agent Orchestrator, Candle-Close Scheduler & 3-Mode Trade Approval Gateway (`scalper.agents`)**:
  - Implemented `gold_day_trading`, `options_trading`, `market_intelligence`, `strategy_evaluation`, and `trade_review` agents, candle-deduplicated scheduled sweeps (`scalper.agents.scheduler`), independent deterministic `AgentTradeRiskValidator`, and 3-Mode `TradeApprovalGateway` (`analysis_only`, `paper`, `live`) with pre-execution quote & risk revalidation.
  - Bridged `OptionsTradingAgent` to the isolated `scalper.options` `ContractSelector` 6-factor whitelist and 13-check `OptionsRiskEngine` (enforcing zero-LLM-cost `NO_TRADE` when `$100` small-account rules yield zero eligible contracts).
- **Automatic Cross-Domain Trade Journal (`Migration 0021`), Advisory `TradeReviewAgent` & Net-of-AI-Cost Strategy Comparison**:
  - Added `TradeJournalService` synchronizing closed Spot, Gold, and Options trades with stored-data-only MFE/MAE excursions, entry slippage (bps), trader notes, and read-only advisory `TradeReviewAgent` critiques.
  - Added `AIStrategyComparisonService` comparing Without-AI vs. Causal AI Regime Gate vs. OpenAI/Gemini Agent variants net of trading fees and metered AI API spend (with prominent Historical LLM Pretraining Look-Ahead Disclosure), plus `/dashboard/ai-overview`, `/dashboard/gold`, `/dashboard/agents`, `/dashboard/journal`, `/dashboard/ai-providers`, and `/dashboard/options/ai-agent`.

---

## `v0.7.8` — Connected Sandbox Broker Order Routing for Options Trading *(2026-12-22)*
- **Connected Sandbox Brokerage Execution (`scalper.options.oms.order_manager`)**:
  - Automatically routes `PAPER`-mode options orders to active connected `SANDBOX` brokerage accounts (e.g., tastytrade certification sandbox `api.cert.tastyworks.com`) via mandatory preflight `dry_run_order` (`POST /accounts/{acct}/orders/dry-run`) followed by live sandbox submission (`POST /accounts/{acct}/orders`).
  - Records authoritative `brokerage_account_id`, `broker_order_id`, and `sandbox_broker_order_submitted` lifecycle events across `options_orders` and `options_positions`.
  - Forwards `modify_order` and `cancel_order` to the connected sandbox account and cleanly handles certification-server `SELL_TO_CLOSE` vs. resting `BUY_TO_OPEN` cancellation so zero orphan orders remain on the broker blotter.
- **Strict Production Account Firewall**:
  - Verified that connected `PRODUCTION` brokerage accounts in `PAPER` mode never auto-submit orders (`_is_sandbox_broker_routed == False`), preserving the 4-gate real-money `LIVE` unlock ceremony.
- **Background Engine Executor Wiring (`scalper.options.engine.runtime`)**:
  - Wired `live_executor=brok.build_live_executor(user)` into `OptionsOrderManager` inside `scalper-options-engine` with mode-aware strategy and exit loops.

---

## `v0.7.7` — Self-Healing Paper Reconciler, Macro Trend Filter, Breakeven Ratchet & Redis Hardening *(2026-12-22)*
- **Self-Healing 30s Paper Open-Order Reconciler (`scalper.paper`)**:
  - Added periodic `reconcile_open_orders()` sweeps every 30 seconds in `BotSupervisor`, re-hydrating resting paper orders after container restarts and automatically clearing stale `closing` position deadlocks.
- **Macro Trend Regime Filter (`EMA 50` + Rising `EMA 21`)**:
  - Added `ema_trend` and `ema_slow_prev` to `FeatureVector` and enforced macro uptrend gating (`require_macro_uptrend`, `require_rising_slow_ema`) across `ema_scalper`, `crypto_momentum`, and `high_beta_breakout` to eliminate counter-trend entries during multi-hour selloffs.
- **Automatic Breakeven Stop Ratchet**:
  - Added `breakeven_trigger_pct` and `breakeven_offset_pct` across `BaseBotRunner`, `LiveBotRunner`, and `BacktestEngine` to lock in round-trip fee coverage once trades reach partial profit.
- **Studio Maker Default & Redis Timeout Hardening**:
  - Enforced post-only `maker` entry default on AI Trading Studio deployments and hardened async Redis clients with `5.0s` socket/connect timeouts and `retry_on_timeout=True`.

---

## `v0.7.6` — Options Intraday Streak Boundary Fix, Walk-Forward Calibration & `high_beta_breakout` *(2026-12-22)*
- **ET Session Boundary Fix for Consecutive Losses**:
  - Scoped `consecutive_losses` strictly to the current Eastern Time (`America/New_York`) trading session in `OptionsMarketAndRiskService` and `OptionsOrderManager` so prior-day losses never block new RTH sessions.
- **Cross-Strategy Cycle Signal Ranking & ATR Invalidation Buffer**:
  - Ranked multi-strategy candidate signals by descending `signal_quality` per cycle, buffered `invalidation_underlying_price` by `0.25 * ATR(14)`, and propagated exact `exit_reason` onto closed positions and trades.
- **New `high_beta_breakout` Scalping Strategy**:
  - Added high-conviction range-expansion + `RVOL` breakout strategy for high-beta spot pairs.

---

## `v0.6.0` – `v0.7.5` — Dedicated Options Day-Trading Module & Multi-Broker Suite
- **Isolated `scalper.options` Bounded Context (`0014`–`0018`, 27 `options_*` Tables)**:
  - Implemented compile-time AST domain firewall (`test_options_domain_boundary.py`), dedicated `scalper-options-engine (:9103)`, and 15-page Options UI (`/dashboard/options/*`).
- **Multi-Broker Integrations**:
  - Shipped **tastytrade** (OAuth2 + DXLink WS + Account Streamer WS), **Tradier** (REST v1 + ORATS Greeks), and **Interactive Brokers** (Web API v1 / SSRF-guarded Client Portal Gateway).
- **6-Factor Contract Selector, 4 Strategies, 13-Check `OptionsRiskEngine` & OMS**:
  - Added empirical walk-forward weight calibration, 4-strategy purged walk-forward tournament, pure-RTH Champion/Challenger ML trainer with 5-bin PSI/Brier rule-only fallback, 8-Gate Micro-Live Readiness Scorecard, `16:05 ET` Post-Close RTH Digest, and 12-panel Grafana Options dashboard.

---

## `v0.2.0` – `v0.5.0` — Multi-Instrument Expansion, Alpaca Equities & AI Trading Studio
- **10-Tab AI Trading Studio (`/dashboard/studio`, Migration `0012`)**:
  - Versioned SHA-256 datasets, 31 anti-leakage causal features, Visual DAG & isolated `python -I` strategy sandbox, Optuna/TPE walk-forward HPO, pure-JSON model registry, 7-gate deployments with 1-click rollback, 15m diurnal PSI monitoring, and grounded GenAI Studio.
- **Multi-Instrument Registry & Alpaca U.S. Equities**:
  - Added `BTC/USD`, `ETH/USD`, `SOL/USD`, `BTC/USDT`, and Alpaca U.S. Equities (`equity_session_momentum`) with asset-class-dispatched risk profiles.

---

## `v0.1.0` — Core Non-Custodial BTC/USD Scalping Platform
- Initial release featuring Coinbase Advanced Trade CDP ES256 integration (`can_transfer` block), `ema_scalper`, 18-check `RiskEngine`, write-ahead `OrderManager`, `PaperExchange`, `ExchangeReconciler`, Argon2id + cookie JWT + TOTP 2FA + `KeyRing` AES-256-GCM vault, Prometheus/Grafana observability, and hardened Docker Compose deployment.
