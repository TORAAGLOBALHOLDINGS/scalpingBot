# End-to-End Application & SaaS Gap Analysis — `scalper`

**Audit Date:** 2026-12-07  
**Audited Commit:** `1ead20e` (`main`)  
**Master Report:** [application-audit-report.md](./application-audit-report.md)

This document traces every primary user and system journey from the React/Next.js frontend through FastAPI routers, backend domain services, PostgreSQL/TimescaleDB & Redis, and the Coinbase Advanced Trade v3 adapter—identifying exact discrepancies between `PROJECT_SPEC.md` / `docs/IMPLEMENTATION_PLAN.md` and actual repository code, and separating **Private Trading Desk** requirements from **Commercial Multi-User SaaS** requirements.

---

## 1. End-to-End User Journey Traces (§4)

### 1.1 Journey 1: User Registration, Authentication, Session Lifecycle & Isolation

| Step | Frontend UI | API Endpoint | Backend Service & DB | Verified Status & Concrete Gaps |
|---|---|---|---|---|
| **Registration** | `frontend/src/app/register/page.tsx` (`POST /api/auth/register`) | `api/routers/auth.py:77` (`REGISTER_IP` 5/h) | `AuthService.register` (`auth/service.py:188-221`) inserts `users` (Argon2id) + `email_tokens` (SHA-256) + `audit_logs`, sends verification link via `EmailSender`. | **Implemented.** *Gap:* Duplicate-email check (`line 192`) returns generic message without running dummy Argon2id hash (~80ms timing side-channel). |
| **Email Verification** | `app/verify-email/page.tsx` (`POST /api/auth/verify-email`) + resend button on `settings/page.tsx:539` | `api/routers/auth.py:131, 140` (`VERIFY_IP` 20/h) | `AuthService.verify_email` (`auth/service.py:223-242`) locks `EmailToken` (`FOR UPDATE`), sets `user.email_verified_at`. | **Partially implemented.** *Gaps:* `POST /api/auth/mfa/*`, `PATCH /api/bots/{id}`, `PATCH /api/risk/config`, and `AdminUser` use `CurrentUser` instead of `VerifiedUser` (`F-20`, `SEC-06`). Header `<Badge>EMAIL UNVERIFIED</Badge>` (`dashboard-shell.tsx:158`) has no resend CTA. |
| **Login & Lockout** | `app/login/page.tsx` (`POST /api/auth/login`) with conditional 6-digit TOTP step | `api/routers/auth.py:88` (`LOGIN_IP` 20/m, `LOGIN_EMAIL` 5/m) | `AuthService.login` (`auth/service.py:244-297`) runs constant-time Argon2id check, enforces 5-failure / 15m `locked_until`, verifies TOTP if enabled, creates `UserSession`, sets `HttpOnly` `sc_access` (10m) + `sc_refresh` (14d) + `sc_csrf` cookies. | **Partially implemented.** *Gaps:* `User` row is not locked with `FOR UPDATE` during login (`SEC-04`), permitting concurrent same-step TOTP replay; unconditional 5-failure lockout enables targeted DoS against known trader emails (`SEC-05`). |
| **Session Refresh & Multi-Tab Sync** | `frontend/src/lib/api.ts:47-69, 97-108` auto-calls `POST /api/auth/refresh` on 401 | `api/routers/auth.py:99` (`REFRESH_IP` 60/m) | `AuthService.refresh` (`auth/service.py:300-335`) locks `UserSession` (`FOR UPDATE`), rotates token, and revokes entire `family_id` on `revoked_reason == "rotated"`. | **Broken across multiple tabs (`F-13`).** Two open browser tabs hitting 401 simultaneously race on `FOR UPDATE` with 0s grace window, triggering `reuse_detected` family revocation and logging out all tabs. Failed refresh throws 401 without redirecting to `/login`, leaving stale `"RISK ENGINE ARMED"` UI (`dashboard-shell.tsx:43`). |
| **Logout & Session Management** | `dashboard-shell.tsx:166` (`POST /api/auth/logout`), `settings/page.tsx:702-756` (`logout-all`, per-session `DELETE`) | `api/routers/auth.py:113, 122`, `api/routers/users.py:57, 83` | Marks `UserSession.revoked_at = now` and clears `sc_access`/`sc_refresh`. REST `get_auth_context` (`api/deps.py:117-128`) checks `UserSession.revoked_at` on every request. | **Partially implemented.** *Gaps:* Open SSE streams (`GET /api/stream`, `routers/stream.py:126`) never re-check `UserSession.revoked_at` after connect (`F-11`); `clear_auth_cookies` leaves `sc_csrf` intact; `DELETE /api/users/me/sessions/{id}` omits `record_audit`. |
| **Password Reset & Change** | `app/forgot-password/page.tsx`, `app/reset-password/page.tsx`, `settings/page.tsx:671-698` | `api/routers/auth.py:147, 159`, `api/routers/users.py:51` | Single-use SHA-256 reset token revokes all sessions; `change_password` revokes other sessions. | **Partially implemented.** *Gaps:* `POST /api/users/me/password` has **no rate limit, no lockout counter, and no TOTP step-up** (`SEC-04`); `reset_password` preserves pre-verification attacker MFA (`F-20`). |
| **MFA (TOTP)** | `settings/page.tsx:605-669` (`/api/auth/mfa/setup`, `/enable`, `/disable`) | `api/routers/auth.py:168-192` (`MFA_USER` 10/5m) | `User.mfa_secret_enc` sealed via `KeyRing.seal_text` (AES-256-GCM AAD bound to `user_id`); `mfa_last_step` tracks replay. | **Partially implemented (`F-26`).** *Gaps:* UI ignores `otpauth_uri` (no QR code rendered); **zero MFA backup/recovery codes** exist anywhere in DB, backend, or UI. |
| **Account Isolation (IDOR)** | All `/dashboard/*` views | All 11 FastAPI routers | Every query joins/filters `user_id == user.id`. | **Implemented and verified.** Zero cross-tenant IDOR read/write leaks across REST endpoints (`GET /api/ai/predictions` has a non-disclosing global scoring write side-effect, `F-29`). |

---

### 1.2 Journey 2: Exchange Connection, Permission Verification & Balance Retrieval

```mermaid
sequenceDiagram
  participant UI as SettingsPage (/dashboard/settings)
  participant API as POST /api/exchanges/connect
  participant Svc as ExchangeAccountService
  participant CB as Coinbase Advanced Trade v3
  participant DB as PostgreSQL (exchange_accounts + api_credentials)

  UI->>API: { exchange, environment, label, api_key, api_secret }
  Note over UI: Clears apiKey & apiSecret React state immediately after submit
  API->>Svc: VerifiedUser + EXCHANGE_CONNECT_USER (10/h)
  Svc->>CB: GET /api/v3/brokerage/key_permissions (ES256/EdDSA JWT)
  CB-->>Svc: { can_view, can_trade, can_transfer, portfolio_uuid }
  Svc->>Svc: assess_permissions() — FAILS if can_transfer != False!
  Svc->>CB: GET /api/v3/brokerage/accounts + /transaction_summary
  Svc->>DB: KeyRing.seal_record() (256-bit DEK wrapped by Master Key + AAD)
  API-->>UI: 201 { account (key_hint only, zero secrets), warnings }
```

- **What Works End-to-End:**
  - Write-only secret handling: `api_secret` is wrapped in Pydantic `SecretStr`, wiped from React input state immediately after submit (`settings-credentials.test.tsx`), never stored in `localStorage`/`sessionStorage`, never logged, and never returned in any response (`key_hint` shows last 4 chars only).
  - Least-privilege enforcement: Keys with `can_transfer=True` (or `None`) are rejected with HTTP `400` before DB persistence (`exchanges/service.py:160-167`), and marked `INVALID` if scope changes later (`preflight.py:318-322`).
  - Disconnection (`DELETE /api/exchanges/{id}`): Crypto-shreds `key_ciphertext`, `secret_ciphertext`, and `data_key_wrapped` (`b""`), marks `ExchangeAccount.status = REVOKED`, and writes an immutable `AuditLog`.
- **Verified Gaps:**
  1. **Broken `"sandbox"` Dropdown Option in UI (`F-26`):** `settings/page.tsx:383-385` hardcodes `<option value="sandbox">Static Sandbox</option>` instead of reading `GET /api/exchanges/supported` (`environments: ["production"]`), guaranteeing HTTP `422` if selected.
  2. **Broken Paper/Sandbox Balance Card & Incomplete Live Balance Card (`F-18`):** `/dashboard` (`dashboard/page.tsx:110-111`) reads `paper_balances.USD` instead of `USD_total` (always displaying `"—"`), `trading.py:416` omits `SANDBOX` balances, and Live mode shows only `.total` (omitting `Available` vs `Hold` breakdown and ignoring 2nd+ exchange accounts).
  3. **Disconnecting an Active Key Does Not Stop Running Bots:** `ExchangeAccountService.disconnect` (`exchanges/service.py:333-358`) revokes credentials in DB, **but never checks or stops `RUNNING` bots using that `exchange_account_id`**—leaving an in-memory `LiveBotRunner` in `scalper-engine` holding its already-loaded `CoinbaseSigner` in RAM until `engine` restarts!

---

### 1.3 Journey 3: Bot Configuration, Live Promotion & Start/Stop Control

- **Creation & Parameter Validation (`POST /api/bots`, `bots/page.tsx:180-202`):**
  - Blocks direct creation in `LIVE` mode (`409 live_confirmation_required`), validates `EmaScalperParams` (`extra="forbid"`), and persists version 1 `BotConfig` (`NUMERIC(38, 18)`).
  - *Gaps:* UI hardcodes `BTC/USD` and `ema_scalper`, hides core `EmaScalperParams` (`ema_fast`, `ema_slow`, `rsi_entry_min/max`, `stop_mode`, `tp_atr_mult`, `sl_atr_mult`) and `max_hold_minutes` / `cooldown_minutes`, defaults `entryLiquidity = "maker"` (which wedges via `F-05`), and defaults `tpPct = "0.60"` (which deadlocks at `0` trades on retail fees via `F-06`).
- **Capital Allocation & Daily Loss Limits:**
  - Stored **per-bot** on `BotConfig` (`capital_per_trade_pct`, `max_position_quote`, `max_daily_loss_quote`, `max_drawdown_pct`).
  - *Gaps:* **No dedicated per-bot capital pool exists in `LIVE` mode** (`capital_per_trade_pct` sizes against 100% of the entire Coinbase portfolio's equity, `live_runner.py:516`), and **no user/account-wide `RiskProfile` cap exists**—running 2+ bots on one exchange account multiplies daily loss limits and crashes on `uq_balance_snapshots` (`F-08`).
- **Start / Stop Lifecycle (`POST /api/bots/{id}/start`, `/stop`):**
  - *Critical Gaps:*
    1. `start_bot` sets `Bot.status = RUNNING` immediately in DB before `BotSupervisor` loads it (up to 5s lag; shows green `"running"` even when `scalper-engine` is stopped or failing recovery!).
    2. `stop_bot` (`api/routers/bots.py:765-796`) **does NOT cancel open resting orders on Coinbase for `LIVE` bots** (`F-01`) and provides **no option to flatten an open live position**.

---

### 1.4 Journey 4: Complete End-to-End Trade Lifecycle Trace

```mermaid
flowchart TD
  A["1. Public WS (market_trades + level2)"] --> B["2. CandleBuilder (1m/5m) + OrderBook (SortedDict)"]
  B --> C["3. OnlineFeatureExtractor.step() (Indicators + 20 ML Features)"]
  C --> D["4. EmaScalper.evaluate_entry() (11 Gates incl. EDGE_BELOW_COSTS)"]
  D -->|Signal| E["5. LoadedModel.predict_proba() + AIPrediction Row"]
  E --> F["6. size_entry() + RiskEngine.evaluate() (18 Checks + KillSwitch)"]
  F -->|Approved| G["7. OrderManager.submit() -> PENDING_SUBMIT -> SUBMITTED"]
  G --> H["8. Coinbase POST /orders -> ACCEPTED (fills=empty)"]
  H --> I["9. CoinbaseUserStream + 30s Reconciler -> GET /orders/historical/fills"]
  I --> J["10. apply_fill_to_position() -> Position OPEN"]
  J --> K["11. on_book (250ms) / on_candle -> _maybe_exit() -> MARKET IOC SELL"]
  K --> L["12. Exit Fill -> Position CLOSED -> long_round_trip() -> Trade + TradePerformance"]
  L --> M["13. Dashboard Poll + /api/stream SSE Snapshot"]
```

**Unsafe, Inconsistent, or Missing Transitions Identified Along This Chain:**
- **Step 2 → 3 (`F-07`, `F-10`, `F-15`):** Inline `BotSupervisor._lock` on Step 1–2 stalls WS `recv()` whenever Step 8–9 makes Coinbase REST calls; `"5m"` bots get 0 warmup candles on restart; live WS feeds real `taker_buy_ratio` into models trained on REST `0.5` fallbacks.
- **Step 4 (`F-06`):** Default `0.60%` TP fails `EDGE_BELOW_COSTS` on retail Coinbase fee tiers (`100%` `NO_TRADE`).
- **Step 6 (`F-08`, `F-09`, `F-30`):** Live `_peak_equity` resets to `0` on restart; `size_entry` budgets `maker_rate` while `RiskEngine` demands `taker_fee` cash; shared exchange accounts crash on `uq_balance_snapshots`.
- **Step 7 → 8 (`F-03`, `F-05`, `F-21`, `F-27`):** Maker orders send `post_only=False` and rest `GTC` forever if unfilled; `ExchangeAuthError` (e.g. 2s clock skew on `nbf`) leaves order permanently stuck in `SUBMITTED`; timeout `UNKNOWN` recovery only checks 100 orders; `SANDBOX` mode wedges on Step 11 `SELL` preview.
- **Step 9 → 11 (`F-01`, `F-02`, `F-04`, `F-22`):** Stops exist **only** in Python memory/DB (zero exchange-resting stop order); `HALTED`/`STOPPED` unloads the bot and abandons open positions; partial `BUY` + early Step 11 `SELL` mutates `CLOSED` position when residual `BUY` fills; `< $1.00` dust loops Step 11 rejections 4x/sec forever.
- **Step 12 → 13 (`F-11`, `F-18`, `F-23`):** `/dashboard` displays `"—"` for Paper/Sandbox wallet; `/dashboard/live` shows gross pre-fee unrealized P&L; `/api/performance` divides live drawdown by hardcoded `$10,000`; SSE keeps streaming after session revocation.

---

### 1.5 Journey 5: User Monitoring, Performance & Risk Warnings

| Monitoring Surface | Actual Data Source | Accuracy & Staleness Audit |
|---|---|---|
| **Portfolio Balance (`/dashboard`)** | `GET /api/performance` (`paper_balances`) & `GET /api/exchanges/{id}/balances` | **Broken in Paper & Sandbox (`"—"`, `F-18`).** Live mode shows real Coinbase `.total` USD/BTC (not mock), but omits Available vs Hold and ignores multi-account setups. |
| **Open Positions & Active Orders (`/dashboard/live`, `/dashboard/trades`)** | `GET /api/stream` (1s SSE) + `GET /api/positions`, `GET /api/orders` | Reflects real DB ledger (updated from confirmed fills, never hardcoded). *Gaps:* Gross unrealized P&L omits exit taker fee; zero manual Cancel Order or Flatten Position action; absent from `/dashboard` overview. |
| **Bot Status (`/dashboard`, `/dashboard/bots`)** | `Bot.status` column in PostgreSQL | **Can be misleading:** Shows `"running"` even when `scalper-engine` container is down or `_start_bot` is failing recovery every 5s (`dashboard/page.tsx` does not check `engine_running`). Lacks `stopping`, `paused`, and `awaiting_reconciliation` states. |
| **Trade History & Performance (`/dashboard`, `/dashboard/trades`)** | `trades` and `trade_performance` tables | Real `NUMERIC(38, 18)` fill-derived net P&L and fees. *Gaps:* No portfolio equity chart; `trades/page.tsx` omits `entry_time`, pagination, and CSV export; live `max_drawdown_pct` uses hardcoded `$10,000` base (`F-23`). |
| **Risk Warnings & Error Notifications (`DashboardShell`, `/dashboard/ai`, `/dashboard/settings`)** | `GET /api/risk/status` (10s poll) + `GET /api/ai/model-status` | In-app `RiskEvent` feed and kill-switch banner are live (until session expires, when 401 is swallowed silently). **Out-of-band email/alert notifications are 100% unimplemented (`F-24`).** |

---

## 2. Specification vs. Repository Drift (`PROJECT_SPEC.md` & `IMPLEMENTATION_PLAN.md`)

| Documented Specification / Plan Claim | Actual Repository Reality (`1ead20e`) | Gap Classification |
|---|---|---|
| `IMPLEMENTATION_PLAN.md` §3: Redis command & event streams (`cmd.bot`, `cmd.killswitch`, `events.*`) between `api` and `engine`. | Not implemented. `BotSupervisor` polls PostgreSQL `SELECT * FROM bots WHERE status='running'` every `5.0s` (`paper/supervisor.py:83, 108`). | Architectural simplification causing `F-01`/`F-02` stop/halt hazards. |
| `IMPLEMENTATION_PLAN.md` §3: CPU-heavy backtesting and ML training executed in `worker`, never `api`. | Not implemented in `worker`. `POST /api/backtests` runs synchronously on FastAPI's event loop; `POST /api/ai/retrain` runs `asyncio.to_thread` inside `api`. | High availability & DoS gap (`F-12`, `API-03`). |
| `PROJECT_SPEC.md` §4 / §8: Portfolio equity curve chart, backtest equity curve visualization, EMA/VWAP/trade-marker chart overlays, and trade `entry_time` column. | API computes `backtest.equity_curve` and `daily_series`, **but frontend renders neither chart**, omits chart indicator/trade overlays, and omits `entry_time` in `trades/page.tsx`. | Frontend visualization gap. |
| `IMPLEMENTATION_PLAN.md` §7: Playwright E2E browser test suite & `docs/RISK_DISCLOSURE.md`. | Zero Playwright tests (`frontend/package.json`) and `docs/RISK_DISCLOSURE.md` does not exist (disclaimers are inline banners). | QA & legal documentation gap (`F-31`). |
| `IMPLEMENTATION_PLAN.md` Risk R9: Exchange server-time offset monitoring for JWT clock skew. | Not implemented (`coinbase/auth.py:50` uses raw `int(time.time())` with `0s` `nbf` leeway). | Live auth reliability gap (`F-27`). |
| `SettingsPage`: Alert toggles (`alert_on_kill_switch`, `alert_on_daily_loss`, `alert_on_bot_halt`) and `"Post-Only Maker"` label (`bots/page.tsx:529`). | Alert toggles have zero backend dispatcher (`F-24`); `"Post-Only Maker"` sends `"post_only": false` (`F-05`). | Placeholder UI / behavioral mismatch. |

---

## 3. Private Trading Application vs. Commercial Multi-User SaaS Gap Analysis (§15)

To avoid over-engineering before trading edge and execution safety are proven, capabilities below are strictly separated into **(A) Required for a Private Single-Operator / Internal Desk** vs. **(B) Required Only Before Accepting External Commercial SaaS Users**.

| Capability Area | Current Status | Needed for Private Live Desk? | Needed for Commercial Multi-User SaaS? | Business Value Justification |
|---|---|---|---|---|
| **Live Order Cancel on Stop/Kill-Switch, Protective Stops & Manual Flatten** | Missing (`F-01`, `F-02`) | **YES — Mandatory** | **YES — Mandatory** | Direct capital protection: prevents orphaned orders and unmonitored BTC crash exposure. |
| **Fee-Tier Viability Gate, Maker `post_only`/TTL, Partial-Fill & Dust Safety** | Partial/Broken (`F-04`–`F-06`) | **YES — Mandatory** | **YES — Mandatory** | Prevents guaranteed fee bleed, adverse-selection fills, and corrupted position accounting. |
| **Out-of-Band Risk/Halt Email or Webhook Alerts + Alertmanager** | Missing (`F-24`) | **YES — Mandatory** | **YES — Mandatory** | A 24/7 automated bot cannot rely on a human staring at an open browser tab to notice a drift halt or engine crash. |
| **Encrypted Automated Off-Site Backups (DB + `ml_artifacts`)** | Partial (`F-25`) | **YES — Mandatory** | **YES — Mandatory** | Preserves tax/financial ledger and encrypted credentials across VPS disk failure. |
| **MFA QR Code + Single-Use Backup Recovery Codes** | Partial (`F-26`) | **YES — High Value** | **YES — Mandatory** | Prevents permanent self-lockout if the operator's authenticator phone is lost or damaged. |
| **Per-Bot Async Queue Isolation & Worker-Offloaded Backtests/Training** | Missing (`F-10`, `F-12`) | **Recommended** (keeps WS live during backtests) | **YES — Mandatory** | Prevents Tenant A's 90-day backtest or slow Coinbase API call from stalling Tenant B's stop-loss execution. |
| **Per-User Quotas (Max Bots, Max Daily Backtests, Max SSE Tabs)** | Missing | **No** (single trusted operator) | **YES — Mandatory** | Protects shared CPU, DB connections, and memory against noisy/abusive free-tier or standard tenants. |
| **Account-Wide `RiskProfile` & Per-Bot Sub-Account Capital Envelopes** | Missing (`F-08`) | **No** (if restricted to 1 live bot per exchange key) | **YES — Mandatory** (if users run multiple bots) | Prevents multiple bots on one Coinbase portfolio from double-spending cash and multiplying daily loss limits. |
| **Self-Service Account Deletion (`DELETE /api/users/me`) & CSV/JSON Tax/GDPR Export** | Missing | **CSV Export only** (for tax accounting) | **YES — Mandatory** | Legal GDPR/CCPA right-to-erasure compliance + mandatory user tax reporting on realized spot trades. |
| **Admin Operations Dashboard & Audit Log Viewer UI** | Backend stubs only (`/api/admin/users`, `/stats`) | **No** (CLI/SQL + `/dashboard/ai` suffices) | **YES — Mandatory** | Customer support needs audited tools to inspect tenant bot halts, trigger global kill switches, and verify user security events. |
| **Guided User Onboarding, Public Landing Page, ToS / Privacy / Risk Disclosure** | Missing (`/` redirects to `/login`) | **No** | **YES — Mandatory** | Reduces user setup errors (least-privilege CDP keys) and establishes contractual liability disclaimers for financial software. |
| **Horizontal Sharded `engine` Replicas + Managed HA Postgres / Redis** | Single-container SPOF | **No** (single hardened VPS +exchange-native stops suffices) | **YES — Mandatory** | Eliminates single-host downtime across paying tenants and enables zero-downtime rolling deploys. |
| **Subscription Tiers, Stripe Billing & Per-Tenant Feature Flags** | Missing | **No — Do NOT build yet** | **YES — Commercial Launch Only** | Zero business value until the strategy demonstrates positive net-of-fee live expectancy; build last after closed-beta validation. |
| **Support Ticketing / Diagnostic Bundle Workflow** | Missing | **No** | **YES — Commercial Launch** | Streamlines triaging user exchange-key and preflight issues without exposing raw credentials. |
