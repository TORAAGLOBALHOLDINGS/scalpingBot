"""Historical Options Chain Importer & CLI (`python -m scalper.options.backtest.importer`).

Ingests historical two-sided option chain quotes and Greeks (CSV or JSONL) into
`options_contracts` and `options_market_quotes` so `run_options_backtest` executes in
`qualified_historical_chains` mode (`is_approximation = False`, §9).

Data-integrity invariants:
1. Every OCC option symbol is parsed and normalized to canonical 21-char OSI (`OccSymbol.padded()`).
2. Every row must carry a valid UTC timestamp and executable two-sided quotes (`bid > 0`,
   `ask > 0`, `ask >= bid`). Crossed, zero, negative, or `last`-only rows are rejected and
   counted — `last` traded price is NEVER substituted for `bid` or `ask`.
3. All monetary and Greek fields are parsed strictly as `Decimal` (never IEEE floats).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.errors import AppError
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from scalper.options.marketdata.bar_store import upsert_underlying_bars
from scalper.options.marketdata.quotes import (
    OptionsQuoteCache,
    UnderlyingBar,
    get_options_quote_cache,
)
from scalper.options.persistence.models import OptionsContract, OptionsMarketQuote

MAX_HTTP_IMPORT_BYTES = 2 * 1024 * 1024
MAX_HTTP_IMPORT_ROWS = 10_000
UPSERT_CHUNK_SIZE = 400


@dataclass(frozen=True, slots=True)
class HistoricalQuoteImportSummary:
    contracts_upserted: int
    quotes_upserted: int
    bars_derived: int
    skipped_invalid_rows: int
    underlyings: list[str]
    min_ts: datetime | None
    max_ts: datetime | None
    rejection_reasons: dict[str, int]


@dataclass(frozen=True, slots=True)
class QuoteArchiveCoverage:
    underlying_symbol: str
    distinct_contracts: int
    quote_rows: int
    min_ts: datetime
    max_ts: datetime


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "" or val in {"null", "None", "NaN", "nan", "Infinity", "-Infinity"}:
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _parse_ts(val: Any) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, Decimal)):
        num = int(val)
        if num <= 0:
            return None
        sec = num / 1000.0 if num > 10_000_000_000 else float(num)
        return datetime.fromtimestamp(sec, tz=UTC)
    txt = str(val).strip()
    if not txt:
        return None
    if txt.isdigit():
        num = int(txt)
        sec = num / 1000.0 if num > 10_000_000_000 else float(num)
        return datetime.fromtimestamp(sec, tz=UTC)
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iter_raw_records(fmt: str, payload: str) -> list[dict[str, Any]]:
    clean_fmt = fmt.strip().lower()
    if clean_fmt == "csv":
        reader = csv.DictReader(io.StringIO(payload))
        return [
            {str(k).strip().lower(): v for k, v in row.items() if k is not None} for row in reader
        ]
    if clean_fmt in {"jsonl", "ndjson"}:
        out: list[dict[str, Any]] = []
        for line in payload.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            parsed = json.loads(stripped, parse_float=Decimal)
            if isinstance(parsed, dict):
                out.append({str(k).strip().lower(): v for k, v in parsed.items()})
        return out
    if clean_fmt == "json":
        parsed = json.loads(payload, parse_float=Decimal)
        if isinstance(parsed, list):
            return [
                {str(k).strip().lower(): v for k, v in item.items()}
                for item in parsed
                if isinstance(item, dict)
            ]
        raise AppError(
            422, "invalid_json_payload", "JSON quote import expects an array of objects."
        )
    raise AppError(
        422,
        "unsupported_import_format",
        f"Unsupported format '{fmt}'. Expected 'csv', 'jsonl', or 'json'.",
    )


def _bucket_5m(ts: datetime) -> datetime:
    minute = (ts.minute // 5) * 5
    return ts.replace(minute=minute, second=0, microsecond=0)


def _derive_5m_bars_from_spot_points(
    spot_points: dict[str, list[tuple[datetime, Decimal]]],
    cache: OptionsQuoteCache,
) -> int:
    """Construct chronological 5m `UnderlyingBar` series from imported `underlying_price` ticks
    when `cache` does not already hold 5m bars covering those timestamps."""
    derived_total = 0
    for sym, pts in spot_points.items():
        if not pts:
            continue
        pts_sorted = sorted(pts, key=lambda p: p[0])
        buckets: dict[datetime, list[Decimal]] = defaultdict(list)
        for ts, px in pts_sorted:
            buckets[_bucket_5m(ts)].append(px)

        existing = {b.ts: b for b in cache.get_bars(sym, "5m")}
        added = 0
        for b_ts, prices in sorted(buckets.items()):
            if b_ts in existing:
                continue
            existing[b_ts] = UnderlyingBar(
                symbol=sym,
                ts=b_ts,
                open=prices[0],
                high=max(prices),
                low=min(prices),
                close=prices[-1],
                volume=Decimal("150000"),
                vwap=sum(prices, Decimal(0)) / Decimal(len(prices)),
            )
            added += 1
        if added > 0:
            cache.put_bars(sym, "5m", list(existing.values()))
            derived_total += added
    return derived_total


async def import_historical_option_quotes(
    db: AsyncSession,
    *,
    fmt: str,
    payload: str,
    source: str = "imported",
    derive_underlying_bars: bool = True,
    quote_cache: OptionsQuoteCache | None = None,
    max_rows: int | None = MAX_HTTP_IMPORT_ROWS,
) -> HistoricalQuoteImportSummary:
    """Validate and bulk-upsert historical option quotes + contracts into PostgreSQL/TimescaleDB."""
    if not payload or not payload.strip():
        raise AppError(422, "empty_import_payload", "Quote import payload cannot be empty.")

    clean_src = source.strip().lower()[:16] or "imported"
    try:
        records = _iter_raw_records(fmt, payload)
    except (json.JSONDecodeError, csv.Error) as exc:
        raise AppError(422, "malformed_import_payload", f"Failed to parse {fmt}: {exc}") from None

    if max_rows is not None and len(records) > max_rows:
        raise AppError(
            422,
            "import_row_limit_exceeded",
            f"Import payload has {len(records)} rows (max {max_rows} per HTTP request; "
            f"use `python -m scalper.options.backtest.importer` for larger archives).",
        )

    contracts_by_occ: dict[str, dict[str, Any]] = {}
    quotes_by_key: dict[tuple[str, datetime], dict[str, Any]] = {}
    spot_points: dict[str, list[tuple[datetime, Decimal]]] = defaultdict(list)
    rejections: dict[str, int] = defaultdict(int)
    skipped = 0
    min_ts: datetime | None = None
    max_ts: datetime | None = None

    for rec in records:
        raw_occ = rec.get("occ_symbol") or rec.get("symbol") or rec.get("option_symbol")
        if not raw_occ:
            skipped += 1
            rejections["missing_occ_symbol"] += 1
            continue
        try:
            occ = OccSymbol.parse(str(raw_occ))
        except InvalidOccSymbol:
            skipped += 1
            rejections["invalid_occ_symbol"] += 1
            continue

        ts = _parse_ts(rec.get("ts") or rec.get("timestamp") or rec.get("time"))
        if ts is None:
            skipped += 1
            rejections["invalid_timestamp"] += 1
            continue

        bid = _opt_dec(rec.get("bid") or rec.get("bid_price"))
        ask = _opt_dec(rec.get("ask") or rec.get("ask_price"))
        if bid is None or ask is None or bid <= 0 or ask <= 0:
            skipped += 1
            rejections["missing_or_nonpositive_bid_ask"] += 1
            continue
        if ask < bid:
            skipped += 1
            rejections["crossed_bid_ask"] += 1
            continue

        padded_occ = occ.padded()
        contracts_by_occ[padded_occ] = {
            "occ_symbol": padded_occ,
            "underlying_symbol": occ.root,
            "root_symbol": occ.root,
            "expiration_date": occ.expiration,
            "option_right": occ.right.value,
            "strike": occ.strike,
            "multiplier": 100,
            "streamer_symbol": occ.compact(),
            "active": True,
            "source_broker": clean_src,
        }

        spot = _opt_dec(rec.get("underlying_price") or rec.get("spot") or rec.get("underlying_px"))
        if spot is not None and spot > 0:
            spot_points[occ.root].append((ts, spot))

        quotes_by_key[(padded_occ, ts)] = {
            "occ_symbol": padded_occ,
            "ts": ts,
            "bid": bid,
            "ask": ask,
            "bid_size": _opt_dec(rec.get("bid_size") or rec.get("bidsize")),
            "ask_size": _opt_dec(rec.get("ask_size") or rec.get("asksize")),
            "last": _opt_dec(rec.get("last") or rec.get("last_price")),
            "volume": _opt_dec(rec.get("volume")),
            "open_interest": _opt_dec(rec.get("open_interest") or rec.get("oi")),
            "implied_volatility": _opt_dec(
                rec.get("implied_volatility") or rec.get("iv") or rec.get("mid_iv")
            ),
            "delta": _opt_dec(rec.get("delta")),
            "gamma": _opt_dec(rec.get("gamma")),
            "theta": _opt_dec(rec.get("theta")),
            "vega": _opt_dec(rec.get("vega")),
            "underlying_price": spot,
            "source": clean_src,
        }
        if min_ts is None or ts < min_ts:
            min_ts = ts
        if max_ts is None or ts > max_ts:
            max_ts = ts

    contract_list = list(contracts_by_occ.values())
    for idx in range(0, len(contract_list), UPSERT_CHUNK_SIZE):
        chunk = contract_list[idx : idx + UPSERT_CHUNK_SIZE]
        c_stmt = pg_insert(OptionsContract).values(chunk)
        c_stmt = c_stmt.on_conflict_do_update(
            index_elements=["occ_symbol"],
            set_={
                "active": True,
                "streamer_symbol": c_stmt.excluded.streamer_symbol,
            },
        )
        await db.execute(c_stmt)

    quote_list = list(quotes_by_key.values())
    for idx in range(0, len(quote_list), UPSERT_CHUNK_SIZE):
        chunk = quote_list[idx : idx + UPSERT_CHUNK_SIZE]
        q_stmt = pg_insert(OptionsMarketQuote).values(chunk)
        q_stmt = q_stmt.on_conflict_do_update(
            index_elements=["occ_symbol", "ts"],
            set_={
                "bid": q_stmt.excluded.bid,
                "ask": q_stmt.excluded.ask,
                "bid_size": q_stmt.excluded.bid_size,
                "ask_size": q_stmt.excluded.ask_size,
                "last": q_stmt.excluded.last,
                "volume": q_stmt.excluded.volume,
                "open_interest": q_stmt.excluded.open_interest,
                "implied_volatility": q_stmt.excluded.implied_volatility,
                "delta": q_stmt.excluded.delta,
                "gamma": q_stmt.excluded.gamma,
                "theta": q_stmt.excluded.theta,
                "vega": q_stmt.excluded.vega,
                "underlying_price": q_stmt.excluded.underlying_price,
                "source": q_stmt.excluded.source,
            },
        )
        await db.execute(q_stmt)

    await db.commit()

    bars_derived = 0
    if derive_underlying_bars and spot_points:
        cache = quote_cache or get_options_quote_cache()
        bars_derived = _derive_5m_bars_from_spot_points(spot_points, cache)
        derived_rows = [b for root_sym in spot_points for b in cache.get_bars(root_sym, "5m")]
        if derived_rows:
            await upsert_underlying_bars(
                db,
                derived_rows,
                timeframe="5m",
                source=f"{clean_src[:11]}_spot",
                overwrite_existing=False,
            )
            await db.commit()

    underlyings = sorted({c["underlying_symbol"] for c in contract_list})
    return HistoricalQuoteImportSummary(
        contracts_upserted=len(contract_list),
        quotes_upserted=len(quote_list),
        bars_derived=bars_derived,
        skipped_invalid_rows=skipped,
        underlyings=underlyings,
        min_ts=min_ts,
        max_ts=max_ts,
        rejection_reasons=dict(rejections),
    )


async def list_quote_archive_coverage(db: AsyncSession) -> list[QuoteArchiveCoverage]:
    """Summarize archived `options_market_quotes` coverage grouped by underlying root symbol."""
    root_expr = func.trim(func.substr(OptionsMarketQuote.occ_symbol, 1, 6))
    rows = (
        await db.execute(
            select(
                root_expr.label("root"),
                func.count(func.distinct(OptionsMarketQuote.occ_symbol)).label("contracts"),
                func.count().label("quotes"),
                func.min(OptionsMarketQuote.ts).label("min_ts"),
                func.max(OptionsMarketQuote.ts).label("max_ts"),
            )
            .group_by(root_expr)
            .order_by(root_expr.asc())
        )
    ).all()
    out: list[QuoteArchiveCoverage] = []
    for r in rows:
        if not r.root or r.min_ts is None or r.max_ts is None:
            continue
        out.append(
            QuoteArchiveCoverage(
                underlying_symbol=str(r.root).upper(),
                distinct_contracts=int(r.contracts),
                quote_rows=int(r.quotes),
                min_ts=r.min_ts,
                max_ts=r.max_ts,
            )
        )
    return out


async def _cli_main(*, fmt: str, raw: str, source: str) -> int:
    sm = get_sessionmaker()
    try:
        async with sm() as db:
            summary = await import_historical_option_quotes(
                db,
                fmt=fmt,
                payload=raw,
                source=source,
                derive_underlying_bars=True,
                max_rows=None,
            )
        print(
            json.dumps(
                {
                    "contracts_upserted": summary.contracts_upserted,
                    "quotes_upserted": summary.quotes_upserted,
                    "bars_derived": summary.bars_derived,
                    "skipped_invalid_rows": summary.skipped_invalid_rows,
                    "underlyings": summary.underlyings,
                    "min_ts": summary.min_ts.isoformat() if summary.min_ts else None,
                    "max_ts": summary.max_ts.isoformat() if summary.max_ts else None,
                    "rejection_reasons": summary.rejection_reasons,
                },
                indent=2,
            )
        )
    finally:
        await dispose_engine()
    return 0


def main() -> None:  # pragma: no cover - CLI wrapper
    parser = argparse.ArgumentParser(
        description="Import historical two-sided option chain quotes into options_market_quotes."
    )
    parser.add_argument("--file", required=True, help="Path to CSV, JSONL, or JSON quote archive.")
    parser.add_argument(
        "--format",
        choices=["csv", "jsonl", "json"],
        default=None,
        help="File format (auto-detected from extension if omitted).",
    )
    parser.add_argument(
        "--source",
        default="cli_import",
        help="Source label stored in options_market_quotes.source (max 16 chars).",
    )
    ns = parser.parse_args()
    fpath = Path(ns.file)
    if not fpath.is_file():
        raise SystemExit(f"File not found: {fpath}")
    raw = fpath.read_text(encoding="utf-8")
    fmt = ns.format or ("jsonl" if fpath.suffix.lower() in {".jsonl", ".ndjson"} else "csv")
    raise SystemExit(asyncio.run(_cli_main(fmt=fmt, raw=raw, source=ns.source)))


if __name__ == "__main__":  # pragma: no cover
    main()
