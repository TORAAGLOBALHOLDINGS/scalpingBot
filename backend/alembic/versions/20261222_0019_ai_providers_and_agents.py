"""Add AI Provider Vault, Spend Governance, Versioned AI Agents, Trade Decisions & Reviews

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_provider_credentials",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("api_key_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("data_key_wrapped", sa.LargeBinary(), nullable=False),
        sa.Column("master_key_version", sa.Integer(), nullable=False),
        sa.Column("key_hint", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("selected_model", sa.String(length=120), nullable=True),
        sa.Column("available_models", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=512), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_provider_credentials_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_provider_credentials")),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            name=op.f("uq_ai_provider_credentials_user_id_provider"),
        ),
    )
    op.create_index(
        "ix_ai_provider_credentials_user_provider",
        "ai_provider_credentials",
        ["user_id", "provider"],
        unique=False,
    )

    op.create_table(
        "ai_provider_settings",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("default_provider", sa.String(length=32), nullable=False),
        sa.Column("default_model", sa.String(length=120), nullable=True),
        sa.Column("fallback_enabled", sa.Boolean(), nullable=False),
        sa.Column("fallback_provider", sa.String(length=32), nullable=True),
        sa.Column("fallback_model", sa.String(length=120), nullable=True),
        sa.Column("temperature", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False),
        sa.Column("request_timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("max_requests_per_minute", sa.Integer(), nullable=False),
        sa.Column("daily_budget_usd", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("monthly_budget_usd", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("default_analysis_frequency_seconds", sa.Integer(), nullable=False),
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
        sa.CheckConstraint(
            "max_output_tokens > 0 AND request_timeout_seconds > 0 AND max_requests_per_minute > 0",
            name=op.f("ck_ai_provider_settings_positive_limits"),
        ),
        sa.CheckConstraint(
            "daily_budget_usd >= 0 AND monthly_budget_usd >= 0",
            name=op.f("ck_ai_provider_settings_nonneg_budgets"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_provider_settings_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_provider_settings")),
        sa.UniqueConstraint("user_id", name=op.f("uq_ai_provider_settings_user_id")),
    )

    op.create_table(
        "ai_agents",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("agent_type", sa.String(length=48), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("operating_mode", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("supported_instruments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("supported_timeframes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("analysis_frequency_seconds", sa.Integer(), nullable=False),
        sa.Column("strategy_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("max_daily_budget_usd", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("active_version", sa.Integer(), nullable=False),
        sa.Column("performance_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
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
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_agents_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_agents")),
        sa.UniqueConstraint("user_id", "name", name=op.f("uq_ai_agents_user_id_name")),
    )
    op.create_index(
        "ix_ai_agents_user_type",
        "ai_agents",
        ["user_id", "agent_type"],
        unique=False,
    )

    op.create_table(
        "ai_agent_versions",
        sa.Column("agent_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("operating_mode", sa.String(length=32), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("config_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("change_note", sa.String(length=256), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["ai_agents.id"],
            name=op.f("fk_ai_agent_versions_agent_id_ai_agents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_agent_versions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_agent_versions")),
        sa.UniqueConstraint(
            "agent_id", "version", name=op.f("uq_ai_agent_versions_agent_id_version")
        ),
    )
    op.create_index(
        "ix_ai_agent_versions_agent_created",
        "ai_agent_versions",
        ["agent_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "ai_agent_runs",
        sa.Column("agent_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("agent_version", sa.Integer(), nullable=False),
        sa.Column("trigger_type", sa.String(length=48), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("context_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("output_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.String(length=512), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["ai_agents.id"],
            name=op.f("fk_ai_agent_runs_agent_id_ai_agents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_agent_runs_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_agent_runs")),
    )
    op.create_index(
        "ix_ai_agent_runs_agent_created",
        "ai_agent_runs",
        ["agent_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_ai_agent_runs_user_created",
        "ai_agent_runs",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "ai_usage_records",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("used_fallback", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND total_tokens >= 0 "
            "AND estimated_cost_usd >= 0",
            name=op.f("ck_ai_usage_records_nonneg_usage"),
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["ai_agents.id"],
            name=op.f("fk_ai_usage_records_agent_id_ai_agents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_usage_records_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_usage_records")),
    )
    op.create_index(
        "ix_ai_usage_records_user_created",
        "ai_usage_records",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_ai_usage_records_user_provider_created",
        "ai_usage_records",
        ["user_id", "provider", "created_at"],
        unique=False,
    )

    op.create_table(
        "ai_trade_decisions",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=True),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("operating_mode", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("contract_identifier", sa.String(length=64), nullable=True),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("market_regime", sa.String(length=48), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("strategy_name", sa.String(length=64), nullable=False),
        sa.Column("confidence_raw", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("entry_price", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("stop_loss", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("take_profit", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("quantity", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("risk_reward_ratio", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("reasoning", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_flags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decision_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_assessment", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_approved", sa.Boolean(), nullable=False),
        sa.Column("approval_status", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by_user_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_order_id", sa.String(length=64), nullable=True),
        sa.Column("rejection_reason", sa.String(length=512), nullable=True),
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
            name=op.f("fk_ai_trade_decisions_agent_id_ai_agents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["ai_agent_runs.id"],
            name=op.f("fk_ai_trade_decisions_run_id_ai_agent_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_trade_decisions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_trade_decisions")),
    )
    op.create_index(
        "ix_ai_trade_decisions_user_status_created",
        "ai_trade_decisions",
        ["user_id", "approval_status", "created_at"],
        unique=False,
    )

    op.create_table(
        "ai_trade_reviews",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=True),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("trade_ref_id", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("entry_valid", sa.Boolean(), nullable=False),
        sa.Column("strategy_followed", sa.Boolean(), nullable=False),
        sa.Column("regime_accurate", sa.Boolean(), nullable=False),
        sa.Column("stop_appropriate", sa.Boolean(), nullable=False),
        sa.Column("exit_appropriate", sa.Boolean(), nullable=False),
        sa.Column("ai_value_added", sa.Boolean(), nullable=False),
        sa.Column("mfe_quote", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("mae_quote", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("slippage_bps", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("observations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("review_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["ai_agents.id"],
            name=op.f("fk_ai_trade_reviews_agent_id_ai_agents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_trade_reviews_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_trade_reviews")),
        sa.UniqueConstraint(
            "user_id",
            "domain",
            "trade_ref_id",
            name=op.f("uq_ai_trade_reviews_user_id_domain_trade_ref_id"),
        ),
    )
    op.create_index(
        "ix_ai_trade_reviews_user_created",
        "ai_trade_reviews",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_ai_trade_reviews_user_created", table_name="ai_trade_reviews")
    op.drop_table("ai_trade_reviews")
    op.drop_index(
        "ix_ai_trade_decisions_user_status_created", table_name="ai_trade_decisions"
    )
    op.drop_table("ai_trade_decisions")
    op.drop_index(
        "ix_ai_usage_records_user_provider_created", table_name="ai_usage_records"
    )
    op.drop_index("ix_ai_usage_records_user_created", table_name="ai_usage_records")
    op.drop_table("ai_usage_records")
    op.drop_index("ix_ai_agent_runs_user_created", table_name="ai_agent_runs")
    op.drop_index("ix_ai_agent_runs_agent_created", table_name="ai_agent_runs")
    op.drop_table("ai_agent_runs")
    op.drop_index("ix_ai_agent_versions_agent_created", table_name="ai_agent_versions")
    op.drop_table("ai_agent_versions")
    op.drop_index("ix_ai_agents_user_type", table_name="ai_agents")
    op.drop_table("ai_agents")
    op.drop_table("ai_provider_settings")
    op.drop_index(
        "ix_ai_provider_credentials_user_provider",
        table_name="ai_provider_credentials",
    )
    op.drop_table("ai_provider_credentials")
