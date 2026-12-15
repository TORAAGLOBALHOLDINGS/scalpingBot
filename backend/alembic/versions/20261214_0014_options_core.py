"""Options Trading domain core tables (brokerage accounts, credentials, risk, kill switch)

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-14

Additive only: creates options_* tables. No existing (scalping) table is altered.
Brokerage credentials are KeyRing envelope-encrypted; live trading is disabled by default.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "options_brokerage_accounts",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column(
            "environment",
            sa.Enum(
                "sandbox",
                "production",
                name="options_environment",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending_validation",
                "active",
                "invalid",
                "revoked",
                name="options_account_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("broker_account_number", sa.String(length=32), nullable=True),
        sa.Column(
            "account_type",
            sa.Enum(
                "cash",
                "margin",
                name="options_account_type",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=True,
        ),
        sa.Column(
            "trading_mode",
            sa.Enum(
                "paper",
                "live",
                name="options_trading_mode",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("live_enabled", sa.Boolean(), nullable=False),
        sa.Column("live_enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("live_enabled_by", sa.UUID(), nullable=True),
        sa.Column("available_accounts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("permissions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=512), nullable=True),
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
            "NOT live_enabled OR trading_mode = 'live'",
            name=op.f("ck_options_brokerage_accounts_live_enabled_requires_live_mode"),
        ),
        sa.ForeignKeyConstraint(
            ["live_enabled_by"],
            ["users.id"],
            name=op.f("fk_options_brokerage_accounts_live_enabled_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_options_brokerage_accounts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_brokerage_accounts")),
        sa.UniqueConstraint(
            "user_id",
            "broker",
            "environment",
            "label",
            name=op.f("uq_options_brokerage_accounts_user_id_broker_environment_label"),
        ),
    )
    op.create_index(
        op.f("ix_options_brokerage_accounts_user_id"),
        "options_brokerage_accounts",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "options_brokerage_credentials",
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("client_id_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("client_secret_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("refresh_token_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("data_key_wrapped", sa.LargeBinary(), nullable=False),
        sa.Column("master_key_version", sa.Integer(), nullable=False),
        sa.Column("key_hint", sa.String(length=8), nullable=False),
        sa.Column("refresh_token_rotated_at", sa.DateTime(timezone=True), nullable=True),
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
            ["account_id"],
            ["options_brokerage_accounts.id"],
            name=op.f("fk_options_brokerage_credentials_account_id_options_brokerage_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_brokerage_credentials")),
        sa.UniqueConstraint("account_id", name=op.f("uq_options_brokerage_credentials_account_id")),
    )
    op.create_table(
        "options_account_snapshots",
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("broker_account_number", sa.String(length=32), nullable=False),
        sa.Column("cash_balance", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("net_liquidating_value", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("derivative_buying_power", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("equity_buying_power", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("cash_available_to_withdraw", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("settled_cash_estimate", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("raw", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["options_brokerage_accounts.id"],
            name=op.f("fk_options_account_snapshots_account_id_options_brokerage_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_account_snapshots")),
    )
    op.create_index(
        "ix_options_account_snapshots_account_created",
        "options_account_snapshots",
        ["account_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "options_risk_profiles",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "account_type",
            sa.Enum(
                "cash",
                "margin",
                name="options_profile_account_type",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("starting_capital", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_premium_per_trade", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("preferred_premium_min", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("preferred_premium_max", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_contracts", sa.Integer(), nullable=False),
        sa.Column("max_loss_per_trade", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_daily_loss", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_trades_per_day", sa.Integer(), nullable=False),
        sa.Column("max_open_positions", sa.Integer(), nullable=False),
        sa.Column("max_consecutive_losses", sa.Integer(), nullable=False),
        sa.Column("allow_overnight", sa.Boolean(), nullable=False),
        sa.Column("allow_0dte", sa.Boolean(), nullable=False),
        sa.Column("settled_cash_only", sa.Boolean(), nullable=False),
        sa.Column("allowed_rights", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("min_dte", sa.Integer(), nullable=False),
        sa.Column("max_dte", sa.Integer(), nullable=False),
        sa.Column("allowed_underlyings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("trading_start", sa.String(length=5), nullable=False),
        sa.Column("trading_end", sa.String(length=5), nullable=False),
        sa.Column("force_exit_time", sa.String(length=5), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column(
            "commission_per_contract_open", sa.Numeric(precision=38, scale=18), nullable=False
        ),
        sa.Column(
            "commission_per_contract_close", sa.Numeric(precision=38, scale=18), nullable=False
        ),
        sa.Column("fees_per_contract", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_spread_pct", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_quote_age_seconds", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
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
            "commission_per_contract_open >= 0 AND commission_per_contract_close >= 0 AND fees_per_contract >= 0",
            name=op.f("ck_options_risk_profiles_fees_nonneg"),
        ),
        sa.CheckConstraint(
            "max_consecutive_losses BETWEEN 1 AND 50",
            name=op.f("ck_options_risk_profiles_max_consec_range"),
        ),
        sa.CheckConstraint(
            "max_contracts BETWEEN 1 AND 100",
            name=op.f("ck_options_risk_profiles_max_contracts_range"),
        ),
        sa.CheckConstraint(
            "max_daily_loss > 0", name=op.f("ck_options_risk_profiles_max_daily_loss_pos")
        ),
        sa.CheckConstraint(
            "max_loss_per_trade > 0", name=op.f("ck_options_risk_profiles_max_loss_pos")
        ),
        sa.CheckConstraint(
            "max_open_positions BETWEEN 0 AND 50",
            name=op.f("ck_options_risk_profiles_max_open_range"),
        ),
        sa.CheckConstraint(
            "max_premium_per_trade > 0", name=op.f("ck_options_risk_profiles_max_premium_pos")
        ),
        sa.CheckConstraint(
            "max_quote_age_seconds BETWEEN 1 AND 300",
            name=op.f("ck_options_risk_profiles_quote_age_range"),
        ),
        sa.CheckConstraint(
            "max_spread_pct > 0 AND max_spread_pct <= 100",
            name=op.f("ck_options_risk_profiles_spread_range"),
        ),
        sa.CheckConstraint(
            "max_trades_per_day BETWEEN 0 AND 100",
            name=op.f("ck_options_risk_profiles_max_trades_range"),
        ),
        sa.CheckConstraint(
            "min_dte >= 0 AND min_dte <= max_dte", name=op.f("ck_options_risk_profiles_dte_range")
        ),
        sa.CheckConstraint(
            "preferred_premium_min >= 0 AND preferred_premium_min <= preferred_premium_max",
            name=op.f("ck_options_risk_profiles_preferred_premium_range"),
        ),
        sa.CheckConstraint(
            "starting_capital > 0", name=op.f("ck_options_risk_profiles_starting_capital_pos")
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["options_brokerage_accounts.id"],
            name=op.f("fk_options_risk_profiles_account_id_options_brokerage_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_options_risk_profiles_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_risk_profiles")),
        sa.UniqueConstraint("account_id", name=op.f("uq_options_risk_profiles_account_id")),
    )
    op.create_index(
        op.f("ix_options_risk_profiles_user_id"), "options_risk_profiles", ["user_id"], unique=False
    )
    op.create_index(
        "uq_options_risk_profiles_user_default",
        "options_risk_profiles",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("account_id IS NULL"),
    )
    op.create_table(
        "options_kill_switches",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "scope",
            sa.Enum(
                "user",
                "account",
                name="options_kill_switch_scope",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("account_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("activated_by", sa.UUID(), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cleared_by", sa.UUID(), nullable=True),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "(scope = 'user' AND account_id IS NULL) OR (scope = 'account' AND account_id IS NOT NULL)",
            name=op.f("ck_options_kill_switches_scope_matches_account"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["options_brokerage_accounts.id"],
            name=op.f("fk_options_kill_switches_account_id_options_brokerage_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["activated_by"],
            ["users.id"],
            name=op.f("fk_options_kill_switches_activated_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["cleared_by"],
            ["users.id"],
            name=op.f("fk_options_kill_switches_cleared_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_options_kill_switches_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_kill_switches")),
    )
    op.create_index(
        op.f("ix_options_kill_switches_user_id"), "options_kill_switches", ["user_id"], unique=False
    )
    op.create_index(
        "uq_options_kill_switches_active",
        "options_kill_switches",
        [
            "user_id",
            "scope",
            sa.literal_column("coalesce(account_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
        ],
        unique=True,
        postgresql_where=sa.text("cleared_at IS NULL"),
    )
    op.create_table(
        "options_watchlist_items",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_options_watchlist_items_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_options_watchlist_items")),
        sa.UniqueConstraint(
            "user_id", "symbol", name=op.f("uq_options_watchlist_items_user_id_symbol")
        ),
    )
    op.create_index(
        op.f("ix_options_watchlist_items_user_id"),
        "options_watchlist_items",
        ["user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_options_watchlist_items_user_id"), table_name="options_watchlist_items")
    op.drop_table("options_watchlist_items")
    op.drop_index(
        "uq_options_kill_switches_active",
        table_name="options_kill_switches",
        postgresql_where=sa.text("cleared_at IS NULL"),
    )
    op.drop_index(op.f("ix_options_kill_switches_user_id"), table_name="options_kill_switches")
    op.drop_table("options_kill_switches")
    op.drop_index(
        "uq_options_risk_profiles_user_default",
        table_name="options_risk_profiles",
        postgresql_where=sa.text("account_id IS NULL"),
    )
    op.drop_index(op.f("ix_options_risk_profiles_user_id"), table_name="options_risk_profiles")
    op.drop_table("options_risk_profiles")
    op.drop_index(
        "ix_options_account_snapshots_account_created", table_name="options_account_snapshots"
    )
    op.drop_table("options_account_snapshots")
    op.drop_table("options_brokerage_credentials")
    op.drop_index(
        op.f("ix_options_brokerage_accounts_user_id"), table_name="options_brokerage_accounts"
    )
    op.drop_table("options_brokerage_accounts")
