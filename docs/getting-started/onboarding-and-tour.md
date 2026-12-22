# Account Onboarding & 5-Domain UI Navigation Tour

This guide walks through first-time operator registration, email verification, TOTP two-factor authentication (2FA), and the complete **25-page, 5-domain workspace layout**.

---

## 1. Registration, Email Verification & TOTP 2FA

### Step 1 — Create Your Operator Account (`/register`)
1. Open `http://localhost:3000/register`.
2. Review the platform architecture highlights and enter:
   - **Display Name** (optional)
   - **Email Address**
   - **Password** (minimum **12 characters**; hashed server-side with **Argon2id**)
3. Acknowledge the non-custodial & hypothetical simulation disclosure and click **Create Account**.

### Step 2 — Verify Email Address (`/verify-email`)
All state-changing trading, brokerage, and Studio endpoints enforce the `VerifiedUser` dependency.

- **Mailpit (`SCALPER_EMAIL_BACKEND=smtp`)**: Open `http://localhost:8025`, open the verification message, and click the confirmation URL.
- **Console (`SCALPER_EMAIL_BACKEND=console`)**: Inspect `scalper-api-1` logs for the `/verify-email?token=...` link and open it in your browser.

### Step 3 — Enroll TOTP 2FA & Save Recovery Codes (`/dashboard/settings`)
1. Sign in at `http://localhost:3000/login`.
   - Sessions use `HttpOnly`, `SameSite=Lax` cookies (`sc_access`, `sc_refresh`) + double-submit CSRF (`sc_csrf` -> `X-CSRF-Token`). **Zero tokens are ever written to `localStorage` or `sessionStorage`.**
   - 5 consecutive failed login attempts trigger an automatic **15-minute lockout**.
2. Go to **System Administration -> Settings (`/dashboard/settings`)**:
   - Click **Set Up 2FA (TOTP)** to render an inline SVG QR code (`RFC 6238`).
   - Scan with 1Password, Authy, Google Authenticator, or Ente Auth, enter the current 6-digit code, and confirm.
   - Store the **8 single-use recovery codes** (hashed server-side; shown once) in your password manager.
   - TOTP 2FA is **mandatory** for both Scalping Live Preflight and Gate 6 of the Options 8-Gate Micro-Live Readiness Scorecard.

### Step 4 — Optional Self-Hosted `admin` Role Promotion
To access `/dashboard/admin`, system-wide global kill switches, and admin model-retrain triggers:

```bash
podman exec -it scalper-postgres-1 psql -U scalper -d scalper \
  -c "UPDATE users SET role = 'admin' WHERE email = 'your-email@example.com';"
```

---

## 2. Persistent Header & Dual Emergency Kill Switches

Every `/dashboard/*` page exposes domain-appropriate emergency controls:

- **Scalping Risk Status & Kill Switch (`/api/risk/kill-switch`)**: Halts running crypto/equity bots (`status = halted`) and blocks all new `ENTRY` orders while allowing reduce-only `EXIT` orders. Clearing the switch never auto-restarts halted bots.
- **Options Emergency Kill Switch (`/api/options/kill-switch`)**: Completely independent of scalping (`options_kill_switches` table). Immediately blocks all new `buy_to_open` options orders across automated strategies and quick-trade tickets while keeping `sell_to_close` limit exits and **Emergency Close All** operational.

---

## 3. Complete 5-Domain Navigation Map (25 Pages)

### Domain 1 — Scalping Trading

| Page | Route | Key Capabilities |
|---|---|---|
| **Overview** | `/dashboard` | Mode switcher (`PAPER` \| `SANDBOX` \| `LIVE`), wallet balances, daily/total net-after-fee P&L, active bots table, UTC daily ledger |
| **Live Trading** | `/dashboard/live` | Real-time SSE stream (`/api/stream`), TradingView candlestick chart (`1m`/`5m`/`15m`/`1h`), Level-2 order book imbalance, live signal & AI filter feed |
| **Bots & Backtest** | `/dashboard/bots` | Multi-instrument bot builder (`ema_scalper`, `crypto_momentum`, `high_beta_breakout`, `equity_session_momentum`), immutable config versions, net-after-cost backtester, 8-check live preflight |
| **Trade History** | `/dashboard/trades` | Confirmed round-trip fills, exact `Decimal` fee & slippage attribution, exit-reason breakdown (`take_profit`, `stop_loss`, `breakeven`, `timeout`, `signal`), CSV/JSON export |

### Domain 2 — OPTIONS TRADING (15 Dedicated Pages)

| Page | Route | Key Capabilities |
|---|---|---|
| **Options Overview** | `/dashboard/options` | Paper/Live mode banner, SSE stream (`/api/options/stream`), connected broker & balances, risk utilization, **8-Gate Micro-Live Readiness Scorecard**, **16:05 ET Post-Close Digest**, Options Kill Switch |
| **Account & Risk Config** | `/dashboard/options/account` | Starting capital (with non-destructive paper capital sync), debit & loss caps, coherence warnings, `max_trades_per_day` / `max_paper_trades_per_day`, DTE/0DTE rules, `T+1` settled-cash enforcement, watchlist |
| **Market Scanner** | `/dashboard/options/scanner` | Real-time underlying spot, daily %, intraday `VWAP`, `9/20 EMA`, `14 ATR`, `RVOL`, support/resistance, breakout signals, trend strength (`0–100`), market regime |
| **Options Chain** | `/dashboard/options/chain` | Side-by-side Calls/Puts, two-sided `Bid`/`Ask`/`Mid` (`Last` reference-only), spread %, volume, OI, IV, `Delta`/`Gamma`/`Theta`/`Vega`, intrinsic/extrinsic, break-even, freshness & risk filters |
| **Contract Analysis** | `/dashboard/options/selection` | 6-factor anti-lottery contract ranking breakdown, fee-drag penalty inspection, configurable weights, **Empirical Walk-Forward Weight Calibrator** |
| **Trading Strategies** | `/dashboard/options/strategies` | 4 canonical strategies (`vwap_breakout_retest`, `opening_range_breakout`, `momentum_pullback`, `trend_continuation`), experimental clone workbench, **Signal-to-Order Execution Funnel** |
| **Trade Execution** | `/dashboard/options/execution` | Quick-trade order ticket, HMAC-signed order preview + broker `dry-run` fee check, full 13-check risk verdict table, explicit confirmation |
| **Open Positions** | `/dashboard/options/positions` | Live mark-to-bid unrealized P&L, connected `brokerage_account_id` badge, automated target/stop/ATR-invalidation/EOD rules, 1-click limit close & Emergency Close All |
| **Order Management** | `/dashboard/options/orders` | Working & historical orders, `broker_order_id` & sandbox routing status, full lifecycle event timeline, Account Streamer health bar, manual **Reconcile Broker** |
| **Risk Management** | `/dashboard/options/risk` | Real-time 13-check posture dashboard, Options Kill Switch toggle, searchable pre-trade risk rejection/halt event audit log |
| **Paper Trading** | `/dashboard/options/paper` | Isolated paper equity, `T+1` settled cash vs. unsettled proceeds ledger, slippage config, explicit paper account reset |
| **Backtesting** | `/dashboard/options/backtesting` | OPRA historical quote importer, archive coverage badges, `qualified_historical_chains` vs. `approximation_synthetic` runs, **4-Strategy Walk-Forward Tournament** + **Promote to PAPER** |
| **AI/ML Research** | `/dashboard/options/research` | Pure-RTH purged walk-forward ML trainer, **Champion/Challenger Retrainer**, **PSI/Brier Drift & Rule-Only Fallback Monitor**, Read-Only Grounded Options GenAI |
| **Trade Journal** | `/dashboard/options/journal` | Setup/emotion tags, plan-adherence checkboxes, 1–5 execution score, post-trade notes linked to `options_trades` |
| **Performance Analytics** | `/dashboard/options/performance` | Equity curve, win rate, profit factor, expectancy, Sharpe, **Small-Account Fee-Drag Attribution**, per-strategy & exit-reason breakdown, daily `16:05 ET` snapshots |
| **Brokerage Settings** | `/dashboard/options/brokerage` | Connect/validate/disconnect **tastytrade**, **Tradier**, and **Interactive Brokers** (Sandbox & Production), account selector, triple-gated Live authorization & 1-click Revert to PAPER |

### Domains 3, 4 & 5 — AI/ML Lab, Market Intelligence & Administration

| Domain | Page | Route | Key Capabilities |
|---|---|---|---|
| **3. AI/ML Research Lab** | **AI Trading Studio** | `/dashboard/studio` | 10-tab MLOps workbench: Overview, Strategy Lab, Data & Features, ML Studio, Experiments, GenAI Studio, Model Registry, Deployment Center (maker-default), 15m PSI Monitoring, Config |
| | **AI Insights** | `/dashboard/ai` | Live market regime strip, active vs. latest calibrated meta-label models, calibration reliability metrics, ex-post triple-barrier outcome log |
| **4. Market Intelligence** | **Instruments & Markets** | `/dashboard/instruments` | Venue-hydrated tick/lot/notional specs, cross-asset net-after-fee P&L comparison, read-only Options Underlying Regime & Breakout Intelligence |
| **5. System Administration** | **Settings** | `/dashboard/settings` | Non-custodial Coinbase/Alpaca credential vault (`KeyRing`), TOTP 2FA & recovery codes, password rotation, active browser session revocation |
| | **Admin Ops** | `/dashboard/admin` | Role-gated (`admin`) operator console, global kill switch, background worker job monitor & reconciliation diagnostics |
