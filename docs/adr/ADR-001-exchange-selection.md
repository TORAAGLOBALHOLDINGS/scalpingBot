# ADR-001: Primary Exchange — Coinbase Advanced Trade (vs Kraken)

Status: **Accepted** (2026-12-06). Supersedes the Binance Spot Testnet assumption from Phases 1–3.
Scope: the single U.S.-accessible exchange for the MVP. The adapter layer stays exchange-agnostic, and Kraken is the planned second adapter.

> [!IMPORTANT]
> Facts below come from the exchanges' official API documentation as of the decision date. Fee schedules,
> rate limits and state availability change often. The system reads the user's **actual** fee tier from
> the exchange API instead of hard-coding it. Re-verify the rest before production launch.

## Requirements used for scoring

1. Available to U.S. users (ideally all states).
2. **Withdrawal/transfer permission can be verified as disabled through the API.** This is a hard safety requirement.
3. Official REST for account and order management; WebSocket for market data **and** private order/fill updates.
4. Exchange-side idempotent order submission (client order id).
5. Sandbox / test environment.
6. Historical 1-minute data for backtesting and ML.
7. Trading costs (critical for scalping viability).
8. Library support (CCXT) and SDK quality.

## Comparison

| Criterion | Coinbase Advanced Trade | Kraken (Spot) |
|---|---|---|
| U.S. availability | All 50 states (holds a NY BitLicense) | Not available in **NY** or **ME**; WA historically restricted |
| Key permission introspection | ✅ `GET /api/v3/brokerage/key_permissions` → `can_view`, `can_trade`, `can_transfer`, `portfolio_uuid` | ⚠️ Not reliably documented. Best effort is probing a withdraw endpoint and expecting `EGeneral:Permission denied` |
| Auth | CDP API key → short-lived (2 min) JWT per request, ES256 or EdDSA | API key + HMAC-SHA512 with a strictly increasing nonce (hard to share a key across processes) |
| Market-data WS | `wss://advanced-trade-ws.coinbase.com`: `ticker`, `level2`, `market_trades`, `candles` (**5-min only**), `heartbeats`; `sequence_num` for gap detection | `wss://ws.kraken.com/v2`: `ticker`, `book` (**CRC32 checksum**), `trade`, `ohlc` (1 m+) |
| Private WS | `wss://advanced-trade-ws-user.coinbase.com` `user` channel (orders/fills), JWT-authenticated | `wss://ws-auth.kraken.com/v2` `executions`, `balances` (token from REST) |
| Idempotent orders | `client_order_id` on create order; reusing it does not create a second order | `cl_ord_id`; documented dedupe semantics weaker |
| Pre-trade validation | ✅ `POST /orders/preview` (fees, size and validity without placing) | ❌ (only `validate=true` on AddOrder, no fee preview) |
| Sandbox | ⚠️ **Static mock sandbox** (`api-sandbox.coinbase.com`): canned responses for accounts/orders, no auth, no matching engine | ❌ No public spot sandbox (UAT only for qualified institutions) |
| Historical 1 m candles | ✅ `GET /products/{id}/candles?granularity=ONE_MINUTE`, any range, 350 per request (public variant needs no auth) | ⚠️ OHLC REST returns only the **last 720** candles; history needs the trades endpoint or CSV dumps |
| Fee tier via API | ✅ `GET /transaction_summary` → `fee_tier.maker_fee_rate/taker_fee_rate` | ✅ `TradeVolume` |
| Entry-tier fees (spot, U.S.)* | ≈ 0.40–0.60 % maker / 0.60–1.20 % taker | ≈ 0.25–0.40 % maker / 0.40–0.80 % taker |
| BTC pairs | BTC-USD (deepest), BTC-USDC, BTC-USDT | XBT/USD, XBT/USDT |
| CCXT | `coinbase` (CDP keys supported) | `kraken` (mature) |

\*Approximate, tier-dependent and subject to change. The platform uses the live API value.

## Decision

**Coinbase Advanced Trade, BTC-USD spot**, as the MVP exchange.

Deciding factors:
1. **Verifiable "no transfer" keys.** `key_permissions.can_transfer` lets us *enforce* the no-withdrawal rule at connect time and on every revalidation. With Kraken we could only infer it.
2. **All-state U.S. coverage.**
3. **Idempotent `client_order_id` + order preview + fills over a private WS:** the primitives needed for safe execution and reconciliation.
4. **Unlimited historical 1 m candles** for backtesting and ML without scraping trades.

Accepted drawbacks and mitigations:

| Drawback | Mitigation |
|---|---|
| **Higher entry-tier fees.** Scalping edge may be negative after costs. | Fee tier is fetched per account and fed into the paper, backtest and risk engines. Maker-first (post-only limit) entries are supported. The dashboard shows cost per round trip vs. TP target. Backtests always report net results. |
| **No real sandbox** | Three-stage rollout, see below. The static sandbox is used for automated *contract* tests only. |
| WS `candles` channel is 5-min only | 1-minute candles are **built locally from `market_trades`** and cross-checked/repaired with REST `ONE_MINUTE` candles. |
| No order-book checksum | Use `level2` sequence numbers: on any gap, resubscribe and rebuild from a fresh snapshot. |
| Key = portfolio-scoped | The `portfolio_uuid` from `key_permissions` is recorded. Balances and orders are read for that portfolio only. |

## Trading-mode rollout (paper → sandbox → live)

| Mode | Market data | Orders | Fills | Credentials |
|---|---|---|---|---|
| `paper` | Live Coinbase public WS | Simulated locally | Simulated against the live order book, with real fee tier, spread and slippage | Optional (fee tier only) |
| `sandbox` | Live Coinbase public WS | **Validated by Coinbase** via `POST /orders/preview` using the real account, product rules and fees; **never placed** | Simulated as in paper | Required (view + trade, transfer **off**) |
| `live` | Live Coinbase public WS | Placed on Coinbase with idempotent `client_order_id` | **Exchange is the source of truth** (private `user` WS + REST reconciliation) | Required, plus global `live_trading_enabled`, explicit user confirmation and preflight checks |

> [!WARNING]
> Coinbase offers no matching-engine sandbox, so `sandbox` mode cannot prove real fill behaviour. Its job is to
> validate every order against Coinbase's real rules and fees before real money is involved. The first live
> runs must use the smallest allowed sizes and conservative risk limits.

## Integration approach

- **Native Coinbase adapter** (httpx + our own JWT signer) for everything critical: auth, key permissions, balances, fee tier, product rules, and later orders, fills and the private WS. Reasons: exact decimal strings (CCXT's unified structures use floats), precise error mapping, control over retries (never auto-retry order POSTs), and direct use of Coinbase-specific features (`key_permissions`, `preview`).
- **CCXT** stays the planned basis for secondary exchanges (e.g. the Kraken adapter) where its coverage is adequate. It is not a dependency until then.
- Adding an exchange means implementing the adapter protocols in `scalper.exchanges.base` and registering an `ExchangeSpec`. Strategy, risk and execution code are untouched.

## Out of scope (MVP)
Custody, deposits, wallet signing or seed phrases, withdrawals or transfers of any kind, margin/derivatives, and Coinbase International (INTX).
