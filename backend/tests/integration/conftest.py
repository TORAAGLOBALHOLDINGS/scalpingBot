"""Integration fixtures: a real PostgreSQL database migrated with Alembic.

Set TEST_DATABASE_URL (asyncpg URL) to run, e.g.
  TEST_DATABASE_URL=postgresql+asyncpg://scalper:scalper@localhost:5432/scalper_test
The target database is WIPED (schema public dropped) at session start.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine

from scalper.db.models import Bot, BotConfig, User
from scalper.domain.enums import TradingMode

BACKEND_DIR = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.integration


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if TEST_DATABASE_URL:
        return
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL not set")
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(skip)


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


async def _reset_schema(url: str) -> None:
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


@pytest.fixture(scope="session")
def migrated_db_url() -> Iterator[str]:
    assert TEST_DATABASE_URL
    if "test" not in TEST_DATABASE_URL.rsplit("/", 1)[-1]:
        pytest.exit("Refusing to wipe a database whose name does not contain 'test'")
    asyncio.run(_reset_schema(TEST_DATABASE_URL))
    command.upgrade(alembic_config(TEST_DATABASE_URL), "head")
    yield TEST_DATABASE_URL


@pytest.fixture(scope="session")
async def engine(migrated_db_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_db_url)
    yield eng
    await eng.dispose()


@pytest.fixture
async def conn(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    async with engine.connect() as c:
        trans = await c.begin()
        yield c
        await trans.rollback()


@pytest.fixture
async def session(conn: AsyncConnection) -> AsyncIterator[AsyncSession]:
    """Session bound to an outer transaction that is always rolled back."""
    s = AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    yield s
    await s.close()


STRATEGY_ID = "01937a00-0000-7000-8000-000000000001"  # seeded by migration 0002


async def make_user(session: AsyncSession, email: str = "trader@example.com") -> User:
    user = User(email=email, password_hash="argon2-placeholder-not-a-real-hash")
    session.add(user)
    await session.flush()
    return user


async def make_bot(session: AsyncSession, user: User, **kw: object) -> Bot:
    import uuid

    bot = Bot(
        user_id=user.id,
        strategy_id=uuid.UUID(STRATEGY_ID),
        name=kw.pop("name", "paper bot"),
        mode=kw.pop("mode", TradingMode.PAPER),
        **kw,
    )
    session.add(bot)
    await session.flush()
    return bot


def config_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = dict(
        version=1,
        capital_per_trade_pct=Decimal("5"),
        max_position_quote=Decimal("500"),
        take_profit_pct=Decimal("0.30"),
        stop_loss_pct=Decimal("0.20"),
        max_daily_loss_quote=Decimal("50"),
        max_drawdown_pct=Decimal("10"),
        max_spread_bps=Decimal("5"),
        max_slippage_bps=Decimal("5"),
        min_ai_confidence=Decimal("0.55"),
        max_trades_per_day=20,
    )
    base.update(overrides)
    return base


async def make_config(session: AsyncSession, bot: Bot, **overrides: object) -> BotConfig:
    cfg = BotConfig(bot_id=bot.id, **config_kwargs(**overrides))
    session.add(cfg)
    await session.flush()
    return cfg


def now() -> datetime:
    return datetime.now(UTC)


# ----------------------------------------------------------------------------- API
import os as _os  # noqa: E402
import re as _re  # noqa: E402
from dataclasses import dataclass as _dataclass  # noqa: E402

from httpx import ASGITransport, AsyncClient, Request  # noqa: E402

from scalper.api.deps import get_email_sender, get_keyring, get_rate_limiter  # noqa: E402
from scalper.api.main import create_app  # noqa: E402
from scalper.api.routers.bots import get_product_catalog_factory  # noqa: E402
from scalper.api.routers.exchanges import get_account_adapter_factory  # noqa: E402
from scalper.core.db import session_scope  # noqa: E402
from scalper.core.email import MemoryEmailSender  # noqa: E402
from scalper.core.ratelimit import MemoryRateLimiter  # noqa: E402
from scalper.security.crypto import KeyRing  # noqa: E402
from tests.fakes import FakeAdapterFactory, FakeCatalogFactory  # noqa: E402

PASSWORD = "Correct-Horse-Battery-9"


@_dataclass
class ApiHarness:
    client: AsyncClient
    outbox: MemoryEmailSender
    exchange: FakeAdapterFactory
    catalog: FakeCatalogFactory
    keyring: KeyRing
    limiter: MemoryRateLimiter
    session: AsyncSession
    app: object = None

    def last_token(self, to: str | None = None) -> str:
        msgs = [m for m in self.outbox.outbox if to is None or m.to == to]
        match = _re.search(r"token=([A-Za-z0-9_\-]+)", msgs[-1].body)
        assert match, "no token link in last email"
        return match.group(1)

    async def csrf(self) -> None:
        await self.client.get("/api/auth/csrf")

    async def register(self, email: str = "trader@example.com", password: str = PASSWORD) -> None:
        r = await self.client.post(
            "/api/auth/register", json={"email": email, "password": password}
        )
        assert r.status_code == 202, r.text

    async def login(
        self, email: str = "trader@example.com", password: str = PASSWORD, **extra: str
    ) -> dict:  # type: ignore[type-arg]
        r = await self.client.post(
            "/api/auth/login", json={"email": email, "password": password, **extra}
        )
        assert r.status_code == 200, r.text
        return r.json()  # type: ignore[no-any-return]

    async def signup_verified(self, email: str = "trader@example.com") -> dict:  # type: ignore[type-arg]
        await self.register(email)
        r = await self.client.post("/api/auth/verify-email", json={"token": self.last_token(email)})
        assert r.status_code == 200, r.text
        return await self.login(email)


async def _add_csrf_header(request: Request) -> None:
    # Mirrors the frontend: echo the sc_csrf cookie in X-CSRF-Token.
    cookie = request.headers.get("cookie", "")
    m = _re.search(r"(?:^|;\s*)sc_csrf=([^;]+)", cookie)
    if m and "x-csrf-token" not in request.headers:
        request.headers["X-CSRF-Token"] = m.group(1)


@pytest.fixture
async def api(session: AsyncSession) -> AsyncIterator[ApiHarness]:
    app = create_app()
    outbox = MemoryEmailSender()
    factory = FakeAdapterFactory()
    catalog = FakeCatalogFactory()
    keyring = KeyRing({1: _os.urandom(32)}, 1)
    # Frozen mid-window clock: fixed-window limits must not reset mid-test.
    limiter = MemoryRateLimiter(clock=lambda: 1_700_000_030.0)

    async def _session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[session_scope] = _session
    app.dependency_overrides[get_email_sender] = lambda: outbox
    app.dependency_overrides[get_account_adapter_factory] = lambda: factory
    app.dependency_overrides[get_product_catalog_factory] = lambda: catalog
    app.dependency_overrides[get_keyring] = lambda: keyring
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    client = AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
        event_hooks={"request": [_add_csrf_header]},
    )
    async with client:
        harness = ApiHarness(client, outbox, factory, catalog, keyring, limiter, session, app)
        await harness.csrf()
        yield harness
