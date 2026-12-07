"""Enable ema_scalper v1 for paper trading and backtesting

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE strategies SET is_enabled = true WHERE code = 'ema_scalper' AND version = 1")


def downgrade() -> None:
    op.execute(
        "UPDATE strategies SET is_enabled = false WHERE code = 'ema_scalper' AND version = 1"
    )
