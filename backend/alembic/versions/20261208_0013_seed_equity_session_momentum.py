"""Seed built-in equity_session_momentum strategy for Phase 2 U.S. Equities trading

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO strategies (id, code, version, name, description, params_schema, is_enabled)
        VALUES (
            '01937a00-0000-7000-8000-000000000003',
            'equity_session_momentum', 1,
            'U.S. Equity Regular-Session VWAP & Momentum',
            'Long-only U.S. equity regular-session (09:30-16:00 ET) momentum strategy combining '
            'intraday VWAP, EMA9/EMA21 alignment, RSI14, opening/closing auction buffers, and '
            'automatic end-of-day flattening before the 16:00 ET close.',
            '{}'::jsonb,
            true
        )
        ON CONFLICT (code, version) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM strategies WHERE code = 'equity_session_momentum' AND version = 1")
