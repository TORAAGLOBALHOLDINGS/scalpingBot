import pytest
from fakeredis import FakeAsyncRedis
from redis.exceptions import ConnectionError as RedisConnectionError

from scalper.core.ratelimit import Limit, MemoryRateLimiter, RedisRateLimiter

LIMIT = Limit("t", 3, 60)


async def test_memory_limiter_blocks_after_max() -> None:
    lim = MemoryRateLimiter()
    results = [(await lim.hit(LIMIT, "k")).allowed for _ in range(5)]
    assert results == [True, True, True, False, False]
    assert (await lim.hit(LIMIT, "other")).allowed  # keys are independent


async def test_redis_limiter_blocks_after_max() -> None:
    lim = RedisRateLimiter(FakeAsyncRedis())
    decisions = [await lim.hit(LIMIT, "k") for _ in range(4)]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert decisions[-1].retry_after > 0
    assert decisions[0].remaining == 2


async def test_redis_limiter_fails_open_on_outage() -> None:
    class Broken(FakeAsyncRedis):  # type: ignore[misc]
        def pipeline(self, *a: object, **k: object):  # type: ignore[no-untyped-def]
            raise RedisConnectionError("down")

    lim = RedisRateLimiter(Broken())
    assert (await lim.hit(LIMIT, "k")).allowed


@pytest.mark.parametrize("n", [1, 3])
async def test_remaining_counts_down(n: int) -> None:
    lim = MemoryRateLimiter()
    d = None
    for _ in range(n):
        d = await lim.hit(LIMIT, "x")
    assert d is not None and d.remaining == LIMIT.max_requests - n
