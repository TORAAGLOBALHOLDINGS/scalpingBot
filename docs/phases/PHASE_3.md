# Phase 3 — Authentication & Exchange Integration

Status: **complete**. Date: 2026-12-06.
Exchange: **Binance Spot Testnet** (working assumption; mainnet connections are blocked unless live trading is enabled on the deployment).

## API endpoints added

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/api/auth/csrf` | – | Issues the `sc_csrf` double-submit cookie |
| POST | `/api/auth/register` | – | Always returns 202 (prevents account enumeration); sends a verification email |
| POST | `/api/auth/login` | – | Optional `totp_code`; sets httpOnly cookies |
| POST | `/api/auth/refresh` | refresh cookie | Rotates the refresh token. **Reuse of a rotated token revokes the whole session family.** |
| POST | `/api/auth/logout`, `/logout-all` | ✔ | Server-side revocation takes effect immediately |
| POST | `/api/auth/verify-email`, `/resend-verification` | –/✔ | Single-use, hashed tokens, 24 h expiry |
| POST | `/api/auth/forgot-password`, `/reset-password` | – | 60 min single-use token; a reset revokes all sessions |
| POST | `/api/auth/mfa/setup`, `/enable`, `/disable` | ✔ | TOTP; secret encrypted at rest; replay-protected |
| GET/PATCH | `/api/users/me` | ✔ | Profile and preferences (strict schema; no mass assignment) |
| POST | `/api/users/me/password` | ✔ | Revokes all other sessions |
| GET/DELETE | `/api/users/me/sessions[/{id}]` | ✔ | Ownership enforced |
| GET | `/api/admin/users`, `/api/admin/stats` | admin | RBAC example; the role is read from the DB, never trusted from the JWT |
| POST | `/api/exchanges/connect` | verified | Validates the key with the exchange **before** storing it; rejects keys without trading permission or with withdrawals enabled |
| GET | `/api/exchanges` | verified | Never returns secrets; shows only the last 4 characters of the key |
| GET | `/api/exchanges/{id}/balances` | verified | Exact decimal strings (raw Binance payload, no floats) |
| POST | `/api/exchanges/{id}/validate` | verified | Re-checks permissions; marks the account invalid if they're unsafe |
| DELETE | `/api/exchanges/{id}` | verified | **Crypto-shreds** the ciphertext and wrapped key; blocked while a bot is running on the account |

## Security design
- **Passwords:** Argon2id (t=3, m=19 MiB). Unknown emails get timing equalisation with a dummy hash. 12–128 characters. Transparent rehash on login.
- **Sessions:** 10 min HS256 access JWT (`sc_access`, httpOnly, SameSite=Lax, path `/api`). 14-day rotating opaque refresh token (`sc_refresh`, httpOnly, SameSite=Strict, path `/api/auth`), stored only as SHA-256. Every request checks the session row, so revocation is instant.
- **CSRF:** double-submit cookie + `X-CSRF-Token` header, required on every unsafe `/api/*` request, compared in constant time. Rotated at login.
- **Lockout:** 5 failures → 15 min lock, plus a notification email. Identical responses for wrong password, unknown email and locked account.
- **Rate limits** (Redis fixed window, see `core/ratelimit.py`): login per IP and per email, register, reset, verify, refresh, MFA, exchange connect/balances. Returns 429 with `Retry-After`. **Fails open** if Redis is down (documented; Argon2 + DB lockout still apply).
- **Credential encryption** (`security/crypto.py`): AES-256-GCM envelope. Per-record data key, wrapped by a versioned master key. Associated data binds each ciphertext to its record id and field, so swapping ciphertexts between rows or fields is detected. Key rotation via `rewrap`. Production requires a real base64 32-byte key.
- **Exchange permission policy** (`exchanges/base.py::assess_permissions`): trading permission required; withdrawal permission → reject. On mainnet the key's restrictions are read via SAPI and the connection is rejected if withdrawal status can't be verified. A key without IP restriction gets a warning.
- **No secret exposure:** `SecretStr` input; the validation-error handler strips submitted values; logs redact sensitive keys; CCXT exception context (which may include signed URLs) is not chained; the audit helper drops sensitive keys.
- **Audit log:** register, login, failures, lockouts, logout, refresh-token reuse, password and MFA changes, profile updates, exchange connect/validate/invalidate/disconnect.

## Schema change
- Migration `0003`: `users.mfa_last_step` (TOTP replay protection).

## Test results

```
ruff ............... All checks passed
mypy --strict ...... no issues found in 51 source files
pytest ............. 191 passed, 2 skipped
  unit (120): crypto, passwords, JWT (alg=none, tamper, expiry, type), TOTP (drift, replay),
              rate limiter (memory, Redis via fakeredis, fail-open), CSRF, permission policy,
              Binance client (sandbox URLs, Decimal parsing, error mapping), config safety
  integration (71, PostgreSQL): full auth flows, lockout, rate limiting, refresh rotation and
              reuse detection, logout revocation, reset, MFA, RBAC + forged role claim,
              cross-user access (404), credential encryption + DB-wide plaintext scan,
              crypto-shred on disconnect, exchange downtime/auth errors, migrations
  skipped (2): live Binance testnet (needs BINANCE_TESTNET_API_KEY/SECRET + network)
pip-audit .......... No known vulnerabilities found
```

## Not verified / limitations
- **Live Binance testnet connectivity has not been exercised** (no keys and no network in this environment). Run `BINANCE_TESTNET_API_KEY=... BINANCE_TESTNET_API_SECRET=... uv run pytest -m exchange`. The client was tested against patched CCXT calls.
- **Mainnet permission checks** (`sapi/v1/account/apiRestrictions`) are unit-tested only. Mainnet is blocked anyway while `live_trading_enabled=false`.
- **Client IP behind a proxy:** uvicorn runs with `--forwarded-allow-ips *`. That's safe only while the API port isn't published directly; in Phase 10 it will be pinned to Caddy's address. Rate-limit keys depend on this.
- Redis-backed rate limiting was tested with fakeredis, not a live Redis.
- MFA has no recovery codes yet. Losing the authenticator requires admin intervention, and there's no admin-reset endpoint yet.
- Email links point to frontend routes (`/verify-email`, `/reset-password`) that are built in Phase 9.
- No WebAuthn/passkeys; TOTP is the only MFA factor.

## Next: Phase 4 — Market data engine
Binance public WebSocket ingestion (ticker, 1m/5m klines, aggTrades, depth), reconnection with backoff and jitter, heartbeat/staleness detection, validation, gap detection + REST backfill, persistence, Redis Streams publishing, historical backfill CLI, and the `engine` runtime entrypoint.
