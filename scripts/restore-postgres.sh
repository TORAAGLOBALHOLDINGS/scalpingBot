#!/usr/bin/env bash
# Verified PostgreSQL / TimescaleDB restore script.
# Refuses to overwrite a database unless CONFIRM_RESTORE=YES is explicitly passed.
#
# Usage:
#   CONFIRM_RESTORE=YES \
#   TARGET_PGURL="postgresql://scalper:secret@127.0.0.1:5432/scalper_restore" \
#   ./scripts/restore-postgres.sh /var/backups/scalper/scalper_20261207T120000Z.dump

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: CONFIRM_RESTORE=YES TARGET_PGURL=<postgresql://...> $0 <path-to.dump>" >&2
  exit 1
fi

DUMP_FILE="$1"
SHA_FILE="${DUMP_FILE}.sha256"
TARGET_PGURL="${TARGET_PGURL:-}"
PG_RESTORE_BIN="${PG_RESTORE_BIN:-pg_restore}"

if [[ ! -f "${DUMP_FILE}" ]]; then
  echo "ERROR: Dump file not found: ${DUMP_FILE}" >&2
  exit 1
fi

if [[ "${CONFIRM_RESTORE:-}" != "YES" ]]; then
  echo "ERROR: Restore is destructive. Re-run with CONFIRM_RESTORE=YES." >&2
  exit 1
fi

if [[ -z "${TARGET_PGURL}" ]]; then
  echo "ERROR: Set TARGET_PGURL (postgresql://user:pass@host:port/dbname)." >&2
  exit 1
fi

if [[ -f "${SHA_FILE}" ]]; then
  echo "[restore] Verifying SHA-256 checksum (${SHA_FILE})..."
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum --check "${SHA_FILE}"
  else
    shasum -a 256 --check "${SHA_FILE}"
  fi
fi

echo "[restore] Restoring ${DUMP_FILE} into target database..."
"${PG_RESTORE_BIN}" \
  --dbname="${TARGET_PGURL}" \
  --clean \
  --if-exists \
  --no-owner \
  --no-privileges \
  --single-transaction \
  "${DUMP_FILE}"

echo "[restore] Database restore completed successfully."
