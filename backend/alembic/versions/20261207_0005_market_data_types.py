"""market data: string trade ids (Coinbase), nullable REST-unknown candle fields

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COMPRESSED_TABLES = (
    ("market_trades", "2 days", "exchange, symbol"),
    ("candles", "7 days", "exchange, symbol, interval"),
)


def _timescale_installed() -> bool:
    bind = op.get_bind()
    return bool(
        bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'")).scalar()
    )


def _suspend_timescale_compression() -> bool:
    if not _timescale_installed():
        return False
    for table, _compress_after, _segment_by in _COMPRESSED_TABLES:
        op.execute(f"SELECT remove_compression_policy('{table}', if_exists => true)")
        op.execute(
            f"SELECT decompress_chunk(c, if_compressed => true) FROM show_chunks('{table}') c"
        )
        op.execute(f"ALTER TABLE {table} SET (timescaledb.compress = false)")
    return True


def _restore_timescale_compression() -> None:
    for table, compress_after, segment_by in _COMPRESSED_TABLES:
        op.execute(
            f"ALTER TABLE {table} SET (timescaledb.compress, "
            f"timescaledb.compress_segmentby = '{segment_by}')"
        )
        op.execute(
            f"SELECT add_compression_policy('{table}', INTERVAL '{compress_after}', "
            f"if_not_exists => true)"
        )


def upgrade() -> None:
    ts_active = _suspend_timescale_compression()
    op.alter_column(
        "market_trades",
        "trade_id",
        type_=sa.String(length=64),
        existing_nullable=False,
        postgresql_using="trade_id::text",
    )
    for col, typ in (
        ("quote_volume", sa.Numeric(38, 18)),
        ("trade_count", sa.Integer()),
        ("taker_buy_volume", sa.Numeric(38, 18)),
    ):
        op.alter_column("candles", col, existing_type=typ, nullable=True)
    if ts_active:
        _restore_timescale_compression()


def downgrade() -> None:
    ts_active = _suspend_timescale_compression()
    op.execute(
        "DELETE FROM candles WHERE quote_volume IS NULL OR trade_count IS NULL "
        "OR taker_buy_volume IS NULL"
    )
    for col, typ in (
        ("quote_volume", sa.Numeric(38, 18)),
        ("trade_count", sa.Integer()),
        ("taker_buy_volume", sa.Numeric(38, 18)),
    ):
        op.alter_column("candles", col, existing_type=typ, nullable=False)
    op.execute("DELETE FROM market_trades WHERE trade_id !~ '^[0-9]+$'")
    op.alter_column(
        "market_trades",
        "trade_id",
        type_=sa.BigInteger(),
        existing_nullable=False,
        postgresql_using="trade_id::bigint",
    )
    if ts_active:
        _restore_timescale_compression()
