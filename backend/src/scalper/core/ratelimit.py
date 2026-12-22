"""Fixed-window rate limiting (Redis in deployment, in-memory for tests).

Failure policy: if Redis is unavailable the limiter FAILS OPEN and logs an
error. Brute force against login is still bounded by Argon2 cost and the
per-account lockout stored in PostgreSQL.
"""

from __future__ import annotations

import time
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
    def __init__(self, redis: Redis, *, fallback: MemoryRateLimiter | None = None) -> None:
        self._redis = redis
        self._fallback = fallback or MemoryRateLimiter()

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
            return await self._fallback.hit(limit, key)
        count = int(count)
        retry_after = limit.window_seconds - int(time.time() % limit.window_seconds)
        return Decision(
            count <= limit.max_requests, max(0, limit.max_requests - count), retry_after
        )


class MemoryRateLimiter:
    """Bounded single-process limiter for tests, local runs, and Redis-outage fallback."""

    def __init__(
        self,
        clock: Callable[[], float] = time.time,
        *,
        max_entries: int = 10_000,
    ) -> None:
        self._counts: dict[str, tuple[int, float]] = {}
        self._clock = clock
        self._max_entries = max_entries

    def _evict_expired(self, now: float) -> None:
        expired = [k for k, (_, exp) in self._counts.items() if exp <= now]
        for k in expired:
            self._counts.pop(k, None)
        if len(self._counts) >= self._max_entries:
            # Drop oldest-expiring entries if still at capacity.
            for k, _ in sorted(self._counts.items(), key=lambda kv: kv[1][1])[
                : max(1, self._max_entries // 4)
            ]:
                self._counts.pop(k, None)

    async def hit(self, limit: Limit, key: str) -> Decision:
        now = self._clock()
        window = int(now // limit.window_seconds)
        k = f"{limit.name}:{key}:{window}"
        prev_count, exp = self._counts.get(k, (0, (window + 1) * float(limit.window_seconds)))
        if k not in self._counts and len(self._counts) >= self._max_entries:
            self._evict_expired(now)
        count = prev_count + 1
        self._counts[k] = (count, exp)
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
PASSWORD_CHANGE_USER = Limit("pwchange_user", 5, 300)
VERIFY_IP = Limit("verify_ip", 20, 3600)
REFRESH_IP = Limit("refresh_ip", 60, 60)
MFA_USER = Limit("mfa_user", 10, 300)
EXCHANGE_CONNECT_USER = Limit("exchange_connect_user", 10, 3600)
EXCHANGE_BALANCE_USER = Limit("exchange_balance_user", 30, 60)
BACKTEST_USER = Limit("backtest_user", 10, 60)
AI_RETRAIN_USER = Limit("ai_retrain_user", 5, 300)
AI_PROVIDER_MUTATE_USER = Limit("ai_provider_mutate_user", 20, 3600)
AI_PROVIDER_TEST_USER = Limit("ai_provider_test_user", 15, 300)
AI_AGENT_MUTATE_USER = Limit("ai_agent_mutate_user", 60, 3600)
AI_AGENT_ANALYZE_USER = Limit("ai_agent_analyze_user", 30, 60)
