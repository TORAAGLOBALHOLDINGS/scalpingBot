"""Fixed-window rate limiting (Redis in deployment, in-memory for tests).

Failure policy: if Redis is unavailable the limiter FAILS OPEN and logs an
error. Brute force against login is still bounded by Argon2 cost and the
per-account lockout stored in PostgreSQL.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from scalper.core.logging import get_logger

log = get_logger("ratelimit")


@dataclass(frozen=True, slots=True)
class Limit:
    name: str
    max_requests: int
    window_seconds: int


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    remaining: int
    retry_after: int


class RateLimiter(Protocol):
    async def hit(self, limit: Limit, key: str) -> Decision: ...


class RedisRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hit(self, limit: Limit, key: str) -> Decision:
        window = int(time.time() // limit.window_seconds)
        rkey = f"rl:{limit.name}:{key}:{window}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(rkey)
                pipe.expire(rkey, limit.window_seconds + 1)
                count, _ = await pipe.execute()
        except (RedisError, OSError) as exc:
            log.error("rate_limiter_unavailable", limit=limit.name, error=type(exc).__name__)
            return Decision(True, limit.max_requests, 0)
        count = int(count)
        retry_after = limit.window_seconds - int(time.time() % limit.window_seconds)
        return Decision(
            count <= limit.max_requests, max(0, limit.max_requests - count), retry_after
        )


class MemoryRateLimiter:
    """Single-process limiter for tests and local runs without Redis."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._counts: dict[str, int] = defaultdict(int)
        self._clock = clock

    async def hit(self, limit: Limit, key: str) -> Decision:
        now = self._clock()
        window = int(now // limit.window_seconds)
        k = f"{limit.name}:{key}:{window}"
        self._counts[k] += 1
        count = self._counts[k]
        retry_after = limit.window_seconds - int(now % limit.window_seconds)
        return Decision(
            count <= limit.max_requests, max(0, limit.max_requests - count), retry_after
        )


# Policy table
LOGIN_IP = Limit("login_ip", 20, 60)
LOGIN_EMAIL = Limit("login_email", 5, 60)
REGISTER_IP = Limit("register_ip", 5, 3600)
PASSWORD_RESET_IP = Limit("pwreset_ip", 5, 3600)
PASSWORD_RESET_EMAIL = Limit("pwreset_email", 3, 3600)
VERIFY_IP = Limit("verify_ip", 20, 3600)
REFRESH_IP = Limit("refresh_ip", 60, 60)
MFA_USER = Limit("mfa_user", 10, 300)
EXCHANGE_CONNECT_USER = Limit("exchange_connect_user", 10, 3600)
EXCHANGE_BALANCE_USER = Limit("exchange_balance_user", 30, 60)
