# Scalper Dashboard (`frontend/`)

Dark-mode Next.js 15 + React 19 + TypeScript + Tailwind CSS + shadcn/ui-style component dashboard with TradingView Lightweight Charts and cookie-authenticated Server-Sent Events (`/api/stream`).

> **Risk & Hypothetical Performance Disclosure:** Cryptocurrency trading carries substantial risk of loss. This software does **not** guarantee profits. Paper trading, Coinbase sandbox order-preview trading, and historical backtests are **HYPOTHETICAL** and clearly labeled across every dashboard view.

## Security Invariants

- **Zero browser secret/token storage:** Neither session JWTs nor exchange API secrets are ever written to `localStorage` or `sessionStorage`.
- **Cookie + Double-Submit CSRF:** `apiFetch` (`src/lib/api.ts`) sends `credentials: "include"`, reads the `sc_csrf` cookie into `X-CSRF-Token` on mutating requests, and transparently refreshes expired access cookies once via `POST /api/auth/refresh`.
- **Write-only API credentials:** Coinbase CDP ECDSA private keys entered in `/dashboard/settings` are cleared from React state immediately upon submission and encrypted server-side using AES-256-GCM envelope encryption.
- **Triple-gated live promotion:** `/dashboard/bots` enforces the exact confirmation phrase `"I UNDERSTAND LIVE TRADING RISKS"` plus explicit loss-risk acknowledgement on top of backend `SCALPER_LIVE_TRADING_ENABLED` and 8-check live preflight validation.

## Pages

- `/login`, `/register`, `/verify-email`, `/forgot-password`, `/reset-password` — Cookie-authenticated Argon2id + TOTP MFA onboarding and recovery flows.
- `/dashboard` — Portfolio & P&L Overview (mode switcher `paper` / `sandbox` / `live`, net-after-fee KPIs, bot controls, daily P&L ledger).
- `/dashboard/live` — Live BTC/USD Terminal (TradingView Lightweight Charts `1m`/`5m`/`15m`/`1h` candlesticks + volume histogram, live SSE microstructure strip, active strategy signal + calibrated AI probability meter, open positions, and open orders).
- `/dashboard/bots` — Bot Configuration, 8-Check Live Preflight, Triple-Gated Live Confirmation, and Chronological Net-After-Cost Historical Backtest Lab.
- `/dashboard/trades` — Confirmed-Fill Trade Ledger with mode, bot, and outcome filters.
- `/dashboard/ai` — AI Signal Filter & Market Regime Insights (regime detection, calibrated probability stats, out-of-sample ROC-AUC / Brier / ECE registry cards, ex-post outcomes, and admin walk-forward retrain trigger).
- `/dashboard/settings` — Non-custodial Coinbase Advanced Trade API key connection (`View + Trade` only, `Transfer` disabled), live exchange balance inspection, TOTP 2FA setup, password rotation, and session revocation.

## Local Development

```bash
cd frontend
pnpm install
pnpm dev          # http://localhost:3000 (proxies /api/* to http://127.0.0.1:8000)
```

## Verification

```bash
cd frontend
pnpm typecheck    # tsc --noEmit
pnpm test         # vitest run (security, disclaimers, kill switch, live gate, credential wiping)
pnpm build        # offline production standalone build
pnpm audit --prod # dependency vulnerability check
```
