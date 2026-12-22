"""Four canonical Options Day-Trading Strategies (§5):

* Strategy A: ``VwapBreakoutRetestStrategy`` (CALL & PUT breakout + retest + candle + volume)
* Strategy B: ``OpeningRangeBreakoutStrategy`` (configurable OR duration + volume + retest)
* Strategy C: ``MomentumPullbackStrategy`` (impulse move + controlled retracement + resumption)
* Strategy D: ``TrendContinuationStrategy`` (VWAP + EMA9/EMA20 alignment + RVOL + momentum)
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from scalper.options.domain.enums import OptionRight, OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.strategies.base import (
    OptionsStrategySignalCandidate,
    bool_param,
    clamp_unit,
    compute_atr,
    compute_ema_series,
    compute_rvol,
    compute_session_vwap,
    dec_param,
    int_param,
)

ZERO = Decimal(0)


def _session_bars_for_latest_day(
    bars: Sequence[UnderlyingBar], timezone: str
) -> list[UnderlyingBar]:
    if not bars:
        return []
    tz = ZoneInfo(timezone)
    ordered = sorted(bars, key=lambda b: b.ts)
    latest_date = ordered[-1].ts.astimezone(tz).date()
    session = [
        b
        for b in ordered
        if b.ts.astimezone(tz).date() == latest_date
        and (9 * 60 + 30)
        <= (b.ts.astimezone(tz).hour * 60 + b.ts.astimezone(tz).minute)
        < (16 * 60)
    ]
    return session if len(session) >= 4 else ordered[-78:]


class VwapBreakoutRetestStrategy:
    """Strategy A: VWAP Breakout and Retest (§5 Strategy A)."""

    kind = OptionsStrategyKind.VWAP_BREAKOUT_RETEST

    def evaluate(
        self,
        symbol: str,
        bars: Sequence[UnderlyingBar],
        parameters: dict[str, Any],
        *,
        timezone: str = "America/New_York",
    ) -> OptionsStrategySignalCandidate | None:
        ordered = sorted(bars, key=lambda b: b.ts)
        fast_p = int_param(parameters, "ema_fast", 9)
        slow_p = int_param(parameters, "ema_slow", 20)
        lookback = int_param(parameters, "level_lookback_bars", 12)
        min_rvol = dec_param(parameters, "min_rvol", "1.15")
        tol_atr = dec_param(parameters, "retest_tolerance_atr", "0.45")

        min_bars = max(slow_p + 2, lookback + 4)
        if len(ordered) < min_bars:
            return None

        closes = [b.close for b in ordered]
        ema_fast_s = compute_ema_series(closes, fast_p)
        ema_slow_s = compute_ema_series(closes, slow_p)
        if not ema_fast_s or not ema_slow_s:
            return None
        ema_fast = ema_fast_s[-1]
        ema_slow = ema_slow_s[-1]

        session_bars = _session_bars_for_latest_day(ordered, timezone)
        vwap = compute_session_vwap(session_bars)
        atr = compute_atr(ordered, 14)
        rvol = compute_rvol(ordered, 15)
        if vwap is None or atr is None or atr <= 0 or rvol is None or rvol < min_rvol:
            return None

        # Prior structure window excludes latest 3 bars (breakout bar, retest bar, confirmation bar)
        ref_bars = ordered[-(lookback + 3) : -3]
        if len(ref_bars) < 4:
            return None
        resistance = max(b.high for b in ref_bars)
        support = min(b.low for b in ref_bars)

        recent_3 = ordered[-3:]
        confirm_bar = ordered[-1]
        retest_bars = ordered[-2:]
        tol = atr * tol_atr
        px = confirm_bar.close

        indicators = {
            "vwap": f"{vwap:.4f}",
            "ema_fast": f"{ema_fast:.4f}",
            "ema_slow": f"{ema_slow:.4f}",
            "atr_14": f"{atr:.4f}",
            "rvol": f"{rvol:.2f}",
            "resistance": f"{resistance:.4f}",
            "support": f"{support:.4f}",
        }

        # CALL: price > VWAP, EMA9 > EMA20, breakout, successful retest, bullish candle, volume
        broke_res = any(b.close > resistance for b in recent_3[:-1])
        retested_res = any(
            (b.low <= resistance + tol) and (b.low >= resistance - tol) for b in retest_bars
        )
        bullish_confirm = confirm_bar.close > confirm_bar.open and confirm_bar.close > resistance
        if px > vwap and ema_fast > ema_slow and broke_res and retested_res and bullish_confirm:
            quality = clamp_unit(
                Decimal("0.60")
                + min(Decimal("0.20"), (rvol - min_rvol) * Decimal("0.15"))
                + min(Decimal("0.20"), ((px - resistance) / atr) * Decimal("0.20"))
            )
            return OptionsStrategySignalCandidate(
                strategy_kind=self.kind,
                underlying_symbol=symbol.upper(),
                direction=OptionRight.CALL,
                signal_quality=quality,
                underlying_price=px,
                invalidation_price=resistance - tol,
                indicators=indicators,
                rationale={
                    "setup": "vwap_resistance_breakout_retest_call",
                    "above_vwap": True,
                    "ema_alignment": "bullish",
                    "resistance_broken_and_retested": str(resistance),
                    "volume_confirmed_rvol": f"{rvol:.2f}",
                },
            )

        # PUT: price < VWAP, EMA9 < EMA20, breakdown, failed support retest, bearish candle, volume
        broke_sup = any(b.close < support for b in recent_3[:-1])
        retested_sup = any(
            (b.high >= support - tol) and (b.high <= support + tol) for b in retest_bars
        )
        bearish_confirm = confirm_bar.close < confirm_bar.open and confirm_bar.close < support
        if px < vwap and ema_fast < ema_slow and broke_sup and retested_sup and bearish_confirm:
            quality = clamp_unit(
                Decimal("0.60")
                + min(Decimal("0.20"), (rvol - min_rvol) * Decimal("0.15"))
                + min(Decimal("0.20"), ((support - px) / atr) * Decimal("0.20"))
            )
            return OptionsStrategySignalCandidate(
                strategy_kind=self.kind,
                underlying_symbol=symbol.upper(),
                direction=OptionRight.PUT,
                signal_quality=quality,
                underlying_price=px,
                invalidation_price=support + tol,
                indicators=indicators,
                rationale={
                    "setup": "vwap_support_breakdown_retest_put",
                    "below_vwap": True,
                    "ema_alignment": "bearish",
                    "support_broken_and_retested": str(support),
                    "volume_confirmed_rvol": f"{rvol:.2f}",
                },
            )

        return None


class OpeningRangeBreakoutStrategy:
    """Strategy B: Opening Range Breakout with configurable OR duration (§5 Strategy B)."""

    kind = OptionsStrategyKind.OPENING_RANGE_BREAKOUT

    def evaluate(
        self,
        symbol: str,
        bars: Sequence[UnderlyingBar],
        parameters: dict[str, Any],
        *,
        timezone: str = "America/New_York",
    ) -> OptionsStrategySignalCandidate | None:
        ordered = sorted(bars, key=lambda b: b.ts)
        if len(ordered) < 6:
            return None

        or_minutes = max(5, min(90, int_param(parameters, "opening_range_minutes", 15)))
        min_rvol = dec_param(parameters, "min_rvol", "1.15")
        require_retest = bool_param(parameters, "require_retest", True)
        tol_atr = dec_param(parameters, "retest_tolerance_atr", "0.40")

        tz = ZoneInfo(timezone)
        latest_date = ordered[-1].ts.astimezone(tz).date()
        open_min = 9 * 60 + 30
        or_end_min = open_min + or_minutes

        or_bars: list[UnderlyingBar] = []
        post_or_bars: list[UnderlyingBar] = []
        for b in ordered:
            loc = b.ts.astimezone(tz)
            if loc.date() != latest_date:
                continue
            mins = loc.hour * 60 + loc.minute
            if open_min <= mins < or_end_min:
                or_bars.append(b)
            elif or_end_min <= mins < 16 * 60:
                post_or_bars.append(b)

        if not or_bars or not post_or_bars:
            return None

        or_high = max(b.high for b in or_bars)
        or_low = min(b.low for b in or_bars)
        if or_high <= or_low:
            return None

        atr = compute_atr(ordered, 14) or (or_high - or_low)
        rvol = compute_rvol(ordered, 15)
        if rvol is None or rvol < min_rvol:
            return None

        tol = atr * tol_atr
        last = post_or_bars[-1]
        px = last.close
        or_mid = (or_high + or_low) / Decimal(2)

        indicators = {
            "or_high": f"{or_high:.4f}",
            "or_low": f"{or_low:.4f}",
            "or_minutes": str(or_minutes),
            "atr_14": f"{atr:.4f}",
            "rvol": f"{rvol:.2f}",
        }

        if px > or_high and last.close > last.open:
            if require_retest:
                if len(post_or_bars) < 2:
                    return None
                broke = any(b.close > or_high for b in post_or_bars[:-1])
                retested = any(
                    (b.low <= or_high + tol) and (b.low >= or_high - tol) for b in post_or_bars[-2:]
                )
                if not (broke and retested):
                    return None
            quality = clamp_unit(
                Decimal("0.62")
                + min(
                    Decimal("0.30"), ((px - or_high) / max(atr, Decimal("0.01"))) * Decimal("0.25")
                )
            )
            return OptionsStrategySignalCandidate(
                strategy_kind=self.kind,
                underlying_symbol=symbol.upper(),
                direction=OptionRight.CALL,
                signal_quality=quality,
                underlying_price=px,
                invalidation_price=max(or_mid, or_high - tol),
                indicators=indicators,
                rationale={
                    "setup": "opening_range_breakout_call",
                    "opening_range_minutes": or_minutes,
                    "or_high": str(or_high),
                    "retest_verified": require_retest,
                    "rvol": f"{rvol:.2f}",
                },
            )

        if px < or_low and last.close < last.open:
            if require_retest:
                if len(post_or_bars) < 2:
                    return None
                broke = any(b.close < or_low for b in post_or_bars[:-1])
                retested = any(
                    (b.high >= or_low - tol) and (b.high <= or_low + tol) for b in post_or_bars[-2:]
                )
                if not (broke and retested):
                    return None
            quality = clamp_unit(
                Decimal("0.62")
                + min(
                    Decimal("0.30"), ((or_low - px) / max(atr, Decimal("0.01"))) * Decimal("0.25")
                )
            )
            return OptionsStrategySignalCandidate(
                strategy_kind=self.kind,
                underlying_symbol=symbol.upper(),
                direction=OptionRight.PUT,
                signal_quality=quality,
                underlying_price=px,
                invalidation_price=min(or_mid, or_low + tol),
                indicators=indicators,
                rationale={
                    "setup": "opening_range_breakdown_put",
                    "opening_range_minutes": or_minutes,
                    "or_low": str(or_low),
                    "retest_verified": require_retest,
                    "rvol": f"{rvol:.2f}",
                },
            )

        return None


class MomentumPullbackStrategy:
    """Strategy C: Directional momentum followed by controlled retracement (§5 Strategy C)."""

    kind = OptionsStrategyKind.MOMENTUM_PULLBACK

    def evaluate(
        self,
        symbol: str,
        bars: Sequence[UnderlyingBar],
        parameters: dict[str, Any],
        *,
        timezone: str = "America/New_York",
    ) -> OptionsStrategySignalCandidate | None:
        ordered = sorted(bars, key=lambda b: b.ts)
        fast_p = int_param(parameters, "ema_fast", 9)
        slow_p = int_param(parameters, "ema_slow", 20)
        impulse_bars = int_param(parameters, "impulse_bars", 5)
        impulse_atr_mult = dec_param(parameters, "min_impulse_atr", "1.40")
        min_retrace = dec_param(parameters, "min_retracement_pct", "0.25")
        max_retrace = dec_param(parameters, "max_retracement_pct", "0.65")

        if len(ordered) < max(slow_p + 2, impulse_bars + 4):
            return None

        closes = [b.close for b in ordered]
        ema_fast_s = compute_ema_series(closes, fast_p)
        ema_slow_s = compute_ema_series(closes, slow_p)
        if not ema_fast_s or not ema_slow_s:
            return None
        ema_fast = ema_fast_s[-1]
        ema_slow = ema_slow_s[-1]

        vwap = compute_session_vwap(_session_bars_for_latest_day(ordered, timezone))
        atr = compute_atr(ordered, 14)
        if vwap is None or atr is None or atr <= 0:
            return None

        # Impulse window followed by 2-bar pullback + latest resumption bar
        imp_slice = ordered[-(impulse_bars + 2) : -2]
        pullback_bar = ordered[-2]
        confirm_bar = ordered[-1]
        px = confirm_bar.close

        imp_low = min(b.low for b in imp_slice)
        imp_high = max(b.high for b in imp_slice)
        imp_range = imp_high - imp_low
        if imp_range < atr * impulse_atr_mult or imp_range <= 0:
            return None

        indicators = {
            "vwap": f"{vwap:.4f}",
            "ema_fast": f"{ema_fast:.4f}",
            "ema_slow": f"{ema_slow:.4f}",
            "atr_14": f"{atr:.4f}",
            "impulse_range": f"{imp_range:.4f}",
        }

        # Bullish impulse + controlled pullback + bullish resumption
        if imp_slice[-1].close > imp_slice[0].open and px > vwap and ema_fast > ema_slow:
            retrace = (imp_high - pullback_bar.low) / imp_range
            resumed = confirm_bar.close > confirm_bar.open and confirm_bar.close > pullback_bar.high
            if min_retrace <= retrace <= max_retrace and resumed:
                quality = clamp_unit(
                    Decimal("0.58") + min(Decimal("0.32"), (imp_range / atr) * Decimal("0.12"))
                )
                return OptionsStrategySignalCandidate(
                    strategy_kind=self.kind,
                    underlying_symbol=symbol.upper(),
                    direction=OptionRight.CALL,
                    signal_quality=quality,
                    underlying_price=px,
                    invalidation_price=pullback_bar.low - atr * Decimal("0.25"),
                    indicators=indicators,
                    rationale={
                        "setup": "momentum_pullback_call",
                        "impulse_atr_multiple": f"{(imp_range / atr):.2f}",
                        "retracement_pct": f"{(retrace * Decimal(100)):.1f}",
                    },
                )

        # Bearish impulse + controlled bounce + bearish resumption
        if imp_slice[-1].close < imp_slice[0].open and px < vwap and ema_fast < ema_slow:
            retrace = (pullback_bar.high - imp_low) / imp_range
            resumed = confirm_bar.close < confirm_bar.open and confirm_bar.close < pullback_bar.low
            if min_retrace <= retrace <= max_retrace and resumed:
                quality = clamp_unit(
                    Decimal("0.58") + min(Decimal("0.32"), (imp_range / atr) * Decimal("0.12"))
                )
                return OptionsStrategySignalCandidate(
                    strategy_kind=self.kind,
                    underlying_symbol=symbol.upper(),
                    direction=OptionRight.PUT,
                    signal_quality=quality,
                    underlying_price=px,
                    invalidation_price=pullback_bar.high + atr * Decimal("0.25"),
                    indicators=indicators,
                    rationale={
                        "setup": "momentum_pullback_put",
                        "impulse_atr_multiple": f"{(imp_range / atr):.2f}",
                        "retracement_pct": f"{(retrace * Decimal(100)):.1f}",
                    },
                )

        return None


class TrendContinuationStrategy:
    """Strategy D: Established trend via VWAP, EMA alignment, RVOL, and momentum (§5 Strategy D)."""

    kind = OptionsStrategyKind.TREND_CONTINUATION

    def evaluate(
        self,
        symbol: str,
        bars: Sequence[UnderlyingBar],
        parameters: dict[str, Any],
        *,
        timezone: str = "America/New_York",
    ) -> OptionsStrategySignalCandidate | None:
        ordered = sorted(bars, key=lambda b: b.ts)
        fast_p = int_param(parameters, "ema_fast", 9)
        slow_p = int_param(parameters, "ema_slow", 20)
        mom_bars = int_param(parameters, "momentum_lookback", 4)
        min_rvol = dec_param(parameters, "min_rvol", "1.10")
        min_roc_pct = dec_param(parameters, "min_roc_pct", "0.25")

        if len(ordered) < max(slow_p + 3, mom_bars + 2):
            return None

        closes = [b.close for b in ordered]
        ema_fast_s = compute_ema_series(closes, fast_p)
        ema_slow_s = compute_ema_series(closes, slow_p)
        if len(ema_fast_s) < 3 or len(ema_slow_s) < 3:
            return None

        ema_fast_now, ema_fast_prev = ema_fast_s[-1], ema_fast_s[-3]
        ema_slow_now, ema_slow_prev = ema_slow_s[-1], ema_slow_s[-3]
        vwap = compute_session_vwap(_session_bars_for_latest_day(ordered, timezone))
        atr = compute_atr(ordered, 14)
        rvol = compute_rvol(ordered, 15)
        if vwap is None or atr is None or atr <= 0 or rvol is None or rvol < min_rvol:
            return None

        px = closes[-1]
        ref_close = closes[-(mom_bars + 1)]
        if ref_close <= 0:
            return None
        roc_pct = ((px - ref_close) / ref_close) * Decimal(100)

        indicators = {
            "vwap": f"{vwap:.4f}",
            "ema_fast": f"{ema_fast_now:.4f}",
            "ema_slow": f"{ema_slow_now:.4f}",
            "rvol": f"{rvol:.2f}",
            "roc_pct": f"{roc_pct:.3f}",
        }

        if (
            px > vwap
            and px > ema_fast_now > ema_slow_now
            and ema_fast_now > ema_fast_prev
            and ema_slow_now >= ema_slow_prev
            and roc_pct >= min_roc_pct
            and ordered[-1].close > ordered[-1].open
        ):
            quality = clamp_unit(
                Decimal("0.60")
                + min(Decimal("0.20"), (rvol - min_rvol) * Decimal("0.15"))
                + min(Decimal("0.20"), (roc_pct - min_roc_pct) * Decimal("0.25"))
            )
            return OptionsStrategySignalCandidate(
                strategy_kind=self.kind,
                underlying_symbol=symbol.upper(),
                direction=OptionRight.CALL,
                signal_quality=quality,
                underlying_price=px,
                invalidation_price=min(ema_slow_now, vwap) - atr * Decimal("0.25"),
                indicators=indicators,
                rationale={
                    "setup": "trend_continuation_call",
                    "vwap_and_ema_aligned": True,
                    "rvol": f"{rvol:.2f}",
                    "roc_pct": f"{roc_pct:.3f}",
                },
            )

        if (
            px < vwap
            and px < ema_fast_now < ema_slow_now
            and ema_fast_now < ema_fast_prev
            and ema_slow_now <= ema_slow_prev
            and roc_pct <= -min_roc_pct
            and ordered[-1].close < ordered[-1].open
        ):
            quality = clamp_unit(
                Decimal("0.60")
                + min(Decimal("0.20"), (rvol - min_rvol) * Decimal("0.15"))
                + min(Decimal("0.20"), (abs(roc_pct) - min_roc_pct) * Decimal("0.25"))
            )
            return OptionsStrategySignalCandidate(
                strategy_kind=self.kind,
                underlying_symbol=symbol.upper(),
                direction=OptionRight.PUT,
                signal_quality=quality,
                underlying_price=px,
                invalidation_price=max(ema_slow_now, vwap) + atr * Decimal("0.25"),
                indicators=indicators,
                rationale={
                    "setup": "trend_continuation_put",
                    "vwap_and_ema_aligned": True,
                    "rvol": f"{rvol:.2f}",
                    "roc_pct": f"{roc_pct:.3f}",
                },
            )

        return None


STRATEGY_EVALUATORS: dict[OptionsStrategyKind, Any] = {
    OptionsStrategyKind.VWAP_BREAKOUT_RETEST: VwapBreakoutRetestStrategy(),
    OptionsStrategyKind.OPENING_RANGE_BREAKOUT: OpeningRangeBreakoutStrategy(),
    OptionsStrategyKind.MOMENTUM_PULLBACK: MomentumPullbackStrategy(),
    OptionsStrategyKind.TREND_CONTINUATION: TrendContinuationStrategy(),
    # Custom user strategies reuse configurable TrendContinuation / base rule engine
    OptionsStrategyKind.CUSTOM: TrendContinuationStrategy(),
}


DEFAULT_STRATEGY_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "name": "VWAP Breakout & Retest",
        "strategy_kind": OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
        "description": (
            "Enters long CALLs above VWAP with 9>20 EMA after confirmed resistance breakout, "
            "retest hold, bullish confirmation candle, and RVOL >= 1.15 (mirror PUTs below VWAP)."
        ),
        "timeframe": "5m",
        "parameters": {
            "ema_fast": 9,
            "ema_slow": 20,
            "level_lookback_bars": 12,
            "min_rvol": "1.15",
            "retest_tolerance_atr": "0.45",
        },
        "entry_rules": {
            "require_vwap_alignment": True,
            "require_ema_9_20_alignment": True,
            "require_level_retest": True,
            "require_candle_and_volume_confirmation": True,
        },
        "exit_rules": {
            "profit_target_pct": "25",
            "stop_threshold_pct": "30",
            "use_underlying_invalidation": True,
            "max_hold_minutes": 120,
        },
    },
    {
        "name": "Opening Range Breakout (ORB)",
        "strategy_kind": OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
        "description": (
            "Measures configurable session opening range from 09:30 ET and trades volume-confirmed "
            "breakout and retest of OR high (CALL) or OR low (PUT)."
        ),
        "timeframe": "5m",
        "parameters": {
            "opening_range_minutes": 15,
            "min_rvol": "1.15",
            "require_retest": True,
            "retest_tolerance_atr": "0.40",
        },
        "entry_rules": {
            "opening_range_minutes": 15,
            "require_volume_confirmation": True,
            "require_retest": True,
        },
        "exit_rules": {
            "profit_target_pct": "30",
            "stop_threshold_pct": "30",
            "use_underlying_invalidation": True,
            "max_hold_minutes": 90,
        },
    },
    {
        "name": "Momentum Pullback",
        "strategy_kind": OptionsStrategyKind.MOMENTUM_PULLBACK,
        "description": (
            "Identifies >= 1.4x ATR directional impulse aligned with VWAP and 9/20 EMA, then "
            "waits for a controlled 25%-65% retracement and trend resumption candle."
        ),
        "timeframe": "5m",
        "parameters": {
            "ema_fast": 9,
            "ema_slow": 20,
            "impulse_bars": 5,
            "min_impulse_atr": "1.40",
            "min_retracement_pct": "0.25",
            "max_retracement_pct": "0.65",
        },
        "entry_rules": {
            "require_atr_impulse": True,
            "require_controlled_retracement": True,
            "require_resumption_candle": True,
        },
        "exit_rules": {
            "profit_target_pct": "25",
            "stop_threshold_pct": "25",
            "use_underlying_invalidation": True,
            "max_hold_minutes": 90,
        },
    },
    {
        "name": "Trend Continuation",
        "strategy_kind": OptionsStrategyKind.TREND_CONTINUATION,
        "description": (
            "Follows established intraday trend when price, VWAP, rising/falling 9 & 20 EMAs, "
            "relative volume, and rate-of-change momentum align."
        ),
        "timeframe": "5m",
        "parameters": {
            "ema_fast": 9,
            "ema_slow": 20,
            "momentum_lookback": 4,
            "min_rvol": "1.10",
            "min_roc_pct": "0.25",
        },
        "entry_rules": {
            "require_vwap_alignment": True,
            "require_rising_ema_stack": True,
            "require_rvol_and_roc": True,
        },
        "exit_rules": {
            "profit_target_pct": "25",
            "stop_threshold_pct": "30",
            "use_underlying_invalidation": True,
            "max_hold_minutes": 120,
        },
    },
)


def evaluate_strategy_bars(
    kind: OptionsStrategyKind,
    symbol: str,
    bars: Sequence[UnderlyingBar],
    parameters: dict[str, Any],
    *,
    timezone: str = "America/New_York",
) -> OptionsStrategySignalCandidate | None:
    evaluator = STRATEGY_EVALUATORS[kind]
    return evaluator.evaluate(symbol, bars, parameters, timezone=timezone)  # type: ignore[no-any-return]
