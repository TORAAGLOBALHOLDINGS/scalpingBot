"""Batch 4 unit tests:
1. Inline secret-value log redaction (PEM keys, Bearer tokens, DSN passwords, otpauth secrets).
2. Single-use hashed MFA recovery code generation, constant-time consumption, and replay rejection.
3. Multi-replica ``SymbolLeaseManager`` + ``BotSupervisor`` failover chaos test.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

from scalper.core.logging import redact_processor, redact_string
from scalper.db.models import Bot
from scalper.domain.enums import BotStatus, TradingMode
from scalper.engine.lease import InMemoryLeaseStore, SymbolLeaseManager
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.supervisor import BotSupervisor, _ManagedBot
from scalper.security.totp import consume_recovery_code, generate_recovery_codes


def test_log_redactor_scrubs_inline_pem_bearer_dsn_and_otpauth_secrets() -> None:
    pem_sample = (
        "Failed loading signer for "
        "-----BEGIN EC PRIVATE KEY-----\n"
        "MHcCAQEEII8fakeKeyMaterial0123456789abcdef==\n"
        "-----END EC PRIVATE KEY-----"
    )
    assert "***REDACTED***" in redact_string(pem_sample)
    assert "MHcCAQEE" not in redact_string(pem_sample)

    event: dict[str, Any] = {
        "event": "upstream_error",
        "detail": "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.supersecret",
        "nested": {
            "db": "postgresql+asyncpg://scalper:TopSecretDbPass!99@db.internal:5432/scalper",
            "redis": "redis://:SuperRedisSecret42@redis.internal:6379/0",
            "uri_list": [
                "otpauth://totp/Scalper:trader@example.com?secret=JBSWY3DPEHPK3PXP&issuer=Scalper"
            ],
        },
        "api_secret": "raw-secret",
    }
    cleaned = redact_processor(None, "error", event)
    dumped = str(cleaned)

    assert cleaned["api_secret"] == "***REDACTED***"
    assert "supersecret" not in dumped
    assert "TopSecretDbPass" not in dumped
    assert "SuperRedisSecret42" not in dumped
    assert "JBSWY3DPEHPK3PXP" not in dumped
    assert "Bearer ***REDACTED***" in cleaned["detail"]
    assert "secret=***REDACTED***" in cleaned["nested"]["uri_list"][0]


def test_mfa_recovery_codes_generate_eight_unique_and_consume_single_use() -> None:
    codes, hashes = generate_recovery_codes()
    assert len(codes) == 8
    assert len(hashes) == 8
    assert len(set(codes)) == 8
    assert len(set(hashes)) == 8
    for code, digest in zip(codes, hashes, strict=True):
        assert len(code) == 9 and code[4] == "-"
        assert code.replace("-", "") not in digest

    first_code = codes[0]
    # Case- and hyphen-insensitive consumption succeeds once
    remaining = consume_recovery_code(first_code.lower().replace("-", ""), hashes)
    assert remaining is not None
    assert len(remaining) == 7

    # Replay of the consumed code MUST fail
    assert consume_recovery_code(first_code, remaining) is None

    # Second distinct code still works against remaining hashes
    remaining_after_second = consume_recovery_code(codes[1], remaining)
    assert remaining_after_second is not None
    assert len(remaining_after_second) == 6


@dataclass
class _StubRunner:
    bot_id: uuid.UUID
    cancel_calls: int = 0

    async def cancel_all_open_orders(self, _db: Any, *, reason: str = "") -> int:
        self.cancel_calls += 1
        return 0

    async def on_trade(self, _db: Any, _ev: Any) -> list[Any]:
        return []

    async def on_book(self, _db: Any, _now: datetime | None = None) -> None:
        return None

    async def on_candle(self, _db: Any, _candle: Any, *, now: datetime | None = None) -> None:
        return None


class _FakeScalarResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> list[Any]:
        return self._rows


class _FakeDb:
    def __init__(self, bots: dict[uuid.UUID, Bot]) -> None:
        self._bots = bots

    async def __aenter__(self) -> _FakeDb:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def execute(self, _stmt: Any) -> _FakeScalarResult:
        running = [b for b in self._bots.values() if b.status is BotStatus.RUNNING]
        return _FakeScalarResult(running)

    async def get(self, model: Any, ident: Any) -> Any:
        if model is Bot:
            return self._bots.get(ident)
        return None


@pytest.mark.asyncio
async def test_two_replica_symbol_lease_failover_prevents_duplicate_bot_supervision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scalper.marketdata import store as md_store

    async def _empty_candles(*_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    monkeypatch.setattr(md_store, "load_candles", _empty_candles)

    now_mono = [100.0]
    lease_store = InMemoryLeaseStore(clock=lambda: now_mono[0])

    bot_id = uuid.uuid4()
    bot = Bot(
        id=bot_id,
        user_id=uuid.uuid4(),
        strategy_id=uuid.uuid4(),
        active_config_id=uuid.uuid4(),
        name="ha-bot",
        exchange="coinbase",
        symbol="BTC/USD",
        mode=TradingMode.PAPER,
        status=BotStatus.RUNNING,
    )
    bots_table = {bot_id: bot}

    def _sessions() -> Any:
        return _FakeDb(bots_table)

    created_runners: dict[str, _StubRunner] = {}

    def _make_supervisor(holder_id: str) -> BotSupervisor:
        mgr = SymbolLeaseManager(
            lease_store, holder_id=holder_id, ttl_ms=10_000, fail_open_on_error=False
        )
        sup = BotSupervisor(
            exchange="coinbase",
            symbol="BTC/USD",
            sessions=_sessions,  # type: ignore[arg-type]
            book=OrderBook("BTC/USD"),
            health=FeedHealth("BTC/USD"),
            lease_manager=mgr,
        )

        async def _fake_start_bot(*_a: Any, **_kw: Any) -> _ManagedBot:
            runner = _StubRunner(bot_id=bot_id)
            created_runners[holder_id] = runner
            return _ManagedBot(runner=runner)

        monkeypatch.setattr(sup, "_start_bot", _fake_start_bot)
        return sup

    sup1 = _make_supervisor("engine-replica-1")
    sup2 = _make_supervisor("engine-replica-2")

    # 1. Replica 1 syncs first -> acquires lease & loads the running bot.
    await sup1.sync_once()
    assert sup1.has_lease is True
    assert sup1.active_bot_ids == (bot_id,)

    # 2. Replica 2 syncs while Replica 1 holds the lease -> stands by with 0 bots.
    await sup2.sync_once()
    assert sup2.has_lease is False
    assert sup2.active_bot_ids == ()

    # 3. Replica 1 stalls past the 10s lease TTL -> Replica 2 takes over cleanly.
    now_mono[0] += 11.0
    await sup2.sync_once()
    assert sup2.has_lease is True
    assert sup2.active_bot_ids == (bot_id,)

    # 4. Stalled Replica 1 wakes up -> sees lease owned by Replica 2 -> unloads its local runner
    # WITHOUT canceling live orders on the exchange!
    await sup1.sync_once()
    assert sup1.has_lease is False
    assert sup1.active_bot_ids == ()
    assert created_runners["engine-replica-1"].cancel_calls == 0

    with contextlib.suppress(Exception):
        assert await sup2.lease_manager.release("coinbase", "BTC/USD") is True  # type: ignore[union-attr]
