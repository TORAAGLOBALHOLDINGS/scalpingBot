# Phase 9 — Dashboard and Real-Time UI

Status: **complete** (see "Not verified / limitations" below). Date: 2026-12-07.

> **Risk & Hypothetical Performance Disclosure:** Every dashboard surface displays an explicit `HypotheticalBanner` for `paper`, `sandbox`, and `backtest` modes (or a real-funds risk notice for `live` mode) and a persistent non-custodial disclosure stating that no profits are promised or guaranteed. Live trading remains disabled by default (`SCALPER_LIVE_TRADING_ENABLED=false`).

## Architecture

```mermaid
flowchart LR
    subgraph Browser["Next.js 15 Dark Dashboard (frontend/)"]
        AUTH["AuthProvider + Cookie/CSRF Client<br/>zero localStorage/sessionStorage secrets"]
        SHELL["DashboardShell<br/>Risk Badge + Emergency Kill Switch"]
        PAGES["6 Dashboard Views<br/>Overview · Live · Bots/Backtest · Trades · AI · Settings"]
        CHART["TradingView Lightweight Charts<br/>1m/5m/15m/1h Candles + Volume Histogram"]
        AUTH --> SHELL --> PAGES
        PAGES --> CHART
    end

    subgraph FastAPI["FastAPI Backend (backend/src/scalper/api)"]
        PROXY["Next.js /api/* Rewrite Proxy<br/>(or Caddy in prod)"]
        REST["REST Routers<br/>/auth · /users · /exchanges · /market · /bots · /trades · /backtests · /ai · /risk"]
        SSE["Stream Router (stream.py)<br/>GET /api/signals · GET /api/stream (SSE)"]
    end

    REDIS[("Redis Cache / Streams<br/>md:health · md:latest:*")]
    PG[("PostgreSQL<br/>candles · orderbook · bots · orders · positions · signals · predictions")]

    AUTH -- "credentials: include + X-CSRF-Token" --> PROXY --> REST
    PAGES -- "EventSource(/api/stream, withCredentials)" --> PROXY --> SSE
    SSE --> REDIS
    SSE -- "graceful fallback + trading state" --> PG
    REST <--> PG
```

## Components delivered

### 1. Real-Time Backend Stream & Signal Endpoints (`backend/src/scalper/api/routers/stream.py`)
- **`GET /api/signals`:** Cookie-authenticated endpoint returning recent `StrategySignal` rows outer-joined with `AIPrediction` (`probability`, `passed`), filterable by `bot_id` and `signal_type`, with `hypothetical` flag per row.
- **`GET /api/stream`:** Cookie-authenticated Server-Sent Events (`text/event-stream`, `event: snapshot`) streaming a unified `LiveStreamSnapshot` JSON payload (`engine_running`, `health`, `ticker`, `book`, `latest_candle`, `trading_blocked`, `bots`, `positions`, `open_orders`, and `latest_signal`). Reads live `md:*` keys from Redis when the market-data engine is active and falls back gracefully to PostgreSQL candles and order-book snapshots when Redis is offline.

### 2. Frontend Foundation & Security Layer (`frontend/`)
- **Stack:** Next.js `15.5.29` (App Router, standalone output, strict CSP/frame/content-type headers in `next.config.ts`), React `19`, TypeScript `5.9` (`strict: true`), Tailwind CSS `3.4`, `class-variance-authority` + shadcn/ui-style dark primitives, `lucide-react`, and TradingView `lightweight-charts` `4.2.3`.
- **Cookie + Double-Submit CSRF Client (`src/lib/api.ts`):**
  - Sends `credentials: "include"` on every request.
  - Reads `sc_csrf` cookie (auto-bootstrapping `GET /api/auth/csrf` if absent) and sets `X-CSRF-Token` on `POST`, `PATCH`, `PUT`, and `DELETE`.
  - Coalesces concurrent `401` responses into a single `POST /api/auth/refresh` rotation and retries once.
  - **Zero Web Storage secrets:** Neither JWTs nor exchange API keys/secrets are ever written to `localStorage` or `sessionStorage`.
- **Fixed-Point Display Helpers (`src/lib/utils.ts`, `src/lib/types.ts`):** Backend `DecimalStr` values stay exact strings across wire types and are formatted strictly at render boundaries (`fmtUsd`, `fmtSignedUsd`, `fmtBtc`, `fmtPct`, `fmtBps`).
- **Containerization (`frontend/Dockerfile`):** Multi-stage Node 22 slim build producing a non-root (`uid 10001`) Next.js standalone runtime image with healthcheck.

### 3. Auth Flows & Six Required Dashboard Views (`frontend/src/app/`)
- **Authentication (`/login`, `/register`, `/verify-email`, `/forgot-password`, `/reset-password`):** Argon2id login with dynamic 6-digit TOTP 2FA prompt on `mfa_required`, registration with mandatory non-custodial risk acknowledgement, email token verification, and password reset flows.
- **Persistent Shell (`src/components/dashboard-shell.tsx`):** Responsive dark sidebar, live risk status polling (`/api/risk/status`), non-custodial risk notice, and one-click **Emergency Kill Switch** (`POST /api/risk/kill-switch` to activate or clear user-scoped order blocking).
- **1. Overview (`/dashboard`):** Mode switcher (`paper` / `sandbox` / `live`), `HypotheticalBanner`, paper wallet or live Coinbase balances, Daily Net P&L, Cumulative Net P&L, Win Rate, Max Drawdown, configured bots table with Start/Stop controls, and daily net-after-cost P&L ledger.
- **2. Live Trading (`/dashboard/live`):** `1m` / `5m` / `15m` / `1h` historical candles (`GET /api/market/candles`) + live `EventSource` SSE updates feeding `<CandlestickChart>` (candlesticks + volume histogram + `ResizeObserver`), 6-card microstructure strip (BTC/USD price, Best Bid, Best Ask, Spread `bps`, Volume, Book Imbalance), Active Trading Signal & calibrated AI probability meter, Open Positions card with unrealized mark-to-market estimate, Open Orders table, and Recent Signals feed.
- **3. Bots & Backtest Lab (`/dashboard/bots`):** Create/edit immutable versioned `BotConfig` parameters (`BTC/USD`, `ema_scalper`, `paper` / `sandbox`, connected Coinbase account, post-only maker vs taker entry, capital `%`, max position `$`, TP/SL `%`, daily loss `$`, max drawdown `%`, spread/slippage `bps`, AI filter toggle & threshold), Start/Stop lifecycle, **8-Check Live Preflight** (`POST /api/bots/{id}/preflight`), **Triple-Gated Live Confirmation** (`POST /api/bots/{id}/confirm-live` gated on exact `"I UNDERSTAND LIVE TRADING RISKS"` phrase + loss acknowledgement), and **Chronological Net-After-Cost Backtest Lab** (`POST /api/backtests`).
- **4. Trade History (`/dashboard/trades`):** Confirmed-fill round-trip trade ledger filterable by mode, bot, and outcome, displaying Trade ID, `HYPO` / `LIVE` badge, timestamps, strategy, BTC quantity, entry/exit prices, fees, gross P&L, net P&L (`%`), exit reason, and outcome.
- **5. AI Insights (`/dashboard/ai`):** Market regime detection (`trend`, `volatility_regime`, `atr_pct`, annualized 1h realized vol, `rsi_14`), latest model confidence, active & latest `ModelVersion` cards (algorithm, calibrator, JSON artifact SHA-256, out-of-sample ROC-AUC, Brier, ECE, promotion gate notes), ex-post realized accuracy & Brier score, risk warnings, recent predictions table, and admin-only walk-forward retrain form (`POST /api/ai/retrain`).
- **6. Settings (`/dashboard/settings`):** Non-custodial Coinbase Advanced Trade CDP key connection form enforcing least-privilege guidance (`View + Trade` only; `Transfer / Withdrawal` disabled) with immediate in-memory wiping of write-only API key/PEM inputs on submit, connected accounts list (`key_hint` only, live balance fetch, re-validate, disconnect/revoke), profile & risk alert preferences (`PATCH /api/users/me`), TOTP 2FA setup/enable/disable, password rotation, and active session revocation.

## Files created or modified

- **Created (Backend):**
  - `backend/src/scalper/api/routers/stream.py`
  - `backend/tests/integration/test_stream_api.py`
- **Modified (Backend):**
  - `backend/src/scalper/api/main.py` (mounted `stream.router`)
- **Created (Frontend):**
  - `frontend/package.json`, `frontend/pnpm-workspace.yaml`, `frontend/pnpm-lock.yaml`, `frontend/tsconfig.json`, `frontend/next.config.ts`, `frontend/tailwind.config.ts`, `frontend/postcss.config.mjs`, `frontend/vitest.config.ts`, `frontend/Dockerfile`, `frontend/README.md`
  - `frontend/src/lib/{types,api,utils}.ts`
  - `frontend/src/components/ui/{button,card,badge,input,alert}.tsx`
  - `frontend/src/components/{auth-provider,candlestick-chart,dashboard-shell}.tsx`
  - `frontend/src/app/{globals.css,layout.tsx,page.tsx}`
  - `frontend/src/app/{login,register,verify-email,forgot-password,reset-password}/page.tsx`
  - `frontend/src/app/dashboard/{layout.tsx,page.tsx}`
  - `frontend/src/app/dashboard/{live,bots,trades,ai,settings}/page.tsx`
  - `frontend/src/test/setup.ts`
  - `frontend/src/__tests__/{api-security.test.ts,disclaimers-and-shell.test.tsx,bots-live-gate.test.tsx,settings-credentials.test.tsx}`

## Test and quality results

```
frontend tsc --noEmit ...... 0 errors
frontend vitest run ........ 4 test files passed, 8 passed in 3.79s
frontend next build ........ Compiled & generated 15/15 static routes (offline standalone output)
frontend pnpm audit ........ No known vulnerabilities found (0 prod + 0 dev advisories)
backend ruff check ......... All checks passed
backend mypy --strict ...... Success: no issues found in 127 source/test files
backend pytest (Postgres) .. 435 passed, 6 skipped in 28.99s (including test_stream_api.py)
```

## Not verified / limitations

- **Full browser E2E against a simultaneously running live Redis + market-data engine + browser session was not automated via Playwright:** Component behavior, CSRF/cookie flows, live-gate phrase enforcement, secret wiping, and FastAPI `/api/stream` SSE + `/api/signals` PostgreSQL integration were verified via Vitest (`jsdom`) and `httpx.AsyncClient` PostgreSQL integration tests.
- **Container image build (`docker build frontend/`):** Docker daemon is not installed on this macOS host (`docker` unavailable since Phase 1); `frontend/Dockerfile` mirrors the verified offline `pnpm install` → `pnpm build` standalone artifact layout and will be wired into `docker-compose*.yml` and CI workflows in Phase 10.

## Next: Phase 10 — Hardening, Monitoring, and Deployment
Wire `engine`, `worker`, `frontend`, `caddy`, `prometheus`, and `grafana` into `docker-compose.yml` / `docker-compose.dev.yml` / `docker-compose.prod.yml`, add Prometheus metrics & structured correlation-ID observability dashboards/alerts, add GitHub Actions CI/security workflows (`.github/workflows/`), add operational runbooks (incident response, key rotation, emergency stop, live go-live checklist), and run end-to-end hardening verification.
