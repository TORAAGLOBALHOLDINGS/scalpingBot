"""Integration tests for ``GET /api/signals`` and ``GET /api/stream`` (SSE)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fakeredis import FakeAsyncRedis
from sqlalchemy import select

from scalper.api.routers.stream import reset_local_sse_leases
from scalper.core import db as core_db
from scalper.core.config import get_settings
from scalper.core.redis import get_redis
from scalper.db.models import BotConfig, StrategySignal, UserSession
from scalper.domain.enums import Side, SignalOutcome, SignalType, TradingMode
from tests.integration.conftest import ApiHarness
from tests.trading_helpers import NOW

pytestmark = pytest.mark.integration


async def test_signals_and_sse_stream_authenticated_and_tenant_scoped(
    api: ApiHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_redis = FakeAsyncRedis(decode_responses=True)
    app = api.client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_redis] = lambda: fake_redis

    # Route stream's short-lived session lookup to a savepoint wrapper over the test session
    class _SessionFactory:
        def __call__(self) -> object:
            class _Ctx:
                async def __aenter__(self_inner) -> object:
                    return api.session

                async def __aexit__(self_inner, *_exc: object) -> None:
                    return None

            return _Ctx()

    monkeypatch.setattr("scalper.api.routers.stream.get_sessionmaker", lambda: _SessionFactory())
    assert core_db is not None

    # Unauthenticated requests rejected with 401
    assert (await api.client.get("/api/signals")).status_code == 401
    assert (await api.client.get("/api/stream?max_events=1")).status_code == 401

    await api.signup_verified("stream@example.com")
    r_bot = await api.client.post("/api/bots", json={"name": "sse-bot", "mode": "paper"})
    assert r_bot.status_code == 201
    bot_id = uuid.UUID(r_bot.json()["id"])

    cfg_id = uuid.UUID(r_bot.json()["active_config"]["id"])
    assert await api.session.get(BotConfig, cfg_id) is not None

    sig = StrategySignal(
        bot_id=bot_id,
        config_id=cfg_id,
        mode=TradingMode.PAPER,
        ts=NOW,
        symbol="BTC/USD",
        signal_type=SignalType.ENTRY,
        side=Side.BUY,
        reason_codes=["ema_trend_up", "above_vwap"],
        price_ref=Decimal("50100.25"),
        features_snapshot={"rsi": 58.2},
        outcome=SignalOutcome.ACTED,
    )
    api.session.add(sig)
    await api.session.flush()

    await fake_redis.set("md:health:BTC-USD", json.dumps({"state": "live", "live": True}))
    await fake_redis.set(
        "md:latest:book:BTC-USD",
        json.dumps({"best_bid": "50100.00", "best_ask": "50100.50", "spread_bps": "0.10"}),
    )

    sigs_r = await api.client.get(f"/api/signals?bot_id={bot_id}")
    assert sigs_r.status_code == 200
    sigs = sigs_r.json()
    assert len(sigs) == 1
    assert sigs[0]["price_ref"] == "50100.25"
    assert sigs[0]["hypothetical"] is True

    sse_r = await api.client.get("/api/stream?max_events=1&interval_ms=250")
    assert sse_r.status_code == 200
    assert sse_r.headers["content-type"].startswith("text/event-stream")
    lines = [ln for ln in sse_r.text.splitlines() if ln.startswith("data: ")]
    assert len(lines) == 1
    snap = json.loads(lines[0][len("data: ") :])
    assert snap["symbol"] == "BTC/USD"
    assert snap["engine_running"] is True
    assert snap["book"]["best_bid"] == "50100.00"
    assert snap["latest_signal"]["signal_type"] == "entry"
    assert snap["bots"][0]["name"] == "sse-bot"

    # Verify per-user trading state was cached in Redis
    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
    cached_raw = await fake_redis.get(f"sse:user_snap:{uid}:all")
    assert cached_raw is not None
    assert json.loads(cached_raw)["bots"][0]["name"] == "sse-bot"

    # Enforce max 3 concurrent SSE streams per user -> 4th attempt returns 429 too_many_streams!
    reset_local_sse_leases()
    lease_key = f"sse:conns:{uid}"
    now_epoch = time.time()
    await fake_redis.zadd(lease_key, {"c1": now_epoch, "c2": now_epoch, "c3": now_epoch})
    r_too_many = await api.client.get("/api/stream?max_events=1")
    assert r_too_many.status_code == 429
    assert r_too_many.json()["error"]["code"] == "too_many_streams"
    await fake_redis.delete(lease_key)

    # Periodic session revocation re-check terminates active SSE stream within recheck window
    settings = get_settings()
    monkeypatch.setattr(settings, "sse_min_interval_ms", 50)
    monkeypatch.setattr(settings, "sse_auth_recheck_seconds", 0.05)

    sess_row = (
        await api.session.execute(
            select(UserSession).where(UserSession.user_id == uid, UserSession.revoked_at.is_(None))
        )
    ).scalar_one()

    orig_sleep = __import__("asyncio").sleep

    async def _revoke_on_first_sleep(delay: float) -> None:
        if sess_row.revoked_at is None:
            sess_row.revoked_at = datetime.now(UTC)
            sess_row.revoked_reason = "logout"
            await api.session.flush()
        await orig_sleep(min(delay, 0.06))

    monkeypatch.setattr("scalper.api.routers.stream.asyncio.sleep", _revoke_on_first_sleep)
    revoked_sse = await api.client.get("/api/stream?max_events=5&interval_ms=250")
    assert revoked_sse.status_code == 200
    assert "event: auth_expired" in revoked_sse.text
    assert '"reason":"session_revoked"' in revoked_sse.text
    # Terminated after 1st snapshot + auth_expired instead of emitting all 5 snapshots!
    snap_events = [ln for ln in revoked_sse.text.splitlines() if ln == "event: snapshot"]
    assert len(snap_events) == 1
