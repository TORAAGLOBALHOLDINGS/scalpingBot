"""timescale hypertables, append-only audit log, built-in strategy registry

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07

TimescaleDB is optional: when the extension is available (the docker-compose
image ships it) market-data tables become hypertables with compression and
retention policies. Without it they remain ordinary indexed tables, which is
functionally correct but slower at scale.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table, time column, chunk interval, compress_after, retention (None = keep forever)
HYPERTABLES = [
    ("candles", "open_time", "7 days", "7 days", None, "exchange, symbol, interval"),
    ("market_trades", "ts", "1 day", "2 days", "30 days", "exchange, symbol"),
    ("orderbook_snapshots", "ts", "1 day", "2 days", "90 days", "exchange, symbol"),
]


def _timescale_available() -> bool:
    bind = op.get_bind()
    return bool(
        bind.execute(
            text("SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'")
        ).scalar()
    )


def upgrade() -> None:
    if _timescale_available():
        op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
        for table, col, chunk, compress_after, retention, segment_by in HYPERTABLES:
            op.execute(
                f"SELECT create_hypertable('{table}', '{col}', "
                f"chunk_time_interval => INTERVAL '{chunk}', migrate_data => true, "
                f"if_not_exists => true)"
            )
            op.execute(
                f"ALTER TABLE {table} SET (timescaledb.compress, "
                f"timescaledb.compress_segmentby = '{segment_by}')"
            )
            op.execute(
                f"SELECT add_compression_policy('{table}', INTERVAL '{compress_after}', "
                f"if_not_exists => true)"
            )
            if retention:
                op.execute(
                    f"SELECT add_retention_policy('{table}', INTERVAL '{retention}', "
                    f"if_not_exists => true)"
                )
    else:
        # Equivalent time-range access path without Timescale.
        op.execute("CREATE INDEX IF NOT EXISTS ix_market_trades_ts ON market_trades (ts)")
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_orderbook_snapshots_ts ON orderbook_snapshots (ts)"
        )

    # Audit log is append-only: block UPDATE and DELETE at the database level.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_logs_block_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_logs_no_update_delete
        BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW EXECUTE FUNCTION audit_logs_block_mutation();
        """
    )

    # Built-in strategy registry (no user-supplied code is ever executed).
    op.execute(
        """
        INSERT INTO strategies (id, code, version, name, description, params_schema, is_enabled)
        VALUES (
            '01937a00-0000-7000-8000-000000000001',
            'ema_scalper', 1,
            'EMA/RSI/VWAP Scalper (long-only spot)',
            'EMA9/EMA21 trend with RSI14, ATR14, VWAP, momentum, volume, spread and '
            'order-book imbalance filters. Optional ML probability filter. '
            'Implementation lands in Phase 5; disabled until then.',
            '{}'::jsonb,
            false
        )
        ON CONFLICT (code, version) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM strategies WHERE code = 'ema_scalper' AND version = 1")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_update_delete ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS audit_logs_block_mutation()")
    op.execute("DROP INDEX IF EXISTS ix_market_trades_ts")
    op.execute("DROP INDEX IF EXISTS ix_orderbook_snapshots_ts")
    # Hypertable conversion is not reversed; downgrading 0001 drops the tables anyway.
