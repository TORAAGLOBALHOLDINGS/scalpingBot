"""Orders, order lifecycle events, fills, positions, trades and daily performance."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk, str_enum
from scalper.domain.enums import (
    ExitReason,
    OrderEventSource,
    OrderState,
    OrderType,
    PositionStatus,
    Side,
    TimeInForce,
    TradeOutcome,
    TradingMode,
)

_OPEN_ORDER_STATES = "('pending_submit','submitted','accepted','partially_filled','unknown')"


class Order(UUIDPk, Timestamps, Base):
    """One row per order intent. Written BEFORE submission (write-ahead) so a
    crash between commit and network call is recoverable via reconciliation."""

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("exchange_account_id", "exchange_order_id"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("filled_qty >= 0 AND filled_qty <= quantity", name="filled_within_qty"),
        CheckConstraint("price IS NULL OR price > 0", name="price_positive"),
        CheckConstraint("type <> 'limit' OR price IS NOT NULL", name="limit_requires_price"),
        CheckConstraint("fee_total >= 0", name="fee_nonneg"),
        CheckConstraint(
            "mode = 'paper' OR exchange_account_id IS NOT NULL",
            name="exchange_required_for_non_paper",
        ),
        Index("ix_orders_bot_created", "bot_id", "created_at"),
        Index(
            "ix_orders_open",
            "bot_id",
            "state",
            postgresql_where=text(f"state IN {_OPEN_ORDER_STATES}"),
        ),
    )

    client_order_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="RESTRICT"), nullable=False
    )
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="RESTRICT")
    )
    signal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("strategy_signals.id", ondelete="SET NULL")
    )
    position_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("positions.id", ondelete="SET NULL"), index=True
    )
    mode: Mapped[TradingMode] = mapped_column(str_enum(TradingMode, "trading_mode"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[Side] = mapped_column(str_enum(Side, "order_side"), nullable=False)
    type: Mapped[OrderType] = mapped_column(str_enum(OrderType, "order_type"), nullable=False)
    time_in_force: Mapped[TimeInForce | None] = mapped_column(
        str_enum(TimeInForce, "time_in_force")
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)  # entry/exit/stop/tp
    price: Mapped[Decimal | None]
    quantity: Mapped[Decimal] = mapped_column(nullable=False)
    filled_qty: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    filled_quote: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    avg_fill_price: Mapped[Decimal | None]
    fee_total: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    fee_asset: Mapped[str | None] = mapped_column(String(16))
    expected_price: Mapped[Decimal | None]  # reference price at decision time (for slippage)
    state: Mapped[OrderState] = mapped_column(
        str_enum(OrderState, "order_state"), default=OrderState.PENDING_SUBMIT, nullable=False
    )
    state_reason: Mapped[str | None] = mapped_column(String(512))
    submitted_at: Mapped[datetime | None]
    accepted_at: Mapped[datetime | None]
    closed_at: Mapped[datetime | None]
    last_exchange_update_at: Mapped[datetime | None]
    # Optimistic locking for concurrent updates from WS stream vs reconciler
    row_version: Mapped[int] = mapped_column(nullable=False, default=1)

    __mapper_args__ = {"version_id_col": row_version}  # noqa: RUF012


class OrderEvent(UUIDPk, CreatedAt, Base):
    __tablename__ = "order_events"
    __table_args__ = (Index("ix_order_events_order_created", "order_id", "created_at"),)

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    )
    from_state: Mapped[OrderState | None] = mapped_column(str_enum(OrderState, "from_order_state"))
    to_state: Mapped[OrderState] = mapped_column(
        str_enum(OrderState, "to_order_state"), nullable=False
    )
    source: Mapped[OrderEventSource] = mapped_column(
        str_enum(OrderEventSource, "order_event_source"), nullable=False
    )
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class OrderFill(UUIDPk, CreatedAt, Base):
    __tablename__ = "order_fills"
    __table_args__ = (
        UniqueConstraint("order_id", "exchange_trade_id"),  # idempotent fill ingestion
        CheckConstraint("price > 0", name="price_positive"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("fee >= 0", name="fee_nonneg"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    exchange_trade_id: Mapped[str] = mapped_column(String(64), nullable=False)
    price: Mapped[Decimal] = mapped_column(nullable=False)
    quantity: Mapped[Decimal] = mapped_column(nullable=False)
    quote_quantity: Mapped[Decimal] = mapped_column(nullable=False)
    fee: Mapped[Decimal] = mapped_column(nullable=False)
    fee_asset: Mapped[str] = mapped_column(String(16), nullable=False)
    fee_quote_equiv: Mapped[Decimal] = mapped_column(nullable=False)
    is_maker: Mapped[bool] = mapped_column(nullable=False)
    ts: Mapped[datetime] = mapped_column(nullable=False)


class Position(UUIDPk, Timestamps, Base):
    __tablename__ = "positions"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="quantity_nonneg"),
        # MVP: at most one non-closed position per bot+symbol (spot, long-only)
        Index(
            "uq_positions_one_open",
            "bot_id",
            "symbol",
            unique=True,
            postgresql_where=text("status <> 'closed'"),
        ),
    )

    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    mode: Mapped[TradingMode] = mapped_column(str_enum(TradingMode, "trading_mode"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[PositionStatus] = mapped_column(
        str_enum(PositionStatus, "position_status"), default=PositionStatus.OPEN, nullable=False
    )
    quantity: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    avg_entry_price: Mapped[Decimal | None]
    cost_basis_quote: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    entry_fees_quote: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    stop_price: Mapped[Decimal | None]
    take_profit_price: Mapped[Decimal | None]
    opened_at: Mapped[datetime] = mapped_column(nullable=False)
    closed_at: Mapped[datetime | None]


class Trade(UUIDPk, CreatedAt, Base):
    """A completed round trip (entry fill(s) -> exit fill(s))."""

    __tablename__ = "trades"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("fees_quote >= 0", name="fees_nonneg"),
        CheckConstraint("exit_time >= entry_time", name="exit_after_entry"),
        Index("ix_trades_bot_exit_time", "bot_id", "exit_time"),
    )

    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="RESTRICT"), nullable=False
    )
    position_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("positions.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    entry_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL")
    )
    exit_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL")
    )
    mode: Mapped[TradingMode] = mapped_column(str_enum(TradingMode, "trading_mode"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(nullable=False)
    quantity: Mapped[Decimal] = mapped_column(nullable=False)
    entry_time: Mapped[datetime] = mapped_column(nullable=False)
    exit_time: Mapped[datetime] = mapped_column(nullable=False)
    fees_quote: Mapped[Decimal] = mapped_column(nullable=False)
    gross_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    return_pct: Mapped[Decimal] = mapped_column(nullable=False)
    outcome: Mapped[TradeOutcome] = mapped_column(
        str_enum(TradeOutcome, "trade_outcome"), nullable=False
    )
    exit_reason: Mapped[ExitReason] = mapped_column(
        str_enum(ExitReason, "exit_reason"), nullable=False
    )


class TradePerformance(Base):
    """Daily roll-up per bot and mode (computed by the worker)."""

    __tablename__ = "trade_performance"

    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    mode: Mapped[TradingMode] = mapped_column(
        str_enum(TradingMode, "trading_mode"), primary_key=True
    )
    trades: Mapped[int] = mapped_column(nullable=False, default=0)
    wins: Mapped[int] = mapped_column(nullable=False, default=0)
    losses: Mapped[int] = mapped_column(nullable=False, default=0)
    gross_pnl: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    net_pnl: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    equity_start: Mapped[Decimal | None]
    equity_end: Mapped[Decimal | None]
    max_drawdown_pct: Mapped[Decimal | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)
