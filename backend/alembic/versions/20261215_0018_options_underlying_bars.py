"""Persistent underlying intraday OHLCV + volume bars for Options backtesting & ML

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-15

options_underlying_bars becomes a TimescaleDB hypertable (7 day chunks, compression after
7 days, 90 day retention) when the extension is available. Strictly isolated from scalping tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timescale_available() -> bool:
    bind = op.get_bind()
    return bool(
        bind.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'")).scalar()
    )


def upgrade() -> None:
    op.create_table(
        "options_underlying_bars",
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("high", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("low", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("close", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("volume", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("vwap", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0 AND volume >= 0",
            name=op.f("ck_options_underlying_bars_ohlcv_valid"),
        ),
        sa.PrimaryKeyConstraint(
            "symbol", "timeframe", "ts", name=op.f("pk_options_underlying_bars")
        ),
    )
    if _timescale_available():
        op.execute(
            "SELECT create_hypertable('options_underlying_bars', 'ts', "
            "chunk_time_interval => INTERVAL '7 days', if_not_exists => true)"
        )
        op.execute(
            "ALTER TABLE options_underlying_bars SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'symbol, timeframe')"
        )
        op.execute(
            "SELECT add_compression_policy('options_underlying_bars', INTERVAL '7 days', "
            "if_not_exists => true)"
        )
        op.execute(
            "SELECT add_retention_policy('options_underlying_bars', INTERVAL '90 days', "
            "if_not_exists => true)"
        )


def downgrade() -> None:
    op.drop_table("options_underlying_bars")
