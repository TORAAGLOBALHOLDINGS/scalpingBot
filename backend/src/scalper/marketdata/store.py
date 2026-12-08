"""Market-data persistence (PostgreSQL / TimescaleDB).

Candle precedence on conflict (higher rank wins, equal rank replaces):
  3 = REST (exchange-authoritative)
  2 = complete locally built candles (ws, ws_ffill, rest_ffill, agg)
  1 = partial candles (ws_partial, agg_partial)
So a partial candle never overwrites a complete one, and nothing overwrites REST
except REST.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.money import compact
from scalper.db.models import Candle as CandleRow
from scalper.db.models import DataGap, MarketTrade, OrderbookSnapshot
from scalper.marketdata.models import INTERVALS, Candle, CandleSource, TradeEvent

SOURCE_RANK: dict[str, int] = {
    CandleSource.REST: 3,
    CandleSource.WS: 2,
    CandleSource.WS_FFILL: 2,
    CandleSource.REST_FFILL: 2,
    CandleSource.AGG: 2,
    CandleSource.WS_PARTIAL: 1,
    CandleSource.AGG_PARTIAL: 1,
}


def _rank(col: Any) -> Any:
    return case(
        *[(col == src.value, rank) for src, rank in SOURCE_RANK.items()],  # type: ignore[attr-defined]
        else_=0,
    )


def candle_row(exchange: str, c: Candle) -> dict[str, Any]:
    return {
        "exchange": exchange, "symbol": c.symbol, "interval": c.interval,
        "open_time": c.open_time, "close_time": c.close_time, "open": c.open, "high": c.high,
        "low": c.low, "close": c.close, "volume": c.volume, "quote_volume": c.quote_volume,
        "trade_count": c.trade_count, "taker_buy_volume": c.taker_buy_volume,
        "is_closed": True, "source": c.source.value,
    }  # fmt: skip


MAX_UPSERT_BATCH = 1000


async def upsert_candles(db: AsyncSession, exchange: str, candles: Sequence[Candle]) -> int:
    if not candles:
        return 0
    rows = [candle_row(exchange, c) for c in candles]
    updatable = ("close_time", "open", "high", "low", "close", "volume", "quote_volume",
                 "trade_count", "taker_buy_volume", "is_closed", "source")  # fmt: skip
    preserve_if_null = {"quote_volume", "trade_count", "taker_buy_volume"}
    total = 0
    for i in range(0, len(rows), MAX_UPSERT_BATCH):
        batch = rows[i : i + MAX_UPSERT_BATCH]
        stmt = insert(CandleRow).values(batch)
        excluded = stmt.excluded
        stmt = stmt.on_conflict_do_update(
            index_elements=["exchange", "symbol", "interval", "open_time"],
            set_={
                k: (
                    func.coalesce(getattr(excluded, k), getattr(CandleRow, k))
                    if k in preserve_if_null
                    else getattr(excluded, k)
                )
                for k in updatable
            },
            where=_rank(excluded.source) >= _rank(CandleRow.source),
        )
        result = await db.execute(stmt)
        total += int(result.rowcount or 0)  # type: ignore[attr-defined]
    return total


async def insert_trades(db: AsyncSession, exchange: str, trades: Sequence[TradeEvent]) -> None:
    if not trades:
        return
    rows = [
        {"exchange": exchange, "symbol": t.symbol, "ts": t.ts, "trade_id": t.trade_id,
         "price": t.price, "quantity": t.size, "is_buyer_maker": t.maker_side.value == "buy"}
        for t in trades
    ]  # fmt: skip
    await db.execute(insert(MarketTrade).values(rows).on_conflict_do_nothing())


async def insert_book_snapshots(db: AsyncSession, rows: Sequence[dict[str, Any]]) -> None:
    if rows:
        await db.execute(insert(OrderbookSnapshot).values(list(rows)).on_conflict_do_nothing())


async def load_candles(
    db: AsyncSession, exchange: str, symbol: str, interval: str, start: datetime, end: datetime
) -> list[Candle]:
    rows = (
        await db.execute(
            select(CandleRow)
            .where(
                CandleRow.exchange == exchange,
                CandleRow.symbol == symbol,
                CandleRow.interval == interval,
                CandleRow.open_time >= start,
                CandleRow.open_time < end,
            )
            .order_by(CandleRow.open_time)
        )
    ).scalars()
    return [to_candle(r) for r in rows]


async def latest_candles(
    db: AsyncSession, exchange: str, symbol: str, interval: str, limit: int,
    before: datetime | None = None,
) -> list[Candle]:  # fmt: skip
    q = select(CandleRow).where(
        CandleRow.exchange == exchange, CandleRow.symbol == symbol, CandleRow.interval == interval
    )
    if before is not None:
        q = q.where(CandleRow.open_time < before)
    rows = (await db.execute(q.order_by(CandleRow.open_time.desc()).limit(limit))).scalars()
    return [to_candle(r) for r in reversed(list(rows))]


def to_candle(r: CandleRow) -> Candle:
    def opt(v: Decimal | None) -> Decimal | None:
        return compact(v) if v is not None else None

    return Candle(
        symbol=r.symbol, interval=r.interval, open_time=r.open_time, open=compact(r.open),
        high=compact(r.high), low=compact(r.low), close=compact(r.close),
        volume=compact(r.volume), source=CandleSource(r.source),
        quote_volume=opt(r.quote_volume), trade_count=r.trade_count,
        taker_buy_volume=opt(r.taker_buy_volume),
    )  # fmt: skip


async def find_missing_open_times(
    db: AsyncSession, exchange: str, symbol: str, interval: str, start: datetime, end: datetime,
    *, include_partial: bool = True,
) -> list[datetime]:  # fmt: skip
    """Expected bucket starts in [start, end) with no candle (or only a partial one)."""
    step = INTERVALS[interval]
    partial = [CandleSource.WS_PARTIAL.value, CandleSource.AGG_PARTIAL.value]
    sql = text(
        """
        SELECT g.t FROM generate_series(:start, :last, make_interval(secs => :step)) AS g(t)
        LEFT JOIN candles c
          ON c.exchange = :exchange AND c.symbol = :symbol AND c.interval = :interval
         AND c.open_time = g.t
        WHERE c.open_time IS NULL OR (:include_partial AND c.source = ANY(:partial))
        ORDER BY g.t
        """
    )
    last = end - step
    if last < start:
        return []
    rows = await db.execute(
        sql,
        {"start": start, "last": last, "step": step.total_seconds(), "exchange": exchange,
         "symbol": symbol, "interval": interval, "include_partial": include_partial,
         "partial": partial},
    )  # fmt: skip
    return [r[0] for r in rows]


async def record_gap(
    db: AsyncSession, exchange: str, symbol: str, interval: str, start: datetime,
    end: datetime, detected_at: datetime,
) -> DataGap:  # fmt: skip
    gap = DataGap(exchange=exchange, symbol=symbol, interval=interval, gap_start=start,
                  gap_end=end, detected_at=detected_at)  # fmt: skip
    db.add(gap)
    await db.flush()
    return gap


async def close_gap(db: AsyncSession, gap: DataGap, at: datetime, error: str | None) -> None:
    await db.execute(
        update(DataGap)
        .where(DataGap.id == gap.id)
        .values(repaired_at=None if error else at, repair_error=error[:512] if error else None)
    )


def group_contiguous(times: Sequence[datetime], step: timedelta) -> list[tuple[datetime, datetime]]:
    """[t0, t1, t2(gap), ...] -> [(start, end_exclusive), ...]."""
    ranges: list[tuple[datetime, datetime]] = []
    for t in sorted(times):
        if ranges and t == ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], t + step)
        elif not ranges or t > ranges[-1][1]:
            ranges.append((t, t + step))
    return ranges
