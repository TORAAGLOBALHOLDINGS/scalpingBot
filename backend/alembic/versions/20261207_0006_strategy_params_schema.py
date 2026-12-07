"""ema_scalper v1 parameter schema + description (still disabled until Phase 6)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Static snapshot of EmaScalperParams.model_json_schema() at the time of this migration.
PARAMS_SCHEMA = '{"additionalProperties": false, "description": "User-configurable parameters (validated; no arbitrary code).", "properties": {"atr_period": {"default": 14, "maximum": 100, "minimum": 2, "title": "Atr Period", "type": "integer"}, "ema_fast": {"default": 9, "maximum": 50, "minimum": 2, "title": "Ema Fast", "type": "integer"}, "ema_slow": {"default": 21, "maximum": 200, "minimum": 3, "title": "Ema Slow", "type": "integer"}, "entry_liquidity": {"default": "taker", "enum": ["taker", "maker"], "title": "Entry Liquidity", "type": "string"}, "max_atr_pct": {"default": 0.01, "exclusiveMinimum": 0, "maximum": 0.2, "title": "Max Atr Pct", "type": "number"}, "max_book_age_seconds": {"default": 5.0, "exclusiveMinimum": 0, "maximum": 60, "title": "Max Book Age Seconds", "type": "number"}, "min_atr_pct": {"default": 0.0004, "maximum": 0.05, "minimum": 0, "title": "Min Atr Pct", "type": "number"}, "min_book_imbalance": {"default": -0.2, "maximum": 1, "minimum": -1, "title": "Min Book Imbalance", "type": "number"}, "min_edge_multiple": {"default": 1.5, "maximum": 10, "minimum": 1.0, "title": "Min Edge Multiple", "type": "number"}, "min_momentum": {"default": 0.0, "maximum": 0.05, "minimum": -0.05, "title": "Min Momentum", "type": "number"}, "min_volume_ratio": {"default": 1.0, "maximum": 20, "minimum": 0, "title": "Min Volume Ratio", "type": "number"}, "momentum_lookback": {"default": 5, "maximum": 120, "minimum": 1, "title": "Momentum Lookback", "type": "integer"}, "rsi_entry_max": {"default": 70, "maximum": 100, "minimum": 0, "title": "Rsi Entry Max", "type": "number"}, "rsi_entry_min": {"default": 50, "maximum": 100, "minimum": 0, "title": "Rsi Entry Min", "type": "number"}, "rsi_exit_above": {"default": 78, "maximum": 100, "minimum": 50, "title": "Rsi Exit Above", "type": "number"}, "rsi_period": {"default": 14, "maximum": 50, "minimum": 2, "title": "Rsi Period", "type": "integer"}, "sl_atr_mult": {"default": 1.5, "exclusiveMinimum": 0, "maximum": 20, "title": "Sl Atr Mult", "type": "number"}, "stop_mode": {"default": "pct", "enum": ["pct", "atr"], "title": "Stop Mode", "type": "string"}, "tp_atr_mult": {"default": 2.0, "exclusiveMinimum": 0, "maximum": 20, "title": "Tp Atr Mult", "type": "number"}, "volume_lookback": {"default": 20, "maximum": 500, "minimum": 2, "title": "Volume Lookback", "type": "integer"}, "vwap_window": {"default": 60, "maximum": 1440, "minimum": 5, "title": "Vwap Window", "type": "integer"}}, "title": "EmaScalperParams", "type": "object"}'

DESCRIPTION = (
    "Long-only spot scalper: EMA fast/slow trend, close above EMA and rolling VWAP, positive "
    "momentum, RSI band, volume ratio, spread and order-book imbalance filters, ATR regime band, "
    "and a fee-aware edge check (take-profit must exceed round-trip costs by a margin)."
)


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE strategies SET params_schema = CAST(:schema AS jsonb), description = :d "
            "WHERE code = 'ema_scalper' AND version = 1"
        ).bindparams(schema=PARAMS_SCHEMA, d=DESCRIPTION)
    )


def downgrade() -> None:
    op.execute(
        "UPDATE strategies SET params_schema = '{}'::jsonb WHERE code = 'ema_scalper' AND version = 1"
    )
