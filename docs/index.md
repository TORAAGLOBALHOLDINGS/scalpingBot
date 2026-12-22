# Scalper Platform Documentation

**Non-Custodial Multi-Asset Algorithmic Scalping, Dedicated Options Day-Trading & Quantitative MLOps Platform (`v0.7.8`)**

!!! warning "Risk, Simulation & Non-Custodial Disclosure"
    - **Substantial Risk of Loss:** Cryptocurrency spot scalping, U.S. equity momentum trading, and intraday options trading carry a high risk of rapid capital loss. Commissions, regulatory/clearing fees, bid-ask spreads, implied volatility crush, theta decay, and adverse execution slippage frequently exceed gross price movement. Nothing in this software promises, implies, or guarantees profitability.
    - **Options Stop-Loss Disclaimer:** Options stop-loss thresholds trigger a `sell_to_close` limit order when observed market bids breach a configured threshold—they are **never** guaranteed execution prices. Maximum contractual loss on a long option is 100% of total debit paid plus transaction fees.
    - **Honest Simulation & Data Qualification:** All paper trading, brokerage `dry-run` / `preview` checks, and backtests are **HYPOTHETICAL**. Options backtests executed without archived two-sided historical option chain quotes are explicitly quarantined as `approximation_synthetic` (`is_approximation = true`).
    - **Non-Custodial Architecture & Dual Live Gates (OFF by Default):** Funds remain 100% inside your own brokerage/exchange accounts (Coinbase, Alpaca, tastytrade, Tradier, Interactive Brokers). Exchange keys with transfer/withdrawal permissions (`can_transfer == true`) are hard-rejected. Real-money order submission is disabled by default across code and every template via two independent flags: `SCALPER_LIVE_TRADING_ENABLED=false` (Scalping) and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false` (Options).

---

## Five Bounded Operational Domains

Scalper is engineered around **strict domain separation**—enforced at compile/CI time by AST import firewalls, disjoint database schemas, isolated background containers, and exact fixed-point `Decimal` (`NUMERIC(38,18)`) accounting:

<div class="grid cards" markdown>

-   **1. Multi-Asset Scalping Trading**

    ---

    24/7 Crypto Spot (**Coinbase Advanced Trade**) and RTH U.S. Equities (**Alpaca Markets**) with `ema_scalper`, `crypto_momentum`, `high_beta_breakout`, and `equity_session_momentum`, macro trend filters, breakeven stop ratchets, self-healing 30s paper reconciliation, and an 18-check `RiskEngine`.

    [:octicons-arrow-right-24: Explore Scalping Trading](scalping/venues-and-market-data.md)

-   **2. Dedicated Options Day-Trading (`scalper.options`)**

    ---

    100% isolated single-leg long Call/Put intraday trading environment supporting **tastytrade**, **Tradier**, and **Interactive Brokers**, connected sandbox broker order routing (`v0.7.8`), DXLink real-time chains, 6-factor contract selection, 4 versioned strategies, a 13-check `OptionsRiskEngine`, and an 8-Gate Micro-Live Readiness Scorecard.

    [:octicons-arrow-right-24: Explore Options Trading](options-trading-architecture.md)

-   **3. AI/ML Research Lab & 10-Tab Trading Studio**

    ---

    Purged walk-forward ML training (`XGBoost`, `LightGBM`, `RandomForest`, `LogisticRegression`, `PyTorch MLP`), forward-perturbation anti-leakage verification, pure-JSON SHA-256 artifacts (zero `pickle`), 15m PSI drift monitors, Options rule-only fallback, and read-only grounded GenAI assistants.

    [:octicons-arrow-right-24: Explore AI/ML & Studio](ai-trading-studio-architecture.md)

-   **4. Market Intelligence**

    ---

    Centralized `InstrumentRegistry` with venue-hydrated tick/lot/notional specifications, cross-asset net-after-fee P&L attribution, and live Options Underlying Regime & Breakout Intelligence.

    [:octicons-arrow-right-24: Explore Multi-Instrument Registry](multi-instrument-architecture.md)

-   **5. Security, Observability & Administration**

    ---

    `HttpOnly` cookie sessions with rotating SHA-256 refresh tokens, TOTP 2FA + 8 single-use recovery codes, `KeyRing` AES-256-GCM envelope encryption, immutable PostgreSQL `audit_logs`, 21 Prometheus alerts, and 3 provisioned Grafana dashboards.

    [:octicons-arrow-right-24: Explore Security & Operations](operations/SECURITY_AND_KEY_ROTATION.md)

</div>

---

## High-Level Platform Topology

```mermaid
flowchart TB
  subgraph UI["Next.js 15 / React 19 Frontend (:3000)"]
    SC_UI["1. Scalping Trading<br/>Overview · Live · Bots & Backtest · Trades"]
    OPT_UI["2. OPTIONS TRADING<br/>15 Dedicated Pages (/dashboard/options/*)"]
    ML_UI["3. AI/ML Research Lab<br/>AI Trading Studio (10 tabs) · AI Insights"]
    MI_UI["4. Market Intelligence<br/>Instrument Specs · Cross-Asset P&L · Options Regimes"]
    ADM_UI["5. System Administration<br/>Settings (MFA / Vault) · Admin Ops"]
  end

  EDGE["Caddy 2.9 Reverse Proxy (:443)<br/>Auto-TLS · Security Headers · Unbuffered SSE · /metrics Blocked"]

  subgraph API["FastAPI Control Plane (scalper-api :8000)"]
    SC_API["Scalping & Studio Routers<br/>/api/bots · /orders · /risk · /exchanges · /ai · /studio"]
    OPT_API["Options Router<br/>/api/options/* + /api/options/stream (SSE)"]
    SHARED["Shared Infra Only<br/>Auth/Session/CSRF/MFA · KeyRing AES-256-GCM · AuditLog · Structlog"]
  end

  subgraph RUNTIMES["Isolated Background Runtime Containers"]
    SC_ENG["scalper-engine (:9101)<br/>Coinbase/Alpaca Feeds · 4 Scalping Strategies<br/>18-Check RiskEngine · 30s Paper & Live Reconcilers"]
    OPT_ENG["scalper-options-engine (:9103)<br/>DXLink & Account Streamers · 4 Options Strategies<br/>13-Check OptionsRiskEngine · Sandbox Routing · 16:05 ET Digest"]
    WRK["scalper-worker (:9102)<br/>Async Studio Experiments/HPO · Gap Repair<br/>15m PSI Drift Sweeps · Timescale Retention"]
  end

  subgraph DATA["Authoritative Persistence & Streaming Cache"]
    PG[("PostgreSQL 16 + TimescaleDB<br/>Core & Studio Tables (0001–0013)<br/>27 Isolated options_* Tables (0014–0018)")]
    RD[("Redis 7.4 (AOF)<br/>md:* (Scalping) | options:* (Options)<br/>SSE Streams · Rate Limits · Worker Queue")]
  end

  subgraph VENUES["External Non-Custodial Venues"]
    CB_ALP["Coinbase Advanced Trade<br/>& Alpaca Markets"]
    OPT_BRK["tastytrade · Tradier<br/>& Interactive Brokers (IBKR)"]
  end

  UI --> EDGE --> API
  SC_API & OPT_API --> SHARED
  SC_API & SC_ENG & WRK <--> PG & RD
  OPT_API & OPT_ENG <--> PG & RD
  SC_ENG & SC_API <--> CB_ALP
  OPT_ENG & OPT_API <--> OPT_BRK
```

---

## Core Technology Stack

| Layer | Technology | Role & Design Rationale |
|---|---|---|
| **Backend API & Engines** | Python `3.12`, FastAPI, Pydantic `v2`, `structlog` | Strict `extra="forbid"` request schemas, async non-blocking I/O, structured JSON observability |
| **Persistence & Time-Series** | PostgreSQL `16` + TimescaleDB, SQLAlchemy `2.0` Async, `asyncpg`, Alembic (`0001`–`0018`) | ACID transactional ledger (`NUMERIC(38,18)`), compressed OHLCV/quote hypertables, immutable `audit_logs` |
| **In-Memory Bus & Locks** | Redis `7.4` (AOF `everysec`) | Sub-second market-data pub/sub (`md:*`, `options:md:*`), sliding-window rate limits, distributed symbol leases |
| **Frontend Web UI** | Next.js `15`, React `19`, TypeScript, Tailwind CSS, TradingView Lightweight Charts | 5-domain workspace, real-time SSE streaming (`/api/stream`, `/api/options/stream`), zero browser token storage |
| **Machine Learning** | `scikit-learn`, `xgboost`, `lightgbm`, `optuna` / adaptive TPE | Purged walk-forward cross-validation, Platt/Isotonic calibration, pure UTF-8 JSON model bundles |
| **Cryptography & Auth** | `cryptography` (AES-256-GCM), `argon2-cffi`, `pyjwt`, `pyotp` | Per-record envelope encryption (`KeyRing`), Argon2id passwords, TOTP 2FA + single-use recovery codes |
| **Edge & Observability** | Caddy `2.9`, Prometheus, Alertmanager, Grafana, Mailpit | Automatic Let's Encrypt TLS, 4 metrics targets, 21 automated alerts, 3 provisioned dashboards |

---

## Quick Start in 60 Seconds

=== "Podman Compose"

    ```bash
    cp .env.example .env
    cp env/local.env.example env/local.env
    podman compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
    ```

=== "Docker Compose"

    ```bash
    cp .env.example .env
    cp env/local.env.example env/local.env
    docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
    ```

=== "Local Documentation Site (MkDocs)"

    ```bash
    # Serve live-reloading documentation at http://127.0.0.1:8001
    mkdocs serve -a 127.0.0.1:8001

    # Build static site with strict link checking into ./site
    mkdocs build --strict
    ```

Next, continue to **[Installation & Quick Start](getting-started/installation.md)** or **[Environment & Configuration Reference](getting-started/configuration.md)**.
