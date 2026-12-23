# REST & Server-Sent Events (SSE) API Reference

The Scalper FastAPI control plane (`scalper-api :8000`) exposes strictly typed REST endpoints and real-time Server-Sent Event streams. In non-production profiles (`SCALPER_APP_ENV != "production"`), interactive OpenAPI / Swagger schemas are also available at `http://localhost:8000/api/docs`.

---

## 1. Authentication, CSRF, Decimal Serialization & Rate Limits

### Cookie-Only Session & Double-Submit CSRF
- **Access Cookie (`sc_access`)**: Short-lived (`10m`) `HttpOnly`, `SameSite=Lax` (`Secure` in `production`) signed JWT.
- **Refresh Cookie (`sc_refresh`)**: Rotating `HttpOnly` token hashed with SHA-256 in `user_sessions` (replay detection revokes the entire session family).
- **CSRF Protection (`sc_csrf` -> `X-CSRF-Token`)**: Every state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`) must supply header `X-CSRF-Token` matching the readable `sc_csrf` cookie minted by `GET /api/auth/csrf` or `POST /api/auth/login`.
- **Strict Payload Validation**: Request models enforce `extra="forbid"`. All monetary, quantity, fee, and Greek fields serialize as fixed-point decimal strings (`DecimalStr`).
- **Sliding-Window Rate Limiting**: Enforced via Redis (`rl:*`) across login/MFA, brokerage credential validation, order preview/submission, and GenAI endpoints (`HTTP 429` with `Retry-After` on burst overflow).

---

## 2. Core Identity, Security & Admin Endpoints

| Method & Path | Guard | Description |
|---|---|---|
| `GET /health/live` | Public | Process liveness probe (`{"status": "ok"}`) |
| `GET /health/ready` | Public | Verifies PostgreSQL/TimescaleDB `SELECT 1` and Redis `PING` |
| `GET /api/auth/csrf` | Public | Sets `sc_csrf` cookie and returns CSRF token |
| `POST /api/auth/register` | CSRF + Rate Limit | Creates Argon2id user account and dispatches verification token |
| `POST /api/auth/verify-email` | CSRF | Marks `email_verified_at` using one-time SHA-256 token |
| `POST /api/auth/login` | CSRF + Rate Limit | Authenticates password (+ 6-digit TOTP or single-use recovery code when MFA active), sets `sc_access` & `sc_refresh` |
| `POST /api/auth/refresh` | `sc_refresh` + CSRF | Rotates refresh token and mints fresh `sc_access` cookie |
| `POST /api/auth/logout` | Session + CSRF | Revokes active session and clears auth cookies |
| `POST /api/auth/mfa/setup` | VerifiedUser + CSRF | Generates encrypted TOTP secret + inline SVG QR URI |
| `POST /api/auth/mfa/enable` | VerifiedUser + CSRF | Verifies 6-digit TOTP step and returns 8 single-use recovery codes |
| `POST /api/auth/mfa/disable` | VerifiedUser + TOTP | Disables 2FA after password + TOTP verification |
| `GET /api/users/me`, `DELETE /api/users/me` | Session | Current operator profile or GDPR crypto-shredding account deletion |

---

## 3. Domain 1 — Multi-Asset Scalping & Market Intelligence Endpoints

| Method & Path | Description |
|---|---|
| `GET /api/instruments` | Lists registered `Instrument` specs (tick/lot/notional/hours/live approval) across Coinbase, Alpaca & MetaTrader 5 (`XAU/USD`) |
| `GET /api/performance/by-instrument` | Cross-asset trade count, win rate, gross P&L, fees paid, and net P&L table |
| `GET /api/exchanges`, `POST /api/exchanges/connect` | Connects non-custodial Coinbase CDP, Alpaca, or custom MT5 HTTPS Bridge keys (hard-rejects `can_transfer == true`) |
| `GET /api/exchanges/mt5-bridge/status` | Probes the managed `mt5-bridge` container (`--profile mt5`) for reachability, logged-in MT5 account metadata, and `noVNC` URL without exposing tokens (`v0.9.0`) |
| `POST /api/exchanges/mt5-bridge/link` | 1-click seals `<bridge_url>|<account_login>` and the managed Bridge Bearer token into `KeyRing` (`AES-256-GCM`) and links or updates the user's `mt5` `ExchangeAccount` (`v0.9.0`) |
| `POST /api/exchanges/{id}/validate`, `GET /{id}/balances`, `DELETE /{id}` | Re-verifies permissions, queries live venue balances & fee tier, or crypto-shreds credentials |
| `GET /api/bots`, `POST /api/bots`, `PATCH /api/bots/{id}` | Creates/updates scalping bots (each edit appends an immutable `BotConfig` revision `vN`) |
| `POST /api/bots/{id}/start`, `POST /api/bots/{id}/stop` | Starts or gracefully stops a bot under `BotSupervisor` |
| `POST /api/bots/{id}/preflight` | Runs automated 8-check live (or sandbox) preflight verification |
| `POST /api/bots/{id}/confirm-live` | Completes Gate 3 live unlock (`"I UNDERSTAND LIVE TRADING RISKS"` + TOTP) |
| `POST /api/backtests`, `GET /api/backtests/{id}` | Executes chronological net-after-cost scalping backtest |
| `GET /api/orders`, `GET /api/positions`, `GET /api/trades` | Filtered scalping order, open/closing position, and round-trip trade ledgers (`mode=paper\|sandbox\|live`) |
| `GET /api/risk/status`, `POST /api/risk/kill-switch` | Inspects or toggles `global` (admin), `user`, or `bot` emergency kill switch |
| `GET /api/ai/overview`, `POST /api/ai/retrain` | Calibrated meta-label model registry, live regime strip, and walk-forward retrain trigger |
| `GET /api/stream` | **SSE Stream**: Pushes sub-second spot `ticker`, `book`, `candle`, `signal`, and `risk` events |

---

## 4. Domain 2 — Options Day-Trading Endpoints (`/api/options/*`)

### Brokerage, Account Risk, Watchlist & Scanner

| Method & Path | Description |
|---|---|
| `GET /api/options/health` | Subsystem health: live flags, market session, DXLink cache count, Account Streamer & Reconciler counters |
| `GET /api/options/overview` | Unified dashboard KPIs, paper/broker balances, daily realized/unrealized P&L, fees, risk utilization |
| `GET /api/options/brokers/supported` | Lists `tastytrade`, `tradier`, and `ibkr` capability descriptors |
| `POST /api/options/brokers/connect` | Seals brokerage credentials via `KeyRing`, authenticates, and discovers sub-accounts |
| `POST /api/options/brokers/{id}/validate`, `select-account` | Re-validates session/token health or binds target `broker_account_number` |
| `GET /api/options/brokers/{id}/balances`, `positions`, `transactions` | Live REST account balances (`T+1` settled cash), held positions, and transaction history |
| `POST /api/options/brokers/{id}/enable-live`, `disable-live` | Enforces 8-Gate Readiness + `"I AUTHORIZE LIVE OPTIONS ORDERS"` (blocks `sandbox` accounts) or reverts to `PAPER` |
| `GET/PUT /api/options/risk-profile` | Updates independent Options capital (with non-destructive paper capital sync), debit/loss caps, DTE/0DTE, coherence notes |
| `GET/PUT /api/options/watchlist`, `GET /api/options/scanner` | Manages underlying watchlist and computes real-time VWAP, 9/20 EMA, RVOL, ATR, breakout & regime table |

### Chains, Contract Selection, Strategies, OMS & Exits

| Method & Path | Description |
|---|---|
| `GET /api/options/chains/{symbol}/expirations`, `GET /chains/{symbol}` | Lists valid expirations and full two-sided Call/Put chain with Greeks, IV, spread %, break-even & risk eligibility |
| `POST /api/options/contracts/rank` | Ranks eligible contracts via the 6-factor anti-lottery selector |
| `GET/PUT /api/options/selection/weights`, `POST /selection/weights/calibrate` | Reads/edits 6-factor weights or runs 70/30 chronological walk-forward weight calibration |
| `GET/POST /api/options/strategies`, `PATCH /{id}`, `POST /{id}/clone` | Strategy CRUD and experimental cloning (`is_experimental` hard-blocks live enablement) |
| `POST /api/options/strategies/{id}/enable`, `disable`, `promote`, `promote-paper` | Toggles `PAPER` / `LIVE` flags or promotes tournament variants to `PAPER` |
| `GET /api/options/signals`, `GET /api/options/signals/diagnostics` | Emitted signals and 5m Signal-to-Order Execution Funnel rejection attribution |
| `POST /api/options/orders/preview` | Runs all 13 `OptionsRiskEngine` checks + broker `dry-run` fee check and issues HMAC preview token |
| `POST /api/options/orders`, `PUT /orders/{id}`, `DELETE /orders/{id}` | Submits, modifies, or cancels limit orders (routing `PAPER` orders to active connected `SANDBOX` broker accounts as of `v0.7.8`) |
| `POST /api/options/orders/reconcile` | Runs authoritative broker vs. local order & position reconciliation |
| `GET /api/options/positions`, `POST /positions/{id}/close`, `POST /positions/close-all` | Lists open positions with live mark-to-bid P&L or submits marketable `sell_to_close` limit exits |
| `GET/POST/DELETE /api/options/kill-switch` | Independent Options Emergency Kill Switch (`options_kill_switches`) |

### Paper, Backtesting, Research, Readiness & SSE

| Method & Path | Description |
|---|---|
| `GET /api/options/paper/account`, `POST /paper/reset` | Inspects isolated `T+1` settled/unsettled paper balance or explicitly resets paper account |
| `POST /api/options/backtests/import-quotes`, `GET /backtests/quote-coverage` | Imports historical two-sided OPRA option quotes and reports archived symbol/date coverage |
| `POST /api/options/backtests`, `POST /backtests/tournament`, `GET /backtests/{id}/export` | Runs qualified/synthetic backtests, 16-variant 4-Strategy Walk-Forward Tournament, and CSV/JSON export |
| `GET/POST /api/options/research/experiments`, `GET /research/models`, `POST /models/{id}/deploy` | Pure-RTH purged walk-forward ML training, model registry, and `PAPER`/`LIVE` deployment |
| `GET /api/options/research/monitoring`, `POST /research/retrain-challenger` | Evaluates 5-bin PSI & Brier drift / rule-only fallback posture or runs Champion/Challenger auto-retrain |
| `POST /api/options/genai/query` | Read-only grounded Options Generative AI assistant (`order_authority = "NONE"`) |
| `GET/POST /api/options/journal`, `GET /performance`, `POST /performance/rollup` | Trade journaling, small-account fee-drag performance analytics, and daily snapshot rollup |
| `GET /api/options/readiness`, `GET /readiness/digests`, `POST /readiness/digest` | 8-Gate Micro-Live Readiness Scorecard and 14-session `16:05 ET` Post-Close RTH Digest |
| `GET /api/options/stream` | **Options SSE Stream**: Pushes live overview, working orders, mark-to-bid positions, and kill-switch state |

---

## 5. Domain 3 — AI Trading Studio, AI Agents & Trade Journal Endpoints

See **[AI Trading Studio Architecture](../ai-trading-studio-architecture.md)** for the complete 20-endpoint `/api/studio/*` specification covering Projects, SHA-256 Datasets, Anti-Leakage Feature Sets, Visual DAG & Sandboxed Python Strategies, Async Worker Experiments/HPO, Immutable Model Registry, 7-Gate Deployments & Rollback, 15m PSI Drift Monitoring, and Grounded Studio GenAI.

### AI Providers, Versioned Agents, Approval Gateway & Trade Journal

| Method & Path | Description |
|---|---|
| `GET /api/ai/providers`, `PUT /api/ai/providers/settings` | Encrypted OpenAI & Google Gemini vault status, RPM/daily/monthly USD spend caps, and opt-in fallback policy |
| `POST/PUT/DELETE /api/ai/providers/credentials[/{id}]`, `POST /{provider}/test`, `GET /{provider}/models` | Envelope-encrypted API key lifecycle (`KeyRing`), live connection verification, and dynamic model catalog discovery |
| `GET/POST /api/ai/agents`, `GET/PUT/DELETE /api/ai/agents/{id}`, `POST /{id}/duplicate` | Versioned 5-Agent CRUD (`gold_day_trading`, `options_trading`, `market_intelligence`, `strategy_evaluation`, `trade_review`) |
| `POST /api/ai/agents/{id}/enable`, `disable`, `analyze`, `GET /{id}/runs`, `versions` | Mode-gated activation, event-driven/manual structured LLM evaluation, run history, and immutable config versions |
| `POST /api/options/analyze` | Evaluates `OptionsTradingAgent` strictly over `ContractSelector`-whitelisted contracts (zero-LLM-cost `NO_TRADE` when empty) |
| `GET /api/trading/decisions`, `POST /decisions/{id}/validate`, `approve`, `reject` | 3-Mode Trade Approval Gateway (`analysis_only`, `paper`, `live`) with fresh quote & risk revalidation on approval |
| `GET/PUT /api/ai/risk-profile`, `GET /api/gold/overview`, `GET /api/ai/overview` | Independent Gold/Spot AI risk profile, Spot Gold (`XAU/USD`) MTF SMC dashboard, and unified AI Trading Command Overview |
| `POST /api/ai/agents/sweep` | Runs one candle-deduplicated scheduled evaluation + auto-journal review sweep across enabled AI agents |
| `GET /api/journal`, `GET/PATCH /api/journal/{id}`, `POST /api/journal/{id}/review` | Automatic Spot/Gold/Options trade journaling (stored-data MFE/MAE & slippage), trader notes, and advisory `TradeReviewAgent` evaluation |
| `GET /api/ai/performance`, `POST /api/ai/compare-strategies` | Per-agent vs. Non-AI net-of-API-cost performance attribution and causal Without-AI vs. AI-Validated vs. Multi-Provider backtest comparison |
