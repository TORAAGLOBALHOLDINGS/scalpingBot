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


def upgrade() -> None:
    op.alter_column(
        "market_trades", "trade_id", type_=sa.String(length=64), existing_nullable=False,
        postgresql_using="trade_id::text",
    )  # fmt: skip
    for col, typ in (
        ("quote_volume", sa.Numeric(38, 18)),
        ("trade_count", sa.Integer()),
        ("taker_buy_volume", sa.Numeric(38, 18)),
    ):
        op.alter_column("candles", col, existing_type=typ, nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM candles WHERE quote_volume IS NULL OR trade_count IS NULL "
               "OR taker_buy_volume IS NULL")
    for col, typ in (
        ("quote_volume", sa.Numeric(38, 18)),
        ("trade_count", sa.Integer()),
        ("taker_buy_volume", sa.Numeric(38, 18)),
    ):
        op.alter_column("candles", col, existing_type=typ, nullable=False)
    op.execute("DELETE FROM market_trades WHERE trade_id !~ '^[0-9]+$'")
    op.alter_column(
        "market_trades", "trade_id", type_=sa.BigInteger(), existing_nullable=False,
        postgresql_using="trade_id::bigint",
    )  # fmt: skip
