"""Market data tables. Converted to TimescaleDB hypertables when the
extension is available (see migration); plain tables otherwise."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, UUIDPk


class Candle(Base):
    __tablename__ = "candles"
    __table_args__ = (
        CheckConstraint("high >= low", name="high_gte_low"),
        CheckConstraint("high >= open AND high >= close", name="high_bounds"),
        CheckConstraint("low <= open AND low <= close", name="low_bounds"),
        CheckConstraint("volume >= 0", name="volume_nonneg"),
    )

    exchange: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    interval: Mapped[str] = mapped_column(String(8), primary_key=True)
    open_time: Mapped[datetime] = mapped_column(primary_key=True)
    close_time: Mapped[datetime] = mapped_column(nullable=False)
    open: Mapped[Decimal] = mapped_column(nullable=False)
    high: Mapped[Decimal] = mapped_column(nullable=False)
    low: Mapped[Decimal] = mapped_column(nullable=False)
    close: Mapped[Decimal] = mapped_column(nullable=False)
    volume: Mapped[Decimal] = mapped_column(nullable=False)
    # Unknown (NULL) for exchange REST candles, which do not report these.
    quote_volume: Mapped[Decimal | None]
    trade_count: Mapped[int | None]
    taker_buy_volume: Mapped[Decimal | None]
    is_closed: Mapped[bool] = mapped_column(nullable=False, default=True)
    # See scalper.marketdata.models.CandleSource (ws, ws_partial, ws_ffill, rest, ...)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="ws")


class MarketTrade(Base):
    __tablename__ = "market_trades"

    exchange: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    trade_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    price: Mapped[Decimal] = mapped_column(nullable=False)
    quantity: Mapped[Decimal] = mapped_column(nullable=False)
    is_buyer_maker: Mapped[bool] = mapped_column(nullable=False)


class OrderbookSnapshot(Base):
    __tablename__ = "orderbook_snapshots"
    __table_args__ = (CheckConstraint("best_ask >= best_bid", name="not_crossed"),)

    exchange: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    best_bid: Mapped[Decimal] = mapped_column(nullable=False)
    best_ask: Mapped[Decimal] = mapped_column(nullable=False)
    spread_bps: Mapped[Decimal] = mapped_column(nullable=False)
    bid_depth_quote: Mapped[Decimal] = mapped_column(nullable=False)  # top-N levels
    ask_depth_quote: Mapped[Decimal] = mapped_column(nullable=False)
    imbalance: Mapped[Decimal] = mapped_column(nullable=False)  # (bid-ask)/(bid+ask)
    levels: Mapped[dict[str, Any]] = mapped_column(nullable=False)  # {"bids":[[p,q]..],"asks":..}


class DataGap(UUIDPk, Base):
    __tablename__ = "data_gaps"
    __table_args__ = (
        CheckConstraint("gap_end > gap_start", name="valid_range"),
        Index("ix_data_gaps_open", "exchange", "symbol", "interval", "repaired_at"),
    )

    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    gap_start: Mapped[datetime] = mapped_column(nullable=False)
    gap_end: Mapped[datetime] = mapped_column(nullable=False)
    detected_at: Mapped[datetime] = mapped_column(nullable=False)
    repaired_at: Mapped[datetime | None]
    repair_error: Mapped[str | None] = mapped_column(String(512))
