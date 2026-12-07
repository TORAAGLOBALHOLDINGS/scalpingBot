"""Exchange accounts and encrypted API credentials."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk, str_enum
from scalper.domain.enums import ExchangeAccountStatus, ExchangeEnvironment


class ExchangeAccount(UUIDPk, Timestamps, Base):
    __tablename__ = "exchange_accounts"
    __table_args__ = (UniqueConstraint("user_id", "exchange", "environment", "label"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[ExchangeEnvironment] = mapped_column(
        str_enum(ExchangeEnvironment, "exchange_environment"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    status: Mapped[ExchangeAccountStatus] = mapped_column(
        str_enum(ExchangeAccountStatus, "exchange_account_status"),
        default=ExchangeAccountStatus.PENDING_VALIDATION,
        nullable=False,
    )
    # Snapshot of permissions observed at last validation (canTrade, canWithdraw, ...)
    permissions: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    # True if the key can transfer/withdraw funds (connect is refused when True).
    transfer_enabled: Mapped[bool | None] = mapped_column(Boolean)
    # Exchange-side scope of the key (Coinbase keys are bound to one portfolio).
    portfolio_id: Mapped[str | None] = mapped_column(String(64))
    # Account's current fee tier as reported by the exchange, decimal strings.
    fee_tier: Mapped[dict[str, Any]] = mapped_column(
        default=dict, server_default=text("'{}'::jsonb"), nullable=False
    )
    last_validated_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(512))


class ApiCredential(UUIDPk, Timestamps, Base):
    """Envelope-encrypted API key + secret.

    ``data_key_wrapped`` is a random per-record AES-256 key encrypted with the
    master key identified by ``master_key_version``. Plaintext never leaves
    the backend and is never returned by any API.
    """

    __tablename__ = "api_credentials"

    exchange_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    key_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    data_key_wrapped: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    master_key_version: Mapped[int] = mapped_column(nullable=False)
    # Last 4 chars of the API key for display only
    key_hint: Mapped[str] = mapped_column(String(8), nullable=False)
    revoked_at: Mapped[datetime | None]


class ExchangeBalanceSnapshot(UUIDPk, CreatedAt, Base):
    """Balances as reported BY THE EXCHANGE (source of truth), kept for reconciliation
    and audit. Local ledger balances are compared against these, never the reverse."""

    __tablename__ = "exchange_balance_snapshots"
    __table_args__ = (
        UniqueConstraint("exchange_account_id", "fetched_at", "asset"),
        CheckConstraint("available >= 0 AND hold >= 0", name="non_negative"),
        Index("ix_balance_snapshots_account_asset_time", "exchange_account_id", "asset",
              "fetched_at"),
    )  # fmt: skip

    exchange_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="CASCADE"), nullable=False
    )
    fetched_at: Mapped[datetime] = mapped_column(nullable=False)
    asset: Mapped[str] = mapped_column(String(16), nullable=False)
    available: Mapped[Decimal] = mapped_column(nullable=False)
    hold: Mapped[Decimal] = mapped_column(nullable=False)
