"""Strategies, bots, versioned bot configurations and kill switches."""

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
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk, str_enum
from scalper.domain.enums import BotStatus, KillSwitchScope, TradingMode


class Strategy(UUIDPk, Timestamps, Base):
    """Registry of built-in strategies. User-supplied code is never executed."""

    __tablename__ = "strategies"
    __table_args__ = (UniqueConstraint("code", "version"),)

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    params_schema: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Bot(UUIDPk, Timestamps, Base):
    __tablename__ = "bots"
    __table_args__ = (
        Index("ix_bots_status", "status"),
        # Live bots must carry an explicit, recorded user confirmation.
        CheckConstraint(
            "mode <> 'live' OR live_confirmed_at IS NOT NULL", name="live_requires_confirmation"
        ),
        # Non-paper bots need an exchange account.
        CheckConstraint(
            "mode = 'paper' OR exchange_account_id IS NOT NULL",
            name="exchange_required_for_non_paper",
        ),
        CheckConstraint(
            "peak_equity_quote IS NULL OR peak_equity_quote >= 0",
            name="peak_equity_nonneg",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="RESTRICT"), index=True
    )
    strategy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("strategies.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default="coinbase")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, default="BTC/USD")
    mode: Mapped[TradingMode] = mapped_column(
        str_enum(TradingMode, "trading_mode"), default=TradingMode.PAPER, nullable=False
    )
    status: Mapped[BotStatus] = mapped_column(
        str_enum(BotStatus, "bot_status"), default=BotStatus.STOPPED, nullable=False
    )
    status_reason: Mapped[str | None] = mapped_column(String(255))
    active_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "bot_configs.id", ondelete="SET NULL", use_alter=True, name="fk_bots_active_config"
        )
    )
    live_confirmed_at: Mapped[datetime | None]
    live_confirmed_ip: Mapped[str | None] = mapped_column(String(45))
    peak_equity_quote: Mapped[Decimal | None]
    started_at: Mapped[datetime | None]
    stopped_at: Mapped[datetime | None]


class BotConfig(UUIDPk, CreatedAt, Base):
    """Immutable, versioned configuration. Every edit inserts a new row."""

    __tablename__ = "bot_configs"
    __table_args__ = (
        UniqueConstraint("bot_id", "version"),
        CheckConstraint(
            "capital_per_trade_pct > 0 AND capital_per_trade_pct <= 100",
            name="capital_pct_range",
        ),
        CheckConstraint("take_profit_pct > 0 AND take_profit_pct < 100", name="tp_range"),
        CheckConstraint("stop_loss_pct > 0 AND stop_loss_pct < 100", name="sl_range"),
        CheckConstraint("max_position_quote > 0", name="max_position_positive"),
        CheckConstraint("max_open_positions >= 1", name="max_open_positions_min"),
        CheckConstraint("max_daily_loss_quote > 0", name="max_daily_loss_positive"),
        CheckConstraint(
            "max_drawdown_pct > 0 AND max_drawdown_pct <= 100", name="max_drawdown_range"
        ),
        CheckConstraint("max_spread_bps >= 0", name="max_spread_nonneg"),
        CheckConstraint("max_slippage_bps >= 0", name="max_slippage_nonneg"),
        CheckConstraint(
            "min_ai_confidence >= 0 AND min_ai_confidence <= 1", name="ai_confidence_range"
        ),
        CheckConstraint("max_trades_per_day >= 1", name="max_trades_min"),
        CheckConstraint("loss_streak_cooldown_n >= 1", name="loss_streak_min"),
        CheckConstraint("cooldown_minutes >= 0", name="cooldown_nonneg"),
    )

    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    strategy_params: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)

    candle_interval: Mapped[str] = mapped_column(String(8), nullable=False, default="1m")
    capital_per_trade_pct: Mapped[Decimal] = mapped_column(nullable=False)
    max_position_quote: Mapped[Decimal] = mapped_column(nullable=False)
    max_open_positions: Mapped[int] = mapped_column(nullable=False, default=1)
    take_profit_pct: Mapped[Decimal] = mapped_column(nullable=False)
    stop_loss_pct: Mapped[Decimal] = mapped_column(nullable=False)
    max_daily_loss_quote: Mapped[Decimal] = mapped_column(nullable=False)
    max_drawdown_pct: Mapped[Decimal] = mapped_column(nullable=False)
    max_spread_bps: Mapped[Decimal] = mapped_column(nullable=False)
    max_slippage_bps: Mapped[Decimal] = mapped_column(nullable=False)
    min_ai_confidence: Mapped[Decimal] = mapped_column(nullable=False)
    use_ai_filter: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_trades_per_day: Mapped[int] = mapped_column(nullable=False)
    loss_streak_cooldown_n: Mapped[int] = mapped_column(nullable=False, default=3)
    cooldown_minutes: Mapped[int] = mapped_column(nullable=False, default=30)
    max_hold_minutes: Mapped[int | None]


class KillSwitch(UUIDPk, Base):
    __tablename__ = "kill_switches"
    __table_args__ = (
        # At most one active switch per scope target.
        Index(
            "uq_kill_switches_active_scope",
            "scope",
            text("coalesce(scope_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            unique=True,
            postgresql_where=text("cleared_at IS NULL"),
        ),
        CheckConstraint(
            "(scope = 'global' AND scope_id IS NULL) "
            "OR (scope <> 'global' AND scope_id IS NOT NULL)",
            name="scope_id_matches_scope",
        ),
    )

    scope: Mapped[KillSwitchScope] = mapped_column(
        str_enum(KillSwitchScope, "kill_switch_scope"), nullable=False
    )
    scope_id: Mapped[uuid.UUID | None]
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    activated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    activated_at: Mapped[datetime] = mapped_column(nullable=False)
    cleared_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    cleared_at: Mapped[datetime | None]
