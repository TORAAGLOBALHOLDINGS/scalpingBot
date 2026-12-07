"""Strategy signals, model registry, AI predictions and risk events."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk, str_enum
from scalper.domain.enums import (
    ModelStatus,
    RiskResult,
    Side,
    SignalOutcome,
    SignalType,
    TradingMode,
)


class StrategySignal(UUIDPk, CreatedAt, Base):
    __tablename__ = "strategy_signals"
    __table_args__ = (Index("ix_strategy_signals_bot_ts", "bot_id", "ts"),)

    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), nullable=False
    )
    config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bot_configs.id", ondelete="RESTRICT"), nullable=False
    )
    mode: Mapped[TradingMode] = mapped_column(str_enum(TradingMode, "trading_mode"), nullable=False)
    ts: Mapped[datetime] = mapped_column(nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    signal_type: Mapped[SignalType] = mapped_column(
        str_enum(SignalType, "signal_type"), nullable=False
    )
    side: Mapped[Side | None] = mapped_column(str_enum(Side, "order_side"))
    reason_codes: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, server_default=text("'{}'")
    )
    price_ref: Mapped[Decimal | None]
    features_snapshot: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    outcome: Mapped[SignalOutcome] = mapped_column(
        str_enum(SignalOutcome, "signal_outcome"), default=SignalOutcome.PENDING, nullable=False
    )


class ModelVersion(UUIDPk, Timestamps, Base):
    __tablename__ = "model_versions"
    __table_args__ = (
        UniqueConstraint("name", "version"),
        Index(
            "uq_model_versions_one_active",
            "name",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(nullable=False)
    algorithm: Mapped[str] = mapped_column(String(64), nullable=False)
    feature_set_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    feature_names: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    label_spec: Mapped[dict[str, Any]] = mapped_column(nullable=False)  # tp/sl/horizon
    hyperparams: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    train_start: Mapped[datetime] = mapped_column(nullable=False)
    train_end: Mapped[datetime] = mapped_column(nullable=False)
    val_start: Mapped[datetime] = mapped_column(nullable=False)
    val_end: Mapped[datetime] = mapped_column(nullable=False)
    test_start: Mapped[datetime] = mapped_column(nullable=False)
    test_end: Mapped[datetime] = mapped_column(nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    calibration: Mapped[str | None] = mapped_column(String(32))
    artifact_uri: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ModelStatus] = mapped_column(
        str_enum(ModelStatus, "model_status"), default=ModelStatus.CANDIDATE, nullable=False
    )
    promoted_at: Mapped[datetime | None]
    notes: Mapped[str | None] = mapped_column(Text)


class AIPrediction(UUIDPk, CreatedAt, Base):
    __tablename__ = "ai_predictions"
    __table_args__ = (
        CheckConstraint("probability >= 0 AND probability <= 1", name="probability_range"),
        Index("ix_ai_predictions_model_ts", "model_version_id", "ts"),
        Index("ix_ai_predictions_bot_ts", "bot_id", "ts"),
    )

    model_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("model_versions.id", ondelete="RESTRICT"), nullable=False
    )
    bot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bots.id", ondelete="CASCADE"))
    signal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("strategy_signals.id", ondelete="CASCADE"), unique=True
    )
    ts: Mapped[datetime] = mapped_column(nullable=False)
    probability: Mapped[Decimal] = mapped_column(nullable=False)
    threshold: Mapped[Decimal] = mapped_column(nullable=False)
    passed: Mapped[bool] = mapped_column(nullable=False)
    # Filled in after the label horizon elapses (1 = TP before SL, 0 otherwise)
    realized_label: Mapped[int | None]
    realized_at: Mapped[datetime | None]


class RiskEvent(UUIDPk, CreatedAt, Base):
    __tablename__ = "risk_events"
    __table_args__ = (Index("ix_risk_events_bot_created", "bot_id", "created_at"),)

    bot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bots.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    signal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("strategy_signals.id", ondelete="SET NULL")
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    check_name: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[RiskResult] = mapped_column(str_enum(RiskResult, "risk_result"), nullable=False)
    message: Mapped[str | None] = mapped_column(String(512))
    details: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
