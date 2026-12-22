"""Normalized, exchange-agnostic market-data events and candles.

All prices/quantities are ``Decimal``. Timestamps are timezone-aware UTC.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from scalper.domain.enums import Side


class BookSide(StrEnum):
    BID = "bid"
    ASK = "ask"


@dataclass(frozen=True, slots=True)
class TradeEvent:
    symbol: str
    trade_id: str
    price: Decimal
    size: Decimal
    maker_side: Side  # side of the resting (maker) order
    ts: datetime

    @property
    def taker_side(self) -> Side:
        return Side.SELL if self.maker_side is Side.BUY else Side.BUY


@dataclass(frozen=True, slots=True)
class BookLevel:
    side: BookSide
    price: Decimal
    quantity: Decimal  # absolute quantity at level; 0 = remove


@dataclass(frozen=True, slots=True)
class BookEvent:
    symbol: str
    is_snapshot: bool
    levels: tuple[BookLevel, ...]
    ts: datetime


@dataclass(frozen=True, slots=True)
class TickerEvent:
    symbol: str
    price: Decimal
    best_bid: Decimal
    best_ask: Decimal
    best_bid_qty: Decimal
    best_ask_qty: Decimal
    volume_24h: Decimal
    ts: datetime


@dataclass(frozen=True, slots=True)
class HeartbeatEvent:
    counter: int
    ts: datetime


@dataclass(frozen=True, slots=True)
class ClockTick:
    """Exchange-time watermark carried by every message envelope."""

    ts: datetime


MarketEvent = TradeEvent | BookEvent | TickerEvent | HeartbeatEvent | ClockTick


@dataclass(frozen=True, slots=True)
class FeedConnected:
    at: datetime  # local UTC time


@dataclass(frozen=True, slots=True)
class FeedHealthy:
    """All subscriptions confirmed and initial snapshots received; data is now complete."""

    at: datetime  # exchange time


@dataclass(frozen=True, slots=True)
class FeedDisconnected:
    reason: str
    at: datetime  # best-known exchange time (last watermark) or local time


FeedStatus = FeedConnected | FeedHealthy | FeedDisconnected
FeedItem = MarketEvent | FeedStatus


class CandleSource(StrEnum):
    WS = "ws"  # built from a fully observed trade stream
    WS_PARTIAL = "ws_partial"  # built from trades, but the stream was not healthy all minute
    WS_FFILL = "ws_ffill"  # healthy minute without trades: flat candle at previous close
    REST = "rest"  # exchange REST candle (authoritative)
    REST_FFILL = "rest_ffill"  # minute absent from REST (no trades): flat at previous close
    AGG = "agg"  # higher interval aggregated from complete 1 m candles
    AGG_PARTIAL = "agg_partial"


COMPLETE_SOURCES = frozenset(
    {CandleSource.WS, CandleSource.WS_FFILL, CandleSource.REST, CandleSource.REST_FFILL,
     CandleSource.AGG}
)  # fmt: skip

INTERVALS: dict[str, timedelta] = {
    "1m": timedelta(minutes=1),
    "3m": timedelta(minutes=3),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}


def floor_time(ts: datetime, interval: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    seconds = int(interval.total_seconds())
    offset = int((ts - epoch).total_seconds()) // seconds * seconds
    return epoch + timedelta(seconds=offset)


@dataclass(slots=True)
class Candle:
    symbol: str
    interval: str
    open_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    source: CandleSource
    quote_volume: Decimal | None = None
    trade_count: int | None = None
    taker_buy_volume: Decimal | None = None
    trade_ids: set[str] = field(default_factory=set, repr=False, compare=False)
    first_trade_ts: datetime | None = field(default=None, repr=False, compare=False)
    last_trade_ts: datetime | None = field(default=None, repr=False, compare=False)

    @property
    def close_time(self) -> datetime:
        """Exclusive end of the interval."""
        return self.open_time + INTERVALS[self.interval]

    @property
    def complete(self) -> bool:
        return self.source in COMPLETE_SOURCES

    def add_trade(self, t: TradeEvent) -> None:
        """Order-independent: open/close follow trade timestamps, not arrival order."""
        self.high = max(self.high, t.price)
        self.low = min(self.low, t.price)
        if self.first_trade_ts is None or t.ts < self.first_trade_ts:
            self.first_trade_ts = t.ts
            self.open = t.price
        if self.last_trade_ts is None or t.ts >= self.last_trade_ts:
            self.last_trade_ts = t.ts
            self.close = t.price
        self.volume += t.size
        self.quote_volume = (self.quote_volume or Decimal(0)) + t.price * t.size
        self.trade_count = (self.trade_count or 0) + 1
        if t.taker_side is Side.BUY:
            self.taker_buy_volume = (self.taker_buy_volume or Decimal(0)) + t.size
        self.trade_ids.add(t.trade_id)

    @classmethod
    def from_trade(cls, t: TradeEvent, interval: str, source: CandleSource) -> Candle:
        c = cls(
            symbol=t.symbol, interval=interval,
            open_time=floor_time(t.ts, INTERVALS[interval]),
            open=t.price, high=t.price, low=t.price, close=t.price, volume=Decimal(0),
            source=source, quote_volume=Decimal(0), trade_count=0, taker_buy_volume=Decimal(0),
        )  # fmt: skip
        c.add_trade(t)
        return c

    @classmethod
    def flat(cls, symbol: str, interval: str, open_time: datetime, price: Decimal,
             source: CandleSource) -> Candle:  # fmt: skip
        return cls(
            symbol=symbol, interval=interval, open_time=open_time, open=price, high=price,
            low=price, close=price, volume=Decimal(0), source=source,
            quote_volume=Decimal(0), trade_count=0, taker_buy_volume=Decimal(0),
        )  # fmt: skip
