"""Distributed Redis symbol lease manager for high-availability ``engine`` replicas.

Prevents duplicate bot supervision across active/standby ``engine`` replicas:
* Each replica tries ``acquire_or_renew(exchange, symbol)`` on every supervisor sync tick.
* Only the replica holding ``engine:lease:{exchange}:{product}`` loads and runs ``BotSupervisor``
  runners for that symbol.
* Standby replicas keep ``0`` local bot runners loaded; if a previously active replica loses its
  lease, it shuts down its local runners *without* canceling open exchange orders so the new
  lease holder takes over seamlessly on its next ``sync_once()`` cycle.
"""

from __future__ import annotations

import os
import socket
import time
import uuid
from typing import Any, Protocol

from scalper.core.logging import get_logger

log = get_logger("engine.lease")

_LUA_ACQUIRE_OR_RENEW = """
local cur = redis.call("GET", KEYS[1])
if not cur then
    redis.call("SET", KEYS[1], ARGV[1], "PX", ARGV[2])
    return 1
elseif cur == ARGV[1] then
    redis.call("PEXPIRE", KEYS[1], ARGV[2])
    return 1
else
    return 0
end
"""

_LUA_RELEASE = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


def lease_key(exchange: str, symbol: str) -> str:
    product = symbol.upper().replace("/", "-")
    return f"engine:lease:{exchange.lower()}:{product}"


def default_holder_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class LeaseStoreProtocol(Protocol):
    async def acquire_or_renew_key(self, key: str, holder_id: str, ttl_ms: int) -> bool: ...
    async def release_key(self, key: str, holder_id: str) -> bool: ...
    async def current_holder(self, key: str) -> str | None: ...


class RedisLeaseStore:
    """Atomic Lua-backed Redis lease store."""

    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def acquire_or_renew_key(self, key: str, holder_id: str, ttl_ms: int) -> bool:
        res = await self._redis.eval(_LUA_ACQUIRE_OR_RENEW, 1, key, holder_id, str(ttl_ms))
        return bool(int(res))

    async def release_key(self, key: str, holder_id: str) -> bool:
        res = await self._redis.eval(_LUA_RELEASE, 1, key, holder_id)
        return bool(int(res))

    async def current_holder(self, key: str) -> str | None:
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return raw.decode() if isinstance(raw, bytes) else str(raw)


class InMemoryLeaseStore:
    """Deterministic in-memory lease store with injectable clock for failover tests."""

    def __init__(self, *, clock: Any | None = None) -> None:
        self._clock = clock or time.monotonic
        self._leases: dict[str, tuple[str, float]] = {}

    def _now(self) -> float:
        return float(self._clock())

    def _purge_if_expired(self, key: str) -> None:
        entry = self._leases.get(key)
        if entry is not None and entry[1] <= self._now():
            self._leases.pop(key, None)

    async def acquire_or_renew_key(self, key: str, holder_id: str, ttl_ms: int) -> bool:
        self._purge_if_expired(key)
        entry = self._leases.get(key)
        exp = self._now() + (ttl_ms / 1000.0)
        if entry is None or entry[0] == holder_id:
            self._leases[key] = (holder_id, exp)
            return True
        return False

    async def release_key(self, key: str, holder_id: str) -> bool:
        self._purge_if_expired(key)
        entry = self._leases.get(key)
        if entry is not None and entry[0] == holder_id:
            self._leases.pop(key, None)
            return True
        return False

    async def current_holder(self, key: str) -> str | None:
        self._purge_if_expired(key)
        entry = self._leases.get(key)
        return entry[0] if entry is not None else None


class SymbolLeaseManager:
    """Coordinates exclusive per-symbol supervision ownership across engine replicas."""

    def __init__(
        self,
        store: LeaseStoreProtocol,
        *,
        holder_id: str | None = None,
        ttl_ms: int = 15000,
        fail_open_on_error: bool = True,
    ) -> None:
        self.store = store
        self.holder_id = holder_id or default_holder_id()
        self.ttl_ms = ttl_ms
        self.fail_open_on_error = fail_open_on_error

    async def acquire_or_renew(self, exchange: str, symbol: str) -> bool:
        key = lease_key(exchange, symbol)
        try:
            return await self.store.acquire_or_renew_key(key, self.holder_id, self.ttl_ms)
        except Exception as exc:
            log.warning(
                "engine_lease_error",
                key=key,
                holder=self.holder_id,
                fail_open=self.fail_open_on_error,
                error=type(exc).__name__,
            )
            return self.fail_open_on_error

    async def release(self, exchange: str, symbol: str) -> bool:
        key = lease_key(exchange, symbol)
        try:
            return await self.store.release_key(key, self.holder_id)
        except Exception as exc:
            log.debug("engine_lease_release_failed", key=key, error=type(exc).__name__)
            return False
