"""Paper sessions and backtests. All results here are HYPOTHETICAL."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk, str_enum
from scalper.domain.enums import ExitReason, RunStatus, TradeOutcome


class PaperSession(UUIDPk, Timestamps, Base):
    __tablename__ = "paper_sessions"
    __table_args__ = (
        Index(
            "uq_paper_sessions_one_running",
            "bot_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )

    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"), default=RunStatus.RUNNING, nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(nullable=False)
    ended_at: Mapped[datetime | None]
    # {"USDT": "10000", "BTC": "0"} — decimal strings, never floats
    starting_balances: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    balances: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    fee_model: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    slippage_model: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    hypothetical: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class BacktestRun(UUIDPk, Timestamps, Base):
    __tablename__ = "backtest_runs"
    __table_args__ = (
        CheckConstraint("hypothetical", name="always_hypothetical"),
        CheckConstraint("data_end > data_start", name="valid_range"),
        Index("ix_backtest_runs_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    candle_interval: Mapped[str] = mapped_column(String(8), nullable=False)
    data_start: Mapped[datetime] = mapped_column(nullable=False)
    data_end: Mapped[datetime] = mapped_column(nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    cost_assumptions: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    model_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("model_versions.id", ondelete="SET NULL")
    )
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"), default=RunStatus.PENDING, nullable=False
    )
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    equity_curve: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    hypothetical: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class BacktestTrade(UUIDPk, CreatedAt, Base):
    __tablename__ = "backtest_trades"
    __table_args__ = (Index("ix_backtest_trades_run_entry", "backtest_run_id", "entry_time"),)

    backtest_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE"), nullable=False
    )
    entry_price: Mapped[Decimal] = mapped_column(nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(nullable=False)
    quantity: Mapped[Decimal] = mapped_column(nullable=False)
    entry_time: Mapped[datetime] = mapped_column(nullable=False)
    exit_time: Mapped[datetime] = mapped_column(nullable=False)
    fees_quote: Mapped[Decimal] = mapped_column(nullable=False)
    slippage_quote: Mapped[Decimal] = mapped_column(nullable=False)
    gross_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    outcome: Mapped[TradeOutcome] = mapped_column(
        str_enum(TradeOutcome, "trade_outcome"), nullable=False
    )
    exit_reason: Mapped[ExitReason] = mapped_column(
        str_enum(ExitReason, "exit_reason"), nullable=False
    )
    ai_probability: Mapped[Decimal | None]


class BackgroundJob(UUIDPk, Timestamps, Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        Index("ix_background_jobs_status_created", "status", "created_at"),
        Index("ix_background_jobs_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"), default=RunStatus.PENDING, nullable=False
    )
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    model_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("model_versions.id", ondelete="SET NULL"), nullable=True
    )
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
