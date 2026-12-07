from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from scalper.api.main import create_app
from scalper.api.routers.health import get_readiness_checks


async def _ok() -> None:
    return None


async def _fail() -> None:
    raise ConnectionError("postgresql://user:password@host/db unreachable")


def _client(checks: dict | None = None) -> AsyncClient:  # type: ignore[type-arg]
    app = create_app()
    if checks is not None:
        app.dependency_overrides[get_readiness_checks] = lambda: checks
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with _client() as c:
        yield c


async def test_liveness_reports_live_trading_disabled(client: AsyncClient) -> None:
    r = await client.get("/health/live")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["live_trading_enabled"] is False


async def test_readiness_ok_when_all_checks_pass() -> None:
    async with _client({"database": _ok, "redis": _ok}) as c:
        r = await c.get("/health/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}


async def test_readiness_503_and_no_detail_leak_on_failure() -> None:
    async with _client({"database": _fail, "redis": _ok}) as c:
        r = await c.get("/health/ready")
    assert r.status_code == 503
    assert r.json()["checks"]["database"] == "error:ConnectionError"
    assert "password" not in r.text


async def test_security_headers_and_request_id(client: AsyncClient) -> None:
    r = await client.get("/health/live")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert len(r.headers["x-request-id"]) >= 8


async def test_malicious_request_id_is_replaced(client: AsyncClient) -> None:
    r = await client.get("/health/live", headers={"X-Request-ID": "bad\nvalue<script>"})
    assert r.headers["x-request-id"] != "bad\nvalue<script>"
    assert r.headers["x-request-id"].isalnum()


async def test_valid_request_id_is_propagated(client: AsyncClient) -> None:
    r = await client.get("/health/live", headers={"X-Request-ID": "abc-123-def-456"})
    assert r.headers["x-request-id"] == "abc-123-def-456"


async def test_metrics_endpoint(client: AsyncClient) -> None:
    await client.get("/health/live")
    r = await client.get("/metrics")
    assert r.status_code == 200
    assert "scalper_http_requests_total" in r.text
