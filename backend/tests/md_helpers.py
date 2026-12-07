"""Shared helpers for market-data tests."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from scalper.domain.enums import Side
from scalper.marketdata.models import TradeEvent

FIXTURE = Path(__file__).parent / "fixtures" / "coinbase_ws_btcusd.json"
T0 = datetime(2026, 12, 7, 5, 0, 0, tzinfo=UTC)


def recorded_messages() -> list[dict[str, Any]]:
    return json.loads(FIXTURE.read_text())["messages"]  # type: ignore[no-any-return]


def trade(
    seconds: float, price: str, size: str = "0.01", tid: str | None = None,
    maker: Side = Side.SELL, base: datetime = T0,
) -> TradeEvent:  # fmt: skip
    ts = base + timedelta(seconds=seconds)
    return TradeEvent("BTC/USD", tid or f"t{seconds}", Decimal(price), Decimal(size), maker, ts)


def at(seconds: float, base: datetime = T0) -> datetime:
    return base + timedelta(seconds=seconds)


class FakeConnection:
    """Scripted WebSocket: yields queued raw messages, then blocks (or raises)."""

    def __init__(self, messages: Iterable[str | dict[str, Any]], *, then: str = "block") -> None:
        self._queue = [m if isinstance(m, str) else json.dumps(m) for m in messages]
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self._then = then

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        import asyncio

        if self._queue:
            return self._queue.pop(0)
        if self._then == "close":
            raise ConnectionError("server closed")
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def close(self) -> None:
        self.closed = True


def envelope(seq: int, channel: str, events: list[dict[str, Any]], ts: str) -> dict[str, Any]:
    return {"channel": channel, "timestamp": ts, "sequence_num": seq, "events": events}
