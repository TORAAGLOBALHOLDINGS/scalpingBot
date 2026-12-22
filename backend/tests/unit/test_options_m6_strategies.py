"""Unit tests for Options M6 Strategy Engine:
- Strategy A: VWAP Breakout and Retest (CALL & PUT)
- Strategy B: Opening Range Breakout (configurable OR duration + volume + retest)
- Strategy C: Momentum Pullback (ATR impulse + controlled retracement + resumption)
- Strategy D: Trend Continuation (VWAP + rising/falling EMA9/EMA20 + RVOL + ROC)
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from scalper.options.domain.enums import OptionRight, OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.strategies.implementations import evaluate_strategy_bars

NY = ZoneInfo("America/New_York")


def _bar(ts: datetime, o: str, h: str, lo: str, c: str, vol: str = "100000") -> UnderlyingBar:
    return UnderlyingBar(
        symbol="SPY",
        ts=ts,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=Decimal(vol),
    )


def test_strategy_a_vwap_breakout_and_retest_call_and_put() -> None:
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars: list[UnderlyingBar] = []
    # 20 consolidation bars building EMA9 > EMA20 gently below resistance 100.50
    for i in range(20):
        base = Decimal("99.80") + Decimal(i) * Decimal("0.025")
        bars.append(
            _bar(
                start + timedelta(minutes=5 * i),
                str(base - Decimal("0.05")),
                str(min(Decimal("100.50"), base + Decimal("0.15"))),
                str(base - Decimal("0.15")),
                str(base),
                "100000",
            )
        )
    # Bar 20: breakout above 100.50 resistance
    bars.append(
        _bar(start + timedelta(minutes=100), "100.40", "100.85", "100.38", "100.80", "180000")
    )
    # Bar 21: controlled retest down to 100.52 (near 100.50 resistance)
    bars.append(
        _bar(start + timedelta(minutes=105), "100.78", "100.80", "100.52", "100.60", "120000")
    )
    # Bar 22: bullish confirmation candle with volume confirmation (RVOL > 1.15)
    bars.append(
        _bar(start + timedelta(minutes=110), "100.58", "101.05", "100.56", "100.98", "220000")
    )

    sig_call = evaluate_strategy_bars(
        OptionsStrategyKind.VWAP_BREAKOUT_RETEST, "SPY", bars, {"min_rvol": "1.15"}
    )
    assert sig_call is not None
    assert sig_call.direction is OptionRight.CALL
    assert sig_call.signal_quality >= Decimal("0.60")

    # Mirror bearish breakdown & failed support retest -> PUT
    put_bars: list[UnderlyingBar] = []
    for i in range(20):
        base = Decimal("100.20") - Decimal(i) * Decimal("0.025")
        put_bars.append(
            _bar(
                start + timedelta(minutes=5 * i),
                str(base + Decimal("0.05")),
                str(base + Decimal("0.15")),
                str(max(Decimal("99.50"), base - Decimal("0.15"))),
                str(base),
                "100000",
            )
        )
    put_bars.append(
        _bar(start + timedelta(minutes=100), "99.60", "99.62", "99.15", "99.20", "180000")
    )
    put_bars.append(
        _bar(start + timedelta(minutes=105), "99.22", "99.48", "99.20", "99.40", "120000")
    )
    put_bars.append(
        _bar(start + timedelta(minutes=110), "99.42", "99.44", "98.95", "99.02", "220000")
    )

    sig_put = evaluate_strategy_bars(
        OptionsStrategyKind.VWAP_BREAKOUT_RETEST, "SPY", put_bars, {"min_rvol": "1.15"}
    )
    assert sig_put is not None
    assert sig_put.direction is OptionRight.PUT


def test_strategy_b_opening_range_breakout_configurable_duration() -> None:
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars = [
        # 15-min opening range (09:30, 09:35, 09:40): OR High = 50.40, OR Low = 49.80
        _bar(start + timedelta(minutes=0), "50.00", "50.30", "49.80", "50.15", "100000"),
        _bar(start + timedelta(minutes=5), "50.15", "50.40", "50.05", "50.25", "100000"),
        _bar(start + timedelta(minutes=10), "50.25", "50.35", "50.00", "50.20", "100000"),
        # Post-OR breakout above 50.40 at 09:45
        _bar(start + timedelta(minutes=15), "50.22", "50.65", "50.20", "50.60", "160000"),
        # Retest of 50.40 at 09:50
        _bar(start + timedelta(minutes=20), "50.58", "50.60", "50.42", "50.48", "110000"),
        # Bullish volume-confirmed continuation at 09:55
        _bar(start + timedelta(minutes=25), "50.46", "50.85", "50.44", "50.80", "210000"),
    ]
    sig = evaluate_strategy_bars(
        OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
        "IWM",
        bars,
        {"opening_range_minutes": 15, "min_rvol": "1.15", "require_retest": True},
    )
    assert sig is not None
    assert sig.direction is OptionRight.CALL
    assert sig.rationale["opening_range_minutes"] == 15


def test_strategy_c_momentum_pullback_and_strategy_d_trend_continuation() -> None:
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars: list[UnderlyingBar] = []
    # 18 steady uptrend bars
    for i in range(18):
        px = Decimal("20.00") + Decimal(i) * Decimal("0.08")
        bars.append(
            _bar(
                start + timedelta(minutes=5 * i),
                str(px - Decimal("0.04")),
                str(px + Decimal("0.06")),
                str(px - Decimal("0.06")),
                str(px),
                "100000",
            )
        )
    # 5-bar strong impulse from 21.40 -> 22.40 (1.00 range >> ATR)
    for j in range(5):
        px = Decimal("21.50") + Decimal(j) * Decimal("0.22")
        bars.append(
            _bar(
                start + timedelta(minutes=90 + 5 * j),
                str(px - Decimal("0.15")),
                str(px + Decimal("0.05")),
                str(px - Decimal("0.18")),
                str(px),
                "150000",
            )
        )
    # Controlled ~40% pullback bar (impulse low ~21.32, high ~22.43 -> pullback low 21.98)
    bars.append(_bar(start + timedelta(minutes=115), "22.36", "22.38", "21.98", "22.05", "95000"))
    # Bullish resumption bar closing above pullback high 22.38 with strong RVOL
    bars.append(_bar(start + timedelta(minutes=120), "22.06", "22.58", "22.04", "22.52", "240000"))

    sig_c = evaluate_strategy_bars(OptionsStrategyKind.MOMENTUM_PULLBACK, "SOFI", bars, {})
    assert sig_c is not None
    assert sig_c.direction is OptionRight.CALL
    # MomentumPullback applies a 0.25 * ATR(14) anti-whipsaw buffer below pullback_bar.low (21.98)
    assert sig_c.invalidation_price is not None
    assert sig_c.invalidation_price < Decimal("21.98")

    sig_d = evaluate_strategy_bars(OptionsStrategyKind.TREND_CONTINUATION, "SOFI", bars, {})
    assert sig_d is not None
    assert sig_d.direction is OptionRight.CALL
    # TrendContinuation applies a 0.25 * ATR(14) anti-whipsaw buffer below min(ema_slow, vwap)
    assert sig_d.invalidation_price is not None
    expected_unbuffered = min(
        Decimal(sig_d.indicators["ema_slow"]),
        Decimal(sig_d.indicators["vwap"]),
    )
    assert sig_d.invalidation_price < expected_unbuffered
