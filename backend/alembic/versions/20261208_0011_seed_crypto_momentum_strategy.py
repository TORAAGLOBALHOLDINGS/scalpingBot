"""Seed built-in crypto_momentum strategy for multi-instrument crypto spot trading

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO strategies (id, code, version, name, description, params_schema, is_enabled)
        VALUES (
            '01937a00-0000-7000-8000-000000000002',
            'crypto_momentum', 1,
            'Crypto Spot Momentum & Volume Breakout',
            'Long-only crypto spot momentum strategy targeting high-participation breakouts '
            'above fast EMA and rolling VWAP across BTC, ETH, and SOL spot markets.',
            '{}'::jsonb,
            true
        )
        ON CONFLICT (code, version) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM strategies WHERE code = 'crypto_momentum' AND version = 1")
