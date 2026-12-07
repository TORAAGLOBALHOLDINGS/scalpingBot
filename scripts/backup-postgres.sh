#!/usr/bin/env bash
# Production-grade PostgreSQL / TimescaleDB logical backup with SHA-256 verification
# and retention pruning.
#
# Usage:
#   PGURL="postgresql://scalper:secret@127.0.0.1:5432/scalper" \
#   BACKUP_DIR="/var/backups/scalper" RETENTION_DAYS=14 ./scripts/backup-postgres.sh

set -euo pipefail

PGURL="${PGURL:-${DATABASE_URL:-}}"
if [[ -z "${PGURL}" ]]; then
  echo "ERROR: Set PGURL (postgresql://user:pass@host:port/dbname) before running backup." >&2
  exit 1
fi

BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
PG_DUMP_BIN="${PG_DUMP_BIN:-pg_dump}"
PG_RESTORE_BIN="${PG_RESTORE_BIN:-pg_restore}"

umask 077
mkdir -p "${BACKUP_DIR}"

TS="$(date -u +"%Y%m%dT%H%M%SZ")"
DUMP_FILE="${BACKUP_DIR}/scalper_${TS}.dump"
SHA_FILE="${DUMP_FILE}.sha256"

echo "[backup] Starting custom-format pg_dump -> ${DUMP_FILE}"
"${PG_DUMP_BIN}" \
  --dbname="${PGURL}" \
  --format=custom \
  --compress=6 \
  --no-owner \
  --no-privileges \
  --file="${DUMP_FILE}"

# Verify archive table-of-contents immediately so corrupt backups never pass silently.
TOC_LINES="$("${PG_RESTORE_BIN}" --list "${DUMP_FILE}" | wc -l | tr -d ' ')"
if [[ "${TOC_LINES}" -lt 10 ]]; then
  echo "ERROR: Backup archive TOC appears incomplete (${TOC_LINES} entries)." >&2
  exit 1
fi

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "${DUMP_FILE}" > "${SHA_FILE}"
else
  shasum -a 256 "${DUMP_FILE}" > "${SHA_FILE}"
fi

# Prune backups older than RETENTION_DAYS
find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'scalper_*.dump*' -mtime +"${RETENTION_DAYS}" -delete

echo "[backup] Completed and verified (${TOC_LINES} catalog items). Checksum: $(cat "${SHA_FILE}")"
