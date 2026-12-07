# Backup and Disaster Recovery Procedures

## 1. Stateful Assets

| Asset | Location | Backup Method | Suggested Cadence |
|---|---|---|---|
| **PostgreSQL / TimescaleDB** (users, encrypted credentials, ledger, audit logs, candles) | `pgdata` volume | `scripts/backup-postgres.sh` (`pg_dump -Fc` + SHA-256 + TOC check) + host/cloud disk snapshots or WAL archiving (`pgBackRest`) | Hourly `pg_dump` (14-day retention) + daily off-host encrypted copy (S3/R2/B2) |
| **Environment & Master Key** (`env/production.env`, `.env`) | Operator secret manager / vault | Stored out-of-band in password manager / cloud KMS — **never** stored inside the DB dump | Back up on every key rotation |
| **ML JSON Model Bundles** | `ml_artifacts` volume (`/app/artifacts/models`) | `tar -czf` synced alongside DB backup (verified against `model_versions.artifact_sha256` on load) | After every promoted model version |
| **Redis** (`redisdata`) | Ephemeral cache, rate-limit counters, AOF stream buffer | `appendonly yes` (`everysec`); authoritative trading state always lives in PostgreSQL + Coinbase | Rebuilt automatically on restart |

> **Critical:** A PostgreSQL backup without `SCALPER_CREDENTIALS_MASTER_KEY` cannot decrypt `encrypted_api_credentials` (by design). Store the master key in an independent secret vault.

---

## 2. Automated PostgreSQL Backup

Run directly on the host or via `docker compose exec`:

```bash
# Host / container network invocation:
PGURL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:5432/${POSTGRES_DB}" \
BACKUP_DIR="/var/backups/scalper" \
RETENTION_DAYS=14 \
  ./scripts/backup-postgres.sh
```

What `scripts/backup-postgres.sh` enforces:
1. `umask 077` so dump archives are readable only by the backup user.
2. `pg_dump --format=custom --compress=6 --no-owner --no-privileges`.
3. Immediate `pg_restore --list` catalog verification to detect truncated archives.
4. `.sha256` checksum manifest generation and automatic pruning of archives older than `RETENTION_DAYS`.

Example `cron` / systemd timer entry (every hour at `:07`):
```cron
7 * * * * cd /opt/scalper && set -a && . ./.env && set +a && docker compose exec -T postgres pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB" > /var/backups/scalper/scalper_$(date -u +\%Y\%m\%dT\%H\%M\%SZ).dump
```

---

## 3. Disaster Recovery & Verified Restore Procedure

1. **Stop `engine`, `worker`, and `api` first** so no orders or background writes occur during restoration:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml stop engine worker api
   ```

2. **Verify checksum and restore into PostgreSQL:**
   ```bash
   CONFIRM_RESTORE=YES \
   TARGET_PGURL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:5432/${POSTGRES_DB}" \
     ./scripts/restore-postgres.sh /var/backups/scalper/scalper_YYYYMMDDTHHMMSSZ.dump
   ```

3. **Run Alembic to ensure schema parity with deployed code:**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm migrate
   ```

4. **Activate global kill switch before bringing `engine` back online after a disaster restore** (so live bots reconcile against Coinbase without placing new entries until an operator inspects positions):
   ```sql
   INSERT INTO kill_switches (id, scope, reason, activated_at)
   VALUES (gen_random_uuid(), 'global', 'post-restore reconciliation hold', NOW());
   ```

5. **Start `api`, `worker`, and `engine`, verify `/health/ready` and reconciliation logs, then clear the global kill switch when satisfied:**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d api worker engine
   ```
