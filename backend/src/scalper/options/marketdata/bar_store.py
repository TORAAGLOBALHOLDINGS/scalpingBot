"""PostgreSQL / TimescaleDB persistence for underlying intraday OHLCV + volume bars.

Ensures multi-day `qualified_historical_chains` Options Walk-Forward Tournaments and pure-RTH
Options ML experiments retain real OHLCV and traded volume (`relative_volume` / RVOL) across
`options-engine` and Redis restarts without touching scalping `candles` tables.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.persistence.models import OptionsUnderlyingBar

ZERO = Decimal(0)
UPSERT_CHUNK_SIZE = 400


def merge_bar_series(
    persisted: Sequence[UnderlyingBar],
    live: Sequence[UnderlyingBar],
) -> list[UnderlyingBar]:
    """Merge persisted DB bars with fresh in-memory/Redis bars by UTC timestamp (`live` wins)."""
    by_ts: dict[datetime, UnderlyingBar] = {b.ts: b for b in persisted}
    for b in live:
        by_ts[b.ts] = b
    return [by_ts[k] for k in sorted(by_ts)]


async def upsert_underlying_bars(
    db: AsyncSession,
    bars: Sequence[UnderlyingBar],
    *,
    timeframe: str = "5m",
    source: str = "dxlink",
    overwrite_existing: bool = True,
) -> int:
    """Idempotently persist underlying OHLCV+VWAP bars into `options_underlying_bars`."""
    if not bars:
        return 0
    deduped: dict[tuple[str, str, datetime], dict[str, Any]] = {}
    tf = timeframe.strip()[:8] or "5m"
    src = source.strip()[:16] or "dxlink"
    for b in bars:
        if b.open <= ZERO or b.high <= ZERO or b.low <= ZERO or b.close <= ZERO or b.volume < ZERO:
            continue
        sym = b.symbol.strip().upper()[:16]
        if not sym:
            continue
        deduped[(sym, tf, b.ts)] = {
            "symbol": sym,
            "timeframe": tf,
            "ts": b.ts,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "vwap": b.vwap,
            "source": src,
        }
    rows = list(deduped.values())
    if not rows:
        return 0

    for idx in range(0, len(rows), UPSERT_CHUNK_SIZE):
        chunk = rows[idx : idx + UPSERT_CHUNK_SIZE]
        ins = pg_insert(OptionsUnderlyingBar).values(chunk)
        if overwrite_existing:
            stmt = ins.on_conflict_do_update(
                index_elements=["symbol", "timeframe", "ts"],
                set_={
                    "open": ins.excluded.open,
                    "high": ins.excluded.high,
                    "low": ins.excluded.low,
                    "close": ins.excluded.close,
                    "volume": ins.excluded.volume,
                    "vwap": ins.excluded.vwap,
                    "source": ins.excluded.source,
                },
            )
        else:
            stmt = ins.on_conflict_do_nothing(index_elements=["symbol", "timeframe", "ts"])
        await db.execute(stmt)
    return len(rows)


async def load_underlying_bars(
    db: AsyncSession,
    symbols: Sequence[str],
    *,
    timeframe: str = "5m",
    start_dt: datetime | None = None,
    end_dt: datetime | None = None,
    max_rows: int = 50000,
) -> dict[str, list[UnderlyingBar]]:
    """Load chronological `UnderlyingBar` series from `options_underlying_bars`."""
    clean_syms = sorted({s.strip().upper() for s in symbols if s and s.strip()})
    if not clean_syms:
        return {}
    stmt = select(OptionsUnderlyingBar).where(
        OptionsUnderlyingBar.symbol.in_(clean_syms),
        OptionsUnderlyingBar.timeframe == timeframe,
    )
    if start_dt is not None:
        stmt = stmt.where(OptionsUnderlyingBar.ts >= start_dt)
    if end_dt is not None:
        stmt = stmt.where(OptionsUnderlyingBar.ts <= end_dt)
    db_rows = list(
        (await db.execute(stmt.order_by(OptionsUnderlyingBar.ts.asc()).limit(max_rows))).scalars()
    )
    out: dict[str, list[UnderlyingBar]] = {s: [] for s in clean_syms}
    for r in db_rows:
        out.setdefault(r.symbol, []).append(
            UnderlyingBar(
                symbol=r.symbol,
                ts=r.ts,
                open=r.open,
                high=r.high,
                low=r.low,
                close=r.close,
                volume=r.volume,
                vwap=r.vwap,
            )
        )
    return out
