# Phased Engineering Improvement Roadmap — `scalper`

**Audit Date:** 2026-12-07  
**Audited Commit:** `1ead20e` (`main`)  
**Master Report:** [application-audit-report.md](./application-audit-report.md)

**Effort Scale:**
- **`XS`**: Less than half a day (`< 4h`)
- **`S`**: `0.5–2` days
- **`M`**: `3–5` days
- **`L`**: `1–2` weeks
- **`XL`**: More than `2` weeks

---

## 1. Immediate Critical Fixes

### IR-01 — Live Order Cancellation on Stop / Kill Switch, Reduce-Only Halt Monitoring & Manual Flatten (`F-01`, `F-02`, `TD-02`)
- **Priority:** `Critical` (`P0`)
- **Estimated Effort:** `M` (3–4 days)
- **Dependencies:** None
- **Expected Benefit:** Eliminates orphaned real-money resting orders on Coinbase when stopping or halting a bot, keeps protective stop-losses active on open BTC positions during halts, and gives operators a deterministic one-click position exit.
- **Implementation Scope:**
  1. Add `BotStatus.STOPPING` and `LiveBotRunner.cancel_all_open_orders(db, reason=...)` calling `CoinbaseExecutionAdapter.cancel_order` + `reconciler.reconcile`.
  2. Update `POST /api/bots/{id}/stop` and `kill_switch.activate()` to publish an immediate Redis wake-up signal (`cmd.bot`) and transition active live bots through order cancellation (plus optional `flatten_open_position: bool = False`).
  3. Keep `HALTED` bots with an open `Position` loaded in `BotSupervisor` in **reduce-only exit-monitoring mode** (`on_book` / `on_candle` allowed to run `_maybe_exit`, entries blocked) until `Position.status == CLOSED`.
  4. Add `POST /api/bots/{id}/flatten` and `DELETE /api/orders/{id}` endpoints + confirmation modal controls in `/dashboard/live` and `/dashboard/bots`.
  5. Move `md_startup_backfill_hours` gap repair in `engine/runtime.py:57-66` to run concurrently *after* `BotSupervisor` recovers existing live bots and attaches protective exit monitoring.
- **Acceptance Criteria:**
  - Automated integration test starts a `LIVE` bot with an open resting `GTC` order and an open `Position`, calls `POST /api/bots/{id}/stop` and `POST /api/risk/kill-switch`, and verifies `cancel_order` is called on the exchange within `< 2s` with `0` open exchange orders remaining.
  - Automated integration test verifies a `HALTED` live bot with an open BTC position still executes its `STOP_LOSS` sell order when `best_bid <= stop_price`.

### IR-02 — Partial-Fill Position Lifecycle Integrity & Sub-Minimum Dust Quarantine (`F-04`, `F-22`)
- **Priority:** `Critical` (`P0`)
- **Estimated Effort:** `S` (1–1.5 days)
- **Dependencies:** None
- **Expected Benefit:** Prevents late partial fills on resting `BUY` orders from hiding real BTC inside `CLOSED` positions, and prevents `< $1.00` unsellable dust from wedging bots and spamming 691k DB rows/day.
- **Implementation Scope:**
  1. Before `_maybe_exit()` submits any `Side.SELL` exit order, cancel and reconcile any non-terminal (`OPEN_STATES`) `Side.BUY` order for `(bot_id, symbol)`.
  2. In `execution/ledger.py:apply_fill_to_position()`, if `order.position_id` references a `Position` with `status == PositionStatus.CLOSED`, detach and open a fresh `PositionStatus.OPEN` row (logging a high-severity reconciliation event) rather than mutating the closed position.
  3. When remaining `pos.quantity` after an exit or canceled partial entry falls below `max(rules.base_min_size, rules.quote_min_size / mark_price)`, mark the position `CLOSED` (recording a `dust_qty` audit/field and finalizing the `Trade` for the filled round-trip slice) instead of looping impossible exit orders on `on_book`.
- **Acceptance Criteria:**
  - Unit and integration tests cover: (a) `20%` `BUY` fill → `SELL` exit → late `80%` `BUY` fill racing cancel (results in a new tracked `OPEN` `Position`, never mutating the `CLOSED` row); (b) `$0.40` BTC dust remainder after partial fill + cancel closes cleanly with `0` repeated `RISK_REJECTED` rows on subsequent `on_book` ticks.

### IR-03 — Fix `SandboxPreviewExecutionAdapter` Simulated Exit Wedge (`F-03`)
- **Priority:** `Critical` (`P0`)
- **Estimated Effort:** `S` (1 day)
- **Dependencies:** None
- **Expected Benefit:** Makes Stage-2 Coinbase `SANDBOX` testing (`POST /orders/preview` + simulated fills) actually work end-to-end across full entry-and-exit round trips without holding real BTC.
- **Implementation Scope:**
  1. In `SandboxPreviewExecutionAdapter.submit_order()` (`exchanges/coinbase/execution.py:397-405`), execute live `POST /orders/preview` on `Side.BUY` orders (scaling preview `base_size` down to real `available_quote` if `PaperWallet` equity exceeds the user's real USD balance, while still validating live key auth, product status, and commission rate), and validate `Side.SELL` exits locally against live `ProductRules` + synced `FeeModel` whenever real Coinbase `available_base < req.quantity`.
  2. Include `TradingMode.SANDBOX` in `GET /api/performance` `paper_balances` (`api/routers/trading.py:416`).
- **Acceptance Criteria:**
  - Integration test runs a `TradingMode.SANDBOX` bot connected to a real-schema Coinbase account holding `$25 USD` and `0 BTC` through a complete `BUY` entry (validated via `POST /orders/preview`) and `SELL` stop-loss/take-profit exit (`PositionStatus.CLOSED`, `Trade` recorded).

### IR-04 — Enforce Non-Local Secret Validation & Safe Production Compose Defaults (`F-19`)
- **Priority:** `Critical` (`P0`)
- **Estimated Effort:** `XS` (< 0.5 day)
- **Dependencies:** None
- **Expected Benefit:** Eliminates trivial JWT forgery and weak AES master keys on `sandbox`/`paper` deployments and prevents `docker-compose.prod.yml` from booting in `SCALPER_APP_ENV=local` mode.
- **Implementation Scope:**
  1. In `core/config.py:146`, enforce strong 32-byte `jwt_secret`, base64 32-byte `credentials_master_key`, and `cookie_secure=True` whenever `self.app_env not in {AppEnv.LOCAL, AppEnv.TEST}`; replace raw `SHA-256` derivation in `security/crypto.py:62` with `HKDF-SHA256`.
  2. In `docker-compose.prod.yml`, explicitly set `SCALPER_APP_ENV: production` and `env_file: [${SCALPER_PROD_ENV_FILE:-env/production.env}]` across `migrate`, `api`, `engine`, and `worker`.
- **Acceptance Criteria:**
  - `test_config.py` confirms `AppEnv.SANDBOX` and `AppEnv.PAPER` raise `ValidationError` on empty or placeholder secrets.
  - `docker compose -f docker-compose.yml -f docker-compose.prod.yml config` resolves `SCALPER_APP_ENV: production` even when `.env` has `SCALPER_ENV_FILE=env/local.env`.

---

## 2. Security and Trading Safety

### IR-05 — Exchange-Native Protective Stops, True `post_only` Maker Execution, Entry TTL & Fill-Price SL/TP Rescaling (`F-02`, `F-05`, `F-30`)
- **Priority:** `High` (`P0`)
- **Estimated Effort:** `M` (4–5 days)
- **Dependencies:** `IR-01`, `IR-02`
- **Expected Benefit:** Protects live BTC positions on Coinbase even if `scalper-engine` loses power/network; ensures `"Post-Only Maker"` never crosses the spread as a taker or rests stale for hours; anchors stops accurately to realized fill price.
- **Implementation Scope:**
  1. Add `stop_limit_stop_limit_gtc` support to `build_order_configuration()` (`exchanges/coinbase/execution.py`) so `LiveBotRunner` places a resting protective stop-limit order on Coinbase immediately upon confirmed entry fill, canceling/replacing it cleanly when an intrabar TP/timeout/signal exit executes.
  2. Add `post_only: bool = False` directly to `ExchangeOrderRequest` and set `post_only=True` whenever `entry_liquidity == "maker"`, handling Coinbase post-only crossing rejections gracefully as `NO_TRADE`/`CANCELED`.
  3. Add `maker_entry_ttl_bars: int = 1` (configurable `1–5`) to `EmaScalperParams`; auto-cancel unfilled resting entry orders once `ttl_bars` elapse.
  4. Rescale `Position.stop_price` and `Position.take_profit_price` in `apply_fill_to_position()` relative to `pos.avg_entry_price`.
  5. Align `RiskEngine` `available_capital` (`risk/engine.py:118, 192`) to use `maker_rate` when `intent.order_type is OrderType.LIMIT` and `post_only=True`, and use collared `sor_limit_ioc` orders on emergency/market exits.
- **Acceptance Criteria:**
  - Unit and integration tests verify: (a) `"post_only": true` sent on maker entries, (b) unfilled maker order auto-canceled at bar `t + 2`, (c) `stop_price`/`take_profit_price` rescaled to exact `avg_entry_price`, and (d) protective exchange `stop_limit` placed on fill and canceled prior to TP market exit.

### IR-06 — Single-Live-Bot-Per-Account Guard, Persistent Live `peak_equity` & Intratrade Loss Circuit Breaker (`F-08`, `F-09`, `F-22`)
- **Priority:** `Critical` (`P0`)
- **Estimated Effort:** `M` (3 days)
- **Dependencies:** `IR-01`
- **Expected Benefit:** Prevents `uq_balance_snapshots` crashes, prevents multi-bot balance double-spending and multiplied daily loss limits, preserves drawdown protection across restarts, and caps intratrade bleeding.
- **Implementation Scope:**
  1. Enforce at most one active (`STARTING`/`RUNNING`/`HALTED` with open position) `LIVE` bot per `exchange_account_id` in `POST /api/bots/{id}/start` (with `SELECT ... FOR UPDATE` on `ExchangeAccount`), and use `INSERT ... ON CONFLICT DO NOTHING` on `exchange_balance_snapshots`.
  2. Add `peak_equity_quote` column (migration `0008`) to `bots` (or `live_sessions`), updating and rehydrating it in `LiveBotRunner` across restarts, with an audited `"Reset Drawdown High-Water Mark"` action when flat after legitimate external withdrawals.
  3. Evaluate `daily_loss` (rolling 24h UTC window) and `max_drawdown` inside `on_book` / `on_candle` **while a position is open**, triggering an automatic reduce-only exit + `BotStatus.HALTED` when breached.
- **Acceptance Criteria:**
  - Starting a second `LIVE` bot on the same `exchange_account_id` returns `409 exchange_account_in_use`.
  - Restarting `LiveBotRunner` after a `3%` equity drop preserves `drawdown_pct == 3.0%` rather than resetting to `0%`.
  - An open position whose mark-to-market loss crosses `max_daily_loss_quote` immediately triggers a flatten sell order and transitions the bot to `HALTED`.

### IR-07 — Trusted Proxy IP Hardening, Verified-Email MFA Gate, Row-Locked TOTP & Strict CSP (`F-20`, `SEC-04`, `F-30`)
- **Priority:** `High` (`P1`)
- **Estimated Effort:** `S` (1.5–2 days)
- **Dependencies:** None
- **Expected Benefit:** Closes `X-Forwarded-For` rate-limit bypass and >45-char HTTP 500 crashes, prevents pre-verification MFA account hijacking and concurrent TOTP replay, hardens password change, and adds XSS CSP protection.
- **Implementation Scope:**
  1. Replace `--forwarded-allow-ips "*"` in `backend/Dockerfile:36` with `SCALPER_TRUSTED_PROXIES` (default `127.0.0.1`, prod Caddy subnet), and normalize `request.client.host` via `ipaddress.ip_address()` in `api/deps.py:39`.
  2. Require `VerifiedUser` on `POST /api/auth/mfa/setup`, `/enable`, `/disable`, `PATCH /api/bots/{id}`, `PATCH /api/risk/config`, and `AdminUser`.
  3. Use `SELECT ... FOR UPDATE` on `User` in `AuthService.login`, `mfa_enable`, `mfa_disable`, and `change_password`; add rate limit + lockout accounting + TOTP step-up to `POST /api/users/me/password`.
  4. Add strict `Content-Security-Policy` headers in `frontend/next.config.ts`, bounded LRU fallback in `MemoryRateLimiter`, substring recursive secret redaction in `core/logging.py` + `core/audit.py`, and strict `--frozen-lockfile` + `frontend/.dockerignore`.
- **Acceptance Criteria:**
  - Integration tests confirm spoofed `X-Forwarded-For` from untrusted peers is ignored, 80-char `X-Forwarded-For` never returns HTTP 500, unverified MFA setup returns `403`, concurrent identical TOTP codes reject the second request, and Next.js responses carry `Content-Security-Policy`.

---

## 3. Core Functionality

### IR-08 — Fee-Tier Edge Viability Preflight, Timeframe Warmup Fix & Hot-Reload Parity (`F-06`, `F-15`, `F-28`)
- **Priority:** `Critical` (`P0`)
- **Estimated Effort:** `S` (1.5–2 days)
- **Dependencies:** None
- **Expected Benefit:** Prevents users from starting bots that deadlock at `0` trades on retail fee tiers, fixes 5-hour startup blindness on `5m` bots, and ensures hot-reloaded indicator periods take effect immediately.
- **Implementation Scope:**
  1. Add `fee_edge_viability` check to `run_preflight` (`execution/preflight.py`) comparing `cfg.take_profit_pct` against `round_trip_cost(fee_tier, spread, slippage) * params.min_edge_multiple`, failing preflight with actionable fee/target numbers when mathematically unviable.
  2. Add a real-time **Round-Trip Cost & Minimum Viable TP% Calculator** + timeframe presets (`1m VIP`, `5m/15m Retail Swing`) to `/dashboard/bots`.
  3. Update `BotSupervisor.sync_once` (`paper/supervisor.py:128-135`) to load `>= 120` warmup bars matching each bot's `BotConfig.candle_interval` (`1m` or `5m`), and support `15m` aggregation.
  4. In `BaseBotRunner._sync_config`, compare `params.feature_config()` against `self._extractor.cfg` and rebuild + re-warm `OnlineFeatureExtractor` whenever indicator periods change.
- **Acceptance Criteria:**
  - `run_preflight` fails with `fee_edge_viability` when `fee_tier = 40/60 bps` and `take_profit_pct = 0.60%`.
  - Starting a `5m` bot loads `>= 120` `5m` bars immediately (`warmup_bars >= 60` on first tick).

### IR-09 — Paginated `UNKNOWN` Order Reconciliation, Clock-Skew Leeway & User-WS Task Supervision (`F-21`, `F-27`)
- **Priority:** `High` (`P1`)
- **Estimated Effort:** `S` (1.5 days)
- **Dependencies:** None
- **Expected Benefit:** Eliminates false `UNKNOWN -> REJECTED` duplicate-order hazards when >100 historical orders exist, prevents 2-second NTP drift from breaking Coinbase JWT auth, and keeps private fill streaming resilient across transient DB glitches.
- **Implementation Scope:**
  1. Paginate `CoinbaseExecutionAdapter.get_order()` (`/orders/historical/batch` with `start_date = order.created_at - 5m` and cursor loop) and increase live `unknown_grace` from `10s` to `60s`.
  2. Subtract `5` seconds of clock-skew leeway on JWT `nbf` (`int(time.time()) - 5`) in `exchanges/coinbase/auth.py:50`.
  3. Catch `ExchangeAuthError` and `ExchangeError` in `OrderManager.submit()`, transitioning the order to `UNKNOWN` (for reconciler resolution) and halting the bot on `ExchangeAuthError` instead of leaving `SUBMITTED` wedged.
  4. Isolate per-event exceptions inside `BotSupervisor._consume_user_ws` with backoff/resync and periodic `ExchangeAccount.status == ACTIVE` verification; also halt/stop running bots automatically when `DELETE /api/exchanges/{id}` disconnects their key.
- **Acceptance Criteria:**
  - Unit tests verify `get_order` locates an `UNKNOWN` order on page 3 (>200 orders), `nbf` tolerates `+4s` local clock skew, `ExchangeAuthError` never leaves an order wedged in `SUBMITTED`, and `_consume_user_ws` survives a simulated transient DB error.

### IR-10 — Accurate Dashboard Balances & Real Equity Drawdown Accounting (`F-18`, `F-23`, `TD-08`)
- **Priority:** `High` (`P1`)
- **Estimated Effort:** `S` (1 day)
- **Dependencies:** `IR-03`
- **Expected Benefit:** Fixes `"—"` wallet balances in Paper and Sandbox modes and reports true live account drawdown percentages regardless of account size.
- **Implementation Scope:**
  1. Update `frontend/src/app/dashboard/page.tsx:110-113` (and OpenAPI-generated `types.ts`) to display `USD_total`, `USD_available`, `BTC_total`, and `BTC_available` across Paper, Sandbox, and Live modes (supporting account selector when >1 exchange account exists).
  2. Replace hardcoded `base_equity = Decimal("10000")` in `api/routers/trading.py:415` with actual initial/peak equity from `ExchangeBalanceSnapshot` for `LIVE` mode, and compute aggregate P&L/counts in SQL.
- **Acceptance Criteria:**
  - Vitest test on `DashboardOverviewPage` verifies Paper, Sandbox, and Live wallet balances render exact USD/BTC figures.
  - Integration test verifies a `$50` loss on a `$500` live account reports `10.0%` `max_drawdown_pct` (not `0.5%`).

---

## 4. Reliability and Observability

### IR-11 — Async Engine WS Decoupling, Worker-Offloaded Backtests/Training & Redis-Cached SSE (`F-10`, `F-11`, `F-12`, `TD-03`, `TD-04`, `TD-05`)
- **Priority:** `High` (`P1`)
- **Estimated Effort:** `M` (4–5 days)
- **Dependencies:** `TD-01` (recommended)
- **Expected Benefit:** Guarantees sub-millisecond market-data WS consumption during slow REST calls, keeps FastAPI `/health/live` and `/api/risk/kill-switch` responsive under heavy backtesting/retraining, and cuts SSE PostgreSQL load by >95%.
- **Implementation Scope:**
  1. Refactor `BotSupervisor` so `on_trade`, `on_book`, and `on_candle` push non-blockingly into per-bot bounded queues (`coalescing latest book tick`), each processed by its own task with its own `AsyncSession` and per-bot lock.
  2. Offload `POST /api/backtests` (`<= 90d` window limit + rate limit) and `POST /api/ai/retrain` (serialized via advisory lock) to `scalper.worker` (`202 Accepted` + job polling/SSE progress).
  3. Cache per-user bot/position/order state in Redis (invalidated/updated on writes), clamp `/api/stream` `interval_ms >= 1000`, enforce max 3 concurrent SSE connections/user, and re-check `UserSession.revoked_at` every 15s.
- **Acceptance Criteria:**
  - Injecting a 12-second delay on Coinbase REST `fetch_balances` for Bot A causes `0` WS disconnects and `< 50ms` `on_book` stop-loss evaluation delay for Bot B.
  - Running a 90-day 1m backtest returns `202 Accepted` in `< 50ms` while `/health/live` stays `< 20ms`; revoking a session closes active `/api/stream` connections within `<= 15s`.

### IR-12 — Alertmanager Deployment, User Trading Alert Dispatcher & Encrypted Off-Site Backups (`F-24`, `F-25`)
- **Priority:** `High` (`P1`)
- **Estimated Effort:** `M` (3–4 days)
- **Dependencies:** None
- **Expected Benefit:** Delivers immediate out-of-band notifications to both traders and ops when halts, kill switches, drift, or daemon failures occur, and protects against total host loss.
- **Implementation Scope:**
  1. Add `alertmanager` service to `docker-compose.prod.yml`, wire `alerting:` in `infra/prometheus/prometheus.yml`, add `ScalperWorkerDown` to `infra/prometheus/alerts.yml`, and align `SCALPER_METRICS_BEARER_TOKEN` across Prometheus and internal metrics endpoints.
  2. Implement `NotificationDispatcher` consuming `users.preferences` (`alert_on_kill_switch`, `alert_on_daily_loss`, `alert_on_bot_halt`) to send rate-limited SMTP emails (and optional webhook) whenever kill switch activates or a bot transitions to `HALTED`/`ERROR`.
  3. Harden `scripts/backup-postgres.sh` and `restore-postgres.sh`: use `PGPASSWORD`/`.pgpass` (no password in CLI args), archive `ml_artifacts` alongside `pg_dump`, encrypt archives with `age`/GPG, require `.sha256` verification fail-closed on restore, and add a scheduled off-site S3/B2 upload job.
- **Acceptance Criteria:**
  - Integration test verifies triggering a kill switch or balance-drift `HALT` dispatches an alert email when `alert_on_kill_switch` / `alert_on_bot_halt` is `true` (and suppresses when `false`).
  - Backup/restore smoke test encrypts DB + `ml_artifacts`, rejects tampered `.sha256`, and restores both cleanly.

---

## 5. AI/ML Improvements

### IR-13 — Eliminate `taker_buy_ratio` Skew, Net-of-Fee Meta-Labeling, Out-of-Sample Backtest Guard & Drift Circuit Breaker (`F-07`, `F-14`, `F-16`, `F-17`, `F-29`, `TD-09`)
- **Priority:** `Critical` (`P0` before enabling `use_ai_filter=true` in live trading)
- **Estimated Effort:** `M` (4 days)
- **Dependencies:** `IR-08`
- **Expected Benefit:** Ensures ML probability estimates reflect true net-after-fee win probability on `EmaScalper` signals without train/serve covariate shift or in-sample backtest leakage.
- **Implementation Scope:**
  1. Update `marketdata/store.py:upsert_candles` to `COALESCE(excluded.taker_buy_volume, candles.taker_buy_volume)` so REST repairs stop wiping WS taker flow; remove `taker_buy_ratio` from `FEATURE_NAMES` (`FEATURE_SET_VERSION = "v2"`) unless training exclusively on candles with non-null `taker_buy_volume`.
  2. Deduct round-trip maker/taker fees and exit slippage inside `resolve_triple_barrier` (`ml/labeling.py`) and parameterize `_run_economic_test` (`ml/training.py`) with realistic account/request fee rates instead of hardcoded `0/5 bps`.
  3. Default `candidate_only=True` (meta-labeling `EmaScalper` candidate bars), persist `candle_interval` in `LabelSpec`, and warn/block in `run_preflight` when `BotConfig` TP/SL/interval diverges from `active_model.label_spec`.
  4. Reject (or require explicit `allow_in_sample=True` with `IN_SAMPLE` warning banner) `/api/backtests` runs with `use_ai_filter=True` whose `[data_start, data_end]` overlaps `[mv.train_start, mv.val_end]`; compute backtest Sharpe/Sortino from daily UTC returns (`sqrt(365)`).
  5. Remove DB writes from `GET /api/ai/predictions`, fix `resolve_pending_predictions` to score each prediction using its own model's `label_spec["candle_interval"]`, cache `LoadedModel` in memory by `(mv.id, mv.artifact_sha256)`, and auto-suspend/demote an active model if rolling 100-sample live Brier score exceeds climatology by tolerance.
- **Acceptance Criteria:**
  - Unit tests verify: (a) `label=1` requires clearing entry + exit fees + slippage, (b) `POST /api/backtests` with `use_ai_filter=True` overlapping `train_start..val_end` returns `422 in_sample_model_overlap`, (c) a `"5m"` bot never alters `"1m"` prediction horizons, and (d) degraded rolling Brier score trips the model drift circuit breaker.

---

## 6. User Experience

### IR-14 — Multi-Tab Auth Refresh Lock, MFA QR + Recovery Codes, Equity Curve Visualizations & Accessibility Polish (`F-13`, `F-26`, `TD-12`)
- **Priority:** `High` (`P1`)
- **Estimated Effort:** `M` (4 days)
- **Dependencies:** `IR-07`, `IR-10`
- **Expected Benefit:** Stops multi-tab false-positive session logouts, prevents permanent MFA lockouts, visualizes portfolio/backtest equity and live chart execution levels, and brings forms/modals to WCAG AA quality.
- **Implementation Scope:**
  1. Wrap `tryRefreshSession()` in `frontend/src/lib/api.ts` with `navigator.locks.request("scalper-auth-refresh", ...)` + `BroadcastChannel` notification, redirect cleanly to `/login` when refresh fails terminally, reconnect `/dashboard/live` `EventSource` through auth refresh on error, and add a 5-second rotated-token grace window in `auth/service.py:316`.
  2. Render an inline SVG QR code from `otpauth_uri` during MFA enrollment and generate/display 8 Argon2/SHA-256-hashed single-use MFA backup recovery codes (usable at `/login`).
  3. Populate `/dashboard/settings` exchange connect fields dynamically from `GET /api/exchanges/supported` (removing the broken `"sandbox"` option).
  4. Render: (a) Portfolio Equity & Drawdown chart on `/dashboard`, (b) Backtest Equity Curve, Sharpe/Sortino, and Trade table on `/dashboard/bots`, (c) EMA-9/EMA-21/VWAP, trade fill markers, active TP/SL price lines, net-of-fee unrealized P&L, and live multi-timeframe (`5m`/`15m`/`1h`) updates on `/dashboard/live`, and (d) `entry_time`, pagination, and CSV export on `/dashboard/trades`.
  5. Add explicit `<label>` elements on all Settings inputs, focus-trapped confirmation modals on Kill Switch / Disconnect Key / Flatten Position / Live Confirmation, `aria-current="page"`, and a collapsible mobile sidebar drawer.
- **Acceptance Criteria:**
  - Opening 3 concurrent tabs with an expired `sc_access` cookie rotates `sc_refresh` once without revoking the session family.
  - Playwright E2E + Vitest tests verify MFA recovery-code login, equity curve rendering, CSV trade export, and zero WCAG label/modal violations.

---

## 7. SaaS Expansion

### IR-15 — Multi-Tenant Quotas, Account-Wide Risk Envelopes, GDPR Lifecycle, Admin Ops UI, Horizontal Sharding & Billing (`F-08`, `F-31`)
- **Priority:** `Medium` (`P2` — Required before external multi-user onboarding; **defer Stripe billing until live trading edge is proven**)
- **Estimated Effort:** `XL` (3–4 weeks across sub-phases)
- **Dependencies:** `IR-01` through `IR-14`
- **Expected Benefit:** Transforms `scalper` from a hardened single-operator trading desk into a resilient, compliant, horizontally scalable multi-tenant SaaS.
- **Implementation Scope:**
  1. **Quotas & Account-Wide Risk Envelopes (`M`):** Enforce per-tier limits (max bots, max live bots, max daily backtests, max SSE streams) and introduce an account-level `RiskProfile` capping aggregate daily loss and total BTC exposure across multiple bots on one user/exchange account.
  2. **GDPR / Tax Account Lifecycle (`M`):** Implement `GET /api/users/me/export` (JSON/CSV archive of profile, trades, orders, fills, audit logs) and `DELETE /api/users/me` (stops bots, cancels live orders, revokes sessions, crypto-shreds all `ApiCredential` + `mfa_secret_enc` keys, and anonymizes/deletes PII).
  3. **Admin Operations Portal & Audit Viewer (`M`):** Build `/dashboard/admin` for `UserRole.ADMIN` (tenant list, lock/unlock, verified MFA reset workflow, Global Kill Switch with mandatory reason, system health/bot error inspector, and searchable `AuditLog` viewer; plus `/dashboard/settings` user security audit log).
  4. **Onboarding, Legal & Support (`S`):** Add public landing page, step-by-step Coinbase CDP key wizard, `docs/RISK_DISCLOSURE.md` + Terms/Privacy acceptance versioning, and diagnostic support bundle export.
  5. **Horizontal Engine Sharding & HA Data Tier (`L`):** Add Redis lease-based bot assignment across `N` `scalper-engine` replicas, canary/pinned `ModelVersion` rollouts, and managed Postgres HA + Redis Sentinel deployment templates.
  6. **Subscription Tiers & Stripe Billing (`L` — Build Last):** Add plan entitlements and Stripe Checkout/Customer Portal webhooks only after closed-beta live performance validates commercial product-market fit.
- **Acceptance Criteria:**
  - Chaos test kills 1 of 2 `scalper-engine` replicas under active load; surviving replica acquires orphaned bot leases within `< 15s`, reconciles open orders without duplicates, and resumes exit monitoring.
  - Self-service account deletion integration test confirms active live orders are canceled, ciphertexts are zeroed (`b""`), sessions fail immediately, and exported CSV reconciles 100% of closed trades.
