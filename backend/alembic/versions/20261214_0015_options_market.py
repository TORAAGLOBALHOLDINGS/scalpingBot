"""Options market reference data and quote time-series

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-14

options_market_quotes becomes a TimescaleDB hypertable (1 day chunks, compression after
2 days, 30 day retention) when the extension is available.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timescale_available() -> bool:
    bind = op.get_bind()
    return bool(
        bind.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'")).scalar()
    )


def upgrade() -> None:
    op.create_table(
        "options_contracts",
        sa.Column("occ_symbol", sa.String(length=32), nullable=False),
        sa.Column("underlying_symbol", sa.String(length=16), nullable=False),
        sa.Column("root_symbol", sa.String(length=16), nullable=False),
        sa.Column("expiration_date", sa.Date(), nullable=False),
        sa.Column(
            "option_right",
            sa.Enum(
                "call",
                "put",
                name="option_right",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("strike", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("multiplier", sa.Integer(), nullable=False),
        sa.Column("exercise_style", sa.String(length=16), nullable=True),
        sa.Column("streamer_symbol", sa.String(length=48), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("source_broker", sa.String(length=32), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("multiplier > 0", name=op.f("ck_options_contracts_multiplier_pos")),
        sa.CheckConstraint("strike > 0", name=op.f("ck_options_contracts_strike_pos")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_contracts")),
        sa.UniqueConstraint("occ_symbol", name=op.f("uq_options_contracts_occ_symbol")),
    )
    op.create_index(
        "ix_options_contracts_underlying_exp",
        "options_contracts",
        ["underlying_symbol", "expiration_date"],
        unique=False,
    )
    op.create_table(
        "options_instruments",
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=True),
        sa.Column("instrument_type", sa.String(length=16), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_instruments")),
        sa.UniqueConstraint("symbol", name=op.f("uq_options_instruments_symbol")),
    )
    op.create_table(
        "options_market_quotes",
        sa.Column("occ_symbol", sa.String(length=32), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bid", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("ask", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("bid_size", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("ask_size", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("last", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("volume", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("open_interest", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("implied_volatility", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("delta", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("gamma", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("theta", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("vega", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("underlying_price", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.CheckConstraint(
            "bid >= 0 AND ask >= 0", name=op.f("ck_options_market_quotes_prices_nonneg")
        ),
        sa.PrimaryKeyConstraint("occ_symbol", "ts", name=op.f("pk_options_market_quotes")),
    )
    if _timescale_available():
        op.execute(
            "SELECT create_hypertable('options_market_quotes', 'ts', "
            "chunk_time_interval => INTERVAL '1 day', if_not_exists => true)"
        )
        op.execute(
            "ALTER TABLE options_market_quotes SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'occ_symbol')"
        )
        op.execute(
            "SELECT add_compression_policy('options_market_quotes', INTERVAL '2 days', "
            "if_not_exists => true)"
        )
        op.execute(
            "SELECT add_retention_policy('options_market_quotes', INTERVAL '30 days', "
            "if_not_exists => true)"
        )


def downgrade() -> None:
    op.drop_table("options_market_quotes")
    op.drop_table("options_instruments")
    op.drop_index("ix_options_contracts_underlying_exp", table_name="options_contracts")
    op.drop_table("options_contracts")
