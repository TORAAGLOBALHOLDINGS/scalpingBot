"""Seed built-in gold_intraday strategy for Spot Gold (XAU/USD) day trading and scalping.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO strategies (id, code, version, name, description, params_schema, is_enabled)
        VALUES (
            '01937a00-0000-7000-8000-000000000005',
            'gold_intraday', 1,
            'Spot Gold (XAU/USD) Multi-Mode Intraday & Session Strategy',
            'Multi-timeframe Spot Gold (XAU/USD) intraday and scalping strategy supporting EMA '
            'trend following, breakout & retest, momentum scalping, liquidity-sweep reversal, '
            'support/resistance reversal, VWAP mean reversion, and London/New York session '
            'breakouts with round-trip cost viability checks.',
            '{}'::jsonb,
            true
        )
        ON CONFLICT (code, version) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM strategies WHERE code = 'gold_intraday' AND version = 1")
