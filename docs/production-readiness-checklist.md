# Production Readiness Checklist — `scalper`

**Audit Date:** 2026-12-07  
**Audited Commit:** `1ead20e` (`main`)  
**Master Report:** [application-audit-report.md](./application-audit-report.md)

This checklist enforces progressive, evidence-based release gates across four distinct operational stages. **A later stage MUST NOT be entered until 100% of items in all preceding stages are checked `[x]` and verified by automated tests or live runbook drills.**

---

## Stage 1: Paper Trading Readiness (`TradingMode.PAPER`)

**Current Verdict:** **CONDITIONAL NO-GO** (11 / 15 passed — 4 targeted fixes required before reliable paper strategy evaluation).

### Core Engine, Market Data & Paper Simulation
- [x] **Public Coinbase WebSocket & L2 Order Book Integrity:** Sequence-tracked L2 `SortedDict` order book resyncs automatically on crossed books or sequence gaps (`marketdata/orderbook.py`, `test_md_orderbook.py`).
- [x] **1m & 5m Candle Aggregation + Gap Repair:** Missing minutes are detected and backfilled from Coinbase REST (`marketdata/backfill.py`, `worker/runtime.py`, `test_md_store.py`).
- [x] **Exact Fixed-Point `Decimal` Accounting:** All prices, quantities, fees, and P&L use `NUMERIC(38, 18)` / `Decimal` with zero `Float` DB columns (`core/money.py`, `test_models_metadata.py`).
- [x] **L2 Book-Walk Slippage & Fee Deduction in `PaperExchange`:** Simulated fills walk visible L2 depth plus `extra_slippage_bps` and deduct maker/taker fees (`paper/exchange.py`, `test_paper_execution.py`).
- [x] **Paper Crash/Restart State Recovery:** `PaperBotRunner.recover()` rehydrates `PaperWallet`, `peak_equity`, open orders, and indicator warmup (`paper/runner.py:136-238`, `test_paper_and_backtest_api.py`).
- [x] **Explicit Hypothetical Simulation Disclaimers:** Every Paper/Backtest response and UI screen displays `HYPOTHETICAL SIMULATION` disclaimers (`disclaimers-and-shell.test.tsx`).
- [ ] **Paper Wallet Balance Display on `/dashboard` (`F-18`):** Fix `dashboard/page.tsx:110-111` reading `paper_balances.USD`/`BTC` instead of `USD_total`/`BTC_total` so simulated balances actually render instead of `"—"`.
- [ ] **Resting Maker Limit Order TTL & Fill-Price SL/TP Rescaling (`F-05`):** Auto-cancel unfilled `GTC` maker entry orders after `1–2` bars (matching `BacktestEngine`) and rescale `stop_price`/`take_profit_price` to actual `avg_entry_price`.
- [ ] **`5m` Timeframe Startup Warmup (`F-15`) & Hot-Patch Extractor Rebuild (`F-28`):** Load warmup candles matching `bot.candle_interval` in `BotSupervisor.sync_once()` (fixing 5-hour blindness on `5m` bots) and rebuild `OnlineFeatureExtractor` when `strategy_params` indicator periods change.
- [ ] **Fee-Tier Economic Presets & Break-Even Guidance (`F-06`):** Surface live break-even `take_profit_pct` vs configured fee rates in `/dashboard/bots` so default bots/backtests do not silently deadlock at `0` trades (`EDGE_BELOW_COSTS`).

### Research & AI Filter Integrity (If `use_ai_filter=true`)
- [x] **Purged & Embargoed Chronological Splits + Calibration:** Walk-forward split purges overlapping label horizons and calibrates probabilities (`ml/splits.py`, `ml/training.py`, `test_ml.py`).
- [x] **Pure-JSON SHA-256 Model Bundles & Veto-Only Risk Gate:** Zero `pickle`/`joblib` code execution; AI can only veto entries (`ml/bundle.py`, `risk/engine.py:162-182`).
- [ ] **Eliminate `taker_buy_ratio` Train/Serve Skew (`F-07`):** Remove `taker_buy_ratio` from `FEATURE_NAMES` (or train exclusively on WS-preserved `taker_buy_volume` with `COALESCE` upserts) so live WS inference matches training feature distributions.
- [ ] **Net-of-Fee Barrier Labels, Meta-Label Alignment & Out-of-Sample Backtest Guard (`F-14`, `F-16`, `F-17`):** Deduct realistic round-trip fees in `resolve_triple_barrier` and `_run_economic_test`, default `candidate_only=True`, persist `candle_interval` in `LabelSpec`, and block `/api/backtests` from scoring an active ML model in-sample over `[train_start, val_end]`.
- [x] **Automated Lint, Strict Typecheck & Unit Tests Green:** `ruff check`, `mypy --strict` (130 files), `pytest tests/unit` (330 passed), `tsc --noEmit`, and `vitest` (9 passed) all pass.

---

## Stage 2: Exchange Sandbox Order-Preview Readiness (`TradingMode.SANDBOX`)

**Current Verdict:** **NO-GO** (4 / 9 passed — blocked by `F-03` broken exit preview, `F-19` blank sandbox secrets, and `F-26` UI dropdown bug).

- [x] **AES-256-GCM Envelope Encryption with Per-Record Wrapped DEKs & AAD:** `ApiCredential` keys encrypted at rest and crypto-shredded on disconnect (`security/crypto.py`, `test_crypto.py`, `test_exchanges_api.py`).
- [x] **Fail-Closed Rejection of Transfer/Withdrawal-Capable Keys:** `assess_permissions` rejects `can_transfer=True` or `None` at connect, revalidate, and preflight (`exchanges/base.py:245-266`).
- [x] **Hard Block Against Real Order Placement in Sandbox Mode:** `CoinbaseExecutionAdapter` initialized with `live_trading_enabled=False` refuses `POST /orders` (`exchanges/coinbase/execution.py:181-185`, `paper/supervisor.py:187-189`).
- [x] **Live Account Fee-Tier & Product-Rule Sync:** `run_preflight` fetches real Coinbase `/transaction_summary` fees and `BTC-USD` `ProductRules` (`execution/preflight.py:290-379`).
- [ ] **Fix `SandboxPreviewExecutionAdapter` Simulated `SELL` Exit Wedge (`F-03`):** Do not call real-balance-dependent `POST /orders/preview` on simulated `SELL` exits (or entries exceeding real USD balance) when real BTC was never purchased on Coinbase; validate exits locally against synced `ProductRules` + `FeeTier` so sandbox positions can close cleanly.
- [ ] **Fix Sandbox Wallet Reporting (`F-18`):** Include `TradingMode.SANDBOX` in `GET /api/performance` `paper_balances` (`api/routers/trading.py:416`) and render on `/dashboard`.
- [ ] **Remove Broken `"sandbox"` Option from Settings Coinbase Form (`F-26`):** Populate environment options dynamically from `GET /api/exchanges/supported` (`["production"]`) so users do not hit HTTP `422`.
- [ ] **Enforce Strong Secrets & `cookie_secure=True` in `AppEnv.SANDBOX` / `PAPER` (`F-19`):** Update `core/config.py:146` to enforce 32-byte `jwt_secret` and base64 32-byte `credentials_master_key` in every environment except `local`/`test`.
- [ ] **72-Hour Continuous Sandbox Soak Test Passed:** Execute >= 72 hours of uninterrupted `SANDBOX` runtime against live Coinbase market data + `POST /orders/preview` with zero unhandled exceptions, zero stuck positions, and verified restart recovery.

---

## Stage 3: Private Single-Operator Live Trading Readiness (`TradingMode.LIVE`)

**Current Verdict:** **NO-GO** (6 / 20 passed — **DO NOT enable `SCALPER_LIVE_TRADING_ENABLED=true` until all 20 items are `[x]`**).

### Execution Safety & Capital Protection Gates
- [x] **Triple Live Activation Gate Enforced in API & Engine:** Requires `SCALPER_APP_ENV=production` + `SCALPER_LIVE_TRADING_ENABLED=true` + typed `I UNDERSTAND LIVE TRADING RISKS` confirmation + passing 8-check `run_preflight` (`core/config.py:144`, `api/routers/bots.py:541-674`, `paper/supervisor.py:206-216`).
- [x] **Never Auto-Retry `POST /orders` & Deterministic `client_order_id`:** Network timeouts transition to `OrderState.UNKNOWN` and reconcile idempotently; `DUPLICATE_CLIENT_ORDER_ID` recovers existing order (`exchanges/coinbase/execution.py:180-225`, `test_coinbase_execution.py`).
- [x] **Confirmed-Fill-Only Ledger & Base-Asset Drift Halt:** Positions mutate strictly from `OrderFill` records; `ExchangeReconciler` halts the bot if Coinbase BTC drops below ledger open quantity (`execution/reconciler.py:260-307`, `test_live_execution_and_gating.py`).
- [ ] **Cancel All Open Coinbase Orders on `stop_bot` & `kill_switch` (`F-01`):** `POST /api/bots/{id}/stop` and `POST /api/risk/kill-switch` cancel every non-terminal exchange order via `CoinbaseExecutionAdapter.cancel_order` and reconcile fills before unloading.
- [ ] **Exchange-Native Protective Stop Orders & Reduce-Only `HALTED` Supervision (`F-02`):** Keep `HALTED` bots loaded in reduce-only exit-monitoring mode (never abandoning open BTC positions), decouple startup backfill from live bot recovery, and place exchange-resting `stop_limit` protective orders upon entry fill.
- [ ] **Manual Emergency Flatten Position & Cancel Order Controls (`F-01`, `F-02`):** Expose `POST /api/bots/{id}/flatten` and `DELETE /api/orders/{id}` in API and UI (with confirmation modal).
- [ ] **True `post_only=True` Maker Execution & `RiskEngine` Fee Parity (`F-05`, `F-30`):** Pass `"post_only": true` on maker limit entries and align `size_entry` vs `RiskEngine` fee cash checks.
- [ ] **Partial-Fill `CLOSED` Position Guard & Sub-Minimum Dust Handling (`F-04`, `F-22`):** Cancel residual open `BUY` orders prior to any `SELL` exit, never mutate `Position` rows with `status == CLOSED`, and quarantine `< $1.00` dust remainders without infinite exit loops.
- [ ] **Single-Live-Bot-Per-Exchange-Account Enforcement (`F-08`):** Reject starting a second live bot on an already-active `exchange_account_id` (`HTTP 409`) and use `ON CONFLICT DO NOTHING` on `exchange_balance_snapshots`.
- [ ] **Persistent Live `peak_equity_quote` & Intratrade Daily-Loss/Drawdown Halt (`F-09`, `F-22`, `F-23`):** Persist live high-water-mark equity in PostgreSQL across restarts, evaluate daily-loss/drawdown intratrade, and replace hardcoded `$10,000` in `GET /api/performance` with real snapshot equity.
- [ ] **Fee-Tier Edge Viability Gate in `run_preflight` (`F-06`):** Fail live preflight if `BotConfig.take_profit_pct` cannot clear `round_trip_cost(acct.fee_tier) * min_edge_multiple`.
- [ ] **Paginated `UNKNOWN` Order Reconciliation, JWT `nbf` Leeway & User-WS Task Supervisor (`F-21`, `F-27`):** Paginate `/orders/historical/batch` with `>= 60s` `unknown_grace`, add `5s` negative `nbf` clock-skew leeway on Coinbase JWTs, catch `ExchangeAuthError` in `OrderManager.submit`, and auto-recover `_consume_user_ws` on transient DB errors.
- [ ] **Price-Collared Limit-IOC Exits:** Replace unconstrained `market_market_ioc` exits with collared `sor_limit_ioc` exits (`best_bid * (1 - max_exit_slippage)`) with controlled fallback escalation.

### Infrastructure, Security & Operational Gates
- [x] **Non-Root Read-Only Containers & Internal Network Segmentation:** `uid 10001`, `read_only: true`, `cap_drop: [ALL]`, `internal: true` DB/Redis network (`docker-compose.yml`, `docker-compose.prod.yml`).
- [x] **Automated CI Lint, Typecheck, Unit/Integration Tests, Gitleaks & Trivy:** `.github/workflows/{backend,frontend,security}.yml`.
- [ ] **Pin `SCALPER_APP_ENV=production` in `docker-compose.prod.yml` & Lock Trusted Proxies (`F-19`, `F-20`):** Prevent fallback to `env/local.env` and restrict Uvicorn `--forwarded-allow-ips` to Caddy's subnet + validate IPs via `ipaddress`.
- [ ] **Decouple Public WS `recv()` from `BotSupervisor` & Offload Backtests/Training to `worker` (`F-10`, `F-12`):** Ensure REST latency or backtest runs can never stall market-data WebSocket ingestion or `/health/live`.
- [ ] **Live Alertmanager + User Risk/Halt Email/Webhook Notifications (`F-24`):** Deploy Alertmanager with verified push/email receiver, add `ScalperWorkerDown`, and wire `users.preferences` (`alert_on_kill_switch`, `alert_on_daily_loss`, `alert_on_bot_halt`) to real outbound notifications.
- [ ] **Automated `age`/GPG-Encrypted Off-Site Backups Covering Postgres + `ml_artifacts` (`F-25`):** Daily scheduled encrypted off-site backups with fail-closed `.sha256` verification and a tested restore drill.
- [ ] **Gated Micro-Notional (`$15–$25`) Live Verification Drill Completed:** Execute one real micro-notional entry, verify private WS fill & balance snapshot, verify resting order cancel on Stop/Kill-Switch, verify manual flatten and exact P&L reconciliation against Coinbase statement.

---

## Stage 4: External Multi-User Commercial SaaS Readiness

**Current Verdict:** **NO-GO** (2 / 14 passed — requires full Stage 1–3 completion plus multi-tenant isolation, compliance, and ops).

- [x] **Strict Per-User Row Ownership Across REST Endpoints:** Zero cross-tenant IDOR leaks (`user_id == user.id` verified across all routers).
- [x] **Double-Submit CSRF + `HttpOnly` Cookie Auth + Strict API Schema Validation (`extra="forbid"`):** Zero browser Web Storage token exposure.
- [ ] **Auth & MFA Hardening (`F-13`, `F-20`, `F-26`, `SEC-04`, `SEC-05`):** Require `VerifiedUser` on `/api/auth/mfa/*`, `FOR UPDATE` row lock on TOTP login, rate limit + MFA step-up on password change, multi-tab `/api/auth/refresh` lock + 5s rotation grace, MFA QR code + 8 hashed single-use recovery codes, and anti-DoS progressive login backoff.
- [ ] **Strict Frontend `Content-Security-Policy` & Bounded Fallback Rate Limiting (`F-30`):** Enforce CSP on Next.js HTML responses and bounded LRU fallback limiter during Redis outages.
- [ ] **SSE Re-Authentication, Per-User Stream Caps & Redis Snapshot Fan-Out (`F-11`):** Re-check `UserSession.revoked_at` every 15s, cap at 3 concurrent streams/user (`interval_ms >= 1000`), and eliminate per-tick SQL polling.
- [ ] **Per-Tenant Resource Quotas:** Enforce max bots/user, max active live bots/user, max backtest runs/hour, and max candle window per plan tier.
- [ ] **Account-Wide `RiskProfile` & Sub-Account Capital Envelopes (`F-08`):** Enforce aggregate daily loss and exposure caps across all bots belonging to a user / exchange account.
- [ ] **Horizontally Sharded `scalper-engine` Workers & High-Availability Data Tier:** Lease-based bot sharding across `>= 2` engine replicas, managed Postgres HA standby/failover, and Redis Sentinel/cluster.
- [ ] **Self-Service Account Deletion (`DELETE /api/users/me`) & GDPR / Tax CSV+JSON Export:** Stop active bots, cancel exchange orders, crypto-shred all `ApiCredential` + `mfa_secret_enc` keys, purge PII, and provide downloadable trade/fill/audit exports.
- [ ] **Admin Operations Portal & Audit Log Viewer:** Web UI for user management, stuck-MFA verification/reset, global kill switch with reason audit, tenant bot health inspection, and user/admin `AuditLog` viewing.
- [ ] **Canary / Per-Version ML Rollout & Automated Drift Circuit Breaker:** Pin or canary new `ModelVersion` promotions rather than flipping all live tenants globally at once, with automatic fallback when rolling Brier/PSI breaches threshold.
- [ ] **Full Playwright Browser E2E Suite & `BotSupervisor` Chaos Tests in CI (`F-31`):** Automated E2E coverage across all 13 frontend routes + real Redis + fault-injected exchange scenarios with enforced coverage thresholds.
- [ ] **Legal, Compliance & Onboarding Flows:** Public landing page, guided least-privilege Coinbase CDP key onboarding wizard, Terms of Service, Privacy Policy, and standalone `docs/RISK_DISCLOSURE.md` acceptance tracking.
- [ ] **Subscription Entitlements, Billing Integration (Stripe) & Support Workflow:** Only after live quantitative edge and operational reliability are demonstrated in closed beta.
