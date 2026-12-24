# Release Changelog (`v0.1.0` – `v0.10.0`)

All notable architectural milestones, risk-engine enhancements, brokerage integrations, and MLOps upgrades across the Scalper platform.

---

## `v0.10.0` — Institutional Gold Strategies (`smc_pro_v3` & `gold_velocity_scalper`), Connected MT5 Execution, Multi-Arch Hangover/Wine Runtime & 1-Year MT5 Backtesting *(2026-12-23)*
- **Institutional Spot Gold (`XAU/USD`) Strategies (`scalper.strategies.smc_pro_gold` & `gold_velocity_scalper`)**:
  - **`smc_pro_v3`**: Ported the SMC Pro v3.3 Institutional Confluence Framework into a deterministic, zero-lookahead Python strategy combining a 5-timeframe causal MTF matrix (`5m`, `15m`, `1h`, `4h`, `1d`), confirmed `L`-bar swing pivots, `IDM` sweeps, `BOS`/`CHoCH` displacement strength, Cumulative Delta Volume & absorption divergence, Order Blocks (`50%` CE) & Breaker Blocks, Fair Value Gaps (`FVG`), Liquidity Pool sweeps, Discount/Premium/`OTE` zones, 5-state adaptive Market Regime, `America/New_York` London/NY sessions & ICT Silver Bullet windows (`03:00–04:00`, `10:00–11:00`, `14:00–15:00` ET), Adaptive Confidence (`0–100`) & Composite Signal Grading (`A+`/`A`/`B`/`C`/`Avoid`), Liquidity Wall resistance filtering, ATR stop-loss, post-`TP1` Breakeven Lock, and ATR trailing exits.
  - **`gold_velocity_scalper`**: Added a high-frequency `1m`/`5m` Spot Gold scalper combining three selectable or `hybrid` triggers (`squeeze_breakout` Bollinger-Keltner Volatility Squeeze Ignition, `vwap_pullback` Fast-EMA/VWAP Support-Pocket Pullback, and `range_box_breakout` Compressed Micro-Box Breakout) with `America/New_York` killzone discipline (`london_ny`, `killzones_only`, `any_open`), dollar-bounded ATR stops (`$1.80–$10.50/oz`), fast Breakeven + Fee Shield, and Velocity Chandelier ATR trailing.
  - Added 1-click connected-MT5 / Paper bot deployment & lifecycle controls in `/dashboard/gold` (`GoldTradingPanel`), live `smc_pro_v3` and `gold_velocity_scalper` signal telemetry in `MarketContextBuilder`, and Gold/MT5 presets in `/dashboard/bots`.
- **Connected MT5 Account Execution, `100 oz/lot` Contract Math & Small-Account Margin Sizing**:
  - Routed `mt5` bots in `TradingMode.SANDBOX` linked to `ExchangeEnvironment.SANDBOX` MT5 accounts through `LiveBotRunner(..., mode=TradingMode.SANDBOX, broker_sandbox_execution=True)` with immediate post-submit fill reconciliation, direct MT5 cancel/flatten forwarding, automatic `symbol_info.filling_mode` (`IOC`/`FOK`/`RETURN`) negotiation, and `retail_hedging` exit ticket attachment—while keeping `ExchangeEnvironment.PRODUCTION` / `TradingMode.LIVE` locked behind `SCALPER_LIVE_TRADING_ENABLED=false`.
  - Wired `contract_multiplier = 100` (`tick_size = 0.001`, `lot_size = 0.01` = `1` troy oz) end-to-end across `InstrumentRegistry`, `ProductRules`, `Mt5ProductCatalog`, `Mt5ExecutionAdapter`, `AgentTradeRiskValidator`, `TradeApprovalGateway`, `PaperExchange`, `PaperWallet`, `ledger`, and `pnl`, and aligned `size_forex_spot_instrument` & `RiskEngine` Check #4 (`position_size`) with initial margin (`notional * initial_margin_rate`) so `$500` MT5 accounts validate `0.01` lot Gold cleanly.
  - Started an auxiliary `mt5:XAU/USD` `MarketDataService`, `Backfiller`, and `BotSupervisor` inside `scalper-engine` and wired `run_global_scheduled_agents_sweep` into `scalper-worker`.
- **1-Year (`366`-Day) MT5 Gold Backtesting, Auto-Backfill & 16 MiB Multi-Chunk TCP IPC**:
  - Raised `MAX_BACKTEST_DAYS` to `366`, added automatic chunked MT5 historical backfill (`backfill_mt5_candles_range`) + `100 oz/lot` `InstrumentRegistry` rule forwarding in `scalper.backtest.service`, updated `run_backtest` to lock initial margin and apply `contract_multiplier` across fees, slippage, mark-to-market equity, and closed P&L, upgraded `TcpWineIpcBackend` to reassemble multi-chunk TCP payloads up to `16 MiB`, and added `7D / 30D / 90D / 1Y (365D)` presets in `/dashboard/bots`.
- **Multi-Arch Hangover `10.18` (`arm64`) / WineHQ `10.0` (`amd64`) MT5 Runtime**:
  - Upgraded `infra/mt5-bridge` to native `arm64` Hangover `10.18` + `amd64` WineHQ `10.0`, resolving MetaQuotes' anti-debugger VNC popup on Apple Silicon / ARM64 hosts, allocating a PTY for Wine Python IPC, and hardening `noVNC` WebSocket authentication.

---

## `v0.9.0` — Managed MT5 Desktop UI (`noVNC`) + TLS Bridge Host, Passive Maker Re-Pegging & Options OMS Resilience *(2026-12-22)*
- **Managed MetaTrader 5 Desktop UI (`noVNC`) & TLS Bridge Container (`--profile mt5`, `scalper.exchanges.mt5.bridge_server`)**:
  - Added optional 12th container `mt5-bridge` (`infra/mt5-bridge/Dockerfile`, `entrypoint.sh`, `wine_mt5_worker.py`) pairing browser-accessible MetaTrader 5 Desktop UI (`Xvfb` + `Fluxbox` + `Wine` + `x11vnc` + `noVNC` bound strictly to `127.0.0.1:6080`) with an auto-generated SAN TLS (`:8443`) FastAPI bridge host sharing a read-only `mt5_bridge_tls` CA volume with `api`, `engine`, and `worker`.
  - Added custom CA trust (`build_mt5_ssl_context`, `SCALPER_MT5_BRIDGE_CA_CERT`) across `Mt5BridgeClient` and `Mt5BridgePollingFeed`, plus `GET /api/exchanges/mt5-bridge/status`, `POST /api/exchanges/mt5-bridge/link` (1-click `KeyRing` AES-256-GCM credential sealing without exposing tokens to the browser), and the **MT5 Terminal UI & Gold Bridge** launchpad on `/dashboard/settings`.
- **Scalping Passive `post_only` Maker BUY Re-Pegging & Redis Connection Pool Hardening**:
  - Added `BaseBotRunner.resolve_post_only_maker_buy_price` across `PaperBotRunner` and `LiveBotRunner`, clamping passive `post_only` maker BUY limits to `min(planned_limit_px, fresh_bid, fresh_ask - price_increment)` against the latest L2 order book and vetoing entries (`post_only_repeg_below_stop`) if flash drops push the passive quote at or below `stop_price`.
  - Hardened `get_redis()` (`scalper.core.redis`) with `socket_timeout=10.0`, `max_connections=64`, `retry_on_timeout=True`, and bounded `Retry(ExponentialBackoff(cap=0.5, base=0.05), 2)`.
- **Options OMS Savepoint Isolation, Orphaned `PENDING_SUBMIT` Auto-Recovery & RTH Exit Gating**:
  - Handled `TimeoutError` cleanly on `dry_run_order` across sandbox and live paths and isolated staged `PENDING_SUBMIT` order persistence inside a nested SQLAlchemy savepoint (`db.begin_nested()`) so preflight failures never leave stranded rows or expire outer ORM state.
  - Added self-healing orphaned `PENDING_SUBMIT` cleanup (`paper_orphaned_pending_canceled`) in `OptionsPaperBroker.reconcile_resting`, gated automated `SELL_TO_CLOSE` submissions strictly on `session_state == "open"` with active working-close deduplication, added next-open prior-session liquidation when `allow_overnight == False`, and introduced `PAPER_SOAK_PROFILE_TUNING` (`max_paper_trades_per_day=4`, `max_open_positions=2`, `max_quote_age_seconds=12`).

---

## `v0.8.1` — Dashboard Navigation, 4-Stage Options Sub-Nav & 3-Vault Hub UX Overhaul *(2026-12-22)*
- **Streamlined 5-Domain Sidebar, Breadcrumbs & Mobile Bottom Dock (`DashboardShell`)**:
  - Reorganized navigation around **Scalping & Gold**, **Options Trading** (single top-level entry with dedicated in-domain sub-navigation), **AI & Research Studio**, **Markets**, and **System**, adding contextual breadcrumbs, plain-English tooltips for financial acronyms (`DTE`, `0DTE`, `RVOL`, `VWAP`, `PSI`, `Greeks`, `MFE/MAE`), and a mobile bottom tab bar.
- **4-Stage Options Workflow Bar, 5-Group Studio Switcher & 3-Vault Settings Cross-Switcher**:
  - Grouped all 17 `/dashboard/options/*` pages into **Monitor** · **Analyze & Scan** · **Trade & Risk** · **Research & Review** (`OptionsSubNav`), grouped AI Trading Studio tabs into **Command** · **Data & Lab** · **Models** · **Deploy & Monitor** · **Copilot & Journal**, and linked the three isolated `KeyRing` vaults (**Spot & Gold Keys**, **Options Brokers**, **AI Providers**) via a unified `VaultSwitcher` bar.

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
