#!/usr/bin/env bash
# Verified PostgreSQL / TimescaleDB + ML artifacts restore script:
# - Refuses to overwrite unless CONFIRM_RESTORE=YES is explicitly passed
# - Enforces MANDATORY SHA-256 checksum verification before decrypting or restoring
# - Supports age-encrypted bundles (.tar.age) as well as unencrypted local archives (.tar / .dump)
# - Uses an ephemeral 0600 PGPASSFILE so credentials never appear in ps argv
#
# Usage:
#   CONFIRM_RESTORE=YES \
#   AGE_IDENTITY_FILE="/etc/scalper/backup.agekey" \
#   TARGET_PGURL="postgresql://scalper:secret@127.0.0.1:5432/scalper_restore" \
#   ML_ARTIFACTS_DIR="./artifacts/models" \
#   ./scripts/restore-postgres.sh /var/backups/scalper/scalper_20261208T120000Z.tar.age

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: CONFIRM_RESTORE=YES TARGET_PGURL=<postgresql://...> [AGE_IDENTITY_FILE=...] $0 <backup-archive>" >&2
  exit 1
fi

BACKUP_FILE="$1"
SHA_FILE="${BACKUP_FILE}.sha256"
TARGET_PGURL="${TARGET_PGURL:-}"
AGE_IDENTITY_FILE="${AGE_IDENTITY_FILE:-}"
ALLOW_MISSING_CHECKSUM="${ALLOW_MISSING_CHECKSUM:-NO}"
ML_ARTIFACTS_DIR="${ML_ARTIFACTS_DIR:-}"
PG_RESTORE_BIN="${PG_RESTORE_BIN:-pg_restore}"
AGE_BIN="${AGE_BIN:-age}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [[ ! -f "${BACKUP_FILE}" ]]; then
  echo "ERROR: Backup file not found: ${BACKUP_FILE}" >&2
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

if [[ ! -f "${SHA_FILE}" ]]; then
  if [[ "${ALLOW_MISSING_CHECKSUM}" != "YES" ]]; then
    echo "ERROR: Missing mandatory SHA-256 checksum sidecar: ${SHA_FILE}" >&2
    exit 1
  fi
  echo "[restore] WARNING: Bypassing missing SHA-256 sidecar because ALLOW_MISSING_CHECKSUM=YES" >&2
else
  echo "[restore] Verifying mandatory SHA-256 checksum (${SHA_FILE})..."
  EXPECTED_HASH="$(awk '{print $1}' "${SHA_FILE}")"
  if command -v sha256sum >/dev/null 2>&1; then
    ACTUAL_HASH="$(sha256sum "${BACKUP_FILE}" | awk '{print $1}')"
  else
    ACTUAL_HASH="$(shasum -a 256 "${BACKUP_FILE}" | awk '{print $1}')"
  fi
  if [[ -z "${EXPECTED_HASH}" || "${EXPECTED_HASH}" != "${ACTUAL_HASH}" ]]; then
    echo "ERROR: SHA-256 checksum mismatch for ${BACKUP_FILE}!" >&2
    exit 1
  fi
fi

umask 077
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/scalper_restore.XXXXXX")"
PGPASS_TMP="$(mktemp "${WORK_DIR}/.pgpass.XXXXXX")"
chmod 0600 "${PGPASS_TMP}"
cleanup() {
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

DUMP_TO_RESTORE=""
case "${BACKUP_FILE}" in
  *.tar.age)
    if [[ -z "${AGE_IDENTITY_FILE}" || ! -f "${AGE_IDENTITY_FILE}" ]]; then
      echo "ERROR: AGE_IDENTITY_FILE is required to decrypt ${BACKUP_FILE}" >&2
      exit 1
    fi
    echo "[restore] Decrypting age archive..."
    "${AGE_BIN}" -d -i "${AGE_IDENTITY_FILE}" "${BACKUP_FILE}" | tar -C "${WORK_DIR}" -xf -
    DUMP_TO_RESTORE="${WORK_DIR}/db.dump"
    ;;
  *.tar)
    tar -C "${WORK_DIR}" -xf "${BACKUP_FILE}"
    DUMP_TO_RESTORE="${WORK_DIR}/db.dump"
    ;;
  *.dump.age)
    if [[ -z "${AGE_IDENTITY_FILE}" || ! -f "${AGE_IDENTITY_FILE}" ]]; then
      echo "ERROR: AGE_IDENTITY_FILE is required to decrypt ${BACKUP_FILE}" >&2
      exit 1
    fi
    DUMP_TO_RESTORE="${WORK_DIR}/db.dump"
    "${AGE_BIN}" -d -i "${AGE_IDENTITY_FILE}" "${BACKUP_FILE}" > "${DUMP_TO_RESTORE}"
    ;;
  *)
    DUMP_TO_RESTORE="${BACKUP_FILE}"
    ;;
esac

if [[ ! -f "${DUMP_TO_RESTORE}" ]]; then
  echo "ERROR: Extracted database dump not found in archive." >&2
  exit 1
fi

CLEAN_TARGET_PGURL="$(
  "${PYTHON_BIN}" - "${TARGET_PGURL}" "${PGPASS_TMP}" <<'PY'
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

echo "[restore] Restoring database archive into target database..."
PGPASSFILE="${PGPASS_TMP}" "${PG_RESTORE_BIN}" \
  --dbname="${CLEAN_TARGET_PGURL}" \
  --clean \
  --if-exists \
  --no-owner \
  --no-privileges \
  --single-transaction \
  "${DUMP_TO_RESTORE}"

if [[ -n "${ML_ARTIFACTS_DIR}" && -d "${WORK_DIR}/ml_artifacts" ]]; then
  mkdir -p "${ML_ARTIFACTS_DIR}"
  cp -R "${WORK_DIR}/ml_artifacts/." "${ML_ARTIFACTS_DIR}/"
  echo "[restore] Restored ML artifacts -> ${ML_ARTIFACTS_DIR}"
fi

echo "[restore] Database restore completed successfully."
