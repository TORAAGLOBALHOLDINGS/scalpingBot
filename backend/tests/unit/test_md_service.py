"""MarketDataService wiring: replay recorded feed through book/candles/health/publish."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from scalper.exchanges.coinbase.ws import parse_message
from scalper.marketdata.models import (
    BookEvent,
    BookLevel,
    BookSide,
    ClockTick,
    FeedConnected,
    FeedDisconnected,
    FeedHealthy,
)
from scalper.marketdata.publisher import MemoryPublisher
from scalper.marketdata.service import MarketDataConfig, MarketDataService
from scalper.marketdata.writer import MemorySink
from tests.md_helpers import T0, at, recorded_messages, trade


class StubStream:
    def __init__(self) -> None:
        self.resyncs: list[str] = []
        self.stopped = False

    def events(self) -> Any:
        raise NotImplementedError

    def request_resync(self, reason: str) -> None:
        self.resyncs.append(reason)

    def stop(self) -> None:
        self.stopped = True


def service() -> tuple[MarketDataService, MemorySink, MemoryPublisher, StubStream]:
    sink, pub, stream = MemorySink(), MemoryPublisher(), StubStream()
    svc = MarketDataService("BTC/USD", "coinbase", stream, sink, pub, None,
                            MarketDataConfig(publish_min_interval=0))  # fmt: skip
    return svc, sink, pub, stream


async def replay(svc: MarketDataService) -> None:
    await svc.handle(FeedConnected(T0))
    healthy_sent = False
    pending = {"l2", "trades"}
    for m in recorded_messages():
        parsed = parse_message(m, frozenset({"BTC-USD"}))
        for ev in parsed.events:
            await svc.handle(ev)
        pending -= parsed.snapshot_kinds
        if not pending and not healthy_sent:
            healthy_sent = True
            await svc.handle(FeedHealthy(parsed.ts))


async def test_replay_builds_book_publishes_and_goes_live() -> None:
    svc, sink, pub, _ = service()
    await replay(svc)
    assert svc.health.is_live
    assert svc.book.top() is not None
    assert len(sink.trades) > 100
    book_msgs = pub.on("md.book.BTC-USD")
    assert book_msgs and float(book_msgs[-1]["spread_bps"]) >= 0
    assert pub.on("md.ticker.BTC-USD")
    assert "md:latest:book:BTC-USD" in pub.latest
    row = svc.book_snapshot_row()
    assert row is not None and len(row["levels"]["bids"]) == 20


async def test_candles_finalized_persisted_and_published() -> None:
    svc, sink, pub, _ = service()
    await svc.handle(FeedHealthy(at(-120)))
    await svc.handle(ClockTick(at(-60)))
    for i in range(5):
        await svc.handle(trade(60 * i + 10, str(100 + i), tid=f"x{i}"))
    await svc.handle(ClockTick(at(5 * 60 + 3)))
    ones = [c for c in sink.candles if c.interval == "1m" and c.open_time >= T0]
    assert len(ones) == 5
    fives = [c for c in sink.candles if c.interval == "5m"]
    assert len(fives) == 1 and fives[0].complete
    assert len(pub.on("md.candle.1m.BTC-USD")) >= 5
    assert pub.on("md.candle.5m.BTC-USD")[0]["complete"] is True
    assert svc.health.last_candle_open_time == at(240)


async def test_volatility_computed_from_complete_candles() -> None:
    svc, _, _, _ = service()
    await svc.handle(FeedHealthy(at(-120)))
    await svc.handle(ClockTick(at(-60)))
    for i, p in enumerate(["100", "101", "99", "102", "100"]):
        await svc.handle(trade(60 * i + 10, p, tid=f"v{i}"))
    await svc.handle(ClockTick(at(5 * 60 + 3)))
    assert svc.health.realized_vol_1h is not None and svc.health.realized_vol_1h > 0


async def test_book_integrity_failure_requests_resync() -> None:
    svc, _, _, stream = service()

    def lvl(side: BookSide, price: int) -> BookLevel:
        return BookLevel(side, Decimal(price), Decimal(1))

    snapshot = (lvl(BookSide.BID, 100), lvl(BookSide.ASK, 101))
    await svc.handle(BookEvent("BTC/USD", True, snapshot, T0))
    for _ in range(5):  # persistent crossed book
        await svc.handle(BookEvent("BTC/USD", False, (lvl(BookSide.BID, 105),), T0))
    assert stream.resyncs == ["book_integrity"]
    assert svc.health.book_resyncs == 1


async def test_disconnect_resets_book_and_queues_repairs() -> None:
    svc, _, _, _ = service()
    await replay(svc)
    await svc.handle(FeedDisconnected("sequence_gap", svc.health.last_exchange_ts or T0))
    assert not svc.book.initialized
    assert svc.health.state.value == "disconnected" and svc.health.reconnects == 1
    assert svc.book_snapshot_row() is None


async def test_repairs_wait_for_rest_availability() -> None:
    svc, _, _, _ = service()

    class FakeBackfiller:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, Any]] = []

        async def repair(self, symbol: str, interval: str, lo: Any, hi: Any) -> bool:
            self.calls.append((lo, hi))
            return True

    bf = FakeBackfiller()
    svc.backfiller = bf  # type: ignore[assignment]
    svc._pending_repairs = {T0, at(60), at(180)}
    assert await svc.run_repairs_once(now=T0 + timedelta(seconds=90)) == 0
    assert await svc.run_repairs_once(now=at(600)) == 2
    assert bf.calls == [(T0, at(120)), (at(180), at(240))]
    assert svc._pending_repairs == set()


async def test_periodic_scan_repairs_holes_only_when_live() -> None:
    svc, _, _, _ = service()

    class FakeBackfiller:
        calls = 0

        async def detect_and_repair(self, symbol: str, lookback: Any) -> int:
            FakeBackfiller.calls += 1
            return 1

    svc.backfiller = FakeBackfiller()  # type: ignore[assignment]
    assert await svc.scan_and_repair() == 0  # not live yet
    await svc.handle(FeedHealthy(T0))
    assert await svc.scan_and_repair() == 1 and FakeBackfiller.calls == 1
