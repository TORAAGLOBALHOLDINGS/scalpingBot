# Environment & Configuration Reference

Scalper loads configuration through `pydantic-settings` (`scalper.core.config.Settings`), enforcing strict startup validation (`SCALPER_` prefix) and refusing to boot in `production` if cryptographic secrets, CORS origins, or live-safety invariants are misconfigured.

---

## 1. Two-File Configuration Pattern

| File | Tracked in Git? | Purpose |
|---|---|---|
| `.env` (copied from `.env.example`) | **No** | Docker/Podman Compose infrastructure variables (`POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`, `SCALPER_DOMAIN`, `SCALPER_ENV_FILE`) |
| `env/local.env` (from `env/local.env.example`) | **No** | Local laptop development profile (`SCALPER_APP_ENV=local`, Mailpit/console email, live trading disabled) |
| `env/paper.env` | **No** | Always-on cloud paper-soak profile against live market WebSockets |
| `env/sandbox.env` | **No** | Cloud sandbox preview profile (`POST /orders/preview` + connected sandbox broker dry-runs) |
| `env/production.env` | **No** | Hardened production profile (requires 32-byte master key, 48-char JWT secret, HTTPS CORS, SMTP) |

---

## 2. Core Application & Infrastructure Variables

| Variable | Type / Default | Required in Prod? | Description |
|---|---|---|---|
| `SCALPER_APP_ENV` | `local` \| `paper` \| `sandbox` \| `production` (`local`) | **Yes** (`production`) | Active runtime profile; controls cookie `Secure` flag, OpenAPI exposure, and live-gate eligibility |
| `SCALPER_DATABASE_URL` | `postgresql+asyncpg://...` | **Yes** | Async SQLAlchemy DSN pointing to PostgreSQL 16 + TimescaleDB |
| `SCALPER_DB_POOL_SIZE` | `int` (`10`) | No | SQLAlchemy connection pool size per process |
| `SCALPER_REDIS_URL` | `redis://...` | **Yes** | Redis 7 connection URL (supports `:password@host:6379/0`; configured with `10.0s` socket timeout, `5.0s` connect timeout, `max_connections=64`, and bounded exponential backoff retry on timeout) |
| `SCALPER_LOG_LEVEL` | `INFO` | No | Structured `structlog` level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `SCALPER_LOG_JSON` | `bool` (`true` in prod) | No | Emit newline-delimited JSON logs (`true`) or human-readable console logs (`false`) |
| `SCALPER_CORS_ORIGINS` | `list[str]` (`["http://localhost:3000"]`) | **Yes** (HTTPS) | Explicit allowed browser origins for cookie + CSRF requests |
| `SCALPER_FRONTEND_BASE_URL` | `str` (`http://localhost:3000`) | **Yes** (HTTPS) | Base URL embedded in email verification and password-reset links |

---

## 3. Cryptography, Authentication & Session Security

| Variable | Type / Default | Required in Prod? | Description |
|---|---|---|---|
| `SCALPER_JWT_SECRET` | `str` | **Yes** (`>= 48` chars) | Signs short-lived `HttpOnly` access JWTs (`sc_access`) and domain-separated Options order-preview HMAC tokens |
| `SCALPER_ACCESS_TOKEN_TTL_MINUTES` | `int` (`10`) | No | Lifetime of `sc_access` cookie before transparent refresh rotation |
| `SCALPER_REFRESH_TOKEN_TTL_DAYS` | `int` (`14`) | No | Lifetime of SHA-256-hashed `sc_refresh` session family in `user_sessions` |
| `SCALPER_CREDENTIALS_MASTER_KEY` | Base64 `str` (32 bytes) | **Yes** | Master KEK wrapping per-record 256-bit AES-256-GCM DEKs in `KeyRing` (`openssl rand -base64 32`) |
| `SCALPER_CREDENTIALS_MASTER_KEY_VERSION` | `int` (`1`) | No | Active master key version tag written to newly encrypted credential rows |
| `SCALPER_CREDENTIALS_PREVIOUS_KEYS` | JSON `dict[str, str]` (`{}`) | No | Map of prior `version -> base64_key` entries enabling zero-downtime key rotation |

---

## 4. Dual Independent Live-Trading Master Switches

!!! important "Both Master Switches Default to `false`"
    Enabling one domain's server flag **never** unlocks the other domain. Both also require TOTP 2FA, automated preflight/readiness gates, and exact typed risk-acceptance phrases in the UI.

| Variable | Default | Domain | Additional Unlocks Required Before Any Real-Money Order |
|---|---|---|---|
| `SCALPER_LIVE_TRADING_ENABLED` | **`false`** | Domain 1: Scalping Trading | `SCALPER_APP_ENV=production` + symbol in `SCALPER_LIVE_APPROVED_SYMBOLS` + 8-Check Preflight + TOTP MFA + `"I UNDERSTAND LIVE TRADING RISKS"` |
| `SCALPER_LIVE_APPROVED_SYMBOLS` | `["BTC/USD"]` | Domain 1: Scalping Trading | Per-symbol allowlist preventing unvalidated pairs from entering live trading |
| `SCALPER_OPTIONS_LIVE_TRADING_ENABLED` | **`false`** | Domain 2: Options Trading | All 8 Micro-Live Readiness Gates (`>= 20` paper trades, positive post-fee expectancy, calibrated weights, clean reconciliation, TOTP MFA, validated `production` brokerage account) + `"I AUTHORIZE LIVE OPTIONS ORDERS"` |

!!! note "Connected Sandbox Broker Execution in `PAPER` Mode (`v0.7.8`)"
    When an Options brokerage account with `environment = "sandbox"` (for example, tastytrade certification sandbox `api.cert.tastyworks.com`) is active while `trading_mode = "paper"`, `OptionsOrderManager` automatically routes preflight `dry-run` and order submissions to that sandbox brokerage account **without** setting `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true`. Connected `production` accounts remain 100% blocked in `PAPER` mode.

---

## 5. Market Data, AI Studio & Email Variables

| Variable | Default | Description |
|---|---|---|
| `SCALPER_MD_SYMBOLS` | `["BTC/USD","ETH/USD","SOL/USD"]` | Spot symbols subscribed on `scalper-engine` startup |
| `SCALPER_EXTRA_INSTRUMENTS` | `[]` | Declarative JSON list of additional `Instrument` specs added to `InstrumentRegistry` |
| `SCALPER_STUDIO_SANDBOX_TIMEOUT_S` | `8.0` | Hard wall-clock `SIGKILL` timeout for isolated `python -I` custom strategy/feature subprocesses |
| `SCALPER_GENAI_PROVIDER` | `grounded_local` | `grounded_local` (100% deterministic local grounded synthesis, zero outbound calls) or `openai_compatible` |
| `SCALPER_GENAI_BASE_URL` / `MODEL` / `API_KEY` | unset | Optional OpenAI-compatible endpoint for prose narration over workspace-grounded JSON facts |
| `SCALPER_EMAIL_BACKEND` | `console` (`smtp` in prod) | `console` logs tokens to container stdout; `smtp` sends via Mailpit (`:1025`) or production SMTP |
| `SCALPER_SMTP_HOST` / `PORT` / `USERNAME` / `PASSWORD` / `EMAIL_FROM` | `mailpit` / `1025` | Outbound email settings for verification links, security alerts, and `16:05 ET` Options Post-Close RTH Digests |

---

## 6. AI Agent Scheduler & Managed MT5 Desktop UI / TLS Bridge Variables (`v0.8.0` – `v0.9.0`)

### A. Application Settings (`env/*.env`)

| Variable | Default | Description |
|---|---|---|
| `SCALPER_AI_AGENT_SCHEDULER_ENABLED` | `false` | Enables background candle-close evaluation and post-trade journal review sweeps inside `scalper-worker` (user API keys remain stored solely in `KeyRing`) |
| `SCALPER_AI_AGENT_SWEEP_INTERVAL_S` | `60` | Poll cadence (seconds) for candle-deduplicated scheduled AI agent evaluations |
| `SCALPER_AI_AGENT_MAX_CONCURRENCY` | `2` | Bounded semaphore limiting concurrent background LLM requests across enabled agents |
| `SCALPER_MT5_BRIDGE_URL` | `""` (`https://mt5-bridge:8443` with `--profile mt5`) | Internal HTTPS endpoint of the managed `mt5-bridge` container probed by `/api/exchanges/mt5-bridge/{status,link}` |
| `SCALPER_MT5_BRIDGE_CA_CERT` | `""` (`/tls/mt5-bridge-ca.pem` with `--profile mt5`) | Path to the shared PEM CA certificate generated by `mt5-bridge` for strict SAN-verified TLS |
| `SCALPER_MT5_BRIDGE_NOVNC_URL` | `""` (`http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale`) | Browser URL surfaced in `/dashboard/settings` to open the MetaTrader 5 Desktop UI |
| `SCALPER_MT5_BRIDGE_TOKEN` | `""` | Shared internal Bearer token authenticating `api`/`engine` to `mt5-bridge` (never exposed to browser responses; sealed into `KeyRing` on 1-click link) |

### B. Compose Profile Variables for `--profile mt5` (`.env`)

| `.env` Variable | Requirement | Purpose |
|---|---|---|
| `MT5_BRIDGE_TOKEN` | `>= 16` random chars (`openssl rand -hex 32`) | Authenticates internal HTTPS requests between `scalper-api` / `scalper-engine` and `mt5-bridge:8443` |
| `MT5_VNC_PASSWORD` | `>= 8` chars | Protects the `x11vnc` / `noVNC` MetaTrader 5 desktop session on `127.0.0.1:6080` |
| `MT5_NOVNC_HOST_PORT` | `6080` | Loopback-bound host port (`127.0.0.1:${MT5_NOVNC_HOST_PORT}`) for browser `noVNC` access |
| `MT5_BRIDGE_HOST_PORT` | `8443` | Loopback-bound host port (`127.0.0.1:${MT5_BRIDGE_HOST_PORT}`) for optional host bridge inspection |
