# Phase 3b — Exchange-First Architecture Pivot (Coinbase Advanced Trade)

Status: **complete**. Date: 2026-12-06.
Decision record: [ADR-001](../adr/ADR-001-exchange-selection.md) (Coinbase Advanced Trade vs Kraken).

## Summary
- **Exchange:** Coinbase Advanced Trade, **BTC-USD spot**. Binance support was removed; any pre-existing Binance accounts are revoked and crypto-shredded by migration `0004`.
- **Trading modes:** `paper` → `sandbox` → `live`. Coinbase has only a static mock sandbox, so `sandbox` mode means orders are validated by Coinbase's order-preview endpoint against the real account but never placed, with fills simulated. The preview call itself is implemented in Phase 8.
- **Exchange is the source of truth:** balances are always fetched from the exchange and snapshotted to `exchange_balance_snapshots` for later reconciliation. Positions will be derived only from exchange-confirmed fills (Phases 6/8).
- **Modular adapters:** `scalper.exchanges.base` defines `AccountAdapter`, `ProductCatalog` (now), with `MarketDataAdapter` (Phase 4) and `ExecutionAdapter` (Phase 8) to follow. Exchanges are registered through `ExchangeSpec` in `scalper.exchanges.registry`. The connect/balance/revoke service is exchange-agnostic.
- **CCXT** was removed for now. Coinbase's critical paths use a native adapter (exact decimals, Coinbase-specific `key_permissions`/`preview`, controlled retries). CCXT returns when a secondary exchange (e.g. Kraken) is added.

## Files
| Area | Files |
|---|---|
| Decision / architecture | `docs/adr/ADR-001-exchange-selection.md`, `docs/IMPLEMENTATION_PLAN.md` (D5, D6, D12, D16, component table, risks R5/R11) |
| Adapter contracts | `exchanges/base.py` (errors, `KeyPermissions`, `Balance`, `FeeTier`, `ProductRules`, protocols, `ExchangeSpec`, exchange-agnostic permission policy) |
| Registry | `exchanges/registry.py` |
| Coinbase | `exchanges/coinbase/auth.py` (CDP JWT signer: ES256 + EdDSA, key parsing/normalisation), `client.py` (httpx client: token bucket, GET-only retries, error mapping, `parse_float=Decimal`), `adapter.py` (key permissions, paginated balances, fee tier, product rules), `spec.py` (credential fields, setup instructions) |
| Service / API | `exchanges/service.py` (rewritten, exchange-agnostic), `api/routers/exchanges.py` (+ `GET /api/exchanges/supported`), `api/schemas/exchanges.py` |
| Data model | `ExchangeEnvironment` = `sandbox`/`production`; `TradingMode` = `paper`/`sandbox`/`live`; `exchange_accounts.transfer_enabled` (renamed), `.portfolio_id`, `.fee_tier`; new `exchange_balance_snapshots` table; migration `0004` (reversible) |
| Config | defaults `coinbase` / `BTC/USD`; `AppEnv.SANDBOX`; `env/sandbox.env.example` (replaces testnet) |
| Removed | `exchanges/binance.py`, Binance tests, `ccxt` dependency |

## Connect-time safety checks (Coinbase)
1. Credential format is validated locally (key name pattern; PEM P-256 or Ed25519 key that actually parses) **before** any network call. Errors never echo key material.
2. `GET /api/v3/brokerage/key_permissions` must return `can_view = true`, `can_trade = true`, `can_transfer = false`. A missing `can_transfer` counts as unverifiable and is rejected.
3. `portfolio_uuid` is recorded (keys are portfolio-scoped).
4. `GET /transaction_summary` fee tier is stored for paper/backtest/risk. If it fails, the user gets a warning and conservative defaults are used.
5. Credentials are encrypted (AES-256-GCM envelope, Phase 3) and never returned.
6. Revalidation re-runs steps 2–4 and marks the account `invalid` if transfer permission has since been enabled.

Change from Phase 3: connecting a production key is now allowed even while `live_trading_enabled=false`. Sandbox mode needs a real view+trade key, and connecting a key places no orders. Real order *placement* remains triple-gated (Phase 8/10).

## Test results

```
ruff ............... All checks passed
mypy --strict ...... no issues found in 56 source files
pytest ............. 222 passed, 3 skipped (unit + PostgreSQL integration)
  new unit: CDP JWT (ES256/EdDSA verified with the public key, uri binding, nonce,
            TTL, PEM repair, Ed25519 base64 32/64-byte, corruption, wrong curve,
            key-name validation, no key material in errors); adapter via mocked HTTP
            (auth header, pagination/aggregation, inactive/deleted wallets, runaway
            pagination guard, Decimal with JSON floats, product rules, 401/403/400/404
            no-retry, 429/5xx retry, timeout mapping, sandbox sends no auth); registry;
            permission policy
  new integration: Coinbase-format credentials end to end, unsafe permission matrix,
            fee-tier warning, balance snapshots, transfer re-enabled → invalid
contract (network, opt-in) .. 2 passed against REAL Coinbase endpoints:
            static sandbox /accounts parse; public BTC-USD product rules parse
            (authenticated read-only check skipped: no credentials)
alembic ............ 0004 upgrade/downgrade cycle OK; no model/migration drift
pip-audit .......... No known vulnerabilities found
```

## Not verified / limitations
- **Authenticated Coinbase calls haven't been run against the real API** because no credentials were available. Run `COINBASE_CONTRACT_TESTS=1 COINBASE_API_KEY=... COINBASE_API_SECRET=... uv run pytest tests/contract` with a **View + Trade** key.
- **IP allowlisting** cannot be checked through Coinbase's API. It's covered by setup instructions only (`ip_restricted` is reported as unknown).
- **Fees, rate limits and state availability** in ADR-001 were current at decision time and may change. Fees are read live per account; the client rate limit is a conservative 8 req/s per key.
- **Live trading is not implemented.** Order preview, placement, the private `user` WS and reconciliation are Phase 8 work.
- **The Kraken adapter isn't implemented.** The architecture supports it (implement the protocols + register a spec).

## Next: Phase 4 — Market data engine (Coinbase)
Public WS `wss://advanced-trade-ws.coinbase.com`: `level2` (sequence-gap detection → resubscribe/rebuild), `market_trades` (build 1 m candles locally), `ticker`, `heartbeats` (staleness); 5 m candles from the 1 m aggregation, REST `ONE_MINUTE` repair and backfill, persistence, Redis Streams, and the `engine` entrypoint.
