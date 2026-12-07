# Security Architecture & Key Rotation Procedures

## 1. Enforced Security Controls

| Control Area | Implementation |
|---|---|
| **Non-Custodial Boundary** | No wallet creation, seed phrases, deposits, or withdrawal endpoints exist. Coinbase CDP keys are checked via `GET /api/v3/brokerage/key_permissions` on connection, re-validation, and live preflight; keys with `can_transfer == true` are rejected and invalidated immediately. |
| **Password & Session Auth** | Argon2id password hashing, account lockout after 5 failed attempts, short-lived `HttpOnly` + `Secure` + `SameSite=Lax` access JWT cookie (`sc_access`), rotating refresh cookie (`sc_refresh`) hashed with SHA-256 in `user_sessions` with family-wide reuse revocation, optional TOTP 2FA, and double-submit CSRF (`sc_csrf` → `X-CSRF-Token`). |
| **Zero Browser Secret Storage** | Exchange API secrets are write-only, wiped from React state on submit, and never returned in API responses (`key_hint` exposes last 4 chars of key name only). Neither JWTs nor API keys touch `localStorage` or `sessionStorage`. |
| **Envelope Credential Encryption** | Per-record 256-bit data encryption key (DEK) encrypts each credential via AES-256-GCM bound to `(user_id, exchange_account_id)` AAD; the DEK is wrapped by the versioned master key (`SCALPER_CREDENTIALS_MASTER_KEY`). |
| **Immutable Audit Trail** | `audit_logs` records auth events, key connections/revocations, config updates, backtests, kill switches, and live confirmations; PostgreSQL trigger `audit_logs_immutable` blocks `UPDATE` and `DELETE`. |
| **Zero Arbitrary Code Execution** | Strategies come strictly from a static code registry (`ema_scalper`); ML models serialize strictly as pure UTF-8 JSON verified by SHA-256 (`model_versions.artifact_sha256`), with zero `pickle` or `joblib`. |
| **Container Hardening** | Multi-stage slim images running as unprivileged `scalper` (`uid 10001`), `read_only: true` root filesystems, `cap_drop: [ALL]`, `no-new-privileges:true`, network segmentation (`internal: true` DB/Redis/Prometheus network), and Caddy `/metrics` edge blocking. |

---

## 2. Rotating `SCALPER_CREDENTIALS_MASTER_KEY`

`KeyRing` (`scalper.security.crypto`) supports online key rotation without invalidating stored Coinbase credentials:

1. Generate a fresh 32-byte base64 master key:
   ```bash
   NEW_KEY="$(openssl rand -base64 32)"
   ```
2. Move the current key (e.g. version `1`) into `SCALPER_CREDENTIALS_PREVIOUS_KEYS`, increment `SCALPER_CREDENTIALS_MASTER_KEY_VERSION` to `2`, and set `SCALPER_CREDENTIALS_MASTER_KEY` to `${NEW_KEY}` in `env/production.env`:
   ```dotenv
   SCALPER_CREDENTIALS_MASTER_KEY=<new-base64-key>
   SCALPER_CREDENTIALS_MASTER_KEY_VERSION=2
   SCALPER_CREDENTIALS_PREVIOUS_KEYS={"1":"<previous-base64-key>"}
   ```
3. Restart `api`, `engine`, and `worker`:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d api engine worker
   ```
4. New credentials wrap under version `2`, while existing records wrapped under version `1` continue to decrypt seamlessly and can be re-wrapped or re-connected at user convenience. Once zero rows in `encrypted_api_credentials` reference `master_key_version = 1`, remove version `1` from `SCALPER_CREDENTIALS_PREVIOUS_KEYS`.

---

## 3. Rotating `SCALPER_JWT_SECRET`

1. Generate a new 48-byte base64 secret (`openssl rand -base64 48`), update `SCALPER_JWT_SECRET` in `env/production.env`, and restart `api`.
2. All short-lived access tokens (`<= 10 min`) issued under the old secret immediately stop validating; legitimate browsers transparently call `POST /api/auth/refresh` using their SHA-256-hashed `sc_refresh` cookie to mint a new access cookie (or re-authenticate if sessions are revoked).
3. In a suspected credential compromise, also revoke all sessions in PostgreSQL:
   ```sql
   UPDATE user_sessions SET revoked_at = NOW(), revoked_reason = 'security_rotation'
   WHERE revoked_at IS NULL;
   ```

---

## 4. Revoking Compromised Exchange API Keys

1. In Dashboard → **Settings** (or via `DELETE /api/exchanges/{account_id}`), disconnect the exchange account — this destroys the encrypted ciphertext row in `encrypted_api_credentials`, marks the `ExchangeAccount` `revoked`, and logs `exchange_disconnected` in `audit_logs`.
2. Activate the user or global **Emergency Kill Switch** so running bots halt immediately.
3. Log into **Coinbase Developer Platform (CDP)** and permanently delete the corresponding API key on Coinbase.
