"""exchange pivot: sandbox/production environments, sandbox trading mode,
transfer permission, portfolio scope, fee tier, exchange balance snapshots

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07

See docs/adr/ADR-001-exchange-selection.md.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODE_TABLES = ["bots", "strategy_signals", "orders", "positions", "trades", "trade_performance"]


def upgrade() -> None:
    # --- exchange environment: testnet/mainnet -> sandbox/production -------------
    op.drop_constraint(
        op.f("ck_exchange_accounts_exchange_environment"), "exchange_accounts", type_="check"
    )
    op.execute(
        "UPDATE exchange_accounts SET environment = CASE environment "
        "WHEN 'testnet' THEN 'sandbox' WHEN 'mainnet' THEN 'production' ELSE environment END"
    )
    op.create_check_constraint(
        op.f("ck_exchange_accounts_exchange_environment"),
        "exchange_accounts",
        "environment IN ('sandbox', 'production')",
    )

    # --- trading mode: testnet -> sandbox ---------------------------------------
    for table in MODE_TABLES:
        op.drop_constraint(op.f(f"ck_{table}_trading_mode"), table, type_="check")
        op.execute(f"UPDATE {table} SET mode = 'sandbox' WHERE mode = 'testnet'")
        op.create_check_constraint(
            op.f(f"ck_{table}_trading_mode"), table, "mode IN ('paper', 'sandbox', 'live')"
        )

    # --- exchange account permission/scope/fees ---------------------------------
    op.alter_column("exchange_accounts", "withdraw_enabled", new_column_name="transfer_enabled")
    op.add_column(
        "exchange_accounts", sa.Column("portfolio_id", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "exchange_accounts",
        sa.Column(
            "fee_tier",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )

    # --- exchange-reported balances (source of truth) ---------------------------
    op.create_table(
        "exchange_balance_snapshots",
        sa.Column("exchange_account_id", sa.UUID(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("asset", sa.String(length=16), nullable=False),
        sa.Column("available", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("hold", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "available >= 0 AND hold >= 0", name=op.f("ck_exchange_balance_snapshots_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["exchange_account_id"],
            ["exchange_accounts.id"],
            name=op.f("fk_exchange_balance_snapshots_exchange_account_id_exchange_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exchange_balance_snapshots")),
        sa.UniqueConstraint(
            "exchange_account_id",
            "fetched_at",
            "asset",
            name=op.f("uq_exchange_balance_snapshots_exchange_account_id_fetched_at_asset"),
        ),
    )
    op.create_index(
        "ix_balance_snapshots_account_asset_time",
        "exchange_balance_snapshots",
        ["exchange_account_id", "asset", "fetched_at"],
    )

    # Binance (pre-ADR-001) accounts can no longer be used: revoke and shred them.
    op.execute(
        "UPDATE api_credentials SET key_ciphertext = '', secret_ciphertext = '', "
        "data_key_wrapped = '', revoked_at = now() WHERE exchange_account_id IN "
        "(SELECT id FROM exchange_accounts WHERE exchange = 'binance')"
    )
    op.execute("UPDATE exchange_accounts SET status = 'revoked' WHERE exchange = 'binance'")


def downgrade() -> None:
    op.drop_index(
        "ix_balance_snapshots_account_asset_time", table_name="exchange_balance_snapshots"
    )
    op.drop_table("exchange_balance_snapshots")
    op.drop_column("exchange_accounts", "fee_tier")
    op.drop_column("exchange_accounts", "portfolio_id")
    op.alter_column("exchange_accounts", "transfer_enabled", new_column_name="withdraw_enabled")
    for table in MODE_TABLES:
        op.drop_constraint(op.f(f"ck_{table}_trading_mode"), table, type_="check")
        op.execute(f"UPDATE {table} SET mode = 'testnet' WHERE mode = 'sandbox'")
        op.create_check_constraint(
            op.f(f"ck_{table}_trading_mode"), table, "mode IN ('paper', 'testnet', 'live')"
        )
    op.drop_constraint(
        op.f("ck_exchange_accounts_exchange_environment"), "exchange_accounts", type_="check"
    )
    op.execute(
        "UPDATE exchange_accounts SET environment = CASE environment "
        "WHEN 'sandbox' THEN 'testnet' WHEN 'production' THEN 'mainnet' ELSE environment END"
    )
    op.create_check_constraint(
        op.f("ck_exchange_accounts_exchange_environment"),
        "exchange_accounts",
        "environment IN ('testnet', 'mainnet')",
    )
