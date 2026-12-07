"""CSRF middleware behaviour (no database needed: rejected before routing)."""

from httpx import ASGITransport, AsyncClient

from scalper.api.main import create_app


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test")


async def test_unsafe_request_without_csrf_rejected() -> None:
    async with client() as c:
        r = await c.post("/api/auth/login", json={"email": "a@b.co", "password": "x"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"


async def test_mismatched_csrf_rejected() -> None:
    async with client() as c:
        await c.get("/api/auth/csrf")
        r = await c.post(
            "/api/auth/login",
            json={"email": "a@b.co", "password": "x"},
            headers={"X-CSRF-Token": "attacker-guess-" + "x" * 32},
        )
    assert r.status_code == 403


async def test_header_without_cookie_rejected() -> None:
    async with client() as c:
        r = await c.post("/api/auth/logout", headers={"X-CSRF-Token": "a" * 43})
    assert r.status_code == 403


async def test_csrf_cookie_is_issued_and_readable_by_js() -> None:
    async with client() as c:
        r = await c.get("/api/auth/csrf")
    set_cookie = r.headers["set-cookie"].lower()
    assert "sc_csrf=" in set_cookie
    assert "httponly" not in set_cookie
    assert "samesite=strict" in set_cookie


async def test_safe_methods_not_blocked() -> None:
    async with client() as c:
        r = await c.get("/health/live")
    assert r.status_code == 200
