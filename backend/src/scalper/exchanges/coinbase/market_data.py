"""Coinbase ``MarketDataAdapter``: public WebSocket stream + public REST candles."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from scalper.core.money import to_decimal
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import ExchangeError
from scalper.exchanges.coinbase.adapter import to_exchange_symbol
from scalper.exchanges.coinbase.client import CoinbaseRestClient
from scalper.exchanges.coinbase.ws import CoinbaseMarketStream, ConnectFn, default_connect
from scalper.marketdata.models import INTERVALS, Candle, CandleSource, FeedItem

GRANULARITY = {"1m": "ONE_MINUTE", "5m": "FIVE_MINUTE", "15m": "FIFTEEN_MINUTE", "1h": "ONE_HOUR"}
MAX_CANDLES_PER_REQUEST = 350


def parse_rest_candle(symbol: str, interval: str, raw: dict[str, Any]) -> Candle:
    try:
        open_time = datetime.fromtimestamp(int(raw["start"]), UTC)
        o, h, lo, c, v = (
            to_decimal(str(raw[k])) for k in ("open", "high", "low", "close", "volume")
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise ExchangeError(f"malformed candle: {exc}") from None
    if not (lo <= min(o, c) and h >= max(o, c) and lo > 0 and v >= 0):
        raise ExchangeError(f"candle failed OHLC sanity check at {open_time.isoformat()}")
    # REST candles carry no trade count / quote volume / taker volume.
    return Candle(symbol, interval, open_time, o, h, lo, c, v, CandleSource.REST)


class CoinbaseMarketData:
    def __init__(
        self,
        *,
        environment: ExchangeEnvironment = ExchangeEnvironment.PRODUCTION,
        transport: httpx.AsyncBaseTransport | None = None,
        connect: ConnectFn = default_connect,
        rest_rate_per_sec: float = 5.0,
    ) -> None:
        self._rest = CoinbaseRestClient(
            environment, None, transport=transport, rate_per_sec=rest_rate_per_sec
        )
        self._connect = connect
        self._streams: list[CoinbaseMarketStream] = []

    def stream(self, symbols: Sequence[str]) -> AsyncIterator[FeedItem]:
        s = CoinbaseMarketStream(
            product_ids=tuple(to_exchange_symbol(x) for x in symbols), connect=self._connect
        )
        self._streams.append(s)
        return s.events()

    async def fetch_candles(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[Candle]:
        """Closed candles with ``start <= open_time < end``, oldest first (chunked)."""
        step = INTERVALS[interval]
        product = to_exchange_symbol(symbol)
        out: dict[datetime, Candle] = {}
        cursor = start
        while cursor < end:
            chunk_end = min(end, cursor + step * MAX_CANDLES_PER_REQUEST)
            data = await self._rest.get(
                f"/market/products/{product}/candles",
                {
                    "start": int(cursor.timestamp()),
                    # Coinbase treats `end` inclusively; stop one bucket early.
                    "end": int((chunk_end - step).timestamp()),
                    "granularity": GRANULARITY[interval],
                    "limit": MAX_CANDLES_PER_REQUEST,
                },
                auth=False,
            )
            for raw in data.get("candles", []):
                candle = parse_rest_candle(symbol, interval, raw)
                if start <= candle.open_time < end:
                    out[candle.open_time] = candle
            cursor = chunk_end
        return [out[k] for k in sorted(out)]

    async def close(self) -> None:
        for s in self._streams:
            s.stop()
        await self._rest.close()


def expected_open_times(start: datetime, end: datetime, interval: str) -> list[datetime]:
    step: timedelta = INTERVALS[interval]
    times, t = [], start
    while t < end:
        times.append(t)
        t += step
    return times
