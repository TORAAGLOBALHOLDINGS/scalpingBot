# Multi-Broker Adapters & Connected Sandbox Order Routing

The Options Trading Module (`scalper.options`) uses a clean hexagonal `BrokerAdapter` protocol (`scalper.options.brokers.base`) supporting **tastytrade**, **Tradier**, and **Interactive Brokers (IBKR)** across both **Sandbox / Paper** and **Production** environments.

---

## 1. Supported Brokerages & Wire Capabilities

| Feature | tastytrade (`brokers.tastytrade`) | Tradier (`brokers.tradier`) | Interactive Brokers (`brokers.ibkr`) |
|---|---|---|---|
| **Sandbox Endpoint** | `https://api.cert.tastyworks.com` | `https://api.sandbox.tradier.com/v1` | `DU...` / `DF...` accounts via `api.ibkr.com/v1/api` or SSRF-validated Gateway |
| **Production Endpoint** | `https://api.tastyworks.com` | `https://api.tradier.com/v1` | `U...` accounts via `api.ibkr.com/v1/api` or SSRF-validated Gateway |
| **Credential Format (`KeyRing`)** | OAuth2 `client_id` + `client_secret` + `refresh_token` (auto-rotates & persists new refresh tokens) | Bearer Access Token (+ optional OAuth `/oauth/refreshtoken` rotation) | Bearer / Session Token (+ optional OAuth2 `/oauth2/api/v1/token`, `/iserver/auth/ssodh/init`, `/tickle`) |
| **Real-Time Streaming** | **DXLink WS** (`Quote`, `Trade`, `Summary`, `Greeks`, `5m Candle`) + **Account Streamer WS** (`Order`, `CurrentPosition`, `AccountBalance`) | REST `/markets/options/chains?greeks=true` (ORATS Greeks) + `/markets/timesales?interval=5min` | 2-pass `/iserver/marketdata/snapshot` (fields `84` bid, `86` ask, `7308`–`7311` Greeks, `7633` IV%) + `/marketdata/history` |
| **Mandatory Pre-Trade Dry-Run** | `POST /accounts/{acct}/orders/dry-run` | `POST /accounts/{acct}/orders` (`preview=true`) | `POST /iserver/account/{acct}/orders/whatif` |
| **Order Placement & Cancel** | `POST /accounts/{acct}/orders`, `PUT /{id}`, `DELETE /{id}` | `POST /accounts/{acct}/orders` (`tag={client_order_id}`), `PUT /{id}`, `DELETE /{id}` | `POST /iserver/account/{acct}/orders` (`cOID={client_order_id}` + precautionary reply guard), `POST /order/{id}`, `DELETE /order/{id}` |

### Universal Quote & Credential Safety Invariants
1. **Last Price Is Never Executable**: Across all three adapters, `last` is treated as informational display metadata only. Entries require a fresh two-sided `ask > 0` (`ask >= bid`); exits require a fresh `bid > 0`.
2. **Write-Only Vault Storage**: Credentials entered on **Options Trading -> Brokerage Settings** (`/dashboard/options/brokerage`) are sealed immediately via `KeyRing` (AES-256-GCM per-record DEK bound to `(user_id, brokerage_account_id)` AAD) and are never returned in HTTP responses or written to logs.
3. **Resilient Backoff & Zero Blind Order Retries**: Read-only and idempotent preflight endpoints (`GET`, `/orders/dry-run`) retry transient HTTP 5xx/429 responses with exponential backoff, whereas order-creating `POST /orders` calls execute **at most once** and move to `UNKNOWN` on timeout.

---

## 2. Connected Sandbox Broker Order Routing (`v0.7.8`)

When you connect and activate a **`SANDBOX`** brokerage account (such as a tastytrade certification sandbox account `5WP...` on `api.cert.tastyworks.com`) while running in **`PAPER`** trading mode, Scalper routes orders directly to your connected sandbox brokerage account so every trade is validated and visible on your broker's order blotter!

```mermaid
sequenceDiagram
    participant Engine as options-engine / Quick-Trade UI
    participant Risk as 13-Check OptionsRiskEngine
    participant OMS as OptionsOrderManager
    participant Cert as Connected Sandbox Broker (e.g. tastytrade cert)
    participant Paper as Local OPRA Paper Fill Simulator

    Engine->>Risk: evaluate(order, fresh_quote, profile)
    Risk-->>Engine: ALLOW (All 13 checks passed)
    Engine->>OMS: submit_order(user, mode=PAPER)
    OMS->>OMS: _is_sandbox_broker_routed(acct) == True (ACTIVE + SANDBOX + live_executor)
    OMS->>Cert: dry_run_order(acct_num, occ_symbol, BUY_TO_OPEN, qty, limit)
    Cert-->>OMS: HTTP 201 approved=True, estimated_fees
    OMS->>Cert: submit_order(acct_num, client_order_id, ...)
    Cert-->>OMS: HTTP 201 broker_order_id (e.g. "2543008"), status="accepted"
    OMS->>Paper: Persist brokerage_account_id + broker_order_id + simulate realistic OPRA bid/ask fill
```

### How Sandbox Broker Routing Works End-to-End

1. **Activation Predicate (`_is_sandbox_broker_routed`)**:
   - Triggers automatically when the user's selected `OptionsBrokerageAccount` has `status == ACTIVE`, `environment == SANDBOX`, a selected `broker_account_number`, and `live_executor` wired (enabled in both FastAPI `/api/options/orders` and `scalper-options-engine`).
2. **Authoritative `BUY_TO_OPEN` Execution**:
   - Runs mandatory `dry_run_order` against the connected sandbox broker account; if the broker rejects the dry-run (e.g., invalid symbol, cash account restriction, or buying power), the local order transitions cleanly to `REJECTED`.
   - Submits the real order via `submit_order`, persists `order.brokerage_account_id = acct.id`, `order.broker_order_id = snap.broker_order_id`, and `position.brokerage_account_id = acct.id`, and records an audited `sandbox_broker_order_submitted` lifecycle event.
3. **Modify & Cancel Forwarding**:
   - `modify_order` (`PUT`) and `cancel_order` (`DELETE`) forward directly to the connected sandbox broker account using `order.broker_order_id`.
4. **Certification Sandbox `SELL_TO_CLOSE` Nuance Handled Cleanly**:
   - Because tastytrade's `api.cert.tastyworks.com` certification sandbox is not connected to live OPRA exchange matching engines, a `BUY_TO_OPEN` order submitted to `cert` creates an authoritative `broker_order_id` (`Accepted` / `Live`, `filled_qty = 0`) even when the limit price is immediately marketable against real-time OPRA `ask`.
   - Scalper simulates realistic contract fills and P&L locally against real-time two-sided OPRA `bid`/`ask` quotes, and when closing (`SELL_TO_CLOSE`), checks `dry_run_order` on `cert` first:
     - If `cert` filled the position, Scalper submits `SELL_TO_CLOSE` to the sandbox account.
     - If `cert` left the entry `BUY_TO_OPEN` resting `Live` (`filled_qty = 0`), Scalper automatically cancels that resting `BUY_TO_OPEN` order on the sandbox account so **zero orphan orders** remain on your broker blotter.

!!! danger "Strict Production Account Firewall"
    `_is_sandbox_broker_routed(acct)` checks `acct.environment is OptionsEnvironment.SANDBOX`. If you connect a real-money **`PRODUCTION`** brokerage account while `trading_mode == "paper"`, `_is_sandbox_broker_routed` returns **`False`** (verified by unit test `test_is_sandbox_broker_routed_requires_active_sandbox_account_and_executor`). A `PRODUCTION` account can **never** receive an order unless all 4 real-money `LIVE` gates (`SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true`, 8-Gate Readiness Scorecard, TOTP MFA, and `"I AUTHORIZE LIVE OPTIONS ORDERS"`) are explicitly unlocked.
