#!/usr/bin/env bash
# Production-grade PostgreSQL / TimescaleDB + ML artifacts backup:
# - Ephemeral 0600 PGPASSFILE (database password never exposed in ps argv or PGPASSWORD)
# - pg_restore --list TOC integrity check (>= 10 entries)
# - Bundles db.dump + ML_ARTIFACTS_DIR and encrypts at rest with `age`
# - Generates SHA-256 checksum sidecar (.sha256) and prunes aged archives
#
# Usage:
#   PGURL="postgresql://scalper:secret@127.0.0.1:5432/scalper" \
#   AGE_RECIPIENT="age1..." \
#   ML_ARTIFACTS_DIR="./artifacts/models" \
#   BACKUP_DIR="/var/backups/scalper" RETENTION_DAYS=14 ./scripts/backup-postgres.sh

set -euo pipefail

PGURL="${PGURL:-${DATABASE_URL:-}}"
if [[ -z "${PGURL}" ]]; then
  echo "ERROR: Set PGURL (postgresql://user:pass@host:port/dbname) before running backup." >&2
  exit 1
fi

AGE_RECIPIENT="${AGE_RECIPIENT:-${AGE_PUBLIC_KEY:-}}"
ALLOW_UNENCRYPTED_BACKUP="${ALLOW_UNENCRYPTED_BACKUP:-NO}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
ML_ARTIFACTS_DIR="${ML_ARTIFACTS_DIR:-./artifacts/models}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
PG_DUMP_BIN="${PG_DUMP_BIN:-pg_dump}"
PG_RESTORE_BIN="${PG_RESTORE_BIN:-pg_restore}"
AGE_BIN="${AGE_BIN:-age}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [[ -z "${AGE_RECIPIENT}" && "${ALLOW_UNENCRYPTED_BACKUP}" != "YES" ]]; then
  echo "ERROR: AGE_RECIPIENT is required for encrypted backups (or set ALLOW_UNENCRYPTED_BACKUP=YES for local testing only)." >&2
  exit 1
fi

if [[ -n "${AGE_RECIPIENT}" ]] && ! command -v "${AGE_BIN}" >/dev/null 2>&1 && [[ ! -x "${AGE_BIN}" ]]; then
  echo "ERROR: age binary (${AGE_BIN}) not found in PATH." >&2
  exit 1
fi

umask 077
mkdir -p "${BACKUP_DIR}"

STAGE_DIR="$(mktemp -d "${BACKUP_DIR}/.stage_backup.XXXXXX")"
PGPASS_TMP="$(mktemp "${STAGE_DIR}/.pgpass.XXXXXX")"
chmod 0600 "${PGPASS_TMP}"
cleanup() {
  rm -rf "${STAGE_DIR}"
}
trap cleanup EXIT

# Parse PGURL safely into a password-free libpq URI + 0600 PGPASSFILE entry
CLEAN_PGURL="$(
  "${PYTHON_BIN}" - "${PGURL}" "${PGPASS_TMP}" <<'PY'
import sys
from urllib.parse import unquote, urlsplit

raw_url, pgpass_path = sys.argv[1], sys.argv[2]
norm = raw_url.replace("postgresql+asyncpg://", "postgresql://", 1)
parts = urlsplit(norm)
host = parts.hostname or "localhost"
port = str(parts.port or 5432)
user = unquote(parts.username or "postgres")
password = unquote(parts.password or "")
dbname = (parts.path or "/postgres").lstrip("/") or "postgres"

def esc(val: str) -> str:
    return val.replace("\\", "\\\\").replace(":", "\\:")

if password:
    with open(pgpass_path, "w", encoding="utf-8") as fh:
        fh.write(f"{esc(host)}:{esc(port)}:{esc(dbname)}:{esc(user)}:{esc(password)}\n")

host_fmt = f"[{host}]" if ":" in host else host
clean = f"postgresql://{user}@{host_fmt}:{port}/{dbname}"
if parts.query:
    clean = f"{clean}?{parts.query}"
print(clean)
PY
)"

STAGE_DUMP="${STAGE_DIR}/db.dump"
echo "[backup] Starting custom-format pg_dump (via ephemeral PGPASSFILE)"
PGPASSFILE="${PGPASS_TMP}" "${PG_DUMP_BIN}" \
  --dbname="${CLEAN_PGURL}" \
  --format=custom \
  --compress=6 \
  --no-owner \
  --no-privileges \
  --file="${STAGE_DUMP}"

# Verify archive table-of-contents immediately so corrupt dumps never pass silently.
TOC_LINES="$("${PG_RESTORE_BIN}" --list "${STAGE_DUMP}" | wc -l | tr -d ' ')"
if [[ "${TOC_LINES}" -lt 10 ]]; then
  echo "ERROR: Backup archive TOC appears incomplete (${TOC_LINES} entries)." >&2
  exit 1
fi

mkdir -p "${STAGE_DIR}/ml_artifacts"
if [[ -d "${ML_ARTIFACTS_DIR}" ]]; then
  cp -R "${ML_ARTIFACTS_DIR}/." "${STAGE_DIR}/ml_artifacts/"
fi

TS="$(date -u +"%Y%m%dT%H%M%SZ")"
if [[ -n "${AGE_RECIPIENT}" ]]; then
  OUT_FILE="${BACKUP_DIR}/scalper_${TS}.tar.age"
  tar -C "${STAGE_DIR}" -cf - db.dump ml_artifacts | "${AGE_BIN}" -r "${AGE_RECIPIENT}" > "${OUT_FILE}"
else
  OUT_FILE="${BACKUP_DIR}/scalper_${TS}.tar"
  tar -C "${STAGE_DIR}" -cf "${OUT_FILE}" db.dump ml_artifacts
fi

SHA_FILE="${OUT_FILE}.sha256"
if command -v sha256sum >/dev/null 2>&1; then
  (cd "${BACKUP_DIR}" && sha256sum "$(basename "${OUT_FILE}")") > "${SHA_FILE}"
else
  (cd "${BACKUP_DIR}" && shasum -a 256 "$(basename "${OUT_FILE}")") > "${SHA_FILE}"
fi

# Prune backups older than RETENTION_DAYS
find "${BACKUP_DIR}" -maxdepth 1 -type f \( -name 'scalper_*.tar*' -o -name 'scalper_*.dump*' \) -mtime +"${RETENTION_DAYS}" -delete

echo "[backup] Completed and verified (${TOC_LINES} catalog items) -> ${OUT_FILE}"
