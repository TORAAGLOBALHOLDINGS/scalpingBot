"""Integration tests for ``GET /api/signals`` and ``GET /api/stream`` (SSE)."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal

import pytest
from fakeredis import FakeAsyncRedis

from scalper.core import db as core_db
from scalper.core.redis import get_redis
from scalper.db.models import BotConfig, StrategySignal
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
