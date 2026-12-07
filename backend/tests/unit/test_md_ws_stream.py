"""Self-healing WS stream: reconnection, sequence gaps, staleness, resync."""

from __future__ import annotations

import asyncio

import pytest

from scalper.exchanges.coinbase.ws import Backoff, CoinbaseMarketStream
from scalper.marketdata.models import (
    FeedConnected,
    FeedDisconnected,
    FeedHealthy,
    FeedItem,
    TradeEvent,
)
from tests.md_helpers import FakeConnection, envelope, recorded_messages

TS = "2026-12-07T05:00:00.000000Z"


def stream_with(connections: list[FakeConnection], **kw: object) -> CoinbaseMarketStream:
    conns = iter(connections)

    async def connect(url: str) -> FakeConnection:
        try:
            return next(conns)
        except StopIteration:
            raise OSError("no more scripted connections") from None

    async def no_sleep(_: float) -> None:
        return None

    return CoinbaseMarketStream(("BTC-USD",), connect=connect, sleep=no_sleep, **kw)  # type: ignore[arg-type]


async def collect(stream: CoinbaseMarketStream, until: int, limit_s: float = 5) -> list[FeedItem]:
    """Collect items until ``until`` FeedDisconnected items were seen (or timeout)."""
    items: list[FeedItem] = []

    async def run() -> None:
        disconnects = 0
        async for item in stream.events():
            items.append(item)
            if isinstance(item, FeedDisconnected):
                disconnects += 1
                if disconnects >= until:
                    stream.stop()
                    return

    await asyncio.wait_for(run(), limit_s)
    return items


async def test_subscribes_to_all_channels_and_becomes_healthy() -> None:
    conn = FakeConnection(recorded_messages(), then="close")
    items = await collect(stream_with([conn]), until=1)
    assert [m["channel"] for m in conn.sent] == ["heartbeats", "level2", "market_trades", "ticker"]
    assert all(m["product_ids"] == ["BTC-USD"] for m in conn.sent)
    assert isinstance(items[0], FeedConnected)
    healthy_idx = next(i for i, x in enumerate(items) if isinstance(x, FeedHealthy))
    assert any(isinstance(x, TradeEvent) for x in items[:healthy_idx])  # snapshot trades first
    assert isinstance(items[-1], FeedDisconnected)
    assert conn.closed


async def test_sequence_gap_triggers_reconnect_with_fresh_connection() -> None:
    msgs = recorded_messages()[:10]
    gapped = msgs[:5] + msgs[6:]  # drop seq 5
    first, second = FakeConnection(gapped), FakeConnection(msgs, then="close")
    items = await collect(stream_with([first, second]), until=2)
    disconnects = [x for x in items if isinstance(x, FeedDisconnected)]
    assert disconnects[0].reason.startswith("sequence_gap:5->6")
    assert sum(isinstance(x, FeedConnected) for x in items) == 2
    assert first.closed and second.sent  # resubscribed on the new connection


async def test_stale_feed_triggers_reconnect() -> None:
    conn = FakeConnection([envelope(0, "heartbeats", [{"heartbeat_counter": 1}], TS)])
    items = await collect(stream_with([conn], stale_after=0.05), until=1)
    assert next(x for x in items if isinstance(x, FeedDisconnected)).reason == "stale"


async def test_connect_failure_backs_off_and_reports() -> None:
    items = await collect(stream_with([]), until=2)
    reasons = [x.reason for x in items if isinstance(x, FeedDisconnected)]
    assert reasons == ["network:OSError", "network:OSError"]


async def test_too_many_invalid_messages_reconnects() -> None:
    conn = FakeConnection(["not json"] * 5)
    items = await collect(stream_with([conn]), until=1)
    assert next(x for x in items if isinstance(x, FeedDisconnected)).reason == "too_many_invalid"


async def test_server_error_reconnects() -> None:
    conn = FakeConnection([{"type": "error", "message": "boom"}])
    items = await collect(stream_with([conn]), until=1)
    assert next(x for x in items if isinstance(x, FeedDisconnected)).reason.startswith(
        "server_error"
    )


async def test_resync_request_forces_reconnect() -> None:
    msgs = recorded_messages()
    stream = stream_with([FakeConnection(msgs), FakeConnection([], then="close")])
    items: list[FeedItem] = []

    async def run() -> None:
        async for item in stream.events():
            items.append(item)
            if isinstance(item, FeedHealthy):
                stream.request_resync("book_integrity")
            if isinstance(item, FeedDisconnected):
                stream.stop()
                return

    await asyncio.wait_for(run(), 5)
    assert next(x for x in items if isinstance(x, FeedDisconnected)).reason == (
        "resync:book_integrity"
    )


@pytest.mark.parametrize("attempts", [0, 3, 10])
def test_backoff_bounds_and_reset(attempts: int) -> None:
    b = Backoff(base=0.5, factor=2, maximum=30)
    delays = [b.next_delay() for _ in range(attempts + 1)]
    cap = min(30, 0.5 * 2**attempts)
    assert cap / 2 <= delays[-1] <= cap
    b.connection_lasted(120)
    assert b.attempt == 0
