#!/usr/bin/env bash
# Start a throwaway local PostgreSQL (no Docker needed) for integration tests.
# Usage: scripts/dev-postgres.sh start|stop
# Then:  TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:55432/scalper_test uv run pytest
set -euo pipefail
PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@15/bin}"
DATA_DIR="${DATA_DIR:-/tmp/scalper-pg}"
PORT="${PORT:-55432}"

case "${1:-start}" in
  start)
    if [ ! -d "$DATA_DIR" ]; then
      "$PG_BIN/initdb" -D "$DATA_DIR" -U postgres --auth=trust -E UTF8 >/dev/null
    fi
    "$PG_BIN/pg_ctl" -D "$DATA_DIR" -o "-p $PORT -k /tmp -c listen_addresses=localhost" -l "$DATA_DIR/server.log" -w start
    "$PG_BIN/psql" -h /tmp -p "$PORT" -U postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='scalper'" | grep -q 1 \
      || "$PG_BIN/psql" -h /tmp -p "$PORT" -U postgres -qc "CREATE ROLE scalper LOGIN PASSWORD 'scalper'"
    for db in scalper scalper_test; do
      "$PG_BIN/psql" -h /tmp -p "$PORT" -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1 \
        || "$PG_BIN/psql" -h /tmp -p "$PORT" -U postgres -qc "CREATE DATABASE $db OWNER scalper"
    done
    echo "PostgreSQL running on localhost:$PORT (TimescaleDB not available; plain tables are used)"
    ;;
  stop)
    "$PG_BIN/pg_ctl" -D "$DATA_DIR" -m fast stop
    ;;
  *)
    echo "usage: $0 start|stop" >&2; exit 2 ;;
esac
