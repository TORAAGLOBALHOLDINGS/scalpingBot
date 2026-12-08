"""Historical backfill, gap repair and verification against exchange REST candles."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from prometheus_client import Counter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.core.logging import get_logger
from scalper.exchanges.base import ExchangeError, MarketDataAdapter
from scalper.marketdata import store
from scalper.marketdata.candles import aggregate
from scalper.marketdata.models import INTERVALS, Candle, CandleSource, floor_time

log = get_logger("marketdata.backfill")

CANDLES_BACKFILLED = Counter(
    "scalper_md_candles_backfilled_total", "Candles written from REST", ["interval", "kind"]
)
CANDLE_REPAIRS = Counter("scalper_md_candle_repairs_total", "Candles repaired", ["reason"])
REST_OHLC_DIVERGENCE = Counter(
    "scalper_md_rest_ohlc_divergence_total",
    "Complete WS candles whose open/high/low differ from the REST candle (diagnostic)",
)

VOLUME_TOLERANCE = Decimal("0.005")  # 0.5 % relative difference


@dataclass(frozen=True, slots=True)
class BackfillResult:
    fetched: int
    forward_filled: int
    written: int


def forward_fill_interior(
    candles: list[Candle], interval: str, start: datetime, end: datetime,
    previous_close: Decimal | None = None,
) -> tuple[list[Candle], int]:  # fmt: skip
    """Coinbase omits buckets without trades. Insert flat candles for *interior* holes only
    (between two observed candles, or after a known previous close). Trailing buckets
    after the last observed candle are left alone: they may simply not be published yet."""
    if not candles:
        return [], 0
    step = INTERVALS[interval]
    by_time = {c.open_time: c for c in candles}
    last_seen = max(by_time)
    out: list[Candle] = []
    filled = 0
    prev = previous_close
    t = start
    while t < end and t <= last_seen:
        c = by_time.get(t)
        if c is not None:
            out.append(c)
            prev = c.close
        elif prev is not None:
            out.append(Candle.flat(candles[0].symbol, interval, t, prev, CandleSource.REST_FFILL))
            filled += 1
        t += step
    return out, filled


class Backfiller:
    def __init__(
        self,
        adapter: MarketDataAdapter,
        sessions: async_sessionmaker[AsyncSession],
        exchange: str,
        *,
        clock: type[datetime] = datetime,
    ) -> None:
        self.adapter = adapter
        self.sessions = sessions
        self.exchange = exchange
        self._clock = clock

    def _now(self) -> datetime:
        return self._clock.now(UTC)

    async def _previous_close(
        self, db: AsyncSession, symbol: str, interval: str, before: datetime
    ) -> Decimal | None:
        prev = await store.latest_candles(db, self.exchange, symbol, interval, 1, before=before)
        return prev[0].close if prev else None

    async def backfill_range(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> BackfillResult:
        step = INTERVALS[interval]
        start, end = floor_time(start, step), floor_time(end, step)
        # Never request the still-open bucket.
        end = min(end, floor_time(self._now(), step))
        if end <= start:
            return BackfillResult(0, 0, 0)
        fetched = await self.adapter.fetch_candles(symbol, interval, start, end)
        async with self.sessions() as db:
            prev = await self._previous_close(db, symbol, interval, start)
            filled_list, filled = forward_fill_interior(fetched, interval, start, end, prev)
            written = await store.upsert_candles(db, self.exchange, filled_list)
            if interval == "1m":
                await self.recompute_higher(db, symbol, "5m", start, end)
            await db.commit()
        CANDLES_BACKFILLED.labels(interval, "rest").inc(len(fetched))
        CANDLES_BACKFILLED.labels(interval, "ffill").inc(filled)
        return BackfillResult(len(fetched), filled, written)

    async def recompute_higher(
        self, db: AsyncSession, symbol: str, interval: str, start: datetime, end: datetime
    ) -> int:
        """Re-aggregate higher-interval buckets overlapping [start, end) from stored 1 m."""
        span = INTERVALS[interval]
        lo, hi = floor_time(start, span), floor_time(end - timedelta(microseconds=1), span) + span
        ones = await store.load_candles(db, self.exchange, symbol, "1m", lo, hi)
        buckets: dict[datetime, list[Candle]] = {}
        for c in ones:
            buckets.setdefault(floor_time(c.open_time, span), []).append(c)
        now_bucket = floor_time(self._now(), span)
        out = [aggregate(cs, interval) for t, cs in buckets.items() if t < now_bucket]
        return await store.upsert_candles(db, self.exchange, out)

    async def repair(self, symbol: str, interval: str, start: datetime, end: datetime) -> bool:
        """Record a gap, backfill it, and close the gap record. Returns success."""
        async with self.sessions() as db:
            gap = await store.record_gap(
                db, self.exchange, symbol, interval, start, end, self._now()
            )
            await db.commit()
        error: str | None = None
        try:
            result = await self.backfill_range(symbol, interval, start, end)
            CANDLE_REPAIRS.labels("gap").inc(result.written)
        except ExchangeError as exc:
            error = f"{type(exc).__name__}: {exc}"
            log.warning("md_gap_repair_failed", start=start.isoformat(), error=error)
        async with self.sessions() as db:
            await store.close_gap(db, gap, self._now(), error)
            await db.commit()
        return error is None

    async def detect_and_repair(
        self, symbol: str, lookback: timedelta, *, settle: timedelta = timedelta(minutes=2)
    ) -> int:
        """Find missing/partial 1 m buckets in the lookback window (excluding the most
        recent ``settle`` period) and repair them. Returns number of ranges repaired."""
        end = floor_time(self._now() - settle, INTERVALS["1m"])
        start = end - lookback
        async with self.sessions() as db:
            missing = await store.find_missing_open_times(
                db, self.exchange, symbol, "1m", start, end
            )
        ranges = store.group_contiguous(missing, INTERVALS["1m"])
        ok = 0
        for lo, hi in ranges:
            ok += int(await self.repair(symbol, "1m", lo, hi))
        return ok

    async def verify_recent(
        self, symbol: str, window: timedelta, *, settle: timedelta = timedelta(minutes=2)
    ) -> int:
        """Compare locally built 1 m candles with REST; overwrite mismatches with REST."""
        end = floor_time(self._now() - settle, INTERVALS["1m"])
        start = end - window
        rest = {c.open_time: c for c in await self.adapter.fetch_candles(symbol, "1m", start, end)}
        async with self.sessions() as db:
            local = await store.load_candles(db, self.exchange, symbol, "1m", start, end)
            fixes: list[Candle] = []
            for c in local:
                if c.source not in (CandleSource.WS, CandleSource.WS_FFILL):
                    continue
                r = rest.get(c.open_time)
                if r is None:
                    if c.source is CandleSource.WS and c.volume > 0:
                        CANDLE_REPAIRS.labels("missing_on_rest").inc()
                    continue
                if mismatch(c, r):
                    fixes.append(r)
            if fixes:
                await store.upsert_candles(db, self.exchange, fixes)
                await self.recompute_higher(db, symbol, "5m", start, end)
                CANDLE_REPAIRS.labels("mismatch").inc(len(fixes))
                if len(fixes) > 5:
                    log.warning("md_candle_mismatch_repaired", count=len(fixes))
                else:
                    log.info("md_candle_mismatch_repaired", count=len(fixes))
            await db.commit()
        return len(fixes)


def mismatch(local: Candle, rest: Candle) -> bool:
    """Does the locally built candle disagree with REST in a way that indicates MISSING DATA?

    Observed on live BTC-USD (2026-12-07): for a minute where our trade set was provably
    complete (contiguous trade ids, volume identical to REST to 8 dp, same close/high),
    Coinbase's REST candle had a different OPEN and LOW. REST OHLC is therefore not a
    pure function of the public trade tape, so open/high/low differences are recorded
    as a divergence metric but are NOT treated as errors. Missing trades show up as a
    volume difference; a wrong last trade shows up as a close difference.
    """
    if (local.open, local.high, local.low) != (rest.open, rest.high, rest.low):
        REST_OHLC_DIVERGENCE.inc()
    if local.close != rest.close:
        return True
    if rest.volume == 0:
        return local.volume != 0
    return abs(local.volume - rest.volume) / rest.volume > VOLUME_TOLERANCE
