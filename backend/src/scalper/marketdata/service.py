"""Market data service: consumes the exchange stream and maintains book, candles, health.

Outputs:
  * persistence via ``MarketSink`` (batched DB writer)
  * distribution via ``Publisher`` (Redis Streams)
  * repair of incomplete minutes via ``Backfiller`` (exchange REST)
"""

from __future__ import annotations

import asyncio
import itertools
import math
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from prometheus_client import Counter

from scalper.core.logging import get_logger
from scalper.exchanges.base import ExchangeError, MarketStream
from scalper.marketdata.backfill import Backfiller
from scalper.marketdata.candles import CandleBuilder, HigherIntervalAggregator
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import (
    INTERVALS,
    BookEvent,
    Candle,
    ClockTick,
    FeedConnected,
    FeedDisconnected,
    FeedHealthy,
    FeedItem,
    HeartbeatEvent,
    TickerEvent,
    TradeEvent,
)
from scalper.marketdata.orderbook import BookIntegrityError, BookTop, OrderBook
from scalper.marketdata.publisher import Publisher, product_key
from scalper.marketdata.store import group_contiguous
from scalper.marketdata.writer import MarketSink

log = get_logger("marketdata.service")

CANDLES_FINALIZED = Counter(
    "scalper_md_candles_finalized_total", "Candles finalized", ["interval", "source"]
)
BOOK_RESYNCS = Counter("scalper_md_book_resyncs_total", "Order-book integrity resyncs")

MINUTES_PER_YEAR = 60 * 24 * 365


@dataclass
class MarketDataConfig:
    book_snapshot_interval: float = 1.0
    book_depth_levels: int = 10
    book_snapshot_levels: int = 20
    publish_min_interval: float = 0.25  # throttle for ticker/book streams
    max_crossed_updates: int = 3
    repair_interval: float = 30.0
    repair_delay: timedelta = timedelta(seconds=75)  # REST candle availability lag
    scan_every_n_repairs: int = 4  # also scan the DB for holes every N repair cycles
    scan_lookback: timedelta = timedelta(hours=2)
    verify_interval: float = 300.0
    verify_window: timedelta = timedelta(minutes=30)
    health_interval: float = 1.0
    vol_window: int = 60


class MarketListener(Protocol):
    async def on_trade(self, ev: TradeEvent) -> None: ...
    async def on_book(self, ts: datetime) -> None: ...
    async def on_candle(self, candle: Candle) -> None: ...


class MarketDataService:
    def __init__(
        self,
        symbol: str,
        exchange: str,
        stream: MarketStream,
        sink: MarketSink,
        publisher: Publisher,
        backfiller: Backfiller | None,
        config: MarketDataConfig | None = None,
        listener: MarketListener | None = None,
    ) -> None:
        self.symbol = symbol
        self.exchange = exchange
        self.product = product_key(symbol)
        self.stream = stream
        self.sink = sink
        self.publisher = publisher
        self.backfiller = backfiller
        self.cfg = config or MarketDataConfig()
        self.listener = listener
        self.book = OrderBook(symbol, max_crossed_updates=self.cfg.max_crossed_updates)
        self.builder = CandleBuilder(symbol)
        self.agg5 = HigherIntervalAggregator("5m")
        self.health = FeedHealth(symbol)
        self.latest_ticker: TickerEvent | None = None
        self._closes: deque[float] = deque(maxlen=self.cfg.vol_window + 1)
        self._last_pub: dict[str, float] = {}
        self._pending_repairs: set[datetime] = set()
        self._awaiting_snapshot = True

    # ---------------------------------------------------------------- event loop
    async def handle(self, item: FeedItem) -> None:
        now = datetime.now(UTC)
        match item:
            case ClockTick(ts=ts):
                self.health.on_message(now, ts)
                for candle in self.builder.advance(ts):
                    await self._on_candle(candle)
            case TradeEvent():
                self.builder.add_trade(item)
                self.sink.add_trade(item)
                self.health.last_trade_at = item.ts
                await self.publisher.publish(
                    f"md.trades.{self.product}",
                    {"id": item.trade_id, "price": item.price, "size": item.size,
                     "taker_side": item.taker_side.value, "ts": item.ts},
                )  # fmt: skip
                if self.listener is not None:
                    await self.listener.on_trade(item)
            case BookEvent():
                await self._on_book(item)
            case TickerEvent():
                self.latest_ticker = item
                if self._throttle("ticker"):
                    await self.publisher.publish(
                        f"md.ticker.{self.product}",
                        {"price": item.price, "best_bid": item.best_bid, "best_ask": item.best_ask,
                         "volume_24h": item.volume_24h, "ts": item.ts},
                        latest_key=f"md:latest:ticker:{self.product}", maxlen=5_000,
                    )  # fmt: skip
            case HeartbeatEvent(counter=counter):
                self.health.last_heartbeat_counter = counter
            case FeedConnected(at=at):
                self.health.on_connected(at)
            case FeedHealthy(at=at):
                self.builder.feed_healthy(at)
                self.health.on_live(now)
                log.info("md_feed_live", symbol=self.symbol)
            case FeedDisconnected(reason=reason, at=at):
                self.builder.feed_unhealthy(at)
                self.book.reset()
                self._awaiting_snapshot = True
                self.health.on_disconnected(reason, now)

    async def _on_book(self, ev: BookEvent) -> None:
        if self._awaiting_snapshot and not ev.is_snapshot:
            return  # resync in progress: ignore deltas until a fresh snapshot arrives
        try:
            if ev.is_snapshot:
                self.book.apply_snapshot(ev.levels, ev.ts)
                self._awaiting_snapshot = False
            else:
                self.book.apply_update(ev.levels, ev.ts)
        except BookIntegrityError as exc:
            BOOK_RESYNCS.inc()
            self.health.book_resyncs += 1
            log.warning("md_book_integrity_failure", error=str(exc))
            self.book.reset()
            self._awaiting_snapshot = True
            self.stream.request_resync("book_integrity")
            return
        self.health.last_book_update_at = ev.ts
        if self._throttle("book"):
            top = self.book.top(self.cfg.book_depth_levels)
            if top is not None:
                await self.publisher.publish(
                    f"md.book.{self.product}", self._book_payload(top),
                    latest_key=f"md:latest:book:{self.product}", maxlen=5_000,
                )  # fmt: skip
                if self.listener is not None:
                    await self.listener.on_book(ev.ts)

    @staticmethod
    def _book_payload(top: BookTop) -> dict[str, Any]:
        return {
            "best_bid": top.best_bid, "best_ask": top.best_ask,
            "best_bid_qty": top.best_bid_qty, "best_ask_qty": top.best_ask_qty, "mid": top.mid,
            "spread": top.spread, "spread_bps": top.spread_bps.quantize(Decimal("0.0001")),
            "bid_depth_quote": top.bid_depth_quote, "ask_depth_quote": top.ask_depth_quote,
            "imbalance": top.imbalance.quantize(Decimal("0.000001")),
            "depth_levels": top.depth_levels, "ts": top.ts,
        }  # fmt: skip

    async def _on_candle(self, candle: Candle) -> None:
        await self._emit_candle(candle)
        if candle.complete:
            self._update_volatility(candle)
        if self.listener is not None:
            await self.listener.on_candle(candle)
        higher = self.agg5.add(candle)
        if higher is not None:
            await self._emit_candle(higher)
            if self.listener is not None:
                await self.listener.on_candle(higher)
        self._pending_repairs.update(self.builder.drain_repairs())

    async def _emit_candle(self, candle: Candle) -> None:
        self.sink.add_candle(candle)
        CANDLES_FINALIZED.labels(candle.interval, candle.source.value).inc()
        if candle.interval == "1m":
            self.health.last_candle_open_time = candle.open_time
        await self.publisher.publish(
            f"md.candle.{candle.interval}.{self.product}",
            {"open_time": candle.open_time, "open": candle.open, "high": candle.high,
             "low": candle.low, "close": candle.close, "volume": candle.volume,
             "trade_count": candle.trade_count, "source": candle.source.value,
             "complete": candle.complete, "realized_vol_1h": self.health.realized_vol_1h},
            latest_key=f"md:latest:candle.{candle.interval}:{self.product}", maxlen=20_000,
        )  # fmt: skip

    def _update_volatility(self, candle: Candle) -> None:
        # Indicator math (not accounting): floats are acceptable here.
        self._closes.append(float(candle.close))
        if len(self._closes) < 3:
            return
        closes = list(self._closes)
        rets = [math.log(b / a) for a, b in itertools.pairwise(closes) if a > 0]
        if len(rets) < 2:
            return
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
        self.health.realized_vol_1h = math.sqrt(var) * math.sqrt(MINUTES_PER_YEAR)

    def _throttle(self, key: str) -> bool:
        now = asyncio.get_running_loop().time()
        if now - self._last_pub.get(key, 0.0) >= self.cfg.publish_min_interval:
            self._last_pub[key] = now
            return True
        return False

    # ---------------------------------------------------------- periodic tasks
    def book_snapshot_row(self) -> dict[str, Any] | None:
        top = self.book.top(self.cfg.book_depth_levels)
        if top is None or top.ts is None or not self.health.is_live:
            return None
        n = self.cfg.book_snapshot_levels
        return {
            "exchange": self.exchange, "symbol": self.symbol, "ts": top.ts,
            "best_bid": top.best_bid, "best_ask": top.best_ask, "spread_bps": top.spread_bps,
            "bid_depth_quote": top.bid_depth_quote, "ask_depth_quote": top.ask_depth_quote,
            "imbalance": top.imbalance,
            "levels": {"bids": [[str(p), str(q)] for p, q in self.book.bids(n)],
                       "asks": [[str(p), str(q)] for p, q in self.book.asks(n)]},
        }  # fmt: skip

    async def _book_sampler(self, stop: asyncio.Event) -> None:
        last_ts: datetime | None = None
        while not await _sleep_or_stop(stop, self.cfg.book_snapshot_interval):
            row = self.book_snapshot_row()
            if row is not None and row["ts"] != last_ts:  # one row per distinct book state
                last_ts = row["ts"]
                self.sink.add_book_snapshot(row)

    async def _health_loop(self, stop: asyncio.Event) -> None:
        while not await _sleep_or_stop(stop, self.cfg.health_interval):
            await self.publisher.set_health(self.symbol, self.health.snapshot())

    async def run_repairs_once(self, now: datetime | None = None) -> int:
        if self.backfiller is None:
            return 0
        now = now or datetime.now(UTC)
        step = INTERVALS["1m"]
        ready = sorted(m for m in self._pending_repairs if m + step + self.cfg.repair_delay <= now)
        repaired = 0
        for lo, hi in group_contiguous(ready, step):
            try:
                if await self.backfiller.repair(self.symbol, "1m", lo, hi):
                    repaired += 1
                    for m in ready:
                        if lo <= m < hi:
                            self._pending_repairs.discard(m)
            except Exception as exc:  # DB down etc.: keep pending, retry next cycle
                log.warning("md_repair_cycle_failed", error=type(exc).__name__)
        return repaired

    async def scan_and_repair(self) -> int:
        """Catch holes the live builder cannot know about, e.g. minutes between the end of
        the startup backfill and the moment the stream became healthy."""
        if self.backfiller is None or not self.health.is_live:
            return 0
        try:
            return await self.backfiller.detect_and_repair(self.symbol, self.cfg.scan_lookback)
        except Exception as exc:
            log.warning("md_scan_repair_failed", error=type(exc).__name__)
            return 0

    async def _repair_loop(self, stop: asyncio.Event) -> None:
        cycle = 0
        while not await _sleep_or_stop(stop, self.cfg.repair_interval):
            await self.run_repairs_once()
            cycle += 1
            if cycle % self.cfg.scan_every_n_repairs == 0:
                await self.scan_and_repair()

    async def _verify_loop(self, stop: asyncio.Event) -> None:
        while not await _sleep_or_stop(stop, self.cfg.verify_interval):
            if self.backfiller is None or not self.health.is_live:
                continue
            try:
                await self.backfiller.verify_recent(self.symbol, self.cfg.verify_window)
            except (ExchangeError, Exception) as exc:
                log.warning("md_verify_failed", error=type(exc).__name__)

    async def _consume(self, stop: asyncio.Event) -> None:
        async for item in self.stream.events():
            await self.handle(item)
            if stop.is_set():
                break

    async def run(self, stop: asyncio.Event) -> None:
        tasks = [
            asyncio.create_task(self._consume(stop), name="md-consume"),
            asyncio.create_task(self._book_sampler(stop), name="md-book-sampler"),
            asyncio.create_task(self._health_loop(stop), name="md-health"),
            asyncio.create_task(self._repair_loop(stop), name="md-repair"),
            asyncio.create_task(self._verify_loop(stop), name="md-verify"),
        ]
        stopper = asyncio.create_task(stop.wait(), name="md-stop")
        try:
            done, _ = await asyncio.wait([*tasks, stopper], return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t is not stopper and t.exception() is not None:
                    log.error("md_task_crashed", task=t.get_name(), error=repr(t.exception()))
                    raise t.exception()  # type: ignore[misc]
        finally:
            self.stream.stop()
            for t in [*tasks, stopper]:
                t.cancel()
            await asyncio.gather(*tasks, stopper, return_exceptions=True)


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> bool:
    """Sleep up to ``seconds``; return True if stop was requested."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
        return True
    except TimeoutError:
        return False
