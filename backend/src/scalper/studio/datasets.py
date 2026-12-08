"""Dataset Management Workspace: market data availability profiling, missing-bar gap
inspection, deterministic SHA-256 dataset versioning, previewing, and CSV/JSONL export.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.errors import AppError
from scalper.core.money import plain
from scalper.db.models import Candle as CandleRow
from scalper.db.models import DataGap, StudioDataset
from scalper.marketdata import store
from scalper.marketdata.models import Candle

INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
}


def compute_candles_sha256(candles: Sequence[Candle]) -> str:
    h = hashlib.sha256()
    for c in candles:
        line = (
            f"{c.open_time.isoformat()}|{plain(c.open)}|{plain(c.high)}|"
            f"{plain(c.low)}|{plain(c.close)}|{plain(c.volume)}\n"
        )
        h.update(line.encode("utf-8"))
    return h.hexdigest()


def detect_candle_gaps(
    candles: Sequence[Candle],
    *,
    interval: str,
    start: datetime,
    end: datetime,
) -> tuple[int, list[dict[str, Any]]]:
    """Identify missing interval bars and return ``(missing_bars_count, gap_windows)``."""
    step_s = INTERVAL_SECONDS.get(interval, 60)
    step = timedelta(seconds=step_s)
    if not candles:
        expected = max(0, int((end - start).total_seconds() // step_s))
        return expected, [
            {
                "gap_start": start.isoformat(),
                "gap_end": end.isoformat(),
                "missing_bars": expected,
            }
        ] if expected > 0 else []

    missing_total = 0
    gaps: list[dict[str, Any]] = []
    for i in range(1, len(candles)):
        prev_t = candles[i - 1].open_time
        curr_t = candles[i].open_time
        diff_s = int((curr_t - prev_t).total_seconds())
        if diff_s > step_s:
            missed = max(1, (diff_s // step_s) - 1)
            missing_total += missed
            if len(gaps) < 50:
                gaps.append(
                    {
                        "gap_start": (prev_t + step).isoformat(),
                        "gap_end": curr_t.isoformat(),
                        "missing_bars": missed,
                    }
                )
    return missing_total, gaps


async def inspect_market_availability(
    db: AsyncSession,
    *,
    exchange: str,
    symbol: str,
    candle_interval: str,
    data_start: datetime | None = None,
    data_end: datetime | None = None,
) -> dict[str, Any]:
    """Inspect stored candle coverage, date bounds, and missing-data gaps."""
    bounds_row = (
        await db.execute(
            select(
                func.min(CandleRow.open_time),
                func.max(CandleRow.open_time),
                func.count(),
            ).where(
                CandleRow.exchange == exchange,
                CandleRow.symbol == symbol,
                CandleRow.interval == candle_interval,
                CandleRow.is_closed.is_(True),
            )
        )
    ).one()
    earliest, latest, total_stored = bounds_row[0], bounds_row[1], int(bounds_row[2] or 0)

    recorded_gaps = list(
        (
            await db.execute(
                select(DataGap)
                .where(
                    DataGap.exchange == exchange,
                    DataGap.symbol == symbol,
                    DataGap.interval == candle_interval,
                )
                .order_by(DataGap.gap_start.desc())
                .limit(20)
            )
        ).scalars()
    )

    eff_start = data_start or earliest
    eff_end = data_end or latest
    range_candles: list[Candle] = []
    missing_bars = 0
    gaps: list[dict[str, Any]] = []
    completeness_pct = 0.0

    if eff_start is not None and eff_end is not None and eff_end >= eff_start:
        range_candles = await store.load_candles(
            db,
            exchange,
            symbol,
            candle_interval,
            eff_start,
            eff_end + timedelta(seconds=1),
        )
        missing_bars, gaps = detect_candle_gaps(
            range_candles,
            interval=candle_interval,
            start=eff_start,
            end=eff_end,
        )
        denom = len(range_candles) + missing_bars
        completeness_pct = round((len(range_candles) / denom) * 100.0, 2) if denom > 0 else 0.0

    return {
        "exchange": exchange,
        "symbol": symbol,
        "candle_interval": candle_interval,
        "total_stored_bars": total_stored,
        "earliest_open_time": earliest.isoformat() if earliest else None,
        "latest_open_time": latest.isoformat() if latest else None,
        "range_bars": len(range_candles),
        "missing_bars_count": missing_bars,
        "completeness_pct": completeness_pct,
        "detected_gaps": gaps,
        "recorded_data_gaps": [
            {
                "gap_start": g.gap_start.isoformat(),
                "gap_end": g.gap_end.isoformat(),
                "repaired": g.repaired_at is not None,
            }
            for g in recorded_gaps
        ],
    }


async def create_versioned_dataset(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    name: str,
    exchange: str,
    symbol: str,
    candle_interval: str,
    data_start: datetime,
    data_end: datetime,
    project_id: uuid.UUID | None = None,
    spec: dict[str, Any] | None = None,
) -> StudioDataset:
    if data_end <= data_start:
        raise AppError(422, "invalid_range", "data_end must be strictly after data_start.")
    if candle_interval not in INTERVAL_SECONDS:
        raise AppError(
            422,
            "unsupported_interval",
            f"Unsupported candle_interval '{candle_interval}'.",
        )

    candles = await store.load_candles(
        db,
        exchange,
        symbol,
        candle_interval,
        data_start,
        data_end + timedelta(seconds=1),
    )
    if len(candles) < 30:
        raise AppError(
            422,
            "insufficient_market_data",
            f"Need at least 30 closed candles in selected window to create a Studio dataset "
            f"(found {len(candles)} for {exchange}:{symbol} {candle_interval}).",
        )

    missing_bars, gaps = detect_candle_gaps(
        candles, interval=candle_interval, start=data_start, end=data_end
    )
    sha = compute_candles_sha256(candles)

    closes = [float(c.close) for c in candles]
    vols = [float(c.volume) for c in candles]
    denom = len(candles) + missing_bars
    quality_report = {
        "completeness_pct": round((len(candles) / denom) * 100.0, 2) if denom > 0 else 100.0,
        "first_bar": candles[0].open_time.isoformat(),
        "last_bar": candles[-1].close_time.isoformat(),
        "price_min": round(min(closes), 6),
        "price_max": round(max(closes), 6),
        "period_return_pct": round(((closes[-1] / closes[0]) - 1.0) * 100.0, 4)
        if closes[0] > 0
        else 0.0,
        "total_volume": round(sum(vols), 6),
        "zero_volume_bars": sum(1 for v in vols if v <= 0),
    }

    max_ver = (
        await db.execute(
            select(func.max(StudioDataset.version)).where(
                StudioDataset.user_id == user_id,
                StudioDataset.name == name.strip(),
            )
        )
    ).scalar_one()
    next_version = int(max_ver or 0) + 1

    ds = StudioDataset(
        user_id=user_id,
        project_id=project_id,
        name=name.strip(),
        version=next_version,
        exchange=exchange,
        symbol=symbol,
        candle_interval=candle_interval,
        data_start=data_start,
        data_end=data_end,
        row_count=len(candles),
        missing_bars_count=missing_bars,
        gap_summary=gaps,
        quality_report=quality_report,
        content_sha256=sha,
        spec=spec or {},
    )
    db.add(ds)
    await db.flush()
    return ds


async def load_dataset_candles(db: AsyncSession, ds: StudioDataset) -> list[Candle]:
    return await store.load_candles(
        db,
        ds.exchange,
        ds.symbol,
        ds.candle_interval,
        ds.data_start,
        ds.data_end + timedelta(seconds=1),
    )


def export_candles_payload(
    candles: Sequence[Candle],
    *,
    fmt: str = "csv",
) -> tuple[str, str]:
    """Serialize dataset candles into ``(content, media_type)`` for CSV or JSONL download."""
    if fmt == "jsonl":
        lines = [
            json.dumps(
                {
                    "open_time": c.open_time.isoformat(),
                    "close_time": c.close_time.isoformat(),
                    "open": plain(c.open),
                    "high": plain(c.high),
                    "low": plain(c.low),
                    "close": plain(c.close),
                    "volume": plain(c.volume),
                }
            )
            for c in candles
        ]
        return "\n".join(lines), "application/x-ndjson"

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["open_time", "close_time", "open", "high", "low", "close", "volume"])
    for c in candles:
        writer.writerow(
            [
                c.open_time.isoformat(),
                c.close_time.isoformat(),
                plain(c.open),
                plain(c.high),
                plain(c.low),
                plain(c.close),
                plain(c.volume),
            ]
        )
    return buf.getvalue(), "text/csv"
