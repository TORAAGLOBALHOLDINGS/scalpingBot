# Incident Runbooks & Triple-Gated Live Trading Go-Live Checklist

---

## Runbook 1 — Emergency Stop (Kill Switch)

**Effect:** Immediately blocks all new `ENTRY` orders across the targeted scope (`global`, `user`, or `bot`), flips running bots in scope to `HALTED`, and writes an immutable `audit_logs` record. Reduce-only `EXIT` orders remain permitted so open positions can still close safely. Clearing a kill switch **never** auto-restarts halted bots.

- **Option A — Dashboard UI (Fastest for user scope):**
  Click the red **Emergency Kill Switch** button in the top-right header of any `/dashboard/*` page.
- **Option B — Authenticated API (`user`, `bot`, or admin `global` scope):**
  ```bash
  curl -X POST https://app.yourdomain.com/api/risk/kill-switch \
    -b cookies.txt -H "X-CSRF-Token: <sc_csrf>" -H "Content-Type: application/json" \
    -d '{"action":"activate","scope":"global","reason":"operator emergency halt"}'
  ```
- **Option C — Direct PostgreSQL break-glass (if API/edge is unreachable):**
  ```sql
  BEGIN;
  INSERT INTO kill_switches (id, scope, reason, activated_at)
  VALUES (gen_random_uuid(), 'global', 'break-glass SQL emergency halt', NOW());
  UPDATE bots SET status = 'halted', status_reason = 'kill switch: break-glass SQL'
  WHERE status IN ('running', 'starting');
  COMMIT;
  ```
- **Option D — Cancel resting orders directly on Coinbase:**
  Log into Coinbase Advanced Trade UI → Orders → **Cancel All**, or revoke the CDP API key. `ExchangeReconciler` automatically detects external cancellations/balances and syncs the local ledger.

---

## Runbook 2 — Uncertain (`UNKNOWN`) Orders or Exchange Downtime

**Trigger:** Alert `UncertainOrderSubmissionDetected` or `ExchangeReconciliationUnreachable`.
- **System behavior:** `CoinbaseRestClient.post` never auto-retries `POST /orders`. On timeout/5xx, `OrderManager` moves the order to `UNKNOWN` and blocks all new entries for that bot. `ExchangeReconciler` queries Coinbase by deterministic `client_order_id` every 30s (respecting the `10s` `unknown_grace` window so eventual consistency cannot prematurely mark an in-flight order `REJECTED`).
- **Operator steps:**
  1. Check Coinbase status (`status.coinbase.com`) and structured engine logs (`docker compose logs -f engine | grep order_submit_unknown`).
  2. Do **not** manually delete `UNKNOWN` rows from `orders`. Allow `ExchangeReconciler` to query `get_order(client_order_id=...)` once Coinbase REST recovers; if Coinbase confirms the order filled, fills are ingested idempotently; if absent past grace window, it transitions cleanly to `REJECTED`.

---

## Runbook 3 — Balance Reconciliation Drift `HALT`

**Trigger:** Alert `BalanceReconciliationDriftHalt` (`RiskEvent` `check_name="balance_reconciliation"`, `result="halt"`).
- **Cause:** Actual `BTC` held on Coinbase (`available + hold`) dropped below the local ledger's open `LIVE` position quantity (e.g., manual sell on Coinbase UI or external account activity).
- **Operator steps:**
  1. Inspect open position vs Coinbase fills (`GET /api/positions?mode=live`, `GET /api/exchanges/{id}/balances`).
  2. Verify whether the BTC position was manually closed on Coinbase outside Scalper's `client_order_id`.
  3. Reconcile or close the stale bot session before restarting the bot.

---

## Runbook 4 — Market-Data Feed Staleness

**Trigger:** Alert `MarketDataFeedStale` (`scalper_md_feed_live == 0`).
- **System behavior:** `RiskEngine` check `market_data_fresh` automatically rejects every entry signal while `feed_live == False` or `book_age_seconds > max_book_age_seconds` (`5s`). `CoinbaseMarketStream` reconnects with exponential backoff + jitter, and `Backfiller` + `scalper.worker` repair missed 1m candles from Coinbase REST.
- **Operator steps:** Verify outbound WSS connectivity from `engine` to `wss://advanced-trade-ws.coinbase.com` and check `scalper_md_ws_reconnects_total`.

---

## Triple-Gated Live Trading Go-Live Checklist

Do **not** enable live trading until every item below is checked off:

1. **Historical & Fee-Tier Reality Check**
   - [ ] Verified account's actual Coinbase maker/taker fee tier in **Settings → Connected Exchange Accounts**. (Note: Coinbase entry-tier fees `0.60%/1.20%` exceed typical scalping targets and will cause `RiskEngine` `EDGE_BELOW_COSTS` rejections or net-negative expectancy; verify net-after-cost backtests using your exact fee rates first.)
2. **Stage 1 — Paper Trading Burn-In (`paper` mode)**
   - [ ] Ran `paper` bot against live Coinbase market feed for >= 48 hours with zero unhandled engine exceptions, verified kill-switch halt behavior, and reviewed net-after-fee hypothetical ledger results.
3. **Stage 2 — Coinbase Sandbox Order-Preview Burn-In (`sandbox` mode)**
   - [ ] Connected a dedicated Coinbase CDP API key with **View + Trade ONLY**, **Transfer/Withdrawal DISABLED** (`transfer_enabled == false` verified), and server IP allowlisted.
   - [ ] Ran `sandbox` bot (`POST /api/v3/brokerage/orders/preview` validation on every signal) with zero precision or product-rule rejections.
4. **Stage 3 — Triple-Gated Live Activation (Small Capital Cap First)**
   - [ ] Conservative risk caps configured on the bot: small `max_position_quote` (e.g., `$25–$100`), tight `max_daily_loss_quote` (e.g., `$15`), `max_drawdown_pct <= 5%`, `max_open_positions = 1`.
   - [ ] **Gate 1 (Operator Env Flag):** Set `SCALPER_LIVE_TRADING_ENABLED=true` in `env/production.env` (`SCALPER_APP_ENV=production` required) and restart `api` + `engine`.
   - [ ] **Gate 2 (Automated 8-Check Live Preflight):** Run **Run 8-Check Live Preflight** in `/dashboard/bots` (`POST /api/bots/{id}/preflight` with `target_mode="live"`) and confirm all 8 checks (`global_live_flag`, `kill_switch`, `unresolved_orders`, `risk_config`, `exchange_account`, `product_status`, `key_permissions` with `¬can_transfer`, `account_balance`) pass.
   - [ ] **Gate 3 (Explicit User Risk Confirmation):** Enter `I UNDERSTAND LIVE TRADING RISKS` + acknowledge loss risk (`POST /api/bots/{id}/confirm-live`), then start the bot and monitor Grafana (`Scalper — Trading, Risk & Reconciliation Overview`) during its first live round-trip trade and reconciliation cycle.
