"""Shared async Redis client."""

from __future__ import annotations

from redis.asyncio import Redis
from redis.maint_notifications import MaintNotificationsConfig

from scalper.core.config import get_settings

_client: Redis | None = None


def get_redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(
            get_settings().redis_url,
            decode_responses=True,
            socket_timeout=5.0,
            socket_connect_timeout=5.0,
            max_connections=32,
            health_check_interval=30,
            maint_notifications_config=MaintNotificationsConfig(enabled=False),
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
    _client = None
