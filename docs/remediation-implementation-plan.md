# Priority-Ordered Remediation Implementation Plan — `scalper`

**Plan Date:** 2026-12-07  
**Baseline Commit:** `1ead20e` (`main`)  
**Source Audits:** [application-audit-report.md](./application-audit-report.md) · [application-gap-analysis.md](./application-gap-analysis.md) · [production-readiness-checklist.md](./production-readiness-checklist.md) · [technical-debt-register.md](./technical-debt-register.md) · [improvement-roadmap.md](./improvement-roadmap.md)

> **Safety Constraint:** Live trading remains strictly disabled (`SCALPER_LIVE_TRADING_ENABLED=false`) across all implementation and verification steps. Zero real exchange orders or production credentials are used; all exchange execution and fault-injection tests run against deterministic mock/fake adapters and simulated venues.

---

## Execution Strategy (Incremental Batches)

To prevent regression risk across interdependent subsystems, remediation is organized into **four priority-ordered batches**:

1. **Batch 1 (Immediate Execution — P0 Critical Security, Trading Safety, Financial Data Integrity & Execution Reliability):** Resolves `F-01`, `F-02`, `F-03`, `F-04`, `F-05`, `F-08`, `F-09`, `F-13` (backend grace + frontend lock), `F-18`, `F-19`, `F-20`, `F-21`, `F-22`, `F-23`, `F-27`, `F-30` (maker fee risk parity & HKDF).
2. **Batch 2 (P0/P1 Quantitative Fee Viability, Strategy Warmup/Hot-Reload & AI/ML Skew/Labeling Remediation):** Resolves `F-06`, `F-07`, `F-14`, `F-15`, `F-16`, `F-17`, `F-28`, `F-29`.
3. **Batch 3 (P1 Async Architecture, Worker Job Offloading, SSE Hardening, Alerting & Encrypted Backups):** Resolves `F-10`, `F-11`, `F-12`, `F-24`, `F-25`, `F-32`, `TD-01`, `TD-03`–`TD-11`.
4. **Batch 4 (P1/P2 Operator UX, Accessibility, Playwright E2E Suite & Multi-Tenant SaaS Controls):** Resolves `F-26`, `F-30` (CSP/Docker/CI), `F-31`, `IR-14`, `IR-15`.

---

## Batch 1: Critical Security, Trading Safety, Financial Data Integrity & Execution Reliability (Implementing First)

### Issue B1-1 — Non-Production Secret Enforcement, Safe Production Compose Defaults, HKDF Key Derivation & Proxy IP Hardening (`F-19`, `F-20`, `F-30`)
- **Exact Files & Components:**
  - `backend/src/scalper/core/config.py` (`Settings`, `Settings._enforce_safety`)
  - `backend/src/scalper/security/crypto.py` (`_decode_master_key`, `KeyRing.from_settings`)
  - `backend/src/scalper/api/deps.py` (`get_request_context`, `_sanitize_client_ip`, `require_role`)
  - `backend/Dockerfile` (`CMD` `--forwarded-allow-ips`)
  - `docker-compose.prod.yml` (`migrate`, `api`, `engine`, `worker` environment & `env_file`)
  - `env/paper.env.example`, `env/sandbox.env.example`, `env/testnet.env.example`
- **Proposed Solution:**
  1. Require strong `>= 32`-char `jwt_secret`, base64-encoded 32-byte `credentials_master_key`, and `cookie_secure=True` for **every** `AppEnv` except `AppEnv.LOCAL` and `AppEnv.TEST` (`smtp` remains mandatory in `AppEnv.PRODUCTION`).
  2. Replace raw `hashlib.sha256` in `_decode_master_key(..., allow_derived=True)` with `HKDF(algorithm= hashes.SHA256(), length=32, salt=b"scalper-hkdf-salt-v1", info=b"scalper-dev-master-key")` and restrict `allow_derived` strictly to `AppEnv.LOCAL` and `AppEnv.TEST`.
  3. Add `trusted_proxies: str = "127.0.0.1"` (`SCALPER_TRUSTED_PROXIES`) to `Settings` and `backend/Dockerfile` (`sh -c` exec form passing `--forwarded-allow-ips "${SCALPER_TRUSTED_PROXIES:-127.0.0.1}"`), and normalize `request.client.host` via `ipaddress.ip_address()` in `get_request_context` (returning `None` on malformed or `> 45`-char inputs to prevent `VARCHAR(45)` HTTP 500 truncation errors).
  4. Pin `SCALPER_APP_ENV: production` and `env_file: [${SCALPER_PROD_ENV_FILE:-env/production.env}]` explicitly inside `docker-compose.prod.yml`.
- **Dependencies:** None.
- **Acceptance Criteria:**
  - `AppEnv.SANDBOX` and `AppEnv.PAPER` reject empty/placeholder secrets and `cookie_secure=False`.
  - Oversized (`> 45` chars) or invalid `request.client.host` values normalize safely to `None` without raising DB errors.
  - `docker-compose.prod.yml` forces `SCALPER_APP_ENV=production`.
- **Automated Tests:** Update `backend/tests/unit/test_config.py`, `backend/tests/unit/test_crypto.py`, and add IP-sanitization unit tests in `backend/tests/unit/test_security_primitives.py`.
- **Estimated Effort:** `S` (0.5 day).

---

### Issue B1-2 — Pre-Verification MFA Hijack Prevention, Row-Locked TOTP Anti-Replay, Password-Change Hardening & Multi-Tab Refresh Grace (`F-13`, `F-20`, `SEC-03`, `SEC-04`)
- **Exact Files & Components:**
  - `backend/src/scalper/api/routers/auth.py` (`mfa_setup`, `mfa_enable`, `mfa_disable`)
  - `backend/src/scalper/api/routers/users.py` (`change_password`, `revoke_session`)
  - `backend/src/scalper/api/schemas/auth.py` (`ChangePasswordRequest`)
  - `backend/src/scalper/api/deps.py` (`require_role` → `VerifiedUser`)
  - `backend/src/scalper/auth/service.py` (`AuthService._user_by_email`, `login`, `refresh`, `change_password`, `mfa_enable`, `mfa_disable`, `reset_password`)
  - `backend/src/scalper/core/ratelimit.py` (`PASSWORD_CHANGE_USER`)
  - `frontend/src/lib/api.ts` (`tryRefreshSession` cross-tab `navigator.locks` coordination + terminal 401 event)
  - `frontend/src/components/auth-provider.tsx` (listen for terminal session expiry and clear stale user state)
- **Proposed Solution:**
  1. Require `VerifiedUser` on `POST /api/auth/mfa/setup`, `/mfa/enable`, `/mfa/disable`, and `AdminUser` (`require_role`). If `reset_password` runs on an account whose `email_verified_at` is `None`, clear any unverified MFA state and mark the email verified upon proving inbox ownership via the reset link.
  2. Lock the `User` row (`with_for_update()`) in `AuthService.login`, `mfa_enable`, `mfa_disable`, and `change_password` to serialize `mfa_last_step` anti-replay checks and `failed_login_count` increments.
  3. Add `PASSWORD_CHANGE_USER = Limit("pwchange_user", 5, 300)`, lockout failure counting on bad `current_password`, optional `totp_code: str | None = None` on `ChangePasswordRequest` (required when `user.mfa_enabled=True`), and `record_audit` on `DELETE /api/users/me/sessions/{session_id}`.
  4. Add a `5-second` same-family grace window in `AuthService.refresh` when `sess.revoked_reason == "rotated"` and `(now - sess.revoked_at) <= timedelta(seconds=5)` (issuing a fresh access/refresh pair on the active child session instead of falsely tripping `reuse_detected` across two concurrent browser tabs, while still revoking the family after 5s or on second reuse), paired with `navigator.locks` in `frontend/src/lib/api.ts`.
- **Dependencies:** `B1-1`.
- **Acceptance Criteria:**
  - Unverified users receive `403 email_not_verified` on `/api/auth/mfa/setup` and `/mfa/enable`.
  - MFA-enabled users must supply a valid, non-replayed `totp_code` on `POST /api/users/me/password`.
  - Two concurrent `/api/auth/refresh` calls within 2 seconds do not revoke the session family, whereas replay after `> 5s` revokes the entire family with `reuse_detected`.
- **Automated Tests:** New unit/integration tests in `backend/tests/unit/test_security_primitives.py`, `backend/tests/integration/test_auth_api.py`, and `frontend/src/__tests__/api-security.test.ts`.
- **Estimated Effort:** `S` (1 day).

---

### Issue B1-3 — Live Order Cancellation on Stop / Kill Switch, Reduce-Only `HALTED` Position Supervision & Manual Cancel/Flatten Endpoints (`F-01`, `F-02`)
- **Exact Files & Components:**
  - `backend/src/scalper/execution/live_runner.py` (`LiveBotRunner.cancel_all_open_orders`, `LiveBotRunner.flatten_open_position`, `on_book`, `on_candle`)
  - `backend/src/scalper/paper/runner.py` (`PaperBotRunner.flatten_open_position`, `on_book`, `on_candle`)
  - `backend/src/scalper/paper/supervisor.py` (`BotSupervisor.sync_once`, `_should_keep_loaded`, per-bot DB session isolation)
  - `backend/src/scalper/api/routers/bots.py` (`stop_bot`, `POST /api/bots/{bot_id}/flatten`, `POST /api/bots/{bot_id}/cancel-orders`)
  - `backend/src/scalper/risk/kill_switch.py` & `backend/src/scalper/api/routers/risk.py` (`kill_switch` cancels open orders across affected bots)
  - `backend/src/scalper/engine/runtime.py` (run startup candle backfill as a background task rather than blocking `BotSupervisor` recovery)
- **Proposed Solution:**
  1. Implement `LiveBotRunner.cancel_all_open_orders(db, reason=...)` and `flatten_open_position(db, reason=...)` (plus matching `PaperBotRunner.flatten_open_position`).
  2. Update `POST /api/bots/{bot_id}/stop` (`bots.py`) and `POST /api/risk/kill-switch` (`risk.py`) so that for `TradingMode.LIVE` bots with open orders (or when `flatten_position=True`), credentials are decrypted via `decrypt_account_credentials` and open Coinbase orders are canceled immediately via `CoinbaseExecutionAdapter` + `OrderManager.cancel` (gracefully recording any cancel failure for `BotSupervisor` retry rather than stranding orders). Add explicit `POST /api/bots/{bot_id}/flatten` and `POST /api/bots/{bot_id}/cancel-orders` endpoints.
  3. Update `BotSupervisor.sync_once()` (`paper/supervisor.py`) so bots with `Bot.status == BotStatus.HALTED` (or `STOPPED`) that still have an active (`status != CLOSED`) `Position` or `OPEN_STATES` `Order` remain loaded in **protective reduce-only mode**: on load/tick they cancel any open `Side.BUY` entry orders, block all new entries, and continue running `_maybe_exit()` stop-loss/take-profit monitoring (`on_book` / `on_candle` permit `_maybe_exit` when `bot.status in {BotStatus.RUNNING, BotStatus.HALTED}`!) until flat.
  4. Run `md_startup_backfill_hours` in `engine/runtime.py` as an async background task so `BotSupervisor` recovers existing live positions immediately on boot.
- **Dependencies:** `B1-4`, `B1-5`.
- **Acceptance Criteria:**
  - Stopping a `LIVE` bot or engaging User/Bot/Global Kill Switch cancels all open resting exchange orders on the execution adapter.
  - A `HALTED` bot with an open BTC position remains supervised and executes its `STOP_LOSS` sell order when `best_bid <= stop_price`, unloading only once `Position.status == CLOSED` and `0` open orders remain.
  - `POST /api/bots/{bot_id}/flatten` cancels open entry orders and submits a reduce-only market exit for the open position.
- **Automated Tests:** New `BotSupervisor` + `LiveBotRunner` unit and integration tests (`backend/tests/unit/test_live_safety_and_supervisor.py`, `backend/tests/integration/test_live_execution_and_gating.py`).
- **Estimated Effort:** `M` (2–3 days).

---

### Issue B1-4 — Partial-Fill `CLOSED` Position Guard, Sub-Minimum Dust Quarantine, Single-Live-Bot-Per-Account Guard, Persistent Live `peak_equity` & Accurate Drawdown/Wallet Reporting (`F-04`, `F-08`, `F-09`, `F-18`, `F-22`, `F-23`)
- **Exact Files & Components:**
  - `backend/alembic/versions/20261207_0008_bot_peak_equity.py` & `backend/src/scalper/db/models/bots.py` (`Bot.peak_equity_quote`)
  - `backend/src/scalper/execution/ledger.py` (`apply_fill_to_position`, `quarantine_dust_position`)
  - `backend/src/scalper/execution/live_runner.py` (`recover`, `_build_account_state`, `_maybe_exit`, intratrade daily-loss/drawdown flatten)
  - `backend/src/scalper/paper/runner.py` (`_maybe_exit` cancel open `BUY`s + intratrade daily-loss/drawdown flatten)
  - `backend/src/scalper/execution/reconciler.py` (`_extract_and_snapshot_balances` collision safety)
  - `backend/src/scalper/api/routers/bots.py` (`start_bot` single-active-live-bot-per-account check)
  - `backend/src/scalper/api/routers/trading.py` (`get_performance` `SANDBOX` balances + real live snapshot `base_equity`)
  - `frontend/src/lib/types.ts` & `frontend/src/app/dashboard/page.tsx` (`paper_balances.USD_total` / `BTC_total` fix)
- **Proposed Solution:**
  1. **Partial-Fill Safety (`F-04`):** In `_maybe_exit()` (`LiveBotRunner` & `PaperBotRunner`), cancel any open `Side.BUY` order before submitting a `Side.SELL` exit. In `ledger.py:apply_fill_to_position()`, if `pos` resolved via `order.position_id` has `pos.status is PositionStatus.CLOSED`, detach `order.position_id` and open/attach to a non-closed `Position` instead of mutating a closed row.
  2. **Sub-Minimum Dust Quarantine (`F-22`):** Add `is_untradable_dust(qty, ref_price, rules)` (`qty < rules.base_min_size` or `qty * ref_price < rules.quote_min_size`). When an exit fill or a canceled partial entry leaves `0 < pos.quantity` in untradable dust, close the `Position` (`PositionStatus.CLOSED`), record the closed `Trade` for any exited fills (or log a `dust_quarantined` `RiskEvent` for an unexited dust entry slice), preventing infinite `on_book` rejection loops.
  3. **Shared-Account Guard & Snapshot Safety (`F-08`):** Reject `POST /api/bots/{bot_id}/start` (`409 exchange_account_in_use`) if another `TradingMode.LIVE` bot on the same `exchange_account_id` is already `RUNNING`/`STARTING` or holds an open `LIVE` position/order; deduplicate `ExchangeBalanceSnapshot` inserts on `(exchange_account_id, fetched_at, asset)`; and isolate per-bot `AsyncSession` instances in `BotSupervisor`.
  4. **Persistent Live `peak_equity_quote` & Intratrade Loss Flatten (`F-09`, `F-22`):** Add nullable `bots.peak_equity_quote NUMERIC(38, 18)` (migration `0008`), hydrate/persist it in `LiveBotRunner`, and evaluate `daily_loss` + `max_drawdown` inside `_maybe_exit()` so an open position breaching either limit triggers an automatic reduce-only exit (`ExitReason.MANUAL` / risk circuit-breaker) and transitions the bot to `BotStatus.HALTED`.
  5. **Dashboard Wallet & Live Drawdown Fix (`F-18`, `F-23`):** Fix `dashboard/page.tsx` to read `USD_total` / `USD_available` / `BTC_total` (with legacy `.USD` fallback), include `TradingMode.SANDBOX` in `trading.py:416`, and compute `LIVE` `base_equity` in `trading.py:415` from earliest/peak `ExchangeBalanceSnapshot` + `Bot.peak_equity_quote` rather than hardcoded `$10,000`.
- **Dependencies:** None.
- **Acceptance Criteria:**
  - Late fill on a `BUY` order whose initial slice already exited opens a fresh `OPEN` position rather than mutating the `CLOSED` position.
  - Sub-`$1.00` dust position closes cleanly without repeated `on_book` `StrategySignal`/`RiskEvent` writes.
  - `LiveBotRunner` preserves `peak_equity_quote` across instance restarts, and starting a second live bot on the same `exchange_account_id` returns `409`.
  - `/dashboard` displays Paper and Sandbox USD/BTC wallet balances accurately.
- **Automated Tests:** Migration `0008` covered by `test_migrations.py`, unit tests in `test_live_safety_and_supervisor.py`, and frontend test in `frontend/src/__tests__/disclaimers-and-shell.test.tsx`.
- **Estimated Effort:** `M` (2 days).

---

### Issue B1-5 — Maker `post_only=True` + Entry TTL + Fill-Price SL/TP Rescaling, `SandboxPreviewExecutionAdapter` Exit Unblock & Exchange Resilience (`F-03`, `F-05`, `F-21`, `F-27`, `F-30`)
- **Exact Files & Components:**
  - `backend/src/scalper/exchanges/base.py` (`ExchangeOrderRequest.post_only`)
  - `backend/src/scalper/exchanges/coinbase/execution.py` (`build_order_configuration`, `CoinbaseExecutionAdapter.get_order` pagination, `SandboxPreviewExecutionAdapter.submit_order`)
  - `backend/src/scalper/exchanges/coinbase/auth.py` (`JWT_NBF_LEEWAY_SECONDS = 5`)
  - `backend/src/scalper/paper/exchange.py` (`_execute_limit` `post_only` crossing rejection)
  - `backend/src/scalper/strategies/ema_scalper.py` (`EmaScalperParams.maker_entry_ttl_bars`)
  - `backend/src/scalper/risk/models.py` & `backend/src/scalper/risk/engine.py` (`OrderIntent.post_only`, maker fee cash check, `ProductRules.post_only` check)
  - `backend/src/scalper/execution/order_manager.py` (`OrderSubmission.post_only`, catch `ExchangeAuthError`/`ExchangeError` on `submit`, fill-price SL/TP rescaling in `ledger.py`)
  - `backend/src/scalper/execution/live_runner.py` & `backend/src/scalper/paper/runner.py` (pass `post_only=True` on maker entries, cancel stale unfilled entry orders after `maker_entry_ttl_bars`, `unknown_grace=60s`)
  - `backend/src/scalper/paper/supervisor.py` (`_consume_user_ws` exception isolation)
- **Proposed Solution:**
  1. **True Post-Only Maker + Entry TTL + SL/TP Rescaling (`F-05`, `F-30`):**
     - Add `post_only: bool = False` to `ExchangeOrderRequest`, `OrderSubmission`, and `OrderIntent`. Honor `req.post_only or self._post_only_limits` in `build_order_configuration` (`"post_only": True`) and reject marketable `post_only` orders in `PaperExchange._execute_limit` (matching Coinbase).
     - Add `maker_entry_ttl_bars: int = Field(1, ge=1, le=20)` to `EmaScalperParams`; at the start of `on_candle` in `PaperBotRunner` & `LiveBotRunner`, cancel any unfilled (`filled_qty == 0`) resting `LIMIT` entry order whose age `>= maker_entry_ttl_bars * interval` (and if `PARTIALLY_FILLED` past TTL, cancel the unfilled remainder so the active position proceeds cleanly!).
     - Rescale `stop_price` and `take_profit_price` proportionally (`level * avg_entry_price / expected_price`) in `apply_fill_to_position()` so maker bids and slipped market entries keep exact configured `%` / `ATR` distances.
     - Use `fees.fee(notional, Liquidity.MAKER)` in `RiskEngine._entry_checks` when `it.order_type is OrderType.LIMIT and it.post_only`, and block `OrderType.MARKET` when `mkt.rules.post_only` is `True`.
  2. **`SandboxPreviewExecutionAdapter` Fix (`F-03`):**
     - On `Side.SELL` in `SandboxPreviewExecutionAdapter.submit_order()`, validate order precision/notional via `validate_order(req.quantity, ref_px, rules)` without calling real-balance-gated `POST /orders/preview` (since real BTC was never bought on Coinbase). On `Side.BUY`, call `POST /orders/preview`, and if Coinbase returns `PREVIEW_INSUFFICIENT_FUND` solely because the user's real USD balance (`>= $10` verified by preflight) is smaller than the `$10,000` simulated `PaperWallet` order size, retry the preview probe once at `rules.base_min_size` to still verify live endpoint auth, product tradability, and commission preview before matching the full simulated order in `PaperExchange`.
  3. **Paginated `UNKNOWN` Order Lookup, Clock-Skew Leeway & Error Resilience (`F-21`, `F-27`):**
     - Paginate `CoinbaseExecutionAdapter.get_order()` across up to 10 pages of `/orders/historical/batch` (`cursor`) and raise `LiveBotRunner` default `unknown_grace` from `10s` to `60s`.
     - Subtract `5s` leeway on `nbf` in `CoinbaseSigner._token` (`"nbf": issued - 5`).
     - Catch `ExchangeAuthError` and generic `ExchangeError` in `OrderManager.submit()`, transitioning the order to `UNKNOWN` (or `REJECTED` on definitive 401/403 auth rejection while rolling `Position.CLOSING` back to `OPEN`) instead of leaving `SUBMITTED` wedged forever.
     - Catch and log non-cancellation exceptions per event inside `BotSupervisor._consume_user_ws` so transient DB errors never kill the private WS task.
- **Dependencies:** None.
- **Acceptance Criteria:**
  - Maker limit entries carry `"post_only": True`, auto-cancel when unfilled after `maker_entry_ttl_bars`, and rescale SL/TP to `avg_entry_price`.
  - `SandboxPreviewExecutionAdapter` completes a full `BUY` + `SELL` round trip when the real Coinbase account holds `$25 USD` and `0 BTC`.
  - `get_order` finds a timed-out `UNKNOWN` order beyond the first 100 orders; `nbf` includes `-5s` leeway; `ExchangeAuthError` never leaves an order wedged in `SUBMITTED`.
- **Automated Tests:** Update/extend `backend/tests/unit/test_coinbase_execution.py`, `backend/tests/unit/test_coinbase_auth.py`, `backend/tests/unit/test_risk.py`, `backend/tests/unit/test_paper_execution.py`, and `backend/tests/unit/test_live_safety_and_supervisor.py`.
- **Estimated Effort:** `M` (2 days).

---

## Batch 2: Quantitative Fee Viability, Strategy Warmup & AI/ML Remediation (Queued Next)

| Issue ID | Scope & Exact Files | Proposed Solution | Dependencies | Tests & Acceptance Criteria | Effort |
|---|---|---|---|---|---|
| **B2-1 (`F-06`, `F-15`, `F-28`)** | `execution/preflight.py`, `paper/supervisor.py`, `paper/runner.py`, `execution/live_runner.py`, `frontend/src/app/dashboard/bots/page.tsx` | Add `fee_edge_viability` preflight check (`tp_pct >= round_trip_cost(fee_tier) * min_edge_multiple`); load warmup candles matching `bot.candle_interval` (`1m`/`5m`); rebuild `OnlineFeatureExtractor` when `params.feature_config()` changes; add live break-even TP calculator in `/dashboard/bots`. | Batch 1 | Preflight blocks unviable retail fee/TP combinations; `5m` bot warms up immediately on boot; hot-patching `ema_fast` rebuilds extractor. | `S` (1.5d) |
| **B2-2 (`F-07`, `F-14`, `F-16`, `F-17`, `F-29`)** | `marketdata/store.py`, `ml/{features,labeling,training,registry,inference}.py`, `backtest/{service,metrics}.py`, `api/routers/ai.py` | Preserve `COALESCE(excluded.taker_buy_volume, candles.taker_buy_volume)` and drop `taker_buy_ratio` skew (`FEATURE_SET_VERSION="v2"`); deduct round-trip fees + exit slippage in `resolve_triple_barrier` and `_run_economic_test`; default `candidate_only=True`; store `candle_interval` in `LabelSpec`; block in-sample AI backtests overlapping `[train_start, val_end]`; daily Sharpe (`sqrt(365)`); lock `register_trained_model`; remove DB writes from `GET /api/ai/predictions`; cache `LoadedModel`. | `B2-1` | Net-of-fee barrier unit tests; `422` on in-sample AI backtest; `"5m"` bot does not alter `"1m"` prediction horizons; concurrent retrain serialization test. | `M` (4d) |

---

## Batch 3: Async Engine Decoupling, Worker Job Offloading, SSE Scaling, Alerting & Encrypted Backups (Queued Third)

| Issue ID | Scope & Exact Files | Proposed Solution | Dependencies | Tests & Acceptance Criteria | Effort |
|---|---|---|---|---|---|
| **B3-1 (`F-10`, `F-11`, `F-12`, `TD-01`, `TD-03`–`TD-05`)** | `marketdata/service.py`, `paper/supervisor.py`, `api/routers/{backtests,ai,stream}.py`, `worker/runtime.py` | Unify `BaseBotRunner`; push market events into non-blocking per-bot bounded queues; move `/api/backtests` (`<= 90d` cap + rate limit) and `/api/ai/retrain` to async `worker` jobs (`202 Accepted`); cache SSE state in Redis, cap at 3 streams/user (`interval_ms >= 1000`), and re-verify session revocation every 15s. | Batch 1–2 | Slow REST mock on Bot A causes 0 WS stalls on Bot B; 90d backtest keeps `/health/live < 20ms`; revoked session closes SSE within 15s. | `M` (4–5d) |
| **B3-2 (`F-24`, `F-25`, `F-32`)** | `docker-compose.prod.yml`, `infra/prometheus/{prometheus,alerts}.yml`, `core/notifications.py`, `scripts/{backup,restore}-postgres.sh`, `domain/order_state.py`, `worker/runtime.py` | Deploy `alertmanager` + `ScalperWorkerDown`; implement SMTP/webhook `NotificationDispatcher` honoring `users.preferences`; `age`-encrypt backups of DB + `ml_artifacts` with mandatory `.sha256` check and `.pgpass`; delete dead `domain/order_state.py`; use Timescale `drop_chunks()`. | Batch 1 | Kill-switch / halt dispatches user alert email; encrypted backup/restore smoke test passes with `ml_artifacts`. | `M` (3–4d) |

---

## Batch 4: Operator UX Polish, Playwright E2E Suite & Multi-Tenant SaaS Controls (Queued Fourth)

| Issue ID | Scope & Exact Files | Proposed Solution | Dependencies | Tests & Acceptance Criteria | Effort |
|---|---|---|---|---|---|
| **B4-1 (`F-26`, `F-30`, `F-31`, `IR-14`)** | `frontend/next.config.ts`, `frontend/Dockerfile`, `frontend/src/app/dashboard/**`, `.github/workflows/*.yml`, `.gitleaks.toml`, `core/logging.py` | Strict Next.js CSP; `--frozen-lockfile` + `frontend/.dockerignore`; dynamic `/api/exchanges/supported` select; MFA SVG QR + 8 hashed recovery codes; portfolio & backtest equity curves + chart overlays + net unrealized P&L + CSV trade export; WCAG labels & confirmation modals; Playwright E2E suite. | Batch 1–3 | Playwright E2E suite passes full Register → MFA Recovery → Paper/Sandbox → Backtest → Kill Switch journeys in CI. | `L` (1.5w) |
| **B4-2 (`IR-15`)** | `api/routers/{users,admin}.py`, `frontend/src/app/dashboard/admin/page.tsx`, `engine/` lease sharding | Per-user bot/backtest/SSE quotas; account-wide `RiskProfile`; `DELETE /api/users/me` + `GET /api/users/me/export`; Admin ops UI & audit viewer; Redis lease-sharded `engine` workers; `docs/RISK_DISCLOSURE.md`. | `B4-1` | Multi-tenant quota, self-service crypto-shredding deletion, and 2-replica `engine` failover chaos tests pass. | `XL` (2–3w) |
