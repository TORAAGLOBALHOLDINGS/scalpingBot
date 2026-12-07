"""Build 1-minute candles from the trade stream; aggregate higher intervals.

Completeness model
------------------
A 1 m candle is *complete* only if the feed was healthy (connected, snapshot received,
no sequence gap) for the entire minute. Otherwise it is emitted as ``WS_PARTIAL`` and
queued for REST repair. Healthy minutes without trades become flat ``WS_FFILL``
candles at the previous close.

Time comes from the exchange (message envelope timestamps), not the local clock, so
local clock skew cannot finalize a minute early. A minute is finalized once the
exchange watermark passes ``minute_end + grace``.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from scalper.marketdata.models import (
    INTERVALS,
    Candle,
    CandleSource,
    TradeEvent,
    floor_time,
)

ONE_MINUTE = INTERVALS["1m"]


@dataclass
class BuilderStats:
    trades: int = 0
    duplicates: int = 0
    late_trades: int = 0
    finalized: int = 0
    partial: int = 0
    ffill: int = 0
    trade_id_gaps: int = 0  # diagnostic: Coinbase BTC-USD trade ids were observed contiguous


@dataclass
class CandleBuilder:
    symbol: str
    grace: timedelta = timedelta(seconds=2)
    dedupe_window: int = 50_000
    stats: BuilderStats = field(default_factory=BuilderStats)

    _open: dict[datetime, Candle] = field(default_factory=dict)
    _tainted: set[datetime] = field(default_factory=set)  # minutes with unhealthy periods
    _healthy_since: datetime | None = None
    _watermark: datetime | None = None
    _next_to_finalize: datetime | None = None
    _last_close: Decimal | None = None
    _recent_ids: OrderedDict[str, None] = field(default_factory=OrderedDict)
    repair_queue: set[datetime] = field(default_factory=set)
    _last_numeric_id: int | None = None

    # ------------------------------------------------------------ feed health
    def feed_healthy(self, at: datetime) -> None:
        """Feed became fully healthy (connected + snapshots received) at exchange time ``at``."""
        if self._healthy_since is None:
            self._healthy_since = at
            self._tainted.add(floor_time(at, ONE_MINUTE))

    def feed_unhealthy(self, at: datetime) -> None:
        """Disconnect / sequence gap / stale feed observed at ``at``."""
        if self._healthy_since is not None:
            self._healthy_since = None
        self._last_numeric_id = None
        minute = floor_time(at, ONE_MINUTE)
        self._tainted.add(minute)
        for m in self._open:
            if m >= minute:
                self._tainted.add(m)

    @property
    def healthy(self) -> bool:
        return self._healthy_since is not None

    # ------------------------------------------------------------------ input
    def add_trade(self, t: TradeEvent) -> None:
        if t.trade_id in self._recent_ids:
            self.stats.duplicates += 1
            return
        self._recent_ids[t.trade_id] = None
        if len(self._recent_ids) > self.dedupe_window:
            self._recent_ids.popitem(last=False)

        if t.trade_id.isdigit() and self.healthy:
            tid = int(t.trade_id)
            if self._last_numeric_id is not None and tid > self._last_numeric_id + 1:
                self.stats.trade_id_gaps += 1
            self._last_numeric_id = max(tid, self._last_numeric_id or tid)

        minute = floor_time(t.ts, ONE_MINUTE)
        if self._next_to_finalize is not None and minute < self._next_to_finalize:
            # Minute already finalized: our candle for it is wrong -> REST repair.
            self.stats.late_trades += 1
            self.repair_queue.add(minute)
            return
        self.stats.trades += 1
        candle = self._open.get(minute)
        if candle is None:
            self._open[minute] = Candle.from_trade(t, "1m", CandleSource.WS)
        else:
            candle.add_trade(t)

    def advance(self, exchange_time: datetime) -> list[Candle]:
        """Move the exchange-time watermark; return candles finalized as a result."""
        if self._watermark is None or exchange_time > self._watermark:
            self._watermark = exchange_time
        if self._next_to_finalize is None:
            # Start finalizing from the first minute we have any knowledge of.
            first = min(self._open) if self._open else floor_time(exchange_time, ONE_MINUTE)
            self._next_to_finalize = first
        out: list[Candle] = []
        while self._next_to_finalize + ONE_MINUTE + self.grace <= self._watermark:
            out.extend(self._finalize(self._next_to_finalize))
            self._next_to_finalize += ONE_MINUTE
        return out

    # --------------------------------------------------------------- internals
    def _minute_was_healthy(self, minute: datetime) -> bool:
        return (
            minute not in self._tainted
            and self._healthy_since is not None
            and self._healthy_since <= minute
        )

    def _finalize(self, minute: datetime) -> list[Candle]:
        candle = self._open.pop(minute, None)
        healthy = self._minute_was_healthy(minute)
        self._tainted.discard(minute)
        if candle is not None:
            if not healthy:
                candle.source = CandleSource.WS_PARTIAL
                self.repair_queue.add(minute)
                self.stats.partial += 1
            self._last_close = candle.close
            self.stats.finalized += 1
            return [candle]
        if healthy and self._last_close is not None:
            self.stats.ffill += 1
            self.stats.finalized += 1
            return [Candle.flat(self.symbol, "1m", minute, self._last_close, CandleSource.WS_FFILL)]
        # No trades and either unhealthy or no reference price: nothing trustworthy to emit.
        self.repair_queue.add(minute)
        return []

    def drain_repairs(self) -> list[datetime]:
        out = sorted(self.repair_queue)
        self.repair_queue.clear()
        return out


def aggregate(candles: list[Candle], interval: str) -> Candle:
    """Aggregate consecutive 1 m candles into one higher-interval candle."""
    if not candles:
        raise ValueError("no candles to aggregate")
    span = INTERVALS[interval]
    open_time = floor_time(candles[0].open_time, span)
    ordered = sorted(candles, key=lambda c: c.open_time)
    expected = int(span / ONE_MINUTE)
    complete = len(ordered) == expected and all(c.complete for c in ordered)

    counts = [c.trade_count for c in ordered]
    return Candle(
        symbol=ordered[0].symbol, interval=interval, open_time=open_time,
        open=ordered[0].open, high=max(c.high for c in ordered),
        low=min(c.low for c in ordered), close=ordered[-1].close,
        volume=sum((c.volume for c in ordered), Decimal(0)),
        source=CandleSource.AGG if complete else CandleSource.AGG_PARTIAL,
        quote_volume=_sum_optional([c.quote_volume for c in ordered]),
        trade_count=None if None in counts else sum(n or 0 for n in counts),
        taker_buy_volume=_sum_optional([c.taker_buy_volume for c in ordered]),
    )  # fmt: skip


def _sum_optional(values: list[Decimal | None]) -> Decimal | None:
    """Sum, or None if any member lacks the value (e.g. REST candles)."""
    if any(v is None for v in values):
        return None
    return sum((v for v in values if v is not None), Decimal(0))


@dataclass
class HigherIntervalAggregator:
    """Emits an aggregated candle when the last 1 m candle of a bucket is finalized."""

    interval: str = "5m"
    _buffer: deque[Candle] = field(default_factory=lambda: deque(maxlen=120))

    def add(self, one_minute: Candle) -> Candle | None:
        self._buffer.append(one_minute)
        span = INTERVALS[self.interval]
        if (one_minute.open_time + ONE_MINUTE) != floor_time(one_minute.open_time, span) + span:
            return None
        start = floor_time(one_minute.open_time, span)
        members = [c for c in self._buffer if start <= c.open_time < start + span]
        return aggregate(members, self.interval)
