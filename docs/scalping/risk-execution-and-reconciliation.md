# 18-Check Risk Engine, OMS & Reconciler

Every scalping order—whether triggered by a deterministic strategy or an AI Trading Studio deployment—passes through the synchronous **18-Check `RiskEngine`**, a **Write-Ahead `OrderManager`**, and continuous **30-Second Reconciliation**.

---

## 1. Synchronous 18-Check `RiskEngine` (`scalper.risk.engine`)

`RiskEngine.evaluate()` is pure, deterministic, and fail-closed (`ALLOW`, `REJECT`, or `HALT`):

| # | Check Name | Enforced Invariant | Failure Action |
|---|---|---|---|
| 1 | `global_kill_switch` | No active `global` row in `kill_switches` | `REJECT` (`HALT` bot) |
| 2 | `user_kill_switch` | No active `user` kill switch for bot owner | `REJECT` (`HALT` bot) |
| 3 | `bot_kill_switch` | No active `bot` kill switch | `REJECT` (`HALT` bot) |
| 4 | `unresolved_unknown_orders` | Zero orders in `UNKNOWN` state for this bot | `REJECT` |
| 5 | `trading_session_open` | Asset session open (24/7 crypto; `09:30–16:00 ET` equities) | `REJECT` |
| 6 | `instrument_tradable` | Venue `trading_status` online & live-approved (in `LIVE` mode) | `REJECT` |
| 7 | `market_data_fresh` | Live ticker/candle feed active & order book age `<= max_book_age_seconds` | `REJECT` |
| 8 | `spread_limit` | Live bid-ask spread `<= max_spread_bps` | `REJECT` |
| 9 | `slippage_budget` | L2 depth walk expected slippage `<= max_slippage_bps` | `REJECT` |
| 10 | `ai_confidence_gate` | When AI filter enabled, calibrated `P(win) >= min_ai_confidence` | `REJECT` |
| 11 | `fee_edge_viability` | Expected target net of round-trip fees + spread + slippage `> 0` | `REJECT` |
| 12 | `min_and_max_order_size` | Quantized quantity satisfies venue `lot_size`, `min_order_size`, `min_notional` | `REJECT` |
| 13 | `max_position_notional` | Order quote notional `<= max_position_quote`; `% capital` cap checks full notional on cash spot and required initial margin (`notional * initial_margin_rate`) on leveraged FX/Commodities (`v0.10.0`) | `REJECT` |
| 14 | `available_balance` | Fee-adjusted available quote cash / free margin covers required order cost or initial margin | `REJECT` |
| 15 | `max_open_positions` | Open + closing positions `< max_open_positions` | `REJECT` |
| 16 | `max_daily_trades` | UTC daily executed entries `< max_daily_trades` | `REJECT` |
| 17 | `max_daily_loss` | UTC daily realized net P&L `> -max_daily_loss_quote` | `HALT` bot |
| 18 | `max_drawdown_hwm` | Drawdown from `peak_equity_quote` high-water mark `< max_drawdown_pct` | `HALT` bot |

!!! info "Exits Always Permitted Under Kill Switch"
    Checks that block new risk exposure apply strictly to `ENTRY` orders. Reduce-only `EXIT` orders remain permitted even when a kill switch or daily loss halt activates so open inventory can always be flattened safely.

---

## 2. Write-Ahead `OrderManager` & Idempotent Ledger

```mermaid
sequenceDiagram
    participant Runner as BotRunner
    participant Risk as 18-Check RiskEngine
    participant DB as PostgreSQL Ledger
    participant Venue as Paper / Sandbox / Coinbase / Alpaca

    Runner->>Risk: evaluate(candidate_order, snapshot)
    Risk-->>Runner: ALLOW
    Runner->>DB: INSERT orders (status='pending_submit', deterministic client_order_id) + COMMIT
    Runner->>Venue: submit_order(client_order_id, ...) [SINGLE ATTEMPT — NO AUTO-RETRY ON TIMEOUT]
    alt HTTP 200 / Immediate Fill or Ack
        Venue-->>Runner: venue_order_id, status, fills
        Runner->>DB: UPDATE orders + INSERT order_fills + UPDATE positions
    else Network Timeout / HTTP 5xx
        Venue--xRunner: TimeoutError
        Runner->>DB: UPDATE orders SET status='unknown' (Blocks new entries until reconciled)
    end
```

- **Deterministic `client_order_id`**: Generated and committed to PostgreSQL **before** any network socket write.
- **Zero Blind Retries**: `POST /orders` is never retried on network timeout; timed-out submissions move to `UNKNOWN` and wait for authoritative reconciliation.
- **Passive `post_only` Maker BUY Re-Pegging (`v0.9.0`, `BaseBotRunner.resolve_post_only_maker_buy_price`)**:
  - When a strategy plans a passive `maker` (`post_only`) BUY entry at candle close, fast downward ticks before order placement can cause the planned limit price to cross the live `ask`, triggering `post_only` venue rejections.
  - Both `PaperBotRunner` and `LiveBotRunner` re-read the live L2 order book immediately prior to submission and clamp the maker BUY limit to `min(planned_limit_px, fresh_bid, fresh_ask - price_increment)` quantized to the instrument's `price_increment`.
  - **Flash-Drop Safety Guard (`post_only_repeg_below_stop`)**: If a flash drop pushes the re-pegged passive quote at or below the planned `stop_price`, the entry is safely vetoed rather than placing an inverted-risk order.

---

## 3. Dual 30-Second Reconcilers (Paper Self-Healing & Live Exchange Truth)

### A. Self-Healing 30s Paper Open-Order Reconciler (`v0.7.7`, `scalper.paper.runner` & `supervisor`)
In `PAPER` and `SANDBOX` modes, resting post-only maker entry or exit orders can outlive a container restart or shift away from market prices:

- Every **30 seconds**, `BotSupervisor` sweeps every running paper bot via `reconcile_open_orders()`:
  - Re-hydrates resting `SUBMITTED` / `PARTIALLY_FILLED` orders from PostgreSQL into `PaperExchange` against the latest live L2 book/candle price and processes immediate fills.
  - Detects orphaned **`closing` positions** whose exit limit order went stale or timed out, cancels stale working exit orders past TTL, and re-arms clean exit protection so no paper bot can become wedged in a `closing` state.

### B. 30s Live `ExchangeReconciler` (`scalper.execution.reconciler`)
In `LIVE` mode, **the exchange is the single source of truth**:

- Queries Coinbase/Alpaca open and recent orders by `client_order_id` every 30 seconds (respecting a `10s` `unknown_grace` window so eventual consistency cannot prematurely mark an in-flight order `REJECTED`).
- Compares actual exchange base asset balance (`available + hold`) against open `LIVE` ledger inventory; if actual held balance drops below ledger quantity, triggers an immediate **`BalanceReconciliationDriftHalt`** (`HALT` + critical Prometheus alert).

### C. Connected MT5 Demo/Sandbox Execution (`v0.10.0`, `LiveBotRunner` with `broker_sandbox_execution=True`)
Unlike Coinbase (where `sandbox` mode calls `POST /orders/preview` and simulates fills locally), MetaTrader 5 provides dedicated **Demo (`ExchangeEnvironment.SANDBOX`)** brokerage accounts:

- When a Spot Gold (`mt5:XAU/USD`) bot is configured in `TradingMode.SANDBOX` with a linked `SANDBOX` MT5 account, `BotSupervisor` instantiates `LiveBotRunner(..., mode=TradingMode.SANDBOX, broker_sandbox_execution=True)`.
- Orders execute directly on the connected MT5 Demo terminal via `Mt5ExecutionAdapter` (with automatic `IOC`/`FOK`/`RETURN` `filling_mode` negotiation and `retail_hedging` exit ticket attachment), reconcile fills immediately into PostgreSQL, and forward stop/cancel/flatten actions to MT5—while `ExchangeEnvironment.PRODUCTION` and `TradingMode.LIVE` remain hard-blocked unless `SCALPER_LIVE_TRADING_ENABLED=true`.

---

## 4. Three-Stage Rollout & 8-Check Live Preflight

Before any bot can switch to `LIVE` (`POST /api/bots/{id}/preflight` -> `POST /api/bots/{id}/confirm-live`), all **8 automated preflight checks** must pass:

1. `global_live_flag` — `SCALPER_LIVE_TRADING_ENABLED=true` and `SCALPER_APP_ENV=production`.
2. `symbol_live_approved` — Pair listed in `SCALPER_LIVE_APPROVED_SYMBOLS`.
3. `kill_switch` — Zero active global, user, or bot kill switches.
4. `unresolved_orders` — Zero `UNKNOWN` orders in ledger.
5. `risk_config` — Bounded `max_position_quote`, `max_daily_loss_quote`, `max_drawdown_pct`, and positive `stop_loss_pct`.
6. `exchange_account` — Active connected non-custodial exchange account + TOTP MFA enabled on user.
7. `key_permissions` — Live venue permission query confirms `can_view && can_trade && !can_transfer`.
8. `account_balance` — Available exchange quote balance satisfies minimum order notional + fee buffer.
