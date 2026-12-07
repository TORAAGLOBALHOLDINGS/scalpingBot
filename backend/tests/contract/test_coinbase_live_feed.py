"""Live Coinbase market-data contract test (network; opt-in).

COINBASE_CONTRACT_TESTS=1 uv run pytest tests/contract -k live_feed
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest

from scalper.exchanges.coinbase.market_data import CoinbaseMarketData
from scalper.marketdata.models import FeedHealthy, HeartbeatEvent, TradeEvent
from scalper.marketdata.publisher import MemoryPublisher
from scalper.marketdata.service import MarketDataConfig, MarketDataService
from scalper.marketdata.writer import MemorySink

pytestmark = [
    pytest.mark.exchange,
    pytest.mark.skipif(
        os.environ.get("COINBASE_CONTRACT_TESTS") != "1", reason="COINBASE_CONTRACT_TESTS=1 not set"
    ),
]

SECONDS = float(os.environ.get("COINBASE_LIVE_SECONDS", "12"))


async def test_live_feed_reaches_live_state_with_sane_book() -> None:
    md = CoinbaseMarketData()
    stream = md.stream(["BTC/USD"])
    sink, pub = MemorySink(), MemoryPublisher()
    svc = MarketDataService("BTC/USD", "coinbase", stream, sink, pub, None,
                            MarketDataConfig(publish_min_interval=0))  # fmt: skip
    seen = {"healthy": 0, "heartbeats": 0, "trades": 0}

    async def consume() -> None:
        async for item in stream.events():
            await svc.handle(item)
            if isinstance(item, FeedHealthy):
                seen["healthy"] += 1
            elif isinstance(item, HeartbeatEvent):
                seen["heartbeats"] += 1
            elif isinstance(item, TradeEvent):
                seen["trades"] += 1

    task = asyncio.create_task(consume())
    await asyncio.sleep(SECONDS)
    stream.stop()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await md.close()

    assert seen["healthy"] == 1, "feed never became healthy"
    assert svc.health.reconnects == 0
    assert seen["heartbeats"] >= SECONDS / 2
    assert seen["trades"] >= 100  # 100-trade snapshot + live trades
    top = svc.book.top(10)
    assert top is not None and top.best_bid < top.best_ask
    assert top.spread_bps < 50
    bids, asks = svc.book.depth
    assert bids > 1000 and asks > 1000  # full-depth snapshot applied
    assert pub.on("md.book.BTC-USD") and pub.on("md.ticker.BTC-USD")


async def test_rest_candles_last_hour() -> None:
    md = CoinbaseMarketData()
    end = datetime.now(UTC).replace(second=0, microsecond=0)
    candles = await md.fetch_candles("BTC/USD", "1m", end - timedelta(hours=1), end)
    await md.close()
    assert len(candles) >= 50  # BTC-USD trades nearly every minute
    assert all(c.low <= c.open <= c.high for c in candles)
