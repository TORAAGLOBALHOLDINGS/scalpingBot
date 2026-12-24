# Scalper Platform Documentation

**Non-Custodial Multi-Asset Algorithmic Scalping, Spot Gold (`XAU/USD`), Dedicated Options Day-Trading & AI Agent MLOps Platform (`v0.10.0`)**

!!! warning "Risk, Simulation & Non-Custodial Disclosure"
    - **Substantial Risk of Loss:** Cryptocurrency spot scalping, Spot Gold (`XAU/USD`) intraday trading, U.S. equity momentum trading, and intraday options trading carry a high risk of rapid capital loss. Commissions, regulatory/clearing fees, bid-ask spreads, implied volatility crush, theta decay, and adverse execution slippage frequently exceed gross price movement. Nothing in this software promises, implies, or guarantees profitability.
    - **Options Stop-Loss Disclaimer:** Options stop-loss thresholds trigger a `sell_to_close` limit order when observed market bids breach a configured threshold—they are **never** guaranteed execution prices. Maximum contractual loss on a long option is 100% of total debit paid plus transaction fees.
    - **Honest Simulation & Data Qualification:** All paper trading, brokerage `dry-run` / `preview` checks, and backtests are **HYPOTHETICAL**. Options backtests executed without archived two-sided historical option chain quotes are explicitly quarantined as `approximation_synthetic` (`is_approximation = true`).
    - **Non-Custodial Architecture & Dual Live Gates (OFF by Default):** Funds remain 100% inside your own brokerage/exchange accounts (Coinbase, Alpaca, MetaTrader 5 brokers, tastytrade, Tradier, Interactive Brokers). Exchange keys with transfer/withdrawal permissions (`can_transfer == true`) are hard-rejected. Real-money order submission is disabled by default across code and every template via two independent flags: `SCALPER_LIVE_TRADING_ENABLED=false` (Scalping & Gold) and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false` (Options).

---

## Five Bounded Operational Domains

Scalper is engineered around **strict domain separation**—enforced at compile/CI time by AST import firewalls, disjoint database schemas, isolated background containers, and exact fixed-point `Decimal` (`NUMERIC(38,18)`) accounting:

<div class="grid cards" markdown>

-   **1. Multi-Asset Scalping & Spot Gold (`XAU/USD`)**

    ---

    24/7 Crypto Spot (**Coinbase Advanced Trade**), RTH U.S. Equities (**Alpaca Markets**), and `24/5` Spot Gold (**`XAU/USD` via Managed MT5 Desktop UI `noVNC` + Connected MT5 Execution**) with `ema_scalper`, `crypto_momentum`, `high_beta_breakout`, `equity_session_momentum`, `gold_intraday`, **`smc_pro_v3`**, and **`gold_velocity_scalper`**, 1-year (`366`-day) MT5 auto-backfill backtesting (`100 oz/lot`), passive `post_only` maker BUY re-pegging, and an 18-check `RiskEngine`.

    [:octicons-arrow-right-24: Explore Scalping & Gold Trading](scalping/venues-and-market-data.md)

-   **2. Dedicated Options Day-Trading (`scalper.options`)**

    ---

    100% isolated single-leg long Call/Put intraday trading environment supporting **tastytrade**, **Tradier**, and **Interactive Brokers**, connected sandbox broker order routing (`v0.7.8`), savepoint-isolated OMS & self-healing orphaned pending orders (`v0.9.0`), DXLink real-time chains, 6-factor contract selection, 4 versioned strategies, a 13-check `OptionsRiskEngine`, and an 8-Gate Micro-Live Readiness Scorecard.

    [:octicons-arrow-right-24: Explore Options Trading](options-trading-architecture.md)

-   **3. AI Agents, Encrypted LLM Vault & Trading Studio**

    ---

    Encrypted **OpenAI & Google Gemini Vault** (`KeyRing` + USD spend caps), **Versioned 5-Agent Orchestrator** & **3-Mode Trade Approval Gateway** (zero direct LLM order authority), **Automatic Cross-Domain MFE/MAE Trade Journal**, **10-Tab AI Trading Studio** (`XGBoost`, `LightGBM`, `RandomForest`, `LogReg`), pure-JSON SHA-256 artifacts, and 15m PSI drift monitors.

    [:octicons-arrow-right-24: Explore AI/ML & Studio](ai-trading-studio-architecture.md)

-   **4. Market Intelligence**

    ---

    Centralized `InstrumentRegistry` with venue-hydrated tick/lot/notional specifications (Crypto, Equities, Spot Gold), cross-asset net-after-fee P&L attribution, and live Options Underlying Regime & Breakout Intelligence.

    [:octicons-arrow-right-24: Explore Multi-Instrument Registry](multi-instrument-architecture.md)

-   **5. Security, Observability & Administration**

    ---

    `HttpOnly` cookie sessions with rotating SHA-256 refresh tokens, TOTP 2FA + 8 single-use recovery codes, 3-Vault `KeyRing` AES-256-GCM envelope encryption, immutable PostgreSQL `audit_logs`, 22 Prometheus alerts, and 3 provisioned Grafana dashboards.

    [:octicons-arrow-right-24: Explore Security & Operations](operations/SECURITY_AND_KEY_ROTATION.md)

</div>

---

## High-Level Platform Topology

```mermaid
flowchart TB
  subgraph UI["Next.js 15 / React 19 Frontend (:3000)"]
    SC_UI["1. Scalping & Gold<br/>Overview · Live · Gold XAU/USD · Bots · Trades"]
    OPT_UI["2. OPTIONS TRADING<br/>4-Stage Workflow · 17 Pages (/dashboard/options/*)"]
    ML_UI["3. AI & Research Studio<br/>AI Overview · Studio · AI Agents · Journal · AI Vault"]
    MI_UI["4. Market Intelligence<br/>Instrument Specs · Cross-Asset P&L · Options Regimes"]
    ADM_UI["5. System Administration<br/>3-Vault Settings (MFA / MT5 UI) · Admin Ops"]
  end

  EDGE["Caddy 2.9 Reverse Proxy (:443)<br/>Auto-TLS · Security Headers · Unbuffered SSE · /metrics Blocked"]

  subgraph API["FastAPI Control Plane (scalper-api :8000)"]
    SC_API["Scalping, AI Agents & Studio Routers<br/>/api/bots · /exchanges · /gold · /ai · /trading · /journal · /studio"]
    OPT_API["Options Router<br/>/api/options/* + /api/options/stream (SSE)"]
    SHARED["Shared Infra Only<br/>Auth/Session/CSRF/MFA · KeyRing AES-256-GCM · AuditLog · Structlog"]
  end

  subgraph RUNTIMES["Isolated Background Runtime Containers"]
    SC_ENG["scalper-engine (:9101)<br/>Coinbase/Alpaca/MT5 Feeds · 7 Scalping & Gold Strategies<br/>18-Check RiskEngine · Maker Re-Peg · 30s Reconcilers"]
    OPT_ENG["scalper-options-engine (:9103)<br/>DXLink & Account Streamers · 4 Options Strategies<br/>13-Check OptionsRiskEngine · RTH Exit Gate · 16:05 ET Digest"]
    WRK["scalper-worker (:9102)<br/>Async Studio HPO · AI Agent Sweeps · Gap Repair<br/>15m PSI Drift Sweeps · Timescale Retention"]
    MT5_BR["mt5-bridge (--profile mt5)<br/>127.0.0.1:6080 noVNC MT5 Desktop UI<br/>:8443 SAN-TLS FastAPI Bridge Host"]
  end

  subgraph DATA["Authoritative Persistence & Streaming Cache"]
    PG[("PostgreSQL 16 + TimescaleDB<br/>Core & Studio (0001–0013) · Options (0014–0018)<br/>AI Vault, Agents, Gold & Journal (0019–0021)")]
    RD[("Redis 7.4 (AOF)<br/>md:* (Scalping) | options:* (Options)<br/>SSE Streams · Rate Limits · Worker Queue")]
  end

  subgraph VENUES["External Non-Custodial Venues & LLM Providers"]
    CB_ALP["Coinbase · Alpaca<br/>& MT5 Brokers (XAU/USD)"]
    OPT_BRK["tastytrade · Tradier<br/>& Interactive Brokers (IBKR)"]
    LLMS["OpenAI & Google Gemini<br/>(Structured JSON · Zero Order Authority)"]
  end

  UI --> EDGE --> API
  SC_API & OPT_API --> SHARED
  SC_API & SC_ENG & WRK <--> PG & RD
  OPT_API & OPT_ENG <--> PG & RD
  SC_ENG & SC_API <--> CB_ALP
  SC_ENG & SC_API -. "SAN-TLS (:8443)" .-> MT5_BR <--> CB_ALP
  OPT_ENG & OPT_API <--> OPT_BRK
  SC_API & WRK -. "Vault-Gated HTTPS" .-> LLMS
```

---

## Core Technology Stack

| Layer | Technology | Role & Design Rationale |
|---|---|---|
| **Backend API & Engines** | Python `3.12`, FastAPI, Pydantic `v2`, `structlog` | Strict `extra="forbid"` request schemas, async non-blocking I/O, structured JSON observability |
| **Persistence & Time-Series** | PostgreSQL `16` + TimescaleDB, SQLAlchemy `2.0` Async, `asyncpg`, Alembic (`0001`–`0021`) | ACID transactional ledger (`NUMERIC(38,18)`), compressed OHLCV/quote hypertables, immutable `audit_logs` |
| **In-Memory Bus & Locks** | Redis `7.4` (AOF `everysec`, `max_connections=64`, backoff retry) | Sub-second market-data pub/sub (`md:*`, `options:md:*`), sliding-window rate limits, distributed symbol leases |
| **Frontend Web UI** | Next.js `15`, React `19`, TypeScript, Tailwind CSS, TradingView Lightweight Charts | 5-domain workspace, 4-stage Options bar, 3-Vault Hub, real-time SSE (`/api/stream`, `/api/options/stream`), zero browser token storage |
| **AI Agents & Machine Learning** | OpenAI & Gemini REST adapters, `scikit-learn`, `xgboost`, `lightgbm`, `optuna` | Versioned 5-Agent orchestrator + 3-Mode Approval Gateway, purged walk-forward CV, pure UTF-8 JSON model bundles |
| **Managed MT5 Bridge (`--profile mt5`)** | Debian `bookworm`, `Xvfb`, Hangover `10.18` (`arm64`) / WineHQ `10.0` (`amd64`), `x11vnc`, `noVNC`, FastAPI TLS | Native multi-arch browser MT5 broker login (`127.0.0.1:6080`) + 1-click `KeyRing`-linked `:8443` HTTPS Gold bridge & direct MT5 Demo execution |
| **Cryptography & Auth** | `cryptography` (AES-256-GCM), `argon2-cffi`, `pyjwt`, `pyotp` | Per-record envelope encryption (`KeyRing`), Argon2id passwords, TOTP 2FA + single-use recovery codes |
| **Edge & Observability** | Caddy `2.9`, Prometheus, Alertmanager, Grafana, Mailpit | Automatic Let's Encrypt TLS, 4 metrics targets, 22 automated alerts, 3 provisioned dashboards |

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
