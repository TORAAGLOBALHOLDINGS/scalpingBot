"""Unit tests for:
1. `should_run_post_market_rollup` (16:05 ET close, 13:05 ET early close, holiday/weekend skip).
2. Historical options chain CSV/JSONL parser and 5m spot bar bucket derivation (`importer.py`).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from scalper.options.backtest.importer import (
    _derive_5m_bars_from_spot_points,
    _iter_raw_records,
    _parse_ts,
)
from scalper.options.marketdata.quotes import OptionsQuoteCache
from scalper.options.services.journal_and_analytics import should_run_post_market_rollup

NY = ZoneInfo("America/New_York")


def _ny_utc(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=NY).astimezone(UTC)


def test_should_run_post_market_rollup_regular_early_close_and_holidays() -> None:
    # Regular session Tue Dec 15, 2026: 16:04 ET -> False; 16:05 ET -> True
    due_1604, d1 = should_run_post_market_rollup(_ny_utc(2026, 12, 15, 16, 4))
    assert due_1604 is False
    assert d1 == date(2026, 12, 15)

    due_1605, d2 = should_run_post_market_rollup(_ny_utc(2026, 12, 15, 16, 5))
    assert due_1605 is True
    assert d2 == date(2026, 12, 15)

    # Early-close Black Friday Nov 27, 2026 (13:00 ET close): 13:03 -> False; 13:05 -> True
    due_bf_early, _ = should_run_post_market_rollup(_ny_utc(2026, 11, 27, 13, 3))
    assert due_bf_early is False
    due_bf_due, d_bf = should_run_post_market_rollup(_ny_utc(2026, 11, 27, 13, 5))
    assert due_bf_due is True
    assert d_bf == date(2026, 11, 27)

    # Good Friday holiday Apr 3, 2026 at 16:30 ET -> False
    due_hol, _ = should_run_post_market_rollup(_ny_utc(2026, 4, 3, 16, 30))
    assert due_hol is False

    # Saturday Dec 19, 2026 at 17:00 ET -> False
    due_wknd, _ = should_run_post_market_rollup(_ny_utc(2026, 12, 19, 17, 0))
    assert due_wknd is False


def test_importer_csv_jsonl_parsing_and_5m_bar_derivation() -> None:
    csv_text = (
        "occ_symbol,ts,bid,ask,delta,underlying_price\n"
        "F261231C00011000,2026-12-15T14:31:00Z,0.11,0.12,0.51,11.02\n"
        "F261231C00011000,2026-12-15T14:34:00Z,0.12,0.13,0.53,11.06\n"
    )
    rows = _iter_raw_records("csv", csv_text)
    assert len(rows) == 2
    assert rows[0]["occ_symbol"] == "F261231C00011000"

    jsonl_text = '{"occ_symbol":"F261231C00011000","ts":1765809000000,"bid":"0.11","ask":"0.12"}\n'
    jrows = _iter_raw_records("jsonl", jsonl_text)
    assert len(jrows) == 1
    parsed_dt = _parse_ts(jrows[0]["ts"])
    assert parsed_dt is not None and parsed_dt.tzinfo == UTC

    cache = OptionsQuoteCache()
    t1 = datetime(2026, 12, 15, 14, 31, tzinfo=UTC)
    t2 = datetime(2026, 12, 15, 14, 34, tzinfo=UTC)
    t3 = datetime(2026, 12, 15, 14, 36, tzinfo=UTC)
    derived = _derive_5m_bars_from_spot_points(
        {
            "F": [
                (t1, Decimal("11.02")),
                (t2, Decimal("11.08")),
                (t3, Decimal("11.05")),
            ]
        },
        cache,
    )
    assert derived == 2
    bars = cache.get_bars("F", "5m")
    assert len(bars) == 2
    assert bars[0].open == Decimal("11.02")
    assert bars[0].high == Decimal("11.08")
    assert bars[0].close == Decimal("11.08")
