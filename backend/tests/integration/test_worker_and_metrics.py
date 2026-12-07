"""PostgreSQL integration tests for the scheduled maintenance worker (retention & cycle)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.config import AppEnv, Settings
from scalper.db.models import MarketTrade, OrderbookSnapshot, UserSession
from scalper.worker.runtime import run_maintenance_cycle, run_retention_cleanup
from tests.integration.conftest import make_user


@pytest.mark.asyncio
async def test_worker_retention_prunes_aged_rows_and_preserves_fresh_rows(
    session: AsyncSession,
) -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    user = await make_user(session, email="retention-worker@example.com")

    # 1. Expired session older than 30 days -> pruned
    old_session = UserSession(
        user_id=user.id,
        refresh_token_hash="a" * 64,
        family_id=uuid.uuid4(),
        expires_at=now - timedelta(days=45),
    )
    # 2. Active session expiring in the future -> preserved
    fresh_session = UserSession(
        user_id=user.id,
        refresh_token_hash="b" * 64,
        family_id=uuid.uuid4(),
        expires_at=now + timedelta(days=10),
    )
    session.add_all([old_session, fresh_session])

    # 3. Market trades: 40 days old (pruned) vs 2 days old (preserved)
    old_trade = MarketTrade(
        exchange="coinbase",
        symbol="BTC/USD",
        ts=now - timedelta(days=40),
        trade_id="t-old",
        price=Decimal("98000.00"),
        quantity=Decimal("0.01"),
        is_buyer_maker=False,
    )
    fresh_trade = MarketTrade(
        exchange="coinbase",
        symbol="BTC/USD",
        ts=now - timedelta(days=2),
        trade_id="t-fresh",
        price=Decimal("101000.00"),
        quantity=Decimal("0.02"),
        is_buyer_maker=True,
    )
    session.add_all([old_trade, fresh_trade])

    # 4. Orderbook snapshots: 100 days old (pruned) vs 5 days old (preserved)
    old_book = OrderbookSnapshot(
        exchange="coinbase",
        symbol="BTC/USD",
        ts=now - timedelta(days=100),
        best_bid=Decimal("90000"),
        best_ask=Decimal("90001"),
        spread_bps=Decimal("0.11"),
        bid_depth_quote=Decimal("50000"),
        ask_depth_quote=Decimal("50000"),
        imbalance=Decimal("0"),
        levels={"bids": [], "asks": []},
    )
    fresh_book = OrderbookSnapshot(
        exchange="coinbase",
        symbol="BTC/USD",
        ts=now - timedelta(days=5),
        best_bid=Decimal("100000"),
        best_ask=Decimal("100001"),
        spread_bps=Decimal("0.10"),
        bid_depth_quote=Decimal("60000"),
        ask_depth_quote=Decimal("55000"),
        imbalance=Decimal("0.04"),
        levels={"bids": [], "asks": []},
    )
    session.add_all([old_book, fresh_book])
    await session.commit()

    summary = await run_retention_cleanup(
        session,
        sessions_days=30,
        trades_days=30,
        orderbook_days=90,
        now=now,
    )
    assert summary.pruned_sessions == 1
    assert summary.pruned_trades == 1
    assert summary.pruned_orderbooks == 1

    rem_sessions = list(
        (await session.execute(select(UserSession).where(UserSession.user_id == user.id))).scalars()
    )
    assert [s.refresh_token_hash for s in rem_sessions] == ["b" * 64]

    rem_trades = list((await session.execute(select(MarketTrade))).scalars())
    assert [t.trade_id for t in rem_trades] == ["t-fresh"]

    rem_books = list((await session.execute(select(OrderbookSnapshot))).scalars())
    assert len(rem_books) == 1
    assert rem_books[0].best_bid == Decimal("100000")


@pytest.mark.asyncio
async def test_worker_maintenance_cycle_executes_cleanly(session: AsyncSession) -> None:
    settings = Settings(app_env=AppEnv.TEST)

    class _SessionFactory:
        def __call__(self) -> _SessionCtx:
            return _SessionCtx(session)

    class _SessionCtx:
        def __init__(self, s: AsyncSession) -> None:
            self._s = s

        async def __aenter__(self) -> AsyncSession:
            return self._s

        async def __aexit__(self, *_: object) -> None:
            return None

    await run_maintenance_cycle(
        settings,
        _SessionFactory(),  # type: ignore[arg-type]
        backfiller=None,
    )
