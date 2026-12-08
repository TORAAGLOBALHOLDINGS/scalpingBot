"""Add mfa_recovery_hashes JSONB column to users

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "mfa_recovery_hashes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    # Allow ON DELETE SET NULL referential anonymization of audit_logs.user_id when a user row is
    # deleted (GDPR erasure), while still blocking all DELETEs and any other column mutation.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_logs_block_mutation() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE'
               AND OLD.user_id IS NOT NULL
               AND NEW.user_id IS NULL
               AND NOT EXISTS (SELECT 1 FROM users WHERE id = OLD.user_id)
               AND NEW.id = OLD.id
               AND NEW.actor_type = OLD.actor_type
               AND NEW.action = OLD.action
               AND NEW.entity_type IS NOT DISTINCT FROM OLD.entity_type
               AND NEW.entity_id IS NOT DISTINCT FROM OLD.entity_id
               AND NEW.ip_address IS NOT DISTINCT FROM OLD.ip_address
               AND NEW.request_id IS NOT DISTINCT FROM OLD.request_id
               AND NEW.details = OLD.details
               AND NEW.created_at = OLD.created_at
            THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'audit_logs is append-only';
        END;
        $$ LANGUAGE plpgsql;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_logs_block_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.drop_column("users", "mfa_recovery_hashes")
