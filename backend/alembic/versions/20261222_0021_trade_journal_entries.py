"""Add automatically synchronized trade journal entries (MFE/MAE, slippage, AI linkage)

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = sa.Numeric(precision=38, scale=18)


def upgrade() -> None:
    op.create_table(
        "trade_journal_entries",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("trade_ref_id", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("strategy_code", sa.String(length=64), nullable=False),
        sa.Column("trading_mode", sa.String(length=16), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=True),
        sa.Column("decision_id", sa.UUID(), nullable=True),
        sa.Column("review_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("entry_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exit_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", MONEY, nullable=False),
        sa.Column("exit_price", MONEY, nullable=False),
        sa.Column("quantity", MONEY, nullable=False),
        sa.Column("stop_loss", MONEY, nullable=True),
        sa.Column("take_profit", MONEY, nullable=True),
        sa.Column("fees", MONEY, nullable=False),
        sa.Column("gross_pnl", MONEY, nullable=False),
        sa.Column("net_pnl", MONEY, nullable=False),
        sa.Column("return_pct", MONEY, nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("exit_reason", sa.String(length=64), nullable=False),
        sa.Column("mfe_quote", MONEY, nullable=True),
        sa.Column("mae_quote", MONEY, nullable=True),
        sa.Column("slippage_bps", MONEY, nullable=True),
        sa.Column("market_regime", sa.String(length=48), nullable=True),
        sa.Column("entry_reasoning", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("ai_recommendation", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_assessment", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("data_quality", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["ai_agents.id"],
            name=op.f("fk_trade_journal_entries_agent_id_ai_agents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["decision_id"],
            ["ai_trade_decisions.id"],
            name=op.f("fk_trade_journal_entries_decision_id_ai_trade_decisions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["review_id"],
            ["ai_trade_reviews.id"],
            name=op.f("fk_trade_journal_entries_review_id_ai_trade_reviews"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_trade_journal_entries_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trade_journal_entries")),
        sa.UniqueConstraint(
            "user_id",
            "domain",
            "trade_ref_id",
            name=op.f("uq_trade_journal_entries_user_id_domain_trade_ref_id"),
        ),
    )
    op.create_index(
        "ix_trade_journal_entries_user_exit",
        "trade_journal_entries",
        ["user_id", "exit_time"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_trade_journal_entries_user_exit", table_name="trade_journal_entries")
    op.drop_table("trade_journal_entries")
