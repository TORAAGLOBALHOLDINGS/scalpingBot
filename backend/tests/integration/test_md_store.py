"""Market-data persistence, backfill, gap repair and verification against PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.db.models import Candle as CandleRow
from scalper.db.models import DataGap, MarketTrade
from scalper.marketdata import store
from scalper.marketdata.backfill import Backfiller
from scalper.marketdata.models import Candle, CandleSource
from scalper.marketdata.writer import BatchWriter
from tests.md_helpers import T0, at, trade

pytestmark = pytest.mark.integration
D = Decimal
EX = "coinbase"


def c1(minute: int, close: str = "100", src: CandleSource = CandleSource.WS,
       vol: str = "1") -> Candle:  # fmt: skip
    p = D(close)
    return Candle("BTC/USD", "1m", at(60 * minute), p, p, p, p, D(vol), src,
                  quote_volume=p * D(vol), trade_count=3, taker_buy_volume=D(0))  # fmt: skip


class FixedClock:
    now_value = at(60 * 120)

    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return cls.now_value


class FakeMarketData:
    """REST candles: one per minute with close = 200 + minute, except listed holes."""

    def __init__(self, holes: set[int] | None = None, fail: bool = False) -> None:
        self.holes = holes or set()
        self.fail = fail
        self.calls: list[tuple[datetime, datetime]] = []

    async def fetch_candles(self, symbol: str, interval: str, start: datetime,
                            end: datetime) -> list[Candle]:  # fmt: skip
        from scalper.exchanges.base import ExchangeUnavailable

        self.calls.append((start, end))
        if self.fail:
            raise ExchangeUnavailable("down")
        out, t = [], start
        while t < end:
            minute = int((t - T0).total_seconds() // 60)
            if minute not in self.holes:
                p = D(200 + minute)
                out.append(Candle(symbol, "1m", t, p, p, p, p, D(2), CandleSource.REST))
            t += timedelta(minutes=1)
        return out

    def stream(self, symbols: object) -> object:
        raise NotImplementedError

    async def close(self) -> None:
        return None


@pytest.fixture
def sessions(session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    """A sessionmaker whose sessions all share the test's rolled-back connection."""

    class _Maker:
        def __call__(self) -> AsyncSession:
            return _Shared(session)  # type: ignore[return-value]

    return _Maker()  # type: ignore[return-value]


class _Shared:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def __aenter__(self) -> AsyncSession:
        return self.s

    async def __aexit__(self, *a: object) -> None:
        return None


async def rows(session: AsyncSession, interval: str = "1m") -> list[CandleRow]:
    session.expire_all()
    return list(
        (
            await session.execute(
                select(CandleRow)
                .where(CandleRow.interval == interval)
                .order_by(CandleRow.open_time)
            )
        ).scalars()
    )


# ------------------------------------------------------------------ precedence
async def test_upsert_precedence_rules(session: AsyncSession) -> None:
    await store.upsert_candles(session, EX, [c1(0, "100", CandleSource.WS_PARTIAL)])
    await store.upsert_candles(
        session, EX, [c1(0, "101", CandleSource.WS)]
    )  # complete beats partial
    assert (await rows(session))[0].close == D(101)
    await store.upsert_candles(session, EX, [c1(0, "102", CandleSource.WS_PARTIAL)])  # ignored
    assert (await rows(session))[0].close == D(101)
    await store.upsert_candles(session, EX, [c1(0, "103", CandleSource.REST)])  # REST wins
    await store.upsert_candles(session, EX, [c1(0, "104", CandleSource.WS)])  # cannot override REST
    r = (await rows(session))[0]
    assert r.close == D(103) and r.source == "rest"


async def test_trades_insert_is_idempotent(session: AsyncSession) -> None:
    t = trade(1, "100", tid="1172896626")
    await store.insert_trades(session, EX, [t, t])
    await store.insert_trades(session, EX, [t])
    n = (await session.execute(select(func.count()).select_from(MarketTrade))).scalar_one()
    assert n == 1


async def test_find_missing_includes_partials(session: AsyncSession) -> None:
    await store.upsert_candles(session, EX, [c1(0), c1(2, src=CandleSource.WS_PARTIAL), c1(4)])
    missing = await store.find_missing_open_times(session, EX, "BTC/USD", "1m", T0, at(300))
    assert missing == [at(60), at(120), at(180)]


# -------------------------------------------------------------------- backfill
async def test_backfill_forward_fills_interior_and_builds_5m(
    session: AsyncSession, sessions: async_sessionmaker[AsyncSession]
) -> None:
    bf = Backfiller(FakeMarketData(holes={2, 3}), sessions, EX, clock=FixedClock)  # type: ignore[arg-type]
    result = await bf.backfill_range("BTC/USD", "1m", T0, at(600))
    assert result.fetched == 8 and result.forward_filled == 2
    r = await rows(session)
    assert [x.source for x in r[1:5]] == ["rest", "rest_ffill", "rest_ffill", "rest"]
    assert r[2].close == D(201) and r[2].volume == 0 and r[2].trade_count == 0
    fives = await rows(session, "5m")
    assert len(fives) == 2 and fives[0].source == "agg"
    assert fives[0].volume == D(6)  # 3 traded minutes x 2 + 2 flat minutes x 0


async def test_backfill_never_requests_open_bucket(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    md = FakeMarketData()
    bf = Backfiller(md, sessions, EX, clock=FixedClock)  # type: ignore[arg-type]
    await bf.backfill_range("BTC/USD", "1m", FixedClock.now_value - timedelta(minutes=5),
                            FixedClock.now_value + timedelta(hours=1))  # fmt: skip
    assert md.calls[0][1] == FixedClock.now_value


async def test_detect_and_repair_records_and_closes_gaps(
    session: AsyncSession, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await store.upsert_candles(session, EX, [c1(m) for m in range(0, 118) if m not in (50, 51, 90)])
    bf = Backfiller(FakeMarketData(), sessions, EX, clock=FixedClock)  # type: ignore[arg-type]
    repaired = await bf.detect_and_repair("BTC/USD", timedelta(minutes=118))
    assert repaired == 2
    gaps = (await session.execute(select(DataGap).order_by(DataGap.gap_start))).scalars().all()
    assert [(g.gap_start, g.gap_end) for g in gaps] == [(at(3000), at(3120)), (at(5400), at(5460))]
    assert all(g.repaired_at is not None for g in gaps)
    assert await store.find_missing_open_times(session, EX, "BTC/USD", "1m", T0, at(60 * 118)) == []


async def test_failed_repair_keeps_gap_open_with_error(
    session: AsyncSession, sessions: async_sessionmaker[AsyncSession]
) -> None:
    bf = Backfiller(FakeMarketData(fail=True), sessions, EX, clock=FixedClock)  # type: ignore[arg-type]
    assert await bf.repair("BTC/USD", "1m", T0, at(120)) is False
    gap = (await session.execute(select(DataGap))).scalar_one()
    assert gap.repaired_at is None and "ExchangeUnavailable" in (gap.repair_error or "")


async def test_verify_recent_overwrites_mismatches_only(
    session: AsyncSession, sessions: async_sessionmaker[AsyncSession]
) -> None:
    # REST says close=200+minute, volume=2
    good = [Candle("BTC/USD", "1m", at(60 * m), D(200 + m), D(200 + m), D(200 + m), D(200 + m),
                   D(2), CandleSource.WS, D(1), 1, D(0)) for m in range(100, 110)]  # fmt: skip
    good[3].close = D(999)  # local mismatch
    good[3].high = D(999)
    await store.upsert_candles(session, EX, good)
    bf = Backfiller(FakeMarketData(), sessions, EX, clock=FixedClock)  # type: ignore[arg-type]
    fixed = await bf.verify_recent("BTC/USD", timedelta(minutes=18))
    assert fixed == 1
    r = {x.open_time: x for x in await rows(session)}
    assert r[at(60 * 103)].source == "rest" and r[at(60 * 103)].close == D(303)
    assert r[at(60 * 104)].source == "ws" and r[at(60 * 104)].trade_count == 1  # untouched


# ---------------------------------------------------------------------- writer
async def test_batch_writer_flushes_and_retains_on_failure(
    session: AsyncSession, sessions: async_sessionmaker[AsyncSession]
) -> None:
    w = BatchWriter(sessions, EX, max_trades=3)
    for i in range(5):
        w.add_trade(trade(i, "100", tid=f"w{i}"))
    w.add_candle(c1(0))
    assert w.pending == 4  # trades bounded to 3 (oldest dropped) + 1 candle
    await w.flush()
    assert w.pending == 0
    n = (await session.execute(select(func.count()).select_from(MarketTrade))).scalar_one()
    assert n == 3

    class Broken:
        def __call__(self) -> object:
            raise ConnectionError("db down")

    w.sessions = Broken()  # type: ignore[assignment]
    w.add_candle(c1(1))
    with pytest.raises(ConnectionError):
        await w.flush()
    assert w.pending == 1  # nothing lost


async def test_now_helper() -> None:
    assert datetime.now(UTC) > T0
