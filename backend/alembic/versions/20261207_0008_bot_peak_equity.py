"""Persist live drawdown high-water-mark peak_equity_quote on bots

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "bots",
        sa.Column("peak_equity_quote", sa.Numeric(precision=38, scale=18), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_bots_peak_equity_nonneg"),
        "bots",
        "peak_equity_quote IS NULL OR peak_equity_quote >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_bots_peak_equity_nonneg"), "bots", type_="check")
    op.drop_column("bots", "peak_equity_quote")
