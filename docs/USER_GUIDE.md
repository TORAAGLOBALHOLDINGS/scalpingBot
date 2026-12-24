# Scalper — Comprehensive User & Operator Guide

> **Important Risk & Non-Custodial Disclosure**
> - **No Guaranteed Profits:** Cryptocurrency trading—especially short-horizon scalping—carries substantial risk of financial loss. Exchange fees, bid-ask spreads, slippage, and regime shifts frequently erase gross price movement. Nothing in this software or documentation promises, implies, or guarantees profits.
> - **Hypothetical Simulation Results:** All metrics produced in **Paper Trading**, **Coinbase Sandbox Order-Preview**, and **Historical Backtesting** are **HYPOTHETICAL**. Simulated fills have inherent limitations and do not represent real exchange queue priority or live liquidity.
> - **Non-Custodial By Design:** Your funds remain 100% in your own Coinbase account. Scalper never holds customer deposits, never generates wallets, never asks for seed phrases, and **refuses** any API key that has transfer/withdrawal permission enabled (`can_transfer == true`).
> - **Live Trading Disabled By Default:** Real-money order placement is turned **OFF** by default across both `SCALPER_LIVE_TRADING_ENABLED=false` (Scalping & Gold) and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false` (Options) and cannot be used unless all domain safety gates (operator environment flag, automated preflight/readiness gates, TOTP 2FA, and explicit user risk confirmation phrase) are satisfied.

> **Multi-Domain Platform Note (`v0.10.0`):** In addition to the core Coinbase BTC/USD walkthrough below, Scalper now encompasses **Multi-Pair Crypto (`ETH/USD`, `SOL/USD`) & Alpaca U.S. Equities**, **Spot Gold (`XAU/USD`, `100 oz/lot`) with `smc_pro_v3` & `gold_velocity_scalper`, Connected MT5 Account Execution, 1-Year (`366`-Day) Auto-Backfill Backtesting & Managed Browser MT5 Desktop UI (`--profile mt5`, `noVNC` + 1-click Vault Link)** — see [Spot Gold & MT5 Bridge](scalping/gold-trading-and-mt5.md), the **Isolated Options Day-Trading Module (`scalper.options`)** — see [Options Architecture](options-trading-architecture.md), and **Encrypted OpenAI/Gemini AI Agents, 3-Mode Approval Gateway & Automatic Trade Journal** — see [AI Agents & Approval Gateway](ai-ml/ai-agents-and-approval-gateway.md).

---

## Table of Contents

1. [Platform Overview & Three-Stage Rollout](#1-platform-overview--three-stage-rollout)
2. [Starting & Stopping the Local Stack (Podman / Docker)](#2-starting--stopping-the-local-stack-podman--docker)
3. [Account Onboarding, Email Verification & Two-Factor Auth (2FA)](#3-account-onboarding-email-verification--two-factor-auth-2fa)
4. [Dashboard Tour (All 6 Pages & Header Controls)](#4-dashboard-tour-all-6-pages--header-controls)
5. [Stage 1: Creating & Running Your First Paper Trading Bot](#5-stage-1-creating--running-your-first-paper-trading-bot)
6. [Running Net-After-Cost Historical Backtests](#6-running-net-after-cost-historical-backtests)
7. [Strategy Rules, Parameters & `NoTradeReason` Reference](#7-strategy-rules-parameters--notradereason-reference)
8. [Understanding the 18-Check Risk Engine & Emergency Kill Switch](#8-understanding-the-18-check-risk-engine--emergency-kill-switch)
9. [Training & Using the Calibrated AI Signal Filter](#9-training--using-the-calibrated-ai-signal-filter)
10. [Connecting Coinbase Advanced Trade (Non-Custodial CDP Keys)](#10-connecting-coinbase-advanced-trade-non-custodial-cdp-keys)
11. [Stage 2: Running Coinbase Sandbox Order-Preview Mode](#11-stage-2-running-coinbase-sandbox-order-preview-mode)
12. [Stage 3: Triple-Gated Live Trading Activation](#12-stage-3-triple-gated-live-trading-activation)
13. [Command-Line Interface (CLI) Reference](#13-command-line-interface-cli-reference)
14. [Monitoring, Logs, Backups & Maintenance](#14-monitoring-logs-backups--maintenance)
15. [Troubleshooting & Frequently Asked Questions](#15-troubleshooting--frequently-asked-questions)

---

## 1. Platform Overview & Three-Stage Rollout

Scalper is a modular **BTC/USD spot** research, simulation, and execution platform built around **Coinbase Advanced Trade**. Every trading signal passes through an identical pipeline across backtesting, paper trading, sandbox validation, and live trading:

```mermaid
flowchart LR
    MD["Live Coinbase WS Feed<br/>BTC/USD Candles + L2 Book"] --> STRAT["EmaScalper v1<br/>Trend · RSI · VWAP · ATR · Cost Gate"]
    STRAT --> AI["Optional Calibrated AI Filter<br/>P(Net TP > Costs) >= Threshold"]
    AI --> SIZER["Fixed-Fraction Sizer<br/>Product Tick / Step / Min Notional"]
    SIZER --> RISK["In-Process 18-Check RiskEngine<br/>+ Kill Switch Veto"]
    RISK --> OM["Write-Ahead OrderManager<br/>Deterministic client_order_id"]
    OM --> ADAPTER["PaperExchange | SandboxPreview | Coinbase Live"]
    ADAPTER --> LEDGER["Confirmed-Fill Decimal Ledger<br/>Orders · Fills · Positions · Net P&L"]
```

### Mandatory Progression Stages

| Stage | Mode | Market Data | Order Validation | Order Execution | Real Money at Risk? |
|---|---|---|---|---|---|
| **Stage 1** | `paper` | Live Coinbase public WebSocket | Local `BTC/USD` product precision & notional rules | Simulated locally by walking live L2 order-book depth + fees + extra slippage | **No** (**HYPOTHETICAL**) |
| **Stage 2** | `sandbox` | Live Coinbase public WebSocket | **Real Coinbase `POST /orders/preview`** against your connected account & real fee tier | Simulated locally via `PaperExchange` (no order is placed on Coinbase) | **No** (**HYPOTHETICAL**) |
| **Stage 3** | `live` | Live Coinbase public WebSocket | 8-check preflight + 18-check `RiskEngine` | Real `POST /orders` + private `user` WS + 30s REST `ExchangeReconciler` (exchange is truth) | **Yes** (Triple-gated, disabled by default) |

---

## 2. Starting & Stopping the Local Stack (Podman / Docker)

### Prerequisites
- **Podman** (`podman machine start` + `podman compose`) or **Docker Desktop / OrbStack** (`docker compose`).
- `.env` and `env/local.env` configured in the repository root.

### First-Time Environment Setup
If you have not already created `.env` and `env/local.env`:

```bash
cp .env.example .env
cp env/local.env.example env/local.env
```

Edit `.env` and set strong URL-safe alphanumeric passwords (`openssl rand -hex 24`) for `POSTGRES_PASSWORD` and `REDIS_PASSWORD`.

> **Tip (Local Email Delivery via Mailpit):** In `env/local.env`, `SCALPER_EMAIL_BACKEND` defaults to `console` (which prints verification and password-reset tokens into the `scalper-api-1` logs). If you prefer viewing clickable HTML emails in the Mailpit web inbox (`http://localhost:8025`), set `SCALPER_EMAIL_BACKEND=smtp` in `env/local.env` (`SCALPER_SMTP_HOST=mailpit` and `SCALPER_SMTP_PORT=1025` are already preconfigured).

### Start the Full Stack

```bash
# Using Podman:
podman compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

# Or using Docker:
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

### Local Service Endpoints

| Service | Container Name | Local URL / Port | Purpose |
|---|---|---|---|
| **Web Dashboard** | `scalper-frontend-1` | http://localhost:3000 | Dark trading UI (proxies `/api/*` to `api:8000`) |
| **FastAPI Backend** | `scalper-api-1` | http://localhost:8000 | REST API, SSE `/api/stream`, `/health/ready` |
| **Swagger / OpenAPI** | `scalper-api-1` | http://localhost:8000/api/docs | Interactive API explorer (disabled in `production`) |
| **Mailpit Web Inbox** | `scalper-mailpit-1` | http://localhost:8025 | Local email viewer for verification & reset links |
| **TimescaleDB (PG16)** | `scalper-postgres-1` | `127.0.0.1:5434` (`-> 5432`) | Authoritative ledger & market-data hypertables |
| **Redis 7.4** | `scalper-redis-1` | `127.0.0.1:6379` | Live `md:*` market cache, rate limits, heartbeats |
| **Trading Engine** | `scalper-engine-1` | internal (`:9101/metrics`) | Live Coinbase WS ingestion + bot execution + reconciler |
| **Maintenance Worker** | `scalper-worker-1` | internal (`:9102/metrics`) | AI outcome scoring, 1m gap repair, data retention |

### Check Health & Stop the Stack

```bash
# Verify all 7 running containers report (healthy):
podman ps --filter "name=scalper-"
curl -fsS http://localhost:8000/health/ready

# Stop containers (preserving TimescaleDB and Redis volumes):
podman compose -f docker-compose.yml -f docker-compose.dev.yml down
```

---

## 3. Account Onboarding, Email Verification & Two-Factor Auth (2FA)

### Step 1 — Register Your Account
1. Open http://localhost:3000/register in your browser.
2. Enter an optional **Display Name**, your **Email Address**, and a **Password** (minimum **12 characters**; hashed server-side with Argon2id).
3. Read and check the **non-custodial & hypothetical performance risk disclosure**, then click **Create Account**.

### Step 2 — Verify Your Email Address
Bot creation, backtesting, and exchange API connections require a verified email (`VerifiedUser` guard).
1. Retrieve your verification token:
   - **If `SCALPER_EMAIL_BACKEND=console` (default in `local.env`):** Run:
     ```bash
     podman logs scalper-api-1 | grep -i "verify-email"
     ```
     Copy either the full `http://localhost:3000/verify-email?token=...` URL or the `token` string.
   - **If `SCALPER_EMAIL_BACKEND=smtp`:** Open Mailpit at http://localhost:8025 and click the verification link inside the email.
2. On `/verify-email`, click **Verify Email** (if the token isn't pre-filled from the URL, paste it into the **Verification Token** box).

### Step 3 — Sign In & Enable TOTP Two-Factor Authentication (Recommended)
1. Sign in at http://localhost:3000/login.
   - Your session is stored strictly in `HttpOnly` cookies (`sc_access`, `sc_refresh`) paired with a double-submit CSRF cookie (`sc_csrf`). Nothing is ever stored in browser `localStorage` or `sessionStorage`.
   - Note: 5 consecutive failed logins trigger a temporary **15-minute account lockout**.
2. Navigate to **Settings** (`/dashboard/settings`) → **Two-Factor Authentication (TOTP) & Password**:
   - Click **Generate TOTP Secret**.
   - Add the Base32 secret to your authenticator app (1Password, Authy, Google Authenticator, Ente Auth).
   - Enter the current **6-digit verification code** and click **Confirm & Enable 2FA**.
   - On future logins, click **"Have 2FA enabled? Enter TOTP code"** (or submit your password first and the 6-digit TOTP input will automatically appear).

### Optional — Promoting Your Account to `admin` (for Walk-Forward Model Retraining UI & Global Kill Switch)
New accounts default to `role = 'user'`. In a self-hosted deployment, you can grant yourself `admin` privileges via TimescaleDB:

```bash
podman exec -it scalper-postgres-1 psql -U scalper -d scalper \
  -c "UPDATE users SET role = 'admin' WHERE email = 'your-email@example.com';"
```

---

## 4. Dashboard Tour (All 6 Pages & Header Controls)

### Persistent Top Header & Sidebar
Available on every `/dashboard/*` screen:
- **Risk Status Pill:** Shows `RISK ENGINE ARMED` (emerald) during normal operation, or `KILL SWITCH ACTIVE — NEW ORDERS BLOCKED` (rose) whenever an emergency stop is active.
- **Emergency Kill Switch Button (Top Right):** One-click toggle that immediately activates a user-scoped kill switch (`POST /api/risk/kill-switch`), halts all of your running bots (`status = halted`), and blocks any new entry orders. Clicking **Clear Kill Switch** removes the block—it **never** auto-restarts halted bots; you must deliberately click **Start** on a bot when ready.
- **Account Badge & Sign Out:** Shows your display name, role (`user` / `admin`), MFA status, and sign-out button.

### The 6 Dashboard Views

1. **Overview (`/dashboard`)**
   - **Mode Switcher (`PAPER` | `SANDBOX` | `LIVE`):** Separates hypothetical paper/sandbox metrics from real live exchange performance so simulated P&L never pollutes real accounting.
   - **KPI Cards:** Simulated Paper Wallet (or Live Coinbase USD/BTC balances), **Daily Net P&L (UTC)** after fees, **Total Net P&L** (with gross P&L comparison), **Win Rate & Max Drawdown**.
   - **Configured Trading Bots Table:** Quick view of every bot's pair, strategy, mode badge, status/reason, config version, and one-click **Start / Stop** controls.
   - **Daily Net-After-Cost P&L Ledger:** Day-by-day UTC breakdown of trades, wins/losses, gross P&L, fees paid, and net P&L.

2. **Live Trading (`/dashboard/live`)**
   - **Real-Time SSE Connection Badge:** Displays `Engine Live` when `scalper-engine-1` is streaming live Coinbase WebSocket ticks through Redis, or `DB Snapshot Stream` if falling back to PostgreSQL.
   - **Microstructure Strip:** Live **BTC/USD Price**, **Best Bid**, **Best Ask**, **Spread (`bps`)**, **24h Volume**, and **Order-Book Imbalance (`%`)**.
   - **Interactive Candlestick Chart:** TradingView Lightweight Charts displaying `1m`, `5m`, `15m`, or `1h` historical bars plus real-time streaming candle updates and color-coded volume histogram.
   - **Active Signal & AI Filter Card:** Shows the latest `entry`, `exit`, or `no_trade` signal, its exact `NoTradeReason` / entry reason badges, and the calibrated AI win-probability progress bar (`Passed Filter` vs `Vetoed`).
   - **Open Positions & Working Orders:** Live long BTC position size, average entry price, hard stop-loss price, take-profit target, gross unrealized mark-to-market estimate, open working orders, and the rolling 15-signal feed.

3. **Bots & Backtest (`/dashboard/bots`)**
   - Create new bots, edit existing bot parameters (each save writes a new **immutable** `BotConfig` version `v1`, `v2`, … for auditability), start/stop bots, run **Sandbox & 8-Check Live Preflights**, complete the **Triple-Gated Live Confirmation**, and run **Chronological Net-After-Cost Backtests**.

4. **Trade History (`/dashboard/trades`)**
   - Filterable ledger of closed round-trip trades (`Execution Mode`, `Bot`, and `Outcome`: Win / Loss / Breakeven).
   - Displays exact `Decimal` quantities, entry/exit prices, fees in USD, gross P&L, net P&L, percentage return, exit reason (`take_profit`, `stop_loss`, `signal`, `timeout`, `kill_switch`, `manual`), and `HYPO` vs `LIVE` badges.

5. **AI Insights (`/dashboard/ai`)**
   - **Market Regime Strip:** Live trend (`uptrend`, `downtrend`, `range`), volatility regime (`low`, `normal`, `high`), `ATR%`, `RSI(14)`, annualized 1-hour realized volatility, latest calibrated model confidence,recent prediction accuracy, and live Brier calibration score.
   - **Model Registry Cards:** Compares the **Active Promoted Model** against the **Latest Trained Version** (algorithm, isotonic/sigmoid calibrator, SHA-256 JSON bundle digest, out-of-sample ROC-AUC, Test Brier/ECE, and promotion gate pass/rejection notes).
   - **Admin Walk-Forward Training Panel:** Visible to `admin` users for triggering purged + embargoed walk-forward retraining directly from the UI.
   - **Ex-Post Outcome Log:** Tracks every AI prediction alongside its realized triple-barrier label (`Net Profitable (1)`, `Stopped / Cost Loss (0)`, or `Pending Horizon`).

6. **Settings (`/dashboard/settings`)**
   - Connect/revalidate/disconnect non-custodial **Coinbase Advanced Trade CDP API keys**, inspect live Coinbase balances and detected maker/taker fee tiers, manage display name and risk alert toggles, enable/disable **TOTP 2FA**, rotate your password, and revoke active browser sessions across devices.

---

## 5. Stage 1: Creating & Running Your First Paper Trading Bot

Paper trading requires **zero exchange API keys**—it consumes the live public Coinbase `BTC/USD` WebSocket feed from `scalper-engine-1` and simulates fills locally against the live Level-2 order book.

1. Go to **Bots & Backtest** (`/dashboard/bots`).
2. Ensure **Select Existing Bot** is set to `— Create New Bot —`.
3. Fill in the recommended starter parameters:
   - **Bot Name:** `BTC Paper Maker Scalper`
   - **Initial Rollout Stage:** `Paper Simulation (L2 Book Walk)`
   - **Connected Coinbase Account:** `None (Paper Only)`
   - **Candle:** `1m`
   - **Entry Order:** `Post-Only Maker` *(crucial: maker limit orders pay lower maker fees and avoid crossing the bid-ask spread on entry)*
   - **Capital Allocation / Trade (%):** `5` (uses 5% of paper equity per trade, capped by Max Position Size)
   - **Max Position Size (USD):** `500`
   - **Take Profit (%):** `0.60`
   - **Stop Loss (%):** `0.35`
   - **Daily Loss Limit (USD):** `100`
   - **Max Drawdown (%):** `5`
   - **Max Spread / Slippage (bps):** `10` / `10`
   - **Max Trades / Day:** `20`
   - **Enable Calibrated AI Probability Filter:** Leave unchecked initially until you have backfilled 14–30 days of candles and promoted an active model (Section 9).
4. Click **Create Paper / Sandbox Bot**.
5. In the **Active Bot Selector & Execution Lifecycle** card at the top:
   - Set **Paper Starting USD** (default `10000`).
   - Click **Start Bot (paper)**.
6. Switch to **Live Trading** (`/dashboard/live`) to watch `scalper-engine-1` evaluate every closed 1-minute `BTC/USD` candle in real time, emit signals + reason codes, walk the live L2 order book on entries/exits, and record hypothetical net-after-fee trades in **Overview** and **Trade History**.

> **Editing a Running Bot:** You must click **Stop Bot** before saving parameter changes. Each save creates a new immutable `BotConfig` version (`v2`, `v3`, …) so historical signals and trades always remain linked to the exact parameters that generated them.

---

## 6. Running Net-After-Cost Historical Backtests

Before trusting any parameter set in paper or live modes, test it across real historical `BTC/USD` candles with realistic fee and slippage assumptions.

### Step 1 — Ensure Sufficient Historical Candles Are Stored
By default, `scalper-engine-1` backfills the last **24 hours** on startup. For meaningful backtests and ML training, backfill **7 to 30 days** of 1-minute Coinbase candles first:

```bash
podman exec scalper-worker-1 python -m scalper.cli backfill --symbol BTC/USD --interval 1m --days 14
```

### Step 2 — Run a Backtest in the Dashboard
1. Open **Bots & Backtest** (`/dashboard/bots`) and scroll down to **Chronological Net-After-Cost Backtest Lab**.
2. Set your **Start UTC** and **End UTC** window (matching your backfilled range).
3. Configure realistic execution costs:
   - **Initial Equity (USD):** `10000`
   - **Maker Fee / Taker Fee:** Enter decimal rates matching your actual Coinbase fee tier:
     - *Example (Coinbase Intro Tier):* Maker `0.006` (`0.60%`), Taker `0.012` (`1.20%`) — expect `0` trades because `EmaScalper`'s cost gate rightly blocks entries whose `0.60%` take-profit cannot cover `1.20%+` round-trip fees!
     - *Example (High-Volume / Advanced Tier):* Maker `0.0005` (`0.05%`), Taker `0.0010` (`0.10%`).
   - **Assumed Spread (`bps`):** `1.0`
   - **Slippage (`bps`):** `2.0`
4. Click **Run Historical Backtest**.
5. Review the **HYPOTHETICAL** result panel:
   - Compare **Gross P&L** vs **Total Fees** vs **Net P&L** — scalping strategies frequently look profitable before fees and net-negative after fees!
   - Inspect **Win Rate**, **Profit Factor**, and **Max Drawdown**.
   - Remember how the backtester prevents look-ahead leakage: decisions on bar `t` execute at bar `t+1` open + half-spread + slippage, and if both Take-Profit and Stop-Loss are touched inside the same 1-minute bar, **Stop-Loss is conservatively assumed to hit first**.

---

## 7. Strategy Rules, Parameters & `NoTradeReason` Reference

Scalper ships with the built-in `ema_scalper` v1 long-only spot strategy (user-supplied arbitrary code is prohibited by design for security).

### Entry Conditions (ALL must pass simultaneously)
1. **Data Integrity:** Market feed is live, last candle is finalized, L2 order book is fresh (`<= 5s` old), and indicator warm-up bars are complete.
2. **Trend Alignment:** `EMA(9) > EMA(21)`, `Close > EMA(9)`, and `Close > Rolling VWAP(60)`.
3. **Controlled Momentum:** 5-bar Rate-of-Change `>= 0` and `RSI(14)` inside `[50, 70]` (confirming upward momentum without buying extreme overbought spikes).
4. **Volume Participation:** Current bar volume `>= 1.0x` the 20-bar average volume.
5. **Order-Book Microstructure:** Bid-ask spread `<= max_spread_bps` and top-of-book L2 imbalance `(bid_depth - ask_depth) / (bid_depth + ask_depth) >= -0.20`.
6. **Volatility Regime (`ATR%`):** `ATR(14) / Close` inside `[0.04%, 1.00%]` (filters dead markets that cannot cover fees and disorderly whipsaw spikes).
7. **Net-Edge Economic Gate:** `take_profit_pct >= 1.5 x expected_round_trip_cost_pct` (where round-trip cost includes entry fee + exit taker fee + spread + expected slippage).

### Exit Conditions (First match wins; reduce-only exits bypass entry filters)
1. **Hard Stop-Loss (`stop_loss`):** Price drops to or below `entry_price * (1 - stop_loss_pct / 100)`.
2. **Take-Profit (`take_profit`):** Price reaches or exceeds `entry_price * (1 + take_profit_pct / 100)`.
3. **Max Hold Time (`timeout`):** Position held longer than `max_hold_minutes` (default `45m`).
4. **Trend Reversal (`signal`):** `EMA(9)` crosses below `EMA(21)`.
5. **Momentum Exhaustion (`signal`):** `RSI(14)` surges above `78`.

### `NoTradeReason` Diagnostic Reference
When you inspect **Active Signal & AI Filter** on `/dashboard/live`, every skipped bar explains *why* no trade was taken:

| Reason Code | Meaning & What to Check |
|---|---|
| `DATA_NOT_LIVE` | Coinbase WebSocket feed is disconnected or stale; `scalper-engine-1` blocks entries automatically. |
| `DATA_INCOMPLETE` | Last candle is partial or L2 book snapshot is older than `max_book_age_seconds` (`5s`). |
| `INSUFFICIENT_HISTORY` | Strategy indicators (`EMA21`, `VWAP60`) are still warming up on initial bars. |
| `EDGE_BELOW_COSTS` | **Most important cost guard:** Your `take_profit_pct` is smaller than `1.5x` round-trip fees + spread + slippage. Switch Entry Order to `Post-Only Maker`, increase `Take Profit (%)`, or verify your Coinbase fee tier. |
| `SPREAD_TOO_WIDE` | Current live bid-ask spread exceeds `Max Spread (bps)`. |
| `VOLATILITY_TOO_LOW` / `TOO_HIGH` | `ATR%` is below `0.04%` (too quiet) or above `1.0%` (excessive whipsaw risk). |
| `TREND_NOT_UP` | `EMA(9) <= EMA(21)` — short-term trend is flat or bearish. |
| `PRICE_BELOW_FAST_EMA` / `BELOW_VWAP` | Price pulled back below `EMA(9)` or 60-minute rolling `VWAP`. |
| `RSI_OUT_OF_RANGE` | `RSI(14)` is `< 50` (weak momentum) or `> 70` (already overbought). |
| `MOMENTUM_WEAK` / `VOLUME_WEAK` | 5-bar ROC `< 0` or bar volume is below the 20-bar average. |
| `BOOK_IMBALANCE_WEAK` | Ask-side L2 order book pressure outweighs bid support beyond `-20%`. |
| `POSITION_OPEN` | Bot already holds an open `BTC/USD` spot position (`max_open_positions = 1`). |

---

## 8. Understanding the 18-Check Risk Engine & Emergency Kill Switch

Even after `EmaScalper` and the AI Filter approve a signal, the synchronous in-process **`RiskEngine`** (`scalper.risk.engine`) evaluates **18 independent pre-trade checks** before `OrderManager` can write an order intent:

- **Immediate Rejects (`REJECT`):** Active kill switch (`global` / `user` / `bot`), unresolved `UNKNOWN`/`PENDING_SUBMIT` orders on the bot, stale market feed or L2 book, untradable product status, invalid order precision/min-notional, insufficient available USD quote balance (including fees), position size exceeding `capital_per_trade_pct` or `max_position_quote`, `open_positions >= max_open_positions`, wide spread (`> max_spread_bps`), estimated L2 book-walk slippage `> max_slippage_bps`, `trades_today >= max_trades_per_day`, active **loss-streak cooldown** (e.g., 30-minute pause after 3 consecutive losses), missing stop-loss/take-profit metadata, insane fee rate (`> 5%`), or AI confidence below `min_ai_confidence` when `use_ai_filter = true`.
- **Circuit-Breaker Halts (`HALT`):** If **Daily Realized + Unrealized Loss** reaches `max_daily_loss_quote` OR **Peak-to-Trough Drawdown** reaches `max_drawdown_pct`, `RiskEngine` returns `HALT` — automatically transitioning the bot to `status = halted` until a human reviews it.
- **Reduce-Only Exit Allowance:** Stop-loss and take-profit **SELL** exits intentionally bypass entry loss limits and kill switches so an open BTC position can always be closed safely to reduce exposure.

### Activating the Emergency Kill Switch
1. **From Any Dashboard Screen:** Click the red **Emergency Kill Switch** button in the top header.
2. **Effect:** All running bots under your account immediately flip to `HALTED` and all new buy orders are blocked.
3. **Recovery:** Click **Clear Kill Switch** in the top header, inspect open positions/orders on `/dashboard/live`, and manually click **Start** on any bot you wish to resume.

---

## 9. Training & Using the Calibrated AI Signal Filter

### Architectural Role of AI in Scalper
The ML subsystem (`scalper.ml`) is strictly a **calibrated decision-support veto filter**—never an autonomous trader:
- It **cannot** invent trades when `EmaScalper` says `no_trade`.
- It **cannot** increase position sizes or override `RiskEngine` limits or hard stop-losses.
- Given a candidate entry bar, it estimates the calibrated probability `P(Net Take-Profit hit before Stop-Loss within N bars after fees, spread & slippage)` using a 20-feature zero-leakage streaming feature extractor.
- Model artifacts are saved as **SHA-256-verified pure UTF-8 JSON** (`scalper_ml_bundle_v1` — zero Python `pickle`/`joblib` execution risk).

### How to Train & Promote a Model

1. **Backfill at least 14–30 days of 1m candles first:**
   ```bash
   podman exec scalper-worker-1 python -m scalper.cli backfill --days 30
   ```
2. **Train via CLI (or via `/dashboard/ai` if logged in as `admin`):**
   ```bash
   podman exec scalper-worker-1 python -m scalper.cli train-model \
     --days 30 \
     --algorithm xgboost \
     --calibration auto \
     --tp-pct 0.30 \
     --sl-pct 0.20 \
     --horizon-bars 15 \
     --threshold 0.55
   ```
   *(Note: In Docker/Podman, run `train-model` inside `scalper-worker-1` or `scalper-api-1`, which mount `/app/artifacts` read-write; `scalper-engine-1` mounts `/app/artifacts:ro` for read-only security!)*
3. **Understand the Promotion Gate:**
   - The trainer splits history chronologically into **Train / Validation / Test** with **purging and embargo** equal to the label horizon so overlapping bars never leak across folds.
   - Calibration (Isotonic Regression or Platt Sigmoid) is fit on the **Validation** fold only.
   - The **Promotion Gate** evaluates the untouched **Test** fold: a candidate becomes `active` only if its out-of-sample `ROC-AUC >= 0.52`, its calibrated `Brier Score` beats climatology, and its `ECE` (Expected Calibration Error) passes threshold. If the data sample has no genuine out-of-sample predictive edge, the model is recorded as `rejected` with clear gate notes on `/dashboard/ai` rather than deploying an overfit model!
4. **Enable the AI Filter on Your Bot:**
   - Once `/dashboard/ai` shows an **Active Promoted Model**, go to `/dashboard/bots`, check **Enable Calibrated AI Probability Filter**, set **Min AI Confidence** (e.g., `0.55`–`0.65`), save the new `BotConfig` version, and start your bot.
   - Every 60 seconds, `scalper-worker-1` scores completed predictions against realized future candles so you can track live **Recent Prediction Accuracy** and **Live Brier Calibration** on `/dashboard/ai`.

---

## 10. Connecting Coinbase Advanced Trade (Non-Custodial CDP Keys)

To use **Stage 2 (`sandbox` order-preview)** or **Stage 3 (`live`)**, connect a restricted Coinbase Developer Platform (CDP) API key.

### Step 1 — Create a Least-Privilege Key on Coinbase CDP
1. Sign in to the **Coinbase Developer Platform (CDP)** API Keys portal for Coinbase Advanced Trade.
2. Create an **ECDSA (`ES256`)** API key restricted to a dedicated trading portfolio if desired:
   - **View permission:** `ENABLED` (required to read balances, fills, orders, and fee tier)
   - **Trade permission:** `ENABLED` (required to run `/orders/preview` and `/orders`)
   - **Transfer / Withdraw permission:** **`DISABLED` (MANDATORY!)**
   - **IP Allowlist:** Restrict to your server's static public IP address in production.
3. Copy the **API Key Name** (`organizations/<org_id>/apiKeys/<key_id>`) and the **EC Private Key PEM** (`-----BEGIN EC PRIVATE KEY----- ... -----END EC PRIVATE KEY-----`).

### Step 2 — Connect the Key in Scalper
1. Go to **Settings** (`/dashboard/settings`) → **Coinbase Advanced Trade API Connection**.
2. Choose **Account Label** (e.g., `coinbase-main`), **Coinbase Environment** (`Production (api.coinbase.com)` for real order-preview / live accounts, or `Static Sandbox` for mock contract testing), paste the **CDP API Key Name** and **CDP ECDSA Private Key (PEM)**, and click **Validate Permissions & Encrypt Credentials**.
3. **What Happens Under the Hood:**
   - Your browser clears the API key and PEM inputs from React memory immediately upon submission.
   - The backend calls Coinbase `GET /api/v3/brokerage/key_permissions`:
     - If `can_transfer == true`, Scalper **refuses the key immediately** and never stores it.
     - If `can_view == true`, `can_trade == true`, and `can_transfer == false`, Scalper fetches your real Coinbase maker/taker fee tier (`transaction_summary`), encrypts the secret using a unique per-record 256-bit AES-GCM data key wrapped by `SCALPER_CREDENTIALS_MASTER_KEY`, and stores only the ciphertext + a 4-character `key_hint`.
4. Use **Read Live Balances** to verify Coinbase USD/BTC balances, **Re-validate** to re-check permissions/fee tiers at any time, or **Disconnect Key** to permanently destroy the encrypted credentials in Scalper (remember to also delete the key in the Coinbase CDP portal for complete revocation).

---

## 11. Stage 2: Running Coinbase Sandbox Order-Preview Mode

Coinbase Advanced Trade does not offer a live matching-engine testnet; instead, it provides an authenticated **`POST /api/v3/brokerage/orders/preview`** endpoint on production accounts that validates every order against Coinbase's real precision rules, portfolio balances, product status, and fee schedule **without placing an order**.

Scalper's **`sandbox` mode** uses this exact capability:
1. Go to **Bots & Backtest** (`/dashboard/bots`).
2. Create (or update a stopped bot) with:
   - **Initial Rollout Stage:** `Coinbase Sandbox (Order Preview)`
   - **Connected Coinbase Account:** Select your active `coinbase-main` account.
3. Click **Run Sandbox Preflight** to verify connectivity, `¬can_transfer` permissions, product status, and risk guardrails.
4. Click **Start Bot (sandbox)**.
5. On every entry/exit signal, `scalper-engine-1` sends a real authenticated `POST /orders/preview` request to Coinbase using your actual fee tier; only if Coinbase approves the preview does `PaperExchange` simulate the fill locally (**HYPOTHETICAL**). Run Stage 2 for at least 24–48 hours and confirm zero unexpected rejections before considering Stage 3.

---

## 12. Stage 3: Triple-Gated Live Trading Activation

> **Warning — Real Capital at Risk:** In `live` mode, `CoinbaseExecutionAdapter` places real orders on your Coinbase account. Always start with tiny position caps (e.g., `Max Position Size = $25–$50`, `Daily Loss Limit = $10`) and verify your Coinbase fee tier supports net-positive expectancy after round-trip fees!

Live trading requires **all three independent gates** to be unlocked:

### Gate 1 — Operator Environment Configuration (`production` only)
By hard code invariant (`Settings._enforce_safety`), `SCALPER_LIVE_TRADING_ENABLED=true` is **rejected at startup** unless `SCALPER_APP_ENV=production` with strong non-placeholder `SCALPER_JWT_SECRET`, 32-byte base64 `SCALPER_CREDENTIALS_MASTER_KEY`, `SCALPER_COOKIE_SECURE=true`, and `SCALPER_EMAIL_BACKEND=smtp` (see [DEPLOYMENT.md](operations/DEPLOYMENT.md)).

### Gate 2 — Automated 8-Check Live Preflight
In `/dashboard/bots`, select your stopped paper/sandbox bot (linked to an active `production` Coinbase account) and click **Run 8-Check Live Preflight**:
1. `global_live_flag`: `SCALPER_LIVE_TRADING_ENABLED == true`
2. `kill_switch`: No global, user, or bot kill switch is active
3. `unresolved_orders`: Zero `UNKNOWN` / `PENDING_SUBMIT` orders exist on the bot
4. `risk_config`: `max_drawdown_pct <= 25%` and `capital_per_trade_pct <= 50%`
5. `exchange_account`: Active account credentials decrypt cleanly
6. `product_status`: Coinbase `BTC-USD` is online, tradable, and not in cancel-only/limit-only outage mode
7. `key_permissions`: Live check against Coinbase confirming `can_view ∧ can_trade ∧ ¬can_transfer` (if `can_transfer` was turned on externally, the account is immediately invalidated!)
8. `account_balance`: Available Coinbase `USD` balance `>= $10.00`

### Gate 3 — Explicit User Risk Phrase Confirmation
1. In the **Promote Bot to Live Coinbase Execution** box on `/dashboard/bots`, type the exact confirmation phrase:
   ```text
   I UNDERSTAND LIVE TRADING RISKS
   ```
2. Tick the loss-risk acknowledgement checkbox and click **Confirm & Promote to Live Mode** (records `live_confirmed_at`, your IP address, and an immutable `audit_logs` entry).
3. Click **Start Bot (live)**.

### How Live Execution & Reconciliation Protect Your Account
- **Write-Ahead Idempotency:** Every order row is committed to PostgreSQL in `PENDING_SUBMIT` with a deterministic `client_order_id` *before* calling Coinbase. `CoinbaseRestClient.post` **never** auto-retries `POST /orders` on network timeouts—uncertain orders move to `UNKNOWN` (blocking new entries) and are reconciled safely by `client_order_id`.
- **Confirmed-Fill Accounting:** Positions change **only** from verified Coinbase fill records (`GET /orders/historical/fills` triggered by private `user` WebSocket events and 30-second REST reconciliation), never from an order-submission ack.
- **External Balance Drift `HALT`:** Every 30 seconds, `ExchangeReconciler` compares your actual Coinbase `BTC` holdings against the local ledger's open `LIVE` position. If you manually sell BTC on Coinbase (causing Coinbase BTC `<` open ledger BTC), the bot automatically writes a `balance_reconciliation` `HALT` event and stops placing orders immediately.

---

## 13. Command-Line Interface (CLI) Reference

Run CLI commands inside the container (Podman/Docker) or inside `backend/` with `uv run`:

```bash
# 1. Backfill historical 1m (or 5m / 15m / 1h) candles from Coinbase REST:
podman exec scalper-worker-1 python -m scalper.cli backfill --symbol BTC/USD --interval 1m --days 30

# 2. Scan recent stored candles for missing 1m bars:
podman exec scalper-worker-1 python -m scalper.cli find-gaps --symbol BTC/USD --hours 48

# 3. Repair detected gaps from Coinbase REST:
podman exec scalper-worker-1 python -m scalper.cli repair-gaps --symbol BTC/USD --hours 48

# 4. Preview hypothetical EmaScalper entry/no-trade reason distribution:
podman exec scalper-worker-1 python -m scalper.cli signal-preview \
  --symbol BTC/USD --days 7 --tp-pct 0.6 --sl-pct 0.35 \
  --maker-rate 0.0005 --taker-rate 0.0010 --spread-bps 1 --slippage-bps 2

# 5. Run a hypothetical net-after-cost CLI backtest:
podman exec scalper-worker-1 python -m scalper.cli backtest \
  --symbol BTC/USD --interval 1m --days 7 --initial-equity 10000 \
  --maker-rate 0.0005 --taker-rate 0.0010 --tp-pct 0.6 --sl-pct 0.35 \
  --params '{"entry_liquidity": "maker"}'

# 6. Train, calibrate, gate, and register a pure-JSON ML filter model:
podman exec scalper-worker-1 python -m scalper.cli train-model \
  --symbol BTC/USD --interval 1m --days 30 --algorithm xgboost --calibration auto
```

---

## 14. Monitoring, Logs, Backups & Maintenance

- **Tailing Structured Logs:**
  ```bash
  podman logs -f scalper-engine-1
  podman logs -f scalper-api-1
  podman logs -f scalper-worker-1
  ```
  Every HTTP request carries an `X-Request-ID` header bound to `structlog` JSON log lines for end-to-end correlation.
- **Database Backups & Verified Restore:**
  ```bash
  # Take a compressed custom-format dump + TOC check + SHA-256 checksum (port 5434 in dev compose):
  PGURL="postgresql://scalper:${POSTGRES_PASSWORD}@127.0.0.1:5434/scalper" \
    ./scripts/backup-postgres.sh
  ```
  See [BACKUP_AND_RECOVERY.md](operations/BACKUP_AND_RECOVERY.md) for automated hourly cron setup and disaster-recovery restore steps.
- **Production Observability (Prometheus + Grafana):**
  When running `docker-compose.prod.yml` (see [DEPLOYMENT.md](operations/DEPLOYMENT.md)), Prometheus scrapes `api:8000`, `engine:9101`, and `worker:9102` every 15 seconds, evaluates 9 safety alert rules (`infra/prometheus/alerts.yml`), and populates the **Scalper — Trading, Risk & Reconciliation Overview** dashboard in Grafana (`127.0.0.1:3001` via SSH tunnel).
- **Key Rotation & Incident Playbooks:**
  - Rotating `SCALPER_CREDENTIALS_MASTER_KEY` or `SCALPER_JWT_SECRET`: [SECURITY_AND_KEY_ROTATION.md](operations/SECURITY_AND_KEY_ROTATION.md)
  - Handling kill switches, exchange outages, `UNKNOWN` orders, and balance drift halts: [RUNBOOKS_AND_LIVE_CHECKLIST.md](operations/RUNBOOKS_AND_LIVE_CHECKLIST.md)

---

## 15. Troubleshooting & Frequently Asked Questions

### Q1: My bot is `running`, candles are streaming, why has it placed `0` trades?
Open **Live Trading** (`/dashboard/live`) and look at **Active Signal & AI Filter → Reason Codes**:
- If you see **`EDGE_BELOW_COSTS`**: Your `Take Profit (%)` is smaller than `1.5x` the round-trip fees + spread + slippage. Default conservative paper/Coinbase entry-tier fees (`0.60%` maker / `1.20%` taker) require `> 2.7%` TP to overcome round-trip costs! Switch **Entry Order** to `Post-Only Maker` or test with fee rates matching an Advanced fee tier in the Backtest Lab.
- If you see **`TREND_NOT_UP` / `BELOW_VWAP` / `RSI_OUT_OF_RANGE`**: `EmaScalper` is long-only spot and deliberately stays flat during downtrends, choppy ranges below VWAP, or weak participation.

### Q2: Why can't I create a bot directly in `live` mode?
By safety design, every bot must be created in `paper` or `sandbox` mode first and can only be promoted to `live` mode after passing `/api/bots/{id}/preflight` and `/api/bots/{id}/confirm-live` while `SCALPER_LIVE_TRADING_ENABLED=true` in `production`.

### Q3: Coinbase rejected my API key when connecting in Settings!
Check the error banner:
1. **`transfer_permission_enabled`:** Your CDP key has Transfer/Withdraw enabled. Create a new key on Coinbase CDP with **View + Trade ONLY** and Transfer disabled.
2. **Invalid PEM / JWT error:** Ensure you created a **Coinbase Developer Platform (CDP) ECDSA (`ES256`)** key (not a legacy Coinbase Pro HMAC key), pasted the full multi-line `-----BEGIN EC PRIVATE KEY-----` block including header/footer lines, and your system clock is NTP-synchronized.

### Q4: `train-model` says insufficient candles or `purged split left an empty fold`!
`train-model --days 30` reads candles **already stored** in TimescaleDB—it does not download them automatically. Run `podman exec scalper-worker-1 python -m scalper.cli backfill --days 30` first and wait for all 30 day-chunks to finish printing before running `train-model`.

### Q5: How do I reset my local development database completely?
```bash
podman compose -f docker-compose.yml -f docker-compose.dev.yml down -v
podman compose -f docker-compose.yml -f docker-compose.dev.yml up -d
```
*(Warning: `-v` permanently deletes local `scalper_pgdata`, `scalper_redisdata`, and `scalper_ml_artifacts` volumes.)*

---

## 16. AI Trading Agents, Spot Gold (`XAU/USD`), Options Agent & Trade Journal Walkthrough

1. **Configure Encrypted AI Provider Keys (`/dashboard/ai-providers`)**:
   - Open **AI Provider Settings**, choose **OpenAI** or **Google Gemini**, paste your API key, and click **Save Encrypted Key**. Keys are envelope-encrypted at rest via `KeyRing` (`AES-256-GCM`) and never returned in plaintext.
   - Click **Test Connection** to discover live models available to your key, pick your default model, set RPM and daily/monthly USD spend budgets, and optionally enable provider fallback.
2. **Inspect Spot Gold (`XAU/USD`) & Connect MT5 Bridge (`/dashboard/gold`)**:
   - View multi-timeframe (`1m`–`1d`) candlesticks, programmatic indicators (`EMA 9/21/50`, `VWAP`, `RSI`, `MACD`, `ADX`, `Stochastic`, `Bollinger Bands`), Smart Money Concepts (`BOS`, `CHoCH`, liquidity sweeps, supply/demand zones), and London/NY session classification.
   - Paper trading on `XAU/USD` works out of the box via `PaperExchange`; to connect an external Windows MetaTrader 5 terminal, add an `mt5` venue connection in **Settings** pointing to your HTTPS MT5 Bridge URL + Bearer token.
3. **Create & Run Versioned AI Agents (`/dashboard/agents` & `/dashboard/ai-overview`)**:
   - Create any of the 5 specialized agents (`gold_day_trading`, `options_trading`, `market_intelligence`, `strategy_evaluation`, `trade_review`) in **Mode A (`analysis_only`)** or **Mode B (`paper`)** (`live` mode remains locked unless server live flags are explicitly enabled in `production`).
   - Trigger **Run Manual Analysis** (or **Run Candle-Close Sweep** from **AI Command Center** `/dashboard/ai-overview`). Every actionable trade proposal is independently validated by `AgentTradeRiskValidator` or the 13-check `OptionsRiskEngine` before appearing in the **Trade Approval Gateway**, where approving re-validates live quote freshness, spread, kill switches, and buying power immediately prior to execution.
4. **Review Automatic Trade Journal & Strategy Comparisons (`/dashboard/journal`)**:
   - Completed Spot, Gold, and Options trades automatically sync into **Trade Journal & Reviews** with stored-data MFE, MAE, and entry slippage (bps).
   - Click **Generate AI Trade Review** for an advisory 6-point discipline critique (which never mutates live strategy parameters), and use **Historical Strategy Comparison** to benchmark **Without AI** vs. **Causal AI Regime Gate** vs. **Configured OpenAI/Gemini Agents** net of both trading fees and metered AI API costs.
