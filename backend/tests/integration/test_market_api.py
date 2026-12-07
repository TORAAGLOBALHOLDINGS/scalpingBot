"""Market API endpoints (engine output read from Redis / PostgreSQL)."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

import pytest
from fakeredis import FakeAsyncRedis

from scalper.marketdata import store
from scalper.marketdata.models import Candle, CandleSource
from tests.integration.conftest import ApiHarness
from tests.md_helpers import at

pytestmark = pytest.mark.integration


@pytest.fixture
def redis(api: ApiHarness) -> FakeAsyncRedis:
    from scalper.core.redis import get_redis

    fake = FakeAsyncRedis(decode_responses=True)
    app = api.client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_redis] = lambda: fake
    return fake


async def test_market_endpoints_require_auth(api: ApiHarness, redis: FakeAsyncRedis) -> None:
    assert (await api.client.get("/api/market/status")).status_code == 401
    assert (await api.client.get("/api/market/candles")).status_code == 401


async def test_status_reports_engine_down_when_no_health_key(
    api: ApiHarness, redis: FakeAsyncRedis
) -> None:
    await api.signup_verified()
    body = (await api.client.get("/api/market/status")).json()
    assert body["engine_running"] is False and body["health"] is None


async def test_status_returns_engine_published_data(api: ApiHarness, redis: FakeAsyncRedis) -> None:
    await api.signup_verified()
    await redis.set("md:health:BTC-USD", json.dumps({"state": "live", "live": True}))
    await redis.set(
        "md:latest:book:BTC-USD", json.dumps({"best_bid": "47700", "best_ask": "47700.01"})
    )
    body = (await api.client.get("/api/market/status")).json()
    assert body["engine_running"] is True and body["health"]["state"] == "live"
    assert body["book"]["best_ask"] == "47700.01"


async def test_unknown_symbol_rejected(api: ApiHarness, redis: FakeAsyncRedis) -> None:
    await api.signup_verified()
    r = await api.client.get("/api/market/status", params={"symbol": "DOGE/USD"})
    assert r.status_code == 404


async def test_candles_endpoint(api: ApiHarness, redis: FakeAsyncRedis) -> None:
    await api.signup_verified()
    d = Decimal
    cs = [
        Candle("BTC/USD", "1m", at(60 * m), d(100), d(101), d(99), d("100.5"), d("1.25"),
               CandleSource.WS)
        for m in range(10)
    ]  # fmt: skip
    await store.upsert_candles(api.session, "coinbase", cs)
    r = await api.client.get("/api/market/candles", params={"limit": 3})
    assert r.status_code == 200
    body = r.json()
    times = [datetime.fromisoformat(c["open_time"].replace("Z", "+00:00")) for c in body]
    assert times == [at(420), at(480), at(540)]
    assert body[0]["close"] == "100.5" and body[0]["volume"] == "1.25"
    assert body[0]["complete"] is True
    r = await api.client.get("/api/market/candles", params={"interval": "2m"})
    assert r.status_code == 422
