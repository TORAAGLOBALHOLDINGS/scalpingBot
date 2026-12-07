# Phase 8 — Order Execution and Reconciliation (`sandbox` → `live` gated)

Status: **complete** (see "Not verified / limitations" below). Date: 2026-12-07.

> **Live trading safety notice:** Live (real-money) trading remains **OFF by default** (`SCALPER_LIVE_TRADING_ENABLED=false` across all templates and code defaults, valid only when `SCALPER_APP_ENV=production`). Both `paper` and `sandbox` modes simulate fills locally and are labeled **HYPOTHETICAL**. Nothing in this system guarantees or implies profits.

## Architecture

```mermaid
flowchart LR
    subgraph Gates["Triple-Gated Live Activation"]
        G1["Gate 1: SCALPER_LIVE_TRADING_ENABLED=true<br/>(production env only · false by default)"]
        G2["Gate 2: POST /api/bots/{id}/preflight<br/>live key_permissions (¬can_transfer) · product · balances · risk"]
        G3["Gate 3: POST /api/bots/{id}/confirm-live<br/>exact risk phrase + recorded timestamp & IP"]
        G1 & G2 & G3 --> START["POST /api/bots/{id}/start"]
    end

    subgraph Runtime["Engine Execution & Reconciliation"]
        STRAT["EmaScalper + ML Filter + RiskEngine"] --> OM["OrderManager<br/>write-ahead PENDING_SUBMIT · client_order_id"]
        OM -- "sandbox mode" --> SB["SandboxPreviewExecutionAdapter<br/>Coinbase POST /orders/preview → PaperExchange"]
        OM -- "live mode" --> CB["CoinbaseExecutionAdapter<br/>POST /orders (no auto-retry) · batch_cancel"]
        UWS["CoinbaseUserStream<br/>wss://advanced-trade-ws-user · fresh JWT"] --> REC["ExchangeReconciler<br/>exchange is truth · grace window · drift HALT"]
        CB <--> REC
        REC --> LEDGER[("PostgreSQL<br/>orders · order_fills · positions · trades · balance_snapshots")]
    end
```

## Components delivered

### 1. Coinbase REST Execution & Sandbox Order-Preview Adapter (`scalper.exchanges.coinbase`)
- **`CoinbaseRestClient.post` (`exchanges/coinbase/client.py`):**
  - Sends authenticated JSON `POST` requests with a single-request CDP JWT (`Bearer ...`).
  - **Never retries `POST` automatically:** timeouts and 5xx errors propagate as `ExchangeUnavailable` so `OrderManager` transitions the order to `UNKNOWN` and reconciles by deterministic `client_order_id` instead of risking duplicate order placement.
- **`CoinbaseExecutionAdapter` (`exchanges/coinbase/execution.py`):**
  - `build_order_configuration`: Maps internal `OrderType` / `TimeInForce` to Coinbase v3 brokerage blocks (`market_market_ioc`, `limit_limit_gtc` with `post_only`, `sor_limit_ioc`, `limit_limit_fok`) using exact `Decimal` quantities aligned to `ProductRules`.
  - `preview_order` (`POST /api/v3/brokerage/orders/preview`): Validates orders against Coinbase's real rules, account balances, and fee schedule without placing an order; raises `ExchangeRejected` if `errs` is non-empty.
  - `submit_order` (`POST /api/v3/brokerage/orders`):
    - **Adapter-level safety gate:** Refuses `POST /orders` in `ExchangeEnvironment.PRODUCTION` unless `live_trading_enabled=True`.
    - **Idempotent duplicate recovery:** When Coinbase returns `DUPLICATE_CLIENT_ORDER_ID`, queries `get_order(client_order_id=...)` to recover the existing order and fills rather than falsely marking it rejected.
    - **Ack-without-fill discipline:** Returns `OrderState.ACCEPTED` with `fills=()`; positions never change until confirmed fills arrive from `GET /orders/historical/fills`.
  - `cancel_order` (`POST /api/v3/brokerage/orders/batch_cancel`), `get_order` (`/orders/historical/{id}` + `/orders/historical/batch`), and `fetch_order_fills` (`/orders/historical/fills`, handling both base-denominated and `size_in_quote=true` fill records).
- **`SandboxPreviewExecutionAdapter` (`exchanges/coinbase/execution.py`):**
  - Implements Stage 2 (`TradingMode.SANDBOX`, ADR-001): calls live Coinbase `POST /orders/preview` on every order intent before delegating fill simulation to `PaperExchange` (`hypothetical=true`).

### 2. Authenticated Private `user` WebSocket Client (`scalper.exchanges.coinbase.ws_user`)
- **`CoinbaseUserStream` (`ws_user.py`):**
  - Connects to `wss://advanced-trade-ws-user.coinbase.com`, minting a fresh 120-second CDP JWT on every connection/reconnection attempt for `heartbeats` and `user`.
  - Enforces contiguous `sequence_num` across messages; on initial connect, reconnect, or sequence gap, emits `UserStreamResyncRequired` so `LiveBotRunner` triggers immediate REST order/fill/balance reconciliation.
  - Parses `user` snapshots and updates into `UserOrderEvent` items.

### 3. Exchange-as-Source-of-Truth Reconciler (`scalper.execution.reconciler`, `order_manager.py`)
- **`unknown_grace` timeout recovery (`order_manager.py`):**
  - When an order enters `UNKNOWN` (or `SUBMITTED`) after a timeout, `reconcile_open_orders` respects `unknown_grace` (default `10 s` for live exchange reconciliation) so eventual-consistency lag on Coinbase's historical index cannot prematurely mark an in-flight order `REJECTED`. During exchange downtime (`ExchangeUnavailable`), orders remain safely in `UNKNOWN` (blocking new entries) until connectivity returns.
- **`ExchangeReconciler` (`execution/reconciler.py`):**
  - `handle_user_ws_event`: Whenever `user` WS reports `cumulative_qty > order.filled_qty` or a terminal order state, fetches exact per-fill records from Coinbase REST (`fetch_order_fills`) and applies them via `OrderManager` (`OrderEventSource.EXCHANGE_WS`).
  - `reconcile`: Reconciles all non-terminal orders, fetches live balances via `AccountAdapter.fetch_balances()`, writes `ExchangeBalanceSnapshot` rows, and enforces **position-vs-balance drift halting** — if actual Coinbase `BTC` holdings fall below the ledger's open `LIVE` position quantity (beyond `1e-6 BTC` dust tolerance), records `RiskEvent(check_name="balance_reconciliation", result=RiskResult.HALT)` and immediately halts the bot (`BotStatus.HALTED`).

### 4. Automated Preflight, Triple-Gated Live Activation & Runtime Supervision
- **`run_preflight` (`execution/preflight.py`):**
  - Runs up to 8 live checks: `global_live_flag` (LIVE), `user_confirmation` (LIVE), `kill_switch`, `unresolved_orders`, `risk_config` guardrails (`max_drawdown_pct <= 25%`, `capital_per_trade_pct <= 50%`), `exchange_account` decryption, live `product_status`, live `key_permissions` (`can_view ∧ can_trade ∧ ¬can_transfer` — immediately invalidates the `ExchangeAccount` if `can_transfer` became `True`), and live `account_balance` (`>= $10 USD`).
- **Bot APIs (`api/routers/bots.py`):**
  - `POST /api/bots/{id}/preflight`: Runs live preflight for `sandbox` or `live` readiness.
  - `POST /api/bots/{id}/confirm-live`: Requires `acknowledge_loss_risk=true`, exact phrase `"I UNDERSTAND LIVE TRADING RISKS"`, `SCALPER_LIVE_TRADING_ENABLED=true`, and a passing `LIVE` preflight before recording `live_confirmed_at` / `live_confirmed_ip` and promoting `bot.mode` to `live`.
  - `POST /api/bots/{id}/start`: Supports `paper`, `sandbox` (live preflight + account fee tier), and triple-gated `live`.
- **`LiveBotRunner` & `BotSupervisor` (`execution/live_runner.py`, `paper/supervisor.py`):**
  - `LiveBotRunner` refuses construction when `live_trading_enabled=False`, runs `reconciler.reconcile` on startup recovery and before every closed-candle evaluation, sizes against real Coinbase balances, and enforces all 18 `RiskEngine` rules + kill switches.
  - `BotSupervisor` supervises `PAPER`, `SANDBOX`, and `LIVE` bots, spawning/cleaning up each live bot's `CoinbaseUserStream` and 30-second periodic reconciliation tasks.

## Files created or modified

- **Created:**
  - `backend/src/scalper/exchanges/coinbase/execution.py`
  - `backend/src/scalper/exchanges/coinbase/ws_user.py`
  - `backend/src/scalper/execution/reconciler.py`
  - `backend/src/scalper/execution/preflight.py`
  - `backend/src/scalper/execution/live_runner.py`
  - `backend/tests/unit/test_coinbase_execution.py`
  - `backend/tests/integration/test_live_execution_and_gating.py`
- **Modified:**
  - `backend/src/scalper/exchanges/coinbase/client.py` (single-attempt `post` + JSON `Content-Type`)
  - `backend/src/scalper/execution/order_manager.py` (`unknown_grace` window + downtime tolerance in `reconcile_open_orders`)
  - `backend/src/scalper/paper/runner.py` (`TradingMode.SANDBOX` support with `SandboxPreviewExecutionAdapter`)
  - `backend/src/scalper/paper/supervisor.py` (unified `paper` / `sandbox` / `live` supervision + `user` WS & periodic reconciler tasks)
  - `backend/src/scalper/api/routers/bots.py` (`/preflight`, `/confirm-live`, `sandbox` & triple-gated `live` lifecycle)
  - `backend/tests/fakes.py`, `backend/tests/integration/conftest.py`, `backend/tests/contract/test_coinbase_contract.py`

## Test and quality results

```
ruff check ................. All checks passed
ruff format --check ........ 173 files already formatted
mypy --strict .............. Success: no issues found in 128 source/test files
alembic check .............. No new upgrade operations detected
pytest ..................... 434 passed, 6 skipped in 18.44s (326 unit + 108 PostgreSQL integration)
contract (network) ......... 3 passed against live Coinbase static sandbox & public BTC-USD catalog
pip-audit .................. No known vulnerabilities found
```

## Not verified / limitations

- **Authenticated real-account `POST /orders/preview` and `POST /orders` canary not run:** No user Coinbase CDP API key is configured in this development environment, and live trading remains disabled by default (`SCALPER_LIVE_TRADING_ENABLED=false`). Request/response schemas, JWT headers, error/duplicate handling, and `user` WS frames were verified via mocked HTTP/WS transports and unauthenticated Coinbase static-sandbox contract tests.
- **Stopping a `LIVE` bot via `POST /api/bots/{id}/stop`:** Flips `bot.status = STOPPED` immediately in PostgreSQL so `BotSupervisor` unloads the runner; cancelling resting live exchange orders directly from the API process (or via an engine command stream `cmd.cancel`) is recommended if maker limit entries are left resting on Coinbase when a live bot is stopped—currently `LiveBotRunner` defaults to `IOC` market orders (`entry_liquidity="taker"`), which never rest on the book.

## Next: Phase 9 — Dashboard and Real-Time UI
Next.js + TypeScript + Tailwind CSS + shadcn/ui dark trading dashboard with TradingView Lightweight Charts and Server-Sent Events (`/api/stream`), covering Overview, Live Trading, Bot Configuration (including `paper` / `sandbox` / gated `live` preflight & confirmation), Trade History, AI Insights, and Settings, with prominent hypothetical disclaimers and zero exchange secret exposure.
