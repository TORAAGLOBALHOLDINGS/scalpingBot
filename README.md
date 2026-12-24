# Scalper — Non-Custodial Multi-Asset Algorithmic Scalping, Dedicated Options Day-Trading & MLOps Platform

> **Risk, Simulation & Non-Custodial Disclosure**
> - **Substantial Risk of Loss:** Cryptocurrency spot scalping, equity momentum trading, and options day trading carry a high risk of rapid financial loss. Commissions, regulatory/clearing fees, bid-ask spreads, implied volatility crush, theta decay, and execution slippage frequently exceed gross price movement. Nothing in this software promises, implies, or guarantees profitability.
> - **Options Stop-Loss Disclaimer:** Options stop-loss thresholds trigger a `sell_to_close` limit order when observed market bids breach a threshold—they are **never** guaranteed execution prices. Maximum contractual loss on a long option is 100% of total debit paid plus transaction fees.
> - **Honest Simulation & Data Qualification:** All paper trading, brokerage `dry-run` / `preview` checks, and backtests are **HYPOTHETICAL**. Options backtests executed without archived two-sided historical option chain quotes are explicitly labeled `approximation_synthetic` (`is_approximation = true`) and are never presented as realistic options performance.
> - **Non-Custodial Security Architecture:** Funds remain 100% inside your own brokerage/exchange accounts (Coinbase, Alpaca, MetaTrader 5 brokers, tastytrade, Tradier, Interactive Brokers). Scalper never holds custody, collects withdrawal keys/seed phrases, or transfers funds—and hard-rejects any exchange API key with transfer/withdrawal permission (`can_transfer == true`).
> - **Dual Independent Live-Trading Master Switches (OFF by Default):** Real-money order submission is disabled by default across code and every environment template via two independent flags: `SCALPER_LIVE_TRADING_ENABLED=false` (Scalping & Gold) and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false` (Options).

---

## Table of Contents

1. [Platform Overview & Bounded Domains](#1-platform-overview--bounded-domains)
2. [System Architecture & Strict Domain Isolation](#2-system-architecture--strict-domain-isolation)
3. [Domain 1 — Multi-Asset Scalping & Spot Trading (Crypto, U.S. Equities & Spot Gold / MT5)](#3-domain-1--multi-asset-scalping--spot-trading-crypto-us-equities--spot-gold--mt5)
4. [Domain 2 — Dedicated Options Day-Trading Environment (`scalper.options`)](#4-domain-2--dedicated-options-day-trading-environment-scalperoptions)
   - [4.1 Multi-Broker Integrations (tastytrade, Tradier, Interactive Brokers)](#41-multi-broker-integrations-tastytrade-tradier-interactive-brokers)
   - [4.2 Intraday Market Scanner & Interactive Options Chain Explorer](#42-intraday-market-scanner--interactive-options-chain-explorer)
   - [4.3 6-Factor Contract Selection Engine & Empirical Weight Calibrator](#43-6-factor-contract-selection-engine--empirical-weight-calibrator)
   - [4.4 Options Strategy Engine, 5m Signal Deduplication & Execution Funnel](#44-options-strategy-engine-5m-signal-deduplication--execution-funnel)
   - [4.5 13-Check Deterministic `OptionsRiskEngine` & Automated Exit Manager](#45-13-check-deterministic-optionsriskengine--automated-exit-manager)
   - [4.6 Options Order Management System (OMS) & Real-Time Reconciler](#46-options-order-management-system-oms--real-time-reconciler)
   - [4.7 Isolated Options Paper Broker, Qualified Backtesting & Walk-Forward Tournament](#47-isolated-options-paper-broker-qualified-backtesting--walk-forward-tournament)
   - [4.8 8-Gate Micro-Live Readiness Scorecard & Automated `16:05 ET` Post-Close RTH Digest](#48-8-gate-micro-live-readiness-scorecard--automated-1605-et-post-close-rth-digest)
5. [Domain 3 — AI/ML Research Lab, AI Trading Studio & Grounded Generative AI](#5-domain-3--aiml-research-lab-ai-trading-studio--grounded-generative-ai)
6. [User Interface & 5-Domain Navigation Map](#6-user-interface--5-domain-navigation-map)
7. [Database Architecture (PostgreSQL 16 + TimescaleDB, Migrations `0001`–`0021`)](#7-database-architecture-postgresql-16--timescaledb-migrations-00010021)
8. [REST & SSE API Reference](#8-rest--sse-api-reference)
9. [Security, Cryptography & Operational Controls](#9-security-cryptography--operational-controls)
10. [Observability, Prometheus Alerts & Grafana Dashboards](#10-observability-prometheus-alerts--grafana-dashboards)
11. [Quick Start (Compose Deployment CLI, Podman / Docker & Bare-Metal)](#11-quick-start-compose-deployment-cli-podman--docker--bare-metal)
12. [Compose Deployment CLI, Operator Utilities, Testing Suite & Production Deployment](#12-compose-deployment-cli-operator-utilities-testing-suite--production-deployment)
13. [Documentation Index](#13-documentation-index)

---

## 1. Platform Overview & Bounded Domains

Scalper is a full-stack quantitative trading, risk management, backtesting, and MLOps platform built with **Python 3.12 (FastAPI + SQLAlchemy 2 Async + Pydantic v2)**, **Next.js 15 (React 19 + TypeScript + Tailwind CSS + TradingView Lightweight Charts)**, **PostgreSQL 16 + TimescaleDB**, and **Redis 7.4**.

The platform is organized into **five strictly separated operational domains**:

| Domain | Scope | Venues / Integrations | Runtime Process |
|---|---|---|---|
| **1. Scalping Trading** | High-frequency & intraday spot/momentum trading across Crypto Spot, U.S. Equities, and **Spot Gold (`XAU/USD`)** | **Coinbase Advanced Trade** (CDP ES256 JWT + WS), **Alpaca Markets** (U.S. Equities REST/IEX), **MT5 HTTPS Bridge** (`24/5` Gold) | `scalper-engine` (`:9101`) |
| **2. Options Trading** | Fully isolated single-leg long Call/Put options day-trading environment (`scalper.options`) + whitelist-gated **Options AI Agent** | **tastytrade** (OAuth2 + DXLink WS + Account Streamer WS), **Tradier** (REST v1 + ORATS Greeks), **Interactive Brokers** (Web API v1 / Client Portal Gateway) | `scalper-options-engine` (`:9103`) |
| **3. AI/ML Research Lab** | **AI Trading Studio**, **Encrypted OpenAI & Google Gemini Vault**, **Versioned 5-Agent Orchestrator**, **3-Mode Trade Approval Gateway**, **Automatic MFE/MAE Trade Journal** & **Net-of-AI-Cost Strategy Comparison** | **OpenAI** & **Google Gemini** (`KeyRing` AES-256-GCM vault + USD spend caps), pure UTF-8 JSON ML artifacts (`XGBoost`, `LightGBM`, `RandomForest`, `LogReg`), zero direct LLM order authority | `scalper-worker` (`:9102`), `scalper-options-engine` (`:9103`) & `scalper.agents.scheduler` |
| **4. Market Intelligence** | Multi-instrument contract specification browser, cross-asset net-after-fee P&L comparison, and read-only Options Regime & Breakout summary | Exchange-sourced lot/tick specs, fee-tier attribution, live Options Scanner snapshot | `scalper-api` (`:8000`) |
| **5. System Administration** | Cookie-only session security, TOTP 2FA + recovery codes, AES-256-GCM credential vault, global kill switches, audit trail, health & reconciliation ops | Argon2id, `KeyRing` envelope encryption, Prometheus, Alertmanager, Grafana, Caddy TLS | `scalper-api` (`:8000`) & `caddy` (`:443`) |

---

## 2. System Architecture & Strict Domain Isolation

```mermaid
flowchart TB
  subgraph UI["Next.js 15 / React 19 Frontend (:3000)"]
    SC_UI["1. Scalping Trading<br/>Overview · Live · Bots & Backtest · Trades"]
    OPT_UI["2. OPTIONS TRADING<br/>15 Dedicated Pages (/dashboard/options/*)"]
    ML_UI["3. AI/ML Research Lab<br/>AI Trading Studio (10 tabs) · AI Insights"]
    MI_UI["4. Market Intelligence<br/>Instrument Specs · Cross-Asset P&L · Options Regimes"]
    ADM_UI["5. System Administration<br/>Settings (MFA / Vault) · Admin Ops"]
  end

  EDGE["Caddy 2.9 Reverse Proxy<br/>Auto-TLS · Security Headers · Unbuffered SSE"]

  subgraph API["FastAPI Service (scalper-api :8000)"]
    SC_API["Scalping & Studio Routers<br/>/api/bots · /orders · /risk · /exchanges · /ai · /studio"]
    OPT_API["Options Router<br/>/api/options/* + /api/options/stream (SSE)"]
    SHARED["Shared Infrastructure Only<br/>Auth/Session/CSRF/MFA · KeyRing AES-256-GCM · AuditLog · Structlog"]
  end

  subgraph RUNTIMES["Isolated Background Engines"]
    SC_ENG["scalper-engine (:9101)<br/>Coinbase/Alpaca/MT5 Feeds · 7 Scalping & Gold Strategies<br/>18-Check RiskEngine · ExchangeReconciler"]
    OPT_ENG["scalper-options-engine (:9103)<br/>DXLink & Account Streamers · 4 Options Strategies<br/>13-Check OptionsRiskEngine · OptionsReconciler · 16:05 ET Digest"]
    WRK["scalper-worker (:9102)<br/>366-Day Backtests · AI Agent Sweeps · ML Retrain<br/>Gap Repair · Studio 15m PSI Monitor · Retention"]
  end

  subgraph DATA["Persistence & In-Memory Bus"]
    PG[("PostgreSQL 16 + TimescaleDB<br/>Scalping & Studio (0001–0013) · Options (0014–0018)<br/>AI Vault, Agents, Gold & Journal (0019–0021)")]
    RD[("Redis 7.4 (AOF)<br/>md:* (Scalping) | options:* (Options)<br/>SSE Leases · Rate Limits · Worker Queue")]
  end

  subgraph VENUES["External Exchanges, Brokerages & MT5 Bridge"]
    CB_ALP["Coinbase · Alpaca<br/>& Managed mt5-bridge (noVNC :6080 / TLS :8443)"]
    OPT_BRK["tastytrade · Tradier<br/>& Interactive Brokers (IBKR)"]
  end

  UI --> EDGE --> API
  SC_API & OPT_API --> SHARED
  SC_API & SC_ENG & WRK <--> PG & RD
  OPT_API & OPT_ENG <--> PG & RD
  SC_ENG & SC_API <--> CB_ALP
  OPT_ENG & OPT_API <--> OPT_BRK
```

### Enforced Domain-Separation Invariants

1. **AST Compile-Time Import Firewall (`backend/tests/unit/test_options_domain_boundary.py`):**
   - Every Python module under `scalper/options/` is parsed via `ast` in CI and forbidden from importing `scalper.{strategies,risk,execution,paper,engine,backtest,exchanges,instruments,ml,studio,marketdata,indicators,accounting,worker}`, `scalper.domain`, or non-identity ORM models. Bidirectional assertions simultaneously forbid scalping packages from importing `scalper.options`.
2. **ML & Generative AI Zero-Order-Authority Firewall (`backend/tests/unit/test_options_m8_research_genai.py`):**
   - `scalper/options/research/` has zero import path to `scalper.options.oms`, `scalper.options.paper`, or `scalper.options.brokers`. Neither ML scores nor Generative AI outputs can bypass deterministic risk gates or submit orders.
3. **Disjoint Database & Redis State:**
   - All 27 options tables are prefixed `options_*` (migrations `0014`–`0018`). Zero scalping tables (`bots`, `bot_configs`, `orders`, `positions`, `trades`, `kill_switches`, `candles`) are shared or mutated by options trading. Redis keys are strictly partitioned (`options:md:*`, `options:ml:*`, `options:reconcile:*`, `options:sse:*`).
4. **Exact Decimal Financial Arithmetic:**
   - Every price, quantity, balance, Greek, fee, slippage figure, and P&L value uses Python `Decimal` and PostgreSQL `NUMERIC(38,18)` serialized over JSON as fixed-point strings (`DecimalStr`)—eliminating IEEE-754 floating-point drift.

---

## 3. Domain 1 — Multi-Asset Scalping & Spot Trading (Crypto, U.S. Equities & Spot Gold / MT5)

### Venues & Instrument Registry
- **Coinbase Advanced Trade (`scalper.exchanges.coinbase`):**
  - Supports multi-pair crypto spot trading (`BTC/USD`, `ETH/USD`, `SOL/USD`, and exchange-discovered spot pairs) with dynamic base/quote precision and minimum lot enforcement.
  - Authenticates via short-lived **Coinbase CDP ES256 JWTs**; automatically inspects key permissions on connection and **rejects any key with `can_transfer == true`**.
  - Streams live `ticker`, `market_trades`, `candles`, and `level2` order books over Coinbase Public WebSocket plus real-time order/fill updates over the authenticated `user` WebSocket.
- **Alpaca Markets (`scalper.exchanges.alpaca`):**
  - Supports U.S. Equities (`SPY`, `QQQ`, `AAPL`, `NVDA`, `MSFT`, etc.) across Paper (`paper-api.alpaca.markets`) and Live environments with regular-session market-hours gating and asset tradability checks.
- **Spot Gold (`XAU/USD`, `100 oz/lot`) & Managed MetaTrader 5 Desktop UI + Connected MT5 Execution (`scalper.exchanges.mt5`, `v0.9.0` – `v0.10.0`):**
  - Registers `mt5:XAU/USD` (`contract_multiplier = 100` troy oz/lot, `tick_size = 0.001`, `lot_size = 0.01` lot = `1` troy oz, `5%` initial margin) on a `24/5` FX/Commodity schedule across 8 timeframes (`1m`, `3m`, `5m`, `15m`, `30m`, `1h`, `4h`, `1d`) with live `scalper-engine` auxiliary market-data ingestion, on-demand candle/tick hydration, and initial-margin-aware small-account sizing (`$500` MT5 accounts trade `0.01` lot cleanly).
  - **Managed Multi-Arch `mt5-bridge` Container (`--profile mt5`):** Pairs a browser-accessible **MetaTrader 5 Desktop UI** (`noVNC` on `127.0.0.1:6080`, running native `arm64` Hangover `10.18` or `amd64` WineHQ `10.0`) with a SAN-TLS FastAPI Bridge Host (`:8443`, 16 MiB multi-chunk IPC framing, automatic `IOC`/`FOK`/`RETURN` `filling_mode` negotiation, and exact-volume FIFO `retail_hedging` `acct.margin_mode == 2` exit ticket attachment) plus 1-click **Link Bridge to Encrypted Vault** in `/dashboard/settings`.
  - **Direct Connected-MT5 Demo/Sandbox Execution, Shared-Account Concurrency & 1-Year (`366`-Day) Auto-Backfill Backtesting:** Multiple Gold strategies (`1m` `gold_velocity_scalper` + `5m` `smc_pro_v3`) can run concurrently on the same linked `SANDBOX` MT5 account via atomic PostgreSQL `ON CONFLICT DO UPDATE` balance snapshot upserts (`scalper.exchanges.snapshots.upsert_balance_snapshots`), executing and reconciling real Demo tickets directly on the connected MT5 terminal via `LiveBotRunner` (keeping `PRODUCTION` / `LIVE` locked behind `SCALPER_LIVE_TRADING_ENABLED=false`), while `/api/backtests` and `/dashboard/bots` (`7D / 30D / 90D / 1Y` presets) support full 366-day Gold backtesting with automatic chunked MT5 historical backfill and exact `100 oz/lot` margin accounting.

### Built-In Scalping & Intraday Strategies
1. **`ema_scalper` (v1):** `EMA 9/21` + macro `EMA 50` trend alignment, `RSI 14` exhaustion filter, `ATR 14` volatility scaling, rolling 60-bar `VWAP`, short-horizon momentum, volume surge ratio, Level-2 order-book bid/ask imbalance, breakeven stop ratchet, and a mandatory **net-edge gate** requiring expected take-profit to exceed `1.5x` round-trip maker/taker fees + spread + slippage.
2. **`crypto_momentum`:** Multi-instrument breakout and volume-expansion momentum engine tailored for liquid 24/7 crypto spot pairs (`BTC/USD`, `ETH/USD`, `SOL/USD`).
3. **`high_beta_breakout`:** Asymmetric range-expansion + `RVOL` breakout strategy with macro `EMA 50` trend gating and breakeven fee-coverage ratchets for high-beta pairs (`SOL/USD`, `ETH/USD`, `BTC/USD`).
4. **`equity_session_momentum`:** U.S. regular-trading-hours (`09:30–16:00 ET`) opening drive and intraday VWAP/EMA continuation strategy with intraday flatten rules.
5. **`smc_pro_v3` (`XAU/USD`, v3):** Institutional Smart Money Concepts v3.3 framework combining a causal 5-timeframe MTF alignment matrix (`5m`/`15m`/`1h`/`4h`/`1d`), confirmed swing pivots, `IDM` sweeps, `BOS`/`CHoCH` displacement strength, Cumulative Delta divergence, Order Blocks (`50%` CE) & Breakers, Fair Value Gaps, Liquidity Pool sweeps, Discount/Premium/`OTE` zones, 5-state adaptive Market Regime, ICT Silver Bullet windows, Liquidity Wall resistance filtering, `A+`/`A`/`B`/`C` composite grading, `TP1` breakeven lock, and ATR trailing stops.
6. **`gold_velocity_scalper` (`XAU/USD`, v1):** High-frequency `1m`/`5m` Spot Gold micro-scalper combining Bollinger-Keltner Volatility Squeeze Ignition (`squeeze_breakout`), Fast-EMA/VWAP Support-Pocket Pullbacks (`vwap_pullback`), and Compressed Micro-Box Breakouts (`range_box_breakout`) with `America/New_York` killzone filters, dollar-bounded ATR stops (`$1.80–$10.50/oz`), fast Breakeven + Fee Shield, and Velocity Chandelier ATR trailing.
7. **`gold_intraday` (`XAU/USD`, v1):** Multi-timeframe (`15m`/`1h` HTF confirmation + `5m`/`1m` execution) 8-setup Gold engine combining EMA trend following, breakout/retest, liquidity-sweep reversals, VWAP mean reversion, and London/New York session breakouts.

### Passive `post_only` Maker BUY Re-Pegging (`v0.9.0`)
- To prevent `post_only` maker BUY rejections when fast-moving markets tick down between candle close and submission, `BaseBotRunner.resolve_post_only_maker_buy_price` dynamically clamps resting maker BUY limits to `min(planned_limit_px, fresh_bid, fresh_ask - price_increment)` against the live L2 book and vetoes entries (`post_only_repeg_below_stop`) if a flash drop pushes the passive quote at or below `stop_price`.

### Synchronous 18-Check `RiskEngine` & Three-Stage Rollout
- **18-Check Pre-Trade `RiskEngine`:** Evaluates global/user/bot kill switches, live market-data freshness (`<= 15s`), maximum bid-ask spread (bps), slippage budget, per-trade capital % and notional caps, open-position concurrency, daily realized loss cap, peak-to-trough high-water-mark drawdown (`peak_equity_quote`), daily trade count cap, minimum calibrated AI confidence, fee-coverage viability, and unresolved `UNKNOWN` order holds.
- **Three-Stage Rollout:**
  1. **`paper` (Default):** Live market feed + realistic Level-2 order-book depth fills with maker/taker fees and slippage (**HYPOTHETICAL**).
  2. **`sandbox` (Exchange Order Preview):** Validates every candidate order against Coinbase's real `POST /api/v3/brokerage/orders/preview` endpoint and real account fee tier while simulating fills locally (**HYPOTHETICAL**; zero live orders placed).
  3. **`live` (Triple-Gated):** Requires `SCALPER_LIVE_TRADING_ENABLED=true`, all 8 automated preflight checks (`POST /api/bots/{id}/preflight`), TOTP MFA, and typed confirmation `"I UNDERSTAND LIVE TRADING RISKS"`. `ExchangeReconciler` continuously reconciles held balances and open orders, halting immediately on base-balance drift.

---

## 4. Domain 2 — Dedicated Options Day-Trading Environment (`scalper.options`)

### 4.1 Multi-Broker Integrations (`tastytrade`, `Tradier`, `Interactive Brokers`)

All brokerages implement the unified `BrokerAdapter` protocol (`scalper.options.brokers.base`), isolating strategy, contract-selection, risk, and OMS logic from broker-specific wire formats:

| Capability | tastytrade (`brokers.tastytrade`) | Tradier (`brokers.tradier`) | Interactive Brokers (`brokers.ibkr`) |
|---|---|---|---|
| **Environments** | Sandbox (`api.cert.tastyworks.com`) & Production (`api.tastyworks.com`) | Sandbox (`api.sandbox.tradier.com`) & Production (`api.tradier.com`) | Paper (`DU...` / `DF...`) & Production (`U...`) via Web API (`api.ibkr.com/v1/api`) or SSRF-guarded Client Portal Gateway |
| **Auth & Renewal** | OAuth2 `refresh_token` grant (`POST /oauth/token`) with automatic rotated token persistence in `KeyRing` | Bearer Access Token with optional OAuth `/oauth/refreshtoken` rotation | Bearer / Gateway Session Token + optional OAuth2 `/oauth2/api/v1/token`, `/iserver/auth/ssodh/init` prime & `/tickle` |
| **Balances & Cash Rules** | Net liquidating value, cash, derivative buying power, T+1 settled-cash estimate | Account balances, option buying power, cash vs. margin classification, T+1 settled cash | `/portfolio/{acct}/summary` clamping cash-account option buying power strictly to `settledcash` |
| **Chains & Greeks** | `GET /option-chains/{sym}/nested` + **DXLink WebSocket** (`Quote`, `Trade`, `Summary`, `Greeks`, `5m Candle`) | `GET /markets/options/expirations` & `/chains?greeks=true` (ORATS Greeks) + `/markets/timesales` | `/iserver/secdef/search`, `/strikes`, `/info` (`conid` <-> 21-char `OccSymbol`) + 2-pass `/iserver/marketdata/snapshot` |
| **Pre-Trade Dry-Run** | Mandatory `POST /accounts/{acct}/orders/dry-run` (`fee-calculation` + buying-power effect) | `POST /accounts/{acct}/orders` with `preview=true` | `POST /iserver/account/{acct}/orders/whatif` after mandatory market-data prime |
| **Live Order Lifecycle** | Single-leg limit `Buy to Open` / `Sell to Close`, replace (`PUT`), cancel (`DELETE`), **Account Streamer WS** push reconciliation | Single-leg limit `buy_to_open` / `sell_to_close` with `tag={client_order_id}`, replace, cancel, order/fill history | Single-leg limit `BUY` / `SELL` with `cOID={client_order_id}`, precautionary reply handler (hard-rejecting margin/short warnings), modify, cancel |

**Universal Broker Safety Rules:**
- API credentials/tokens are **never** hardcoded, logged, emailed, or returned to the browser after submission; write-only inputs clear immediately on connect.
- **Last-traded option prices are never treated as executable** across any broker—entries require a fresh two-sided `ask > 0` (`ask >= bid`) and exits require a fresh `bid > 0`.
- Network timeouts on live `POST /orders` **never** trigger automatic retries; timed-out orders transition to `UNKNOWN` and block new entries until resolved by `OptionsReconciler`.

### 4.2 Intraday Market Scanner & Interactive Options Chain Explorer

- **Options Market Scanner (`/dashboard/options/scanner`):**
  - Default watchlist (`IWM`, `SPY`, `QQQ`, `F`, `SOFI`, `XLF`, `SLV`, user-editable up to 30 underlyings).
  - Computes real-time underlying spot/mark, daily % change, intraday `VWAP`, `9 EMA`, `20 EMA`, `14 ATR`, relative volume (`RVOL`), support/resistance levels, breakout/retest signals, trend strength (`0–100`), and market regime.
  - Continuously archives underlying 5-minute OHLCV + traded volume bars into TimescaleDB (`options_underlying_bars`) alongside sub-second Redis (`options:md:*`) streaming.
- **Interactive Options Chain Explorer (`/dashboard/options/chain`):**
  - Rotating multi-symbol ATM/near-ATM strike discovery (up to 640 concurrent streaming option legs in DXLink FIFO cache) persisted to `options_market_quotes` (TimescaleDB hypertable).
  - Displays Calls and Puts side-by-side with `Bid`, `Ask`, `Mid`, `Last` (reference only), `Spread ($ / %)`, `Volume`, `Open Interest`, `IV`, `Delta`, `Gamma`, `Theta`, `Vega`, `Intrinsic Value`, `Extrinsic Value`, `Break-Even Price`, `DTE`, quote age, affordability badge, and per-contract risk eligibility reasons.
  - Filterable by expiration, max strike distance %, delta band, max debit, IV, volume, open interest, max spread %, and strategy/profile eligibility.

### 4.3 6-Factor Contract Selection Engine & Empirical Weight Calibrator

- **Hard Risk & Affordability Pre-Filter First:** Rejects any contract violating settled cash / buying power, `max_premium_per_trade`, `max_loss_per_trade`, DTE bounds, 0DTE ban, max spread %, or quote freshness before scoring.
- **Anti-Lottery Weighted Scorer (`scalper.options.selection.selector`):**
  - Configurable weights summing to `100%` (default: **Liquidity `20%`**, **Bid/Ask Spread `20%`**, **Strategy Alignment `20%`**, **Delta Suitability `15%`**, **Affordability `15%`**, **IV & Theta Suitability `10%`**).
  - **Anti-Penny & Fee-Drag Protection:** Delta suitability peaks near ATM / slightly ITM (`|delta| ~ 0.52`) and penalizes deep-OTM lottery tickets (`|delta| < 0.25`); affordability peaks inside `[preferred_premium_min, preferred_premium_max]` and applies an explicit **fee-drag multiplier** whenever round-trip commissions + clearing fees exceed `8%` of contract debit.
- **Empirical Walk-Forward Weight Calibrator (`POST /api/options/selection/weights/calibrate`):**
  - Optimizes the 6 weights across archived multi-strike `options_market_quotes` snapshots using a chronological 70% Train / 30% Out-of-Sample split (enforcing anti-lottery bounds `delta_suitability >= 10%` and `affordability <= 25%`). Manual weight edits automatically reset `empirically_validated` to `false` to preserve provenance honesty.

### 4.4 Options Strategy Engine, 5m Signal Deduplication & Execution Funnel

Four built-in versioned intraday strategies (`scalper.options.strategies.implementations`), each with immutable `OptionsStrategyVersion` history, independent timeframes (`1m`, `5m`, `15m`), custom underlyings, entry/exit parameters, and per-strategy P&L attribution:

1. **Strategy A — `vwap_breakout_retest`:** Price above/below intraday VWAP, `9 EMA` vs. `20 EMA` alignment, resistance breakout / support breakdown, controlled ATR retest hold, candle body confirmation, and `RVOL` confirmation.
2. **Strategy B — `opening_range_breakout` (ORB):** Configurable opening-range duration (e.g., `15m` / `30m`), breakout above ORH or breakdown below ORL, `RVOL` surge, and optional level retest confirmation.
3. **Strategy C — `momentum_pullback`:** Strong directional impulse + controlled retracement toward `9 EMA` / `VWAP` without trend invalidation, resuming on confirmation candle.
4. **Strategy D — `trend_continuation`:** Established intraday trend (`VWAP` + `9/20 EMA` spread + multi-bar ROC + `RVOL`) entering on continuation expansion.

- **Experimental Clone & Custom Workbench:** Users can create, edit, enable/disable, and clone strategies in the UI; experimental strategies are **hard-blocked in code** from live deployment until validated.
- **5m Candle Signal Deduplication & Pre-Chain Short-Circuit:** `options-engine` deduplicates emitted signals by `(strategy_id, underlying_symbol, direction, bar_ts)` and short-circuits with `outcome = "portfolio_limit_reached"` before live chain exploration whenever daily trade caps, open-position caps, daily loss limits, or the kill switch are active.
- **Signal-to-Order Execution Funnel (`GET /api/options/signals/diagnostics`):** Attributes every signal across `paper_order_submitted`, `portfolio_limit_reached`, `no_eligible_contract`, `ml_vetoed`, `risk_rejected`, and `fallback_rules_only`, ranking top rejection filters per underlying.

### 4.5 13-Check Deterministic `OptionsRiskEngine` & Automated Exit Manager

Independent of scalping `RiskEngine`, synchronous, pure (zero I/O—cannot fail open), and active regardless of whether any strategy or ML model is enabled:

1. `kill_switch` — Independent `options_kill_switches` (blocks `buy_to_open`; permits reduce-only `sell_to_close` <= held long contracts).
2. `broker_account_status` — Verifies active brokerage status and triple live authorization when in `LIVE` mode.
3. `order_structure` — Enforces single-leg (`leg_count == 1`), `limit` order type, positive limit price, no margin borrowing (`use_margin == False`), and `buy_to_open` / `sell_to_close` only (prohibits naked/uncovered short calls/puts, multi-leg spreads, market orders, and auto-exercise strategies).
4. `contract_eligibility` — Allowed underlying, allowed option right (`call`/`put`), active contract, `min_dte <= DTE <= max_dte`, and explicit `0DTE` block unless enabled.
5. `quote_freshness` — Two-sided quote (`bid > 0`, `ask > 0`, `ask >= bid`) within `max_quote_age_seconds`.
6. `bid_ask_spread` — Spread % of mid `<= max_spread_pct`.
7. `contract_quantity` — `1 <= quantity <= max_contracts` (and `<= held_contracts_for_symbol` on closes).
8. `premium_ceiling` — Total contract debit (`limit_price * 100 * qty`) `<= max_premium_per_trade`.
9. `estimated_fees` — Broker `dry-run` fee calculation (or configured commission + clearing fee schedule) sanity-checked against debit.
10. `max_possible_loss` — Planned stop risk + round-trip fees `<= max_loss_per_trade` (with automatic **Coherence Warning** in `max_debit_note` if `max_loss_per_trade` silently chokes `max_premium_per_trade`).
11. `available_cash_and_buying_power` — Enforces `T+1` **settled cash** (`settled_cash_only = true` to prevent cash-account good-faith violations) and derivative buying power `>= debit + open_fees`.
12. `daily_loss_and_streak` — Blocks new entries when `daily_realized_pnl <= -max_daily_loss` or `consecutive_losses >= max_consecutive_losses`.
13. `position_trade_limits_and_session` — Enforces `max_open_positions`, duplicate working-order prevention, `effective_max_trades_per_day` (optional `max_paper_trades_per_day` in `PAPER` soak; `LIVE` strictly enforces `max_trades_per_day`), NYSE/OPRA holiday & early-close (`12:45 ET`) calendar rules, and session entry/force-exit cutoffs.

**Automated Exit Evaluator (`scalper.options.risk.exits`):**
- Continuously evaluates open positions during open RTH market sessions (`session_state == "open"`, deduplicating active working close orders as of `v0.9.0`)—even if all strategies are disabled—across **% Profit Target**, **% Stop Threshold**, **Underlying Price Invalidation**, **Max Hold Duration**, **Forced EOD & Prior-Session Open Liquidation** (`15:45 ET` regular / `12:45 ET` early-close, plus immediate next-open flatten when `allow_overnight == false`), and **Manual Emergency Close / Close-All**.

### 4.6 Options Order Management System (OMS) & Real-Time Reconciler

- **Strict Order State Machine:** `pending_submit -> submitted -> accepted -> partially_filled -> filled | canceled | rejected | expired | unknown`.
- **Savepoint-Isolated Submissions & Connected Sandbox Routing (`v0.7.8`–`v0.9.0`):** `PAPER` orders automatically route to active connected `SANDBOX` broker accounts (`api.cert.tastyworks.com`) after mandatory `dry_run_order` (with resilient `TimeoutError` handling), while `db.begin_nested()` savepoints and `OptionsPaperBroker` orphan cleanup (`paper_orphaned_pending_canceled`) guarantee zero stranded `PENDING_SUBMIT` orders. Connected `PRODUCTION` accounts remain 100% blocked in `PAPER` mode.
- **HMAC-Signed Preview Gate:** Every manual and live order requires a recent `POST /api/options/orders/preview` token binding contract, action, quantity, limit price, risk verdict, and broker dry-run fees.
- **Pre-Persisted Idempotency:** Deterministic `client_order_id` persisted to PostgreSQL **before** any network socket call prevents duplicate submissions.
- **Event-Driven + 60s `OptionsReconciler`:** Combines tastytrade Account Streamer WebSocket push wakeups with 60-second REST sweeps to resolve `UNKNOWN` orders, sync partial fills, and set `scalper_options_position_discrepancies` / `scalper_options_unresolved_unknown_orders` gauges.

### 4.7 Isolated Options Paper Broker, Qualified Backtesting & Walk-Forward Tournament

- **Options Paper Broker (`scalper.options.paper.broker`):**
  - Simulates executable bid/ask fills (never mid or last), bid/ask spread, configurable slippage (bps), quote-size-aware partial fills, `$1.00` open / `$0.00` close commissions + clearing fees, `100x` multiplier, contract expiration settlement, `T+1` settled-cash rollovers, and **non-destructive capital-delta sync** (`sync_starting_capital`) whenever `starting_capital` is edited in Account Config.
- **Historical Chain Importer & Anti-Lookahead Backtester (`scalper.options.backtest`):**
  - CLI (`python -m scalper.options.backtest.importer`) and UI/HTTP (`POST /api/options/backtests/import-quotes`) ingest historical two-sided OPRA/vendor option quotes (`occ_symbol, ts, bid, ask, greeks`), rejecting crossed or `last`-only rows.
  - Decisions at bar `i` (`bars[:i+1]`) execute strictly on bar `i + 1` using real archived `options_underlying_bars` OHLCV+volume and `options_market_quotes` chains (`qualified_historical_chains`, `is_approximation = false`). When historical chains are absent, runs are quarantined as `approximation_synthetic` (`is_approximation = true`) in both UI banners and CSV/JSON export headers.
- **4-Strategy Purged Walk-Forward Tournament (`POST /api/options/backtests/tournament`):**
  - Evaluates 16 curated parameter + asymmetric exit-rule variants across all 4 strategies on a 70% Train / 30% Out-of-Sample split with embargo purge (`purge_bars`) and causal indicator warmup, ranking variants net of round-trip fee drag with 1-click **Promote to PAPER** (`enabled_live` remains `false`).

### 4.8 8-Gate Micro-Live Readiness Scorecard & Automated `16:05 ET` Post-Close RTH Digest

- **8-Gate Micro-Live Readiness Scorecard (`GET /api/options/readiness`):**
  1. `paper_trade_sample` (`>= 20` closed RTH paper options trades)
  2. `net_expectancy_after_fees` (positive net P&L and net expectancy after commissions & clearing fees)
  3. `daily_loss_discipline` (zero daily realized loss cap breaches)
  4. `empirical_weights_calibrated` (`ContractScoringWeights.empirically_validated == true`)
  5. `reconciliation_clean` (`0` position discrepancies and `0` unresolved `UNKNOWN` orders)
  6. `mfa_enabled` (TOTP 2FA enabled on operator account)
  7. `production_broker_validated` (validated `production` brokerage account connected)
  8. `server_live_flag` (`SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true`, plus typed confirmation `"I AUTHORIZE LIVE OPTIONS ORDERS"`)
- **Automated `16:05 ET` (`13:05 ET` Early-Close) Post-Close RTH Digest (`scalper.options.services.digest`):**
  - Runs idempotently 5 minutes after U.S. options close inside `options-engine` (and on-demand via `POST /api/options/readiness/digest`): rolls up daily `options_performance_snapshots`, recalibrates 6-factor scoring weights, evaluates active ML PSI/Brier health (auto-triggering a `PAPER` Champion/Challenger self-heal retrain if drifted), runs the 4-strategy walk-forward tournament on covered RTH archives, updates the 8-Gate Scorecard, persists a 14-session digest history, and emails a plain-text operator summary (zero secrets/tokens).

---

## 5. Domain 3 — AI/ML Research Lab, AI Trading Studio & Grounded Generative AI

### A. AI Trading Studio (`/dashboard/studio` — Crypto & Equities MLOps Workbench)
- **10-Section MLOps Workspace:** Projects, Datasets, Feature Sets, Strategy Builder, Walk-Forward Experiments (offloaded asynchronously to `scalper-worker`), Model Registry, Staged Deployments (Paper/Sandbox/Live approval), **15-Minute Diurnal PSI Feature & Prediction Drift Monitoring** with edge-triggered breach alerts, Grounded GenAI Research Copilot, and Dark/Light theme switcher.
- **Calibrated Pure-JSON Artifacts:** Cost-aware triple-barrier meta-labeling (`XGBoost` / `LogisticRegression`) with validation-only Isotonic/Platt probability calibration and SHA-256-verified pure JSON bundles (zero `pickle`/`joblib` deserialization risk).

### B. Options AI/ML Research Lab (`/dashboard/options/research` — Isolated Options ML & GenAI)
- **Purged Walk-Forward Time-Series Validation (`scalper.options.research.ml`):**
  - Supports 6 tasks (`breakout_probability`, `directional_movement`, `regime_classification`, `volatility_forecasting`, `entry_quality_scoring`, `contract_ranking`) and 4 algorithms (`logistic_regression`, `random_forest`, `lightgbm`, `xgboost`) over 8 causal intraday 5m features (`vwap_distance_pct`, `ema_9_20_spread_pct`, `relative_volume`, `atr_pct`, `roc_4_pct`, `bar_range_atr_ratio`, `candle_body_ratio`, `intraday_minute_norm`).
  - Automatically strips extended-hours flat bars to train and evaluate on pure Regular Trading Hours (`09:30–16:00 ET`) market structure, serializing pure JSON inference trees/weights + empirical reference quantiles.
- **Champion vs. Challenger Multi-Algorithm Auto-Retrainer (`POST /api/options/research/retrain-challenger`):**
  - Evaluates multiple challenger algorithms on identical purged CV folds from durable `options_underlying_bars` and promotes validated winners to **`PAPER` mode only** when OOS Brier beats the incumbent Champion by `min_brier_improvement` (or recovers a drifted Champion).
- **Continuous PSI Drift, Brier Calibration & Automatic Rule-Only Fallback (`scalper.options.research.monitoring`):**
  - Evaluates full-session (78-bar RTH) 5-bin Population Stability Index across features (`max_feature_psi <= 0.25`) and predictions (`prediction_psi <= 0.25`) plus realized trade-outcome Brier score.
  - If drift or miscalibration breaches thresholds, `options-engine` sets `scalper_options_ml_fallback_active = 1` and **automatically falls back to deterministic rule-only strategy quality** without halting `OptionsRiskEngine`.
- **Read-Only Grounded Generative AI Assistant (`POST /api/options/genai/query`):**
  - Produces cited market summaries, trade explanations, strategy affordability critiques, fee-drag reports, risk posture warnings, and natural-language history queries grounded strictly in PostgreSQL rows (`order_authority = "NONE — read-only advisory"`).

---

## 6. User Interface & 5-Domain Navigation Map

| Sidebar Section | Page | Route | Key Capabilities |
|---|---|---|---|
| **1. Scalping Trading** | Overview | `/dashboard` | Account equity, wallet balances (`USD_total`, `USD_available`, `BTC_total`), active bots, P&L summary, emergency kill switch |
| | Live Trading | `/dashboard/live` | Real-time TradingView candle chart, Level-2 order book, live tape, SSE ticker (`/api/stream`), risk status |
| | Gold Trading (`XAU/USD`) | `/dashboard/gold` | Multi-timeframe Spot Gold cockpit, 1-click connected-MT5 / Paper deployment for `smc_pro_v3`, `gold_velocity_scalper`, and `gold_intraday`, Smart Money Concepts & Gold AI analysis |
| | Bots & Backtest | `/dashboard/bots` | Multi-instrument bot creation, viable fee-tier presets, **366-day (`7D / 30D / 90D / 1Y`) backtest runner with MT5 auto-backfill**, 8-check live preflight & promotion modal |
| | Trade History | `/dashboard/trades` | Confirmed fills, per-trade fee & net P&L ledger, CSV/JSON audit export |
| **2. Options Trading** | Options Overview | `/dashboard/options` | Paper/Live mode banner, live SSE stream (`/api/options/stream`), balances, risk utilization, **8-Gate Readiness Scorecard**, **Post-Close RTH Digest**, Options Kill Switch |
| | Account & Risk Config | `/dashboard/options/account` | Cash/margin rules, capital, debit limits, loss caps, `max_paper_trades_per_day`, DTE/0DTE rules, session cutoffs, commissions, watchlist, coherence warnings |
| | Market Scanner | `/dashboard/options/scanner` | Real-time underlying VWAP, 9/20 EMA, RVOL, ATR, support/resistance, breakout signals, market regime |
| | Options Chain | `/dashboard/options/chain` | Two-sided Calls/Puts chain explorer, Greeks, IV, spread %, intrinsic/extrinsic, break-even, freshness & eligibility filters |
| | Contract Analysis | `/dashboard/options/selection` | 6-factor contract ranking breakdown, configurable scoring weights, **Empirical Walk-Forward Weight Calibrator** |
| | Trading Strategies | `/dashboard/options/strategies` | 4 built-in strategies + custom/cloned experimental workbench, immutable versions, **Signal-to-Order Execution Funnel & Attribution** |
| | Trade Execution | `/dashboard/options/execution` | Quick-trade ticket, HMAC preview + broker dry-run fee check, all 13 pre-trade risk check verdicts, explicit confirmation |
| | Open Positions | `/dashboard/options/positions` | Live mark-to-bid unrealized P&L, target/stop/invalidation/EOD rules, 1-click limit close & emergency close-all |
| | Order Management | `/dashboard/options/orders` | Working/historical orders, lifecycle event timeline, Account Streamer health bar, manual **Reconcile Broker** |
| | Risk Management | `/dashboard/options/risk` | Active 13-check posture, Options Kill Switch control, historical pre-trade risk event audit log |
| | Paper Trading | `/dashboard/options/paper` | Isolated paper cash, `T+1` settled vs. unsettled proceeds, slippage config, paper account reset |
| | Backtesting | `/dashboard/options/backtesting` | Historical OPRA CSV/JSONL quote importer, archive coverage badges, qualified vs. synthetic backtests, **4-Strategy Walk-Forward Tournament** + **Promote to PAPER** |
| | AI/ML Research | `/dashboard/options/research` | Purged walk-forward ML trainer, **Champion/Challenger Retrainer**, **PSI/Brier Drift & Rule-Only Fallback Monitor**, Grounded GenAI |
| | Trade Journal | `/dashboard/options/journal` | Setup/emotion tags, plan-adherence tracking, 1–5 rating, post-trade lessons linked to `options_trades` |
| | Performance Analytics | `/dashboard/options/performance` | Equity curve, win rate, profit factor, Sharpe, **Small-Account Fee-Drag Attribution**, per-strategy breakdown, `16:05 ET` daily snapshots |
| | Brokerage Settings | `/dashboard/options/brokerage` | Connect/validate/disconnect **tastytrade**, **Tradier**, and **Interactive Brokers**, account selector, triple-gated Live unlock |
| **3. AI/ML Research Lab** | AI Command Center | `/dashboard/ai-overview` | Unified active mode, Gold `XAU/USD` snapshot, Options watchlist, OpenAI/Gemini daily spend, risk utilization, candle-close sweep & emergency stop |
| | AI Trading Studio | `/dashboard/studio` | Multi-tab MLOps & AI Agent studio (Command Center, Gold Trading, AI Agents, Trade Journal, AI Strategy Comparison, Strategy Lab, Registry, Drift) |
| | AI Agents & Approvals | `/dashboard/agents` | Versioned 5-Agent CRUD (`gold_day_trading`, `options_trading`, `market_intelligence`, `strategy_evaluation`, `trade_review`) & 3-Mode Trade Approval Gateway |
| | Trade Journal & Reviews | `/dashboard/journal` | Auto-synced Spot/Gold/Options ledger (stored-data MFE/MAE & slippage), advisory `TradeReviewAgent` coaching & Without-AI vs. AI strategy comparison |
| | AI Provider Settings | `/dashboard/ai-providers` | Encrypted OpenAI & Google Gemini API key vault (`KeyRing`), live model discovery, RPM/daily/monthly USD spend caps & opt-in fallback |
| | AI Insights | `/dashboard/ai` | Calibrated meta-label model reliability curves, fold metrics, feature importances & background retrain jobs |
| **4. Market Intelligence** | Instruments & Markets | `/dashboard/instruments` | Exchange contract specs (tick/lot/fees/hours), cross-asset net P&L table, **Options Underlying Regime & Breakout Intelligence** |
| **5. System Administration** | Settings | `/dashboard/settings` | Exchange credential vault, TOTP 2FA QR enrollment & 8 single-use recovery codes, password & session management |
| | Admin Ops | `/dashboard/admin` | Role-gated operator console, system-wide kill switch, background worker & reconciliation diagnostics |

---

## 7. Database Architecture (PostgreSQL 16 + TimescaleDB, Migrations `0001`–`0021`)

All migrations are forward- and backward-tested in CI (`test_no_schema_drift` + `test_downgrade_and_upgrade_cycle`):

- **Core Identity, Scalping & AI Trading Studio (`0001`–`0013`):**
  - Identity & Security: `users` (Argon2id, TOTP secret, `mfa_recovery_hashes`, preferences), `user_sessions`, `email_tokens`, append-only `audit_logs`.
  - Venues & Market Data: `exchange_accounts`, `api_credentials` (`KeyRing`-encrypted), `exchange_balance_snapshots`, TimescaleDB hypertables `candles`, `market_trades`, `orderbook_snapshots`, `data_gaps`.
  - Scalping Execution & ML: `strategies`, `bots`, `bot_configs`, `kill_switches`, `strategy_signals`, `ai_predictions`, `model_versions`, `risk_events`, `orders`, `order_events`, `order_fills`, `positions`, `trades`, `trade_performances`, `paper_sessions`, `backtest_runs`, `backtest_trades`, `background_jobs`.
  - AI Trading Studio (`0012`): `studio_projects`, `studio_datasets`, `studio_feature_sets`, `studio_strategies`, `studio_experiments`, `studio_registered_models`, `studio_deployments`, `studio_monitoring_alert_configs`, `studio_genai_conversations`.
- **Isolated Options Trading Domain (`0014`–`0018` — 27 Additive `options_*` Tables):**
  - `0014_options_core`: `options_brokerages`, `options_brokerage_accounts`, `options_brokerage_credentials`, `options_account_snapshots`, `options_risk_profiles`, `options_kill_switches`, `options_watchlist_items`.
  - `0015_options_market`: `options_instruments`, `options_contracts` (canonical 21-char OSI `occ_symbol`), `options_market_quotes` (TimescaleDB hypertable, 1-day chunks, 2-day compression, 30-day retention).
  - `0016_options_trading`: `options_paper_accounts`, `options_strategies`, `options_strategy_versions`, `options_signals`, `options_orders`, `options_order_events`, `options_fills`, `options_positions`, `options_trades`, `options_risk_events`, `options_trade_journals`, `options_performance_snapshots`.
  - `0017_options_research`: `options_backtest_runs`, `options_backtest_results`, `options_ml_experiments`, `options_ml_models`, `options_model_deployments`.
  - `0018_options_underlying_bars`: `options_underlying_bars` (TimescaleDB hypertable storing durable intraday underlying OHLCV + traded volume + VWAP bars, 7-day compression, 90-day retention).
- **Multi-Provider AI Vault, Versioned AI Agents & Cross-Domain Trade Journal (`0019`–`0021`):**
  - `0019_ai_providers_and_agents`: `ai_provider_credentials` (`KeyRing` AES-256-GCM), `ai_provider_settings`, `ai_usage_records`, `ai_agents`, `ai_agent_versions`, `ai_agent_runs`, `ai_trade_decisions`, `ai_trade_reviews`.
  - `0020_seed_gold_intraday`: Seeds the 8-setup multi-timeframe `gold_intraday` strategy (`XAU/USD`).
  - `0021_trade_journal_entries`: `trade_journal_entries` synchronizing Spot, Gold, and Options closed trades with stored-data MFE/MAE, entry slippage (bps), and post-trade AI review linkage.

---

## 8. REST & SSE API Reference

All state-changing endpoints enforce cookie session auth, email verification, double-submit CSRF (`X-CSRF-Token`), Pydantic `extra="forbid"` request validation, and Redis sliding-window rate limits:

| Prefix | Representative Endpoints |
|---|---|
| `/api/auth/*` | `GET /csrf`, `POST /register`, `POST /verify-email`, `POST /login`, `POST /refresh`, `POST /logout`, `POST /mfa/setup`, `POST /mfa/enable`, `POST /mfa/disable` |
| `/api/exchanges/*` & `/api/instruments/*` | Exchange onboarding (`can_transfer` guard), **`GET/POST /api/exchanges/mt5-bridge/{status,link}`**, balance snapshots, multi-asset contract registry, `/api/performance/by-instrument` |
| `/api/bots/*`, `/api/orders/*`, `/api/risk/*` | Scalping bot CRUD, config versioning, backtests, 8-check `/preflight`, `/confirm-live`, global/user/bot kill switches, `/api/stream` (SSE) |
| `/api/ai/*`, `/api/trading/*`, `/api/journal/*` & `/api/studio/*` | Encrypted OpenAI/Gemini vault, versioned 5-Agent CRUD & candle-close sweeps, 3-Mode Trade Approval Gateway, cross-domain MFE/MAE Trade Journal, 10-domain Studio MLOps & 15m PSI drift |
| `/api/options/brokers/*` | `GET /supported`, `POST /connect` (`tastytrade`, `tradier`, `ibkr`), `POST /{id}/validate`, `POST /{id}/select-account`, `GET /{id}/balances`, `positions`, `transactions`, `POST /{id}/enable-live`, `disable-live` |
| `/api/options/scanner` & `/chains/*` | `GET /overview`, `GET/PUT /risk-profile`, `GET/PUT /watchlist`, `GET /scanner`, `GET /chains/{sym}/expirations`, `GET /chains/{sym}`, `POST /contracts/rank`, `GET/PUT /selection/weights`, `POST /selection/weights/calibrate` |
| `/api/options/strategies/*` & `/signals/*` | Strategy CRUD, `/clone`, `/enable`, `/disable`, `/promote`, `/promote-paper`, `/evaluate`, `GET /signals`, `GET /signals/diagnostics` |
| `/api/options/orders/*` & `/positions/*` | `POST /orders/preview` (HMAC + dry-run), `POST /orders`, `PUT /orders/{id}`, `DELETE /orders/{id}`, `POST /orders/reconcile`, `GET /positions`, `POST /positions/{id}/close`, `POST /positions/close-all`, `GET/POST/DELETE /kill-switch`, `GET/POST /paper/*` |
| `/api/options/backtests/*` & `/performance/*` | `POST /backtests/import-quotes`, `GET /backtests/quote-coverage`, `POST /backtests`, `POST /backtests/tournament`, `GET /backtests/{id}/export`, `GET/POST /journal`, `GET /performance`, `POST /performance/rollup` |
| `/api/options/research/*` & `/readiness/*` | `GET /research/features`, `GET/POST /research/experiments`, `GET /research/models`, `POST /research/models/{id}/deploy`, `GET /research/monitoring`, `POST /research/retrain-challenger`, `POST /genai/query`, `GET /readiness`, `GET /readiness/digests`, `POST /readiness/digest`, `GET /health`, `GET /stream` (SSE) |
| `/health/*` | `GET /health/live`, `GET /health/ready` (verifies PostgreSQL + Redis connectivity) |

---

## 9. Security, Cryptography & Operational Controls

- **Zero Browser Token Storage:** Authentication uses `HttpOnly`, `SameSite=Lax` (`Secure` in production) short-lived JWT access cookies + rotating SHA-256-hashed refresh sessions with automatic reuse detection and family revocation. Zero tokens or API keys are ever placed in `localStorage` or `sessionStorage`.
- **TOTP 2FA & Single-Use Recovery Codes:** Inline SVG QR enrollment (`RFC 6238`) with replay protection (`last_totp_step`) and 8 Argon2/SHA-256 hashed single-use recovery codes; mandatory before enabling live execution in either Scalping or Options.
- **AES-256-GCM Envelope Encryption (`KeyRing`):** Every exchange and brokerage credential record (`api_credentials` and `options_brokerage_credentials`) generates a unique 256-bit data-encryption key (DEK) wrapped by the versioned 32-byte `SCALPER_CREDENTIALS_MASTER_KEY`, supporting online key rotation via `SCALPER_CREDENTIALS_PREVIOUS_KEYS`.
- **SSRF & Input Hardening:** Strict URL validation on custom IBKR Gateway endpoints (blocking cloud metadata IPs, non-HTTPS schemes, and embedded credentials), double-submit CSRF verification, rate limiting across auth/order/broker routes, and pure-JSON ML serialization (no `pickle`).
- **Container Hardening (`docker-compose.yml` & `docker-compose.prod.yml`):** Non-root UID `10001` (`scalper`), `read_only: true` root filesystems, `cap_drop: [ALL]`, `no-new-privileges:true`, segmented `internal` (`internal: true`), `edge`, and `egress` Docker networks, and blocked public `/metrics` (`HTTP 403` at Caddy).

---

## 10. Observability, Prometheus Alerts & Grafana Dashboards

- **4 Prometheus Scrape Targets (`infra/prometheus/prometheus.yml`):** `api:8000`, `engine:9101`, `worker:9102`, and `options-engine:9103`.
- **22 Automated Alert Rules (`infra/prometheus/alerts.yml`):**
  - *Core & Scalping (10 rules):* `ScalperEngineDown`, `ScalperApiDown`, `ScalperWorkerDown`, `MarketDataFeedStale`, `EmergencyKillSwitchActivated`, `BalanceReconciliationDriftHalt`, `ExchangeReconciliationUnreachable`, `UncertainOrderSubmissionDetected`, `ApiHigh5xxRate`, `WorkerMaintenanceJobFailing`.
  - *AI Trading Studio & LLM Provider Governance (5 rules):* `StudioModelFeatureDriftHigh`, `StudioModelPredictionDriftHigh`, `StudioModelInferenceErrorCritical`, `StudioMonitoringSweepFailing`, `AIProviderHighFailureRate`.
  - *Options Trading & ML Drift (7 rules):* `OptionsEngineDown`, `OptionsRiskHaltTriggered`, `OptionsBrokerErrorSpike`, `OptionsPositionDiscrepancyDetected`, `OptionsUnresolvedUnknownOrder`, `OptionsMlDriftRuleOnlyFallbackActive`, `OptionsMlBrierCalibrationDegraded`.
- **3 Provisioned Grafana Dashboards (`infra/grafana/dashboards/`):**
  1. `scalper-overview.json` — Scalping engine, market-data latency, risk rejections, and Coinbase reconciliation.
  2. `scalper-studio-mlops.json` — AI Trading Studio deployments, diurnal PSI drift, and inference telemetry.
  3. `scalper-options-trading.json` (12 panels) — `options-engine` / DXLink / Account Streamer status, position discrepancies & `UNKNOWN` orders, Options ML PSI/Brier/Rule-Only Fallback gauges, 5m Signal-to-Order Funnel, 13-Check Rejections, Automated Exits, 5m Bar Archival, and `16:05 ET` Post-Close Digests.

---

## 11. Quick Start (Compose Deployment CLI, Podman / Docker & Bare-Metal)

### Option A — 1-Command Compose Deployment CLI (`./scripts/scalper-deploy.sh` & `Makefile`, Recommended)

Scalper includes a zero-dependency deployment CLI (`./scripts/scalper-deploy.sh`) and root `Makefile` that auto-detect **Docker Compose** or **Podman Compose**, bootstrap `0600` cryptographic secrets (including a validated 32-byte AES-256-GCM `KeyRing` master key while enforcing `SCALPER_LIVE_TRADING_ENABLED=false` and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false`), validate `compose config` schemas, and launch the full 11–12 container stack:

```bash
# 1. Standard 11-container local stack (Crypto, Equities, Options, AI Studio, Grafana, Mailpit):
./scripts/scalper-deploy.sh --env dev init
./scripts/scalper-deploy.sh --env dev up
# (Or via Makefile:  make init && make up)

# 2. Full 12-container stack INCLUDING Managed MetaTrader 5 Desktop (noVNC :6080) + TLS Gold Bridge (:8443):
./scripts/scalper-deploy.sh --env dev --mt5 init
./scripts/scalper-deploy.sh --env dev --mt5 up
# (Or via Makefile:  make init-mt5 && make up-mt5)

# 3. Low-memory hosts / Podman VMs (<= 4 GB RAM — builds images sequentially one service at a time):
./scripts/scalper-deploy.sh --env dev --mt5 --low-mem up
# (Or via Makefile:  make up-mt5 LOW_MEM=1)

# 4. Verify live readiness across Postgres, Redis, FastAPI, Scalping/Options Engines, Worker & MT5:
./scripts/scalper-deploy.sh --mt5 health
# (Or via Makefile:  make health MT5=1)
```

<details>
<summary><strong>Direct Raw Docker / Podman Compose Invocation (Manual Alternative)</strong></summary>

```bash
cp .env.example .env              # set strong POSTGRES_PASSWORD, REDIS_PASSWORD, GRAFANA_ADMIN_PASSWORD
cp env/local.env.example env/local.env

# Launch with Docker Compose (or replace `docker` with `podman`):
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

# Optional: include the Managed MetaTrader 5 Desktop UI (noVNC) + TLS Gold Bridge container:
# (Set MT5_BRIDGE_TOKEN >= 16 chars and MT5_VNC_PASSWORD >= 8 chars in .env first)
docker compose --profile mt5 -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```
</details>

| Local Endpoint | URL / Port | Purpose |
|---|---|---|
| **Web Application** | http://localhost:3000 | All 5 domains (Scalping & Gold, Options Trading, AI/ML Studio, Markets, Admin) |
| **FastAPI Readiness** | http://localhost:8000/health/ready | TimescaleDB + Redis readiness probe |
| **Options Subsystem Health** | http://localhost:8000/api/options/health | Live flags, market session, DXLink cache, Account Streamer & Reconciler status |
| **OpenAPI / Swagger** | http://localhost:8000/api/docs | Interactive REST schema explorer (non-production environments) |
| **MT5 Desktop UI (`noVNC`)** | http://127.0.0.1:6080 | Browser-based MetaTrader 5 terminal when launched with `--profile mt5` |
| **Mailpit Web UI** | http://localhost:8025 | Local email inbox (verification links, MFA notices, `16:05 ET` Options RTH Digests) |
| **Grafana** | http://localhost:3001 | Pre-provisioned Scalping, Studio MLOps, and 12-panel Options dashboards |
| **Prometheus** | http://localhost:9090 | Scrape targets & 22 safety/drift/AI alert rules |

### Option B — Bare-Metal Local Development (`uv` + `pnpm`)

```bash
# 1. Backend (Python 3.12 via uv)
cd backend
uv sync
scripts/dev-postgres.sh start
export SCALPER_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper
uv run alembic upgrade head

uv run uvicorn scalper.api.main:app --reload      # Terminal 1: FastAPI (:8000)
uv run python -m scalper.engine                   # Terminal 2: Scalping Engine (:9101)
uv run python -m scalper.options.engine           # Terminal 3: Options Engine (:9103)
uv run python -m scalper.worker                   # Terminal 4: Maintenance Worker (:9102)

# 2. Frontend (Node 22 + pnpm)
cd ../frontend
pnpm install
pnpm dev                                          # Terminal 5: Next.js UI (http://localhost:3000)
```

---

## 12. Compose Deployment CLI, Operator Utilities, Testing Suite & Production Deployment

### A. Docker / Podman Compose Deployment CLI (`./scripts/scalper-deploy.sh` & `Makefile`)

`./scripts/scalper-deploy.sh` (Bash 3.2+ compatible on macOS & Linux) accepts global flags (`--env dev|prod`, `--mt5`, `--runtime auto|docker|podman`, `--low-mem`, `--dry-run`) before any subcommand. Run `./scripts/scalper-deploy.sh --help` or `make help` for inline help:

| CLI Command | `Makefile` Shortcut | Operational Behavior |
|---|---|---|
| `./scripts/scalper-deploy.sh --env dev [--mt5] init [--force]` | `make init` / `make init-mt5` | Creates `0600` `.env` + `env/local.env` with fresh `openssl` secrets & 32-byte AES master key (`live` flags forced `false`) |
| `./scripts/scalper-deploy.sh --env prod init --domain app.yourdomain.com` | `make init-prod DOMAIN=app.yourdomain.com` | Creates `0600` `.env` + `env/production.env`, configures domain CORS/base URL, and enforces `live` flags `false` |
| `./scripts/scalper-deploy.sh [--env dev\|prod] [--mt5] preflight` | `make preflight` / `make preflight-prod` | Validates runtime, non-placeholder secrets, 32-byte Base64 master key, MT5 secrets, `vm.overcommit_memory`, and `compose config -q` |
| `./scripts/scalper-deploy.sh [--env dev\|prod] [--mt5] [--low-mem] up [svc...]` | `make up` / `make up-mt5` / `make prod-up` | Runs `preflight`, builds images (sequentially under `--low-mem`), starts detached stack, and prints service URLs |
| `./scripts/scalper-deploy.sh [--low-mem] build [--no-cache] [svc...]` | `make build` / `make build-low-mem` | Rebuilds container images (prevents parallel Next.js + Python OOM on `<= 4 GB` VPSes under `--low-mem`) |
| `./scripts/scalper-deploy.sh restart [svc...]` | `make restart SERVICES="api engine"` | Restarts stateless services (`api`, `engine`, `options-engine`, `worker`, `frontend`) while preserving DB/Redis/MT5 sessions |
| `./scripts/scalper-deploy.sh migrate [revision]` | `make migrate` | Runs `alembic upgrade <revision>` (`head` by default) inside the hardened one-shot `migrate` service |
| `./scripts/scalper-deploy.sh --env prod [--mt5] upgrade [--skip-backup]` | `make prod-upgrade` | Runs `preflight`, creates a pre-upgrade DB + ML backup, rebuilds images, runs `alembic upgrade head`, rolls containers, and runs `health` |
| `./scripts/scalper-deploy.sh status` | `make status` | Displays active overlay/profile, both `SCALPER_*_LIVE_TRADING_ENABLED` master switches, and `compose ps` |
| `./scripts/scalper-deploy.sh [--mt5] health` | `make health` | Probes Postgres (`pg_isready`), Redis (`PONG`), `api` (`/health/ready` & `/api/options/health`), `:9101/:9102/:9103/metrics`, and `mt5-bridge` |
| `./scripts/scalper-deploy.sh logs [-f] [--tail N] [svc...]` | `make logs SERVICES="engine" TAIL=100` | Tails or follows structured container logs |
| `./scripts/scalper-deploy.sh cli <args...>` | `make cli ARGS="backfill --days 7"` | Executes `python -m scalper.cli <args...>` inside the running `api` container |
| `./scripts/scalper-deploy.sh import-options-quotes <file>` | — | Streams a `> 2 MB` host OPRA/vendor quote archive into `api:/tmp`, runs `scalper.options.backtest.importer`, and cleans `/tmp` |
| `./scripts/scalper-deploy.sh backup [--allow-unencrypted]` | `make backup` | Dumps `postgres` (`pg_dump -Fc -Z 6`) over internal compose network, verifies `pg_restore --list` TOC, bundles ML models + `.sha256` (and encrypts with `age` when `AGE_RECIPIENT` is set) |
| `./scripts/scalper-deploy.sh restore <archive> --confirm` | — | Verifies mandatory `.sha256` checksum (and decrypts `.tar.age` via `AGE_IDENTITY_FILE`) before restoring into compose `postgres` |
| `./scripts/scalper-deploy.sh down [--volumes --confirm-wipe]` | `make down` | Stops stack gracefully (`20s` engine drain); refuses persistent volume deletion unless `--volumes --confirm-wipe` are both passed |

### B. Python Market-Data, Backtest & Options Importer CLIs

```bash
# Via Compose Deployment CLI (executes inside running `api` container):
./scripts/scalper-deploy.sh cli backfill --symbol BTC/USD --interval 1m --days 30
./scripts/scalper-deploy.sh cli find-gaps --symbol BTC/USD --hours 24
./scripts/scalper-deploy.sh cli repair-gaps --symbol BTC/USD --hours 24
./scripts/scalper-deploy.sh cli backtest --days 7 --maker-rate 0.0005 --taker-rate 0.0010
./scripts/scalper-deploy.sh cli train-model --days 30 --algorithm xgboost --calibration auto
./scripts/scalper-deploy.sh import-options-quotes /path/to/opra_quotes.csv --format csv --source opra_csv

# Or directly in a bare-metal `backend/` uv environment:
python -m scalper.cli backfill --symbol BTC/USD --interval 1m --days 30
python -m scalper.options.backtest.importer --file /path/to/opra_quotes.csv --format csv --source opra_csv
```

### C. Automated Test & Security Suite (`700+` Automated Tests)

```bash
# Backend: Ruff lint/format, strict mypy, 520+ unit tests (incl. AST domain boundary, MT5 bridge & deploy CLI),
# and 150+ PostgreSQL/TimescaleDB integration + Alembic downgrade/upgrade tests
cd backend
uv run ruff check src tests alembic
uv run ruff format --check src tests alembic
uv run mypy
TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:5434/scalper_options_test uv run pytest -q
COINBASE_CONTRACT_TESTS=1 uv run pytest tests/contract

# Frontend: TypeScript typecheck, 49 Vitest UI & security tests (17 files), Next.js standalone build, and dependency audit
cd ../frontend
pnpm typecheck && pnpm test && pnpm build && pnpm audit
```

### D. Hardened Production Deployment & Zero-Downtime Rolling Upgrades

Review **[docs/operations/DEPLOYMENT.md](docs/operations/DEPLOYMENT.md)**, **[docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md](docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md)**, and **[docs/options-operations-runbook.md](docs/options-operations-runbook.md)** prior to cloud deployment:

```bash
# 1. Bootstrap 0600 secrets + 32-byte AES-256-GCM master key (live trading remains OFF):
./scripts/scalper-deploy.sh --env prod init --domain app.yourdomain.com
# Edit env/production.env to fill in SMTP settings (SCALPER_SMTP_HOST, SCALPER_EMAIL_FROM, etc.)

# 2. Validate production preflight, build (add --low-mem on <= 4 GB VPS, --mt5 for Gold MT5 Bridge), and launch:
./scripts/scalper-deploy.sh --env prod preflight
./scripts/scalper-deploy.sh --env prod up
./scripts/scalper-deploy.sh --env prod health

# 3. Subsequent release upgrades (pre-upgrade backup + image build + Alembic migrate + rolling reload + health check):
git fetch --tags && git checkout <release-tag>
AGE_RECIPIENT="age1..." ./scripts/scalper-deploy.sh --env prod upgrade
```

Both `SCALPER_LIVE_TRADING_ENABLED=false` and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false` remain off by default on initial deployment so you can run an always-on cloud `PAPER` soak before completing the live preflight and 8-Gate Options Readiness Scorecard.

---

## 13. Documentation Index (MkDocs Material)

Scalper includes a full **MkDocs Material** documentation site configured in [`mkdocs.yml`](mkdocs.yml) and validated via `mkdocs build --strict` in CI (`.github/workflows/docs.yml`):

```bash
pip install -r docs/requirements.txt
mkdocs serve -a 127.0.0.1:8001   # Live preview at http://127.0.0.1:8001
mkdocs build --strict            # Static HTML build into ./site
```

- **Getting Started & Architecture:**
  - **[Documentation Home](docs/index.md)** · **[Installation & Quick Start](docs/getting-started/installation.md)** · **[Environment & Configuration](docs/getting-started/configuration.md)** · **[Onboarding & 5-Domain UI Tour](docs/getting-started/onboarding-and-tour.md)** · **[Comprehensive User & Operator Guide](docs/USER_GUIDE.md)**
  - **[System Overview & 4-Layer Domain Isolation](docs/architecture/system-overview.md)** · **[Database Schema & Migrations (`0001`–`0021`)](docs/architecture/database-schema.md)** · **[Multi-Instrument Spot & Equities Architecture](docs/multi-instrument-architecture.md)** · **[ADR-001: Exchange Selection](docs/adr/ADR-001-exchange-selection.md)**
- **Domain Deep Dives (Scalping, Options & AI/ML):**
  - **[Scalping Venues & Market Data](docs/scalping/venues-and-market-data.md)** · **[Scalping Strategies, Indicators & Regime Filters](docs/scalping/strategies-and-indicators.md)** · **[18-Check Risk Engine, OMS & 30s Reconcilers](docs/scalping/risk-execution-and-reconciliation.md)**
  - **[Options Trading Module Architecture](docs/options-trading-architecture.md)** · **[Multi-Broker Adapters & Connected Sandbox Routing](docs/options/brokers-and-sandbox-routing.md)** · **[Scanner, Chains & 6-Factor Contract Selection](docs/options/scanner-chains-and-selection.md)** · **[Options Strategies, 13-Check Risk & OMS](docs/options/strategies-risk-and-oms.md)** · **[Paper Broker, Qualified Backtesting & 8-Gate Readiness](docs/options/paper-backtesting-and-readiness.md)**
  - **[AI Trading Studio Architecture](docs/ai-trading-studio-architecture.md)** · **[ML Experimentation](docs/ml-experimentation-guide.md)** · **[Model Training](docs/model-training-guide.md)** · **[Strategy Lab](docs/strategy-development-guide.md)** · **[Model Deployment](docs/model-deployment-guide.md)** · **[Model Monitoring](docs/model-monitoring-guide.md)** · **[GenAI Studio Guide](docs/genai-studio-guide.md)** · **[AI Providers Vault & Budgets](docs/ai-ml/ai-providers-and-settings.md)** · **[AI Agents & Approval Gateway](docs/ai-ml/ai-agents-and-approval-gateway.md)** · **[Trade Journal & AI Strategy Comparison](docs/ai-ml/trade-journal-and-ai-comparison.md)** · **[Spot Gold (XAU/USD) & MT5 Bridge](docs/scalping/gold-trading-and-mt5.md)** · **[Options AI/ML Research & Drift Fallback](docs/ai-ml/options-ml-and-genai.md)** · **[Developer Guide](docs/DEVELOPER_GUIDE.md)**
- **API, CLI, Observability & Production Runbooks:**
  - **[REST & SSE API Reference](docs/reference/api-reference.md)** · **[CLI Utilities & Automated Test Suite](docs/reference/cli-and-testing.md)** · **[Observability, Metrics & 22 Alerts](docs/reference/observability-and-metrics.md)** · **[Release Changelog (`v0.1.0`–`v0.10.0`)](docs/reference/changelog.md)**
  - **[Linux VPS / Cloud Deployment Guide](docs/operations/DEPLOYMENT.md)** · **[Options Operations, Deployment & Rollback Runbook](docs/options-operations-runbook.md)** · **[Security Architecture & Key Rotation](docs/operations/SECURITY_AND_KEY_ROTATION.md)** · **[Tenant Isolation & Python Sandbox](docs/security-and-code-execution.md)** · **[Backup & Verified Disaster Recovery](docs/operations/BACKUP_AND_RECOVERY.md)** · **[Incident Runbooks & Live Go-Live Checklist](docs/operations/RUNBOOKS_AND_LIVE_CHECKLIST.md)** · **[Risk Disclosure](docs/RISK_DISCLOSURE.md)**
