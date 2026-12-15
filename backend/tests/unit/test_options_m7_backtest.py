"""Unit tests for Options M7 Backtesting Engine (§9):
- Mandatory ``approximation_synthetic`` labeling when historical option chain quotes are missing
- ``qualified_historical_chains`` labeling when recorded historical chain quotes cover entries/exits
- Strict anti-lookahead guarantee: mutating future bars after bar ``t`` never alters entry signals
  or entry prices taken on bar ``t + 1``!
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from scalper.options.backtest.engine import (
    BacktestConfigSpec,
    HistoricalOptionQuotePoint,
    run_options_backtest,
)
from scalper.options.domain.enums import OptionRight, OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar

NY = ZoneInfo("America/New_York")


def _orb_bars(future_crash: bool = False) -> list[UnderlyingBar]:
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars = [
        # 15m ORB (09:30-09:40): High 11.40, Low 11.00
        UnderlyingBar(
            "F",
            start + timedelta(minutes=0),
            Decimal("11.10"),
            Decimal("11.30"),
            Decimal("11.00"),
            Decimal("11.20"),
            Decimal("100000"),
        ),
        UnderlyingBar(
            "F",
            start + timedelta(minutes=5),
            Decimal("11.20"),
            Decimal("11.40"),
            Decimal("11.15"),
            Decimal("11.25"),
            Decimal("100000"),
        ),
        UnderlyingBar(
            "F",
            start + timedelta(minutes=10),
            Decimal("11.25"),
            Decimal("11.35"),
            Decimal("11.10"),
            Decimal("11.22"),
            Decimal("100000"),
        ),
        # Padding inside/post OR
        UnderlyingBar(
            "F",
            start + timedelta(minutes=15),
            Decimal("11.22"),
            Decimal("11.36"),
            Decimal("11.18"),
            Decimal("11.30"),
            Decimal("100000"),
        ),
        UnderlyingBar(
            "F",
            start + timedelta(minutes=20),
            Decimal("11.30"),
            Decimal("11.38"),
            Decimal("11.24"),
            Decimal("11.34"),
            Decimal("100000"),
        ),
        # Breakout above 11.40 at bar 5 (09:55)
        UnderlyingBar(
            "F",
            start + timedelta(minutes=25),
            Decimal("11.34"),
            Decimal("11.58"),
            Decimal("11.32"),
            Decimal("11.55"),
            Decimal("160000"),
        ),
        # Retest of 11.40 at bar 6 (10:00)
        UnderlyingBar(
            "F",
            start + timedelta(minutes=30),
            Decimal("11.54"),
            Decimal("11.56"),
            Decimal("11.41"),
            Decimal("11.46"),
            Decimal("110000"),
        ),
        # Bullish confirmation at bar 7 (10:05) -> triggers entry on bar 8 (10:10)!
        UnderlyingBar(
            "F",
            start + timedelta(minutes=35),
            Decimal("11.45"),
            Decimal("11.68"),
            Decimal("11.44"),
            Decimal("11.65"),
            Decimal("240000"),
        ),
        # Execution bar 8 (10:10)
        UnderlyingBar(
            "F",
            start + timedelta(minutes=40),
            Decimal("11.66"),
            Decimal("11.80"),
            Decimal("11.62"),
            Decimal("11.78"),
            Decimal("180000"),
        ),
    ]
    # Trailing bars 9..13 (different future outcome to test zero look-ahead bias on entry!)
    for k in range(5):
        ts = start + timedelta(minutes=45 + 5 * k)
        if future_crash:
            px = Decimal("10.50") - Decimal(k) * Decimal("0.20")
        else:
            px = Decimal("11.85") + Decimal(k) * Decimal("0.15")
        bars.append(
            UnderlyingBar(
                "F", ts, px, px + Decimal("0.08"), px - Decimal("0.08"), px, Decimal("150000")
            )
        )
    return bars


def test_backtest_labels_synthetic_approximations_and_prevents_lookahead() -> None:
    spec = BacktestConfigSpec(
        strategy_kind=OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
        parameters={"opening_range_minutes": 15, "min_rvol": "1.15", "require_retest": True},
        starting_capital=Decimal("500"),
        max_premium_per_trade=Decimal("200"),
        slippage_bps=Decimal("0"),
    )

    res_rally = run_options_backtest({"F": _orb_bars(future_crash=False)}, spec)
    res_crash = run_options_backtest({"F": _orb_bars(future_crash=True)}, spec)

    assert res_rally.is_approximation is True
    assert res_rally.data_quality == "approximation_synthetic"
    assert "APPROXIMATION" in res_rally.data_quality_notice
    assert res_rally.trades_count >= 1
    assert res_crash.trades_count >= 1

    # Anti-lookahead proof: entry timestamp and entry fill price on bar 8 are IDENTICAL regardless
    # of whether bars 9..13 rallied or crashed!
    t_rally = res_rally.trades_ledger[0]
    t_crash = res_crash.trades_ledger[0]
    assert t_rally["entry_ts"] == t_crash["entry_ts"]
    assert t_rally["entry_price"] == t_crash["entry_price"]


def test_backtest_marks_qualified_when_historical_option_chain_quotes_exist() -> None:
    bars = _orb_bars(future_crash=False)
    exp = date(2027, 1, 2)
    occ = "F     270102C00012000"
    quotes = [
        HistoricalOptionQuotePoint(
            ts=b.ts,
            occ_symbol=occ,
            underlying_symbol="F",
            expiration_date=exp,
            right=OptionRight.CALL,
            strike=Decimal("12"),
            bid=Decimal("0.30") + Decimal(idx) * Decimal("0.03"),
            ask=Decimal("0.32") + Decimal(idx) * Decimal("0.03"),
        )
        for idx, b in enumerate(bars)
    ]
    spec = BacktestConfigSpec(
        strategy_kind=OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
        parameters={"opening_range_minutes": 15, "min_rvol": "1.15", "require_retest": True},
        starting_capital=Decimal("500"),
        max_premium_per_trade=Decimal("200"),
    )
    res = run_options_backtest({"F": bars}, spec, historical_quotes_by_symbol={"F": quotes})
    assert res.trades_count >= 1
    assert res.is_approximation is False
    assert res.data_quality == "qualified_historical_chains"
    assert res.trades_ledger[0]["pricing_source"] == "historical_chain"
