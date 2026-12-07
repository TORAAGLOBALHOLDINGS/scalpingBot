"""Publish market data to Redis Streams (consumed by strategy engine and API/SSE).

Streams (approximate MAXLEN trimming):
  md.trades.<PRODUCT>        every trade
  md.ticker.<PRODUCT>        throttled ticker
  md.book.<PRODUCT>          throttled top-of-book + depth metrics
  md.candle.1m.<PRODUCT>     finalized 1 m candles
  md.candle.5m.<PRODUCT>     finalized 5 m candles
  md.health                  feed health (all products)
Keys:
  md:latest:<kind>:<PRODUCT> latest JSON payload per kind
  md:health:<PRODUCT>        health JSON, TTL 15 s (absent = engine not running)

Redis is a distribution layer, not the system of record: failures are logged and
counted but never stop ingestion (PostgreSQL persistence continues).
"""

from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import Any, Protocol

from prometheus_client import Counter
from redis.asyncio import Redis
from redis.exceptions import RedisError

from scalper.core.logging import get_logger
from scalper.core.money import plain

log = get_logger("marketdata.publisher")

PUBLISH_ERRORS = Counter("scalper_md_publish_errors_total", "Redis publish failures")
HEALTH_TTL_SECONDS = 15
LOG_EVERY_SECONDS = 30.0
_last_logged: dict[str, float] = {}


def _log_throttled(event: str, **kw: Any) -> None:
    """Redis outages would otherwise log on every message; log at most every 30 s."""
    now = time.monotonic()
    if now - _last_logged.get(event, -LOG_EVERY_SECONDS) >= LOG_EVERY_SECONDS:
        _last_logged[event] = now
        log.warning(event, **kw)


def product_key(symbol: str) -> str:
    return symbol.replace("/", "-")


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return plain(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def encode(payload: dict[str, Any]) -> str:
    return json.dumps({k: _jsonable(v) for k, v in payload.items()}, separators=(",", ":"))


class Publisher(Protocol):
    async def publish(self, stream: str, payload: dict[str, Any], *, latest_key: str | None = None,
                      maxlen: int = 10_000) -> None: ...  # fmt: skip
    async def set_health(self, symbol: str, payload: dict[str, Any]) -> None: ...


class RedisPublisher:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def publish(
        self, stream: str, payload: dict[str, Any], *, latest_key: str | None = None,
        maxlen: int = 10_000,
    ) -> None:  # fmt: skip
        data = encode(payload)
        try:
            async with self.redis.pipeline(transaction=False) as pipe:
                pipe.xadd(stream, {"data": data}, maxlen=maxlen, approximate=True)
                if latest_key:
                    pipe.set(latest_key, data, ex=3600)
                await pipe.execute()
        except (RedisError, OSError) as exc:
            PUBLISH_ERRORS.inc()
            _log_throttled("md_publish_failed", stream=stream, error=type(exc).__name__)

    async def set_health(self, symbol: str, payload: dict[str, Any]) -> None:
        data = encode(payload)
        try:
            async with self.redis.pipeline(transaction=False) as pipe:
                pipe.set(f"md:health:{product_key(symbol)}", data, ex=HEALTH_TTL_SECONDS)
                pipe.xadd("md.health", {"data": data}, maxlen=1_000, approximate=True)
                await pipe.execute()
        except (RedisError, OSError) as exc:
            PUBLISH_ERRORS.inc()
            _log_throttled("md_health_publish_failed", error=type(exc).__name__)


class MemoryPublisher:
    """Test double."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, Any]]] = []
        self.latest: dict[str, dict[str, Any]] = {}
        self.health: dict[str, dict[str, Any]] = {}

    async def publish(
        self, stream: str, payload: dict[str, Any], *, latest_key: str | None = None,
        maxlen: int = 10_000,
    ) -> None:  # fmt: skip
        decoded = json.loads(encode(payload))
        self.messages.append((stream, decoded))
        if latest_key:
            self.latest[latest_key] = decoded

    async def set_health(self, symbol: str, payload: dict[str, Any]) -> None:
        self.health[symbol] = json.loads(encode(payload))

    def on(self, stream: str) -> list[dict[str, Any]]:
        return [p for s, p in self.messages if s == stream]
