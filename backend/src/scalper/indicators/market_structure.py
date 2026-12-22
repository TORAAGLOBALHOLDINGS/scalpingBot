"""Programmatic Market Structure, Smart Money Concepts (BOS / CHoCH / Liquidity Sweeps),
Supply & Demand Zones, Intraday Gold Session Clock, and 10-State Market Regime Classifier.

All numerical indicators and price-action levels are calculated deterministically in Python
so LLMs never invent indicator readings or structural pivot prices.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from scalper.indicators.batch import (
    adx,
    atr,
    bollinger_bands,
    ema,
    macd,
    momentum,
    realized_volatility,
    rolling_vwap,
    rsi,
    sma,
    stochastic,
    volume_ratio,
)
from scalper.instruments.models import TradingHoursSpec

GOLD_HOURS = TradingHoursSpec.forex_24_5()

SUPPORTED_GOLD_TIMEFRAMES: tuple[str, ...] = (
    "1m",
    "3m",
    "5m",
    "15m",
    "30m",
    "1h",
    "4h",
    "1d",
)


def classify_gold_session(ts: datetime) -> str:
    """Classify UTC timestamp into global Gold (XAU/USD) liquidity sessions."""
    utc_dt = ts.astimezone(UTC)
    if not GOLD_HOURS.is_open(utc_dt, apply_buffers=False):
        return "weekend_closed"
    mins = utc_dt.hour * 60 + utc_dt.minute
    # London 08:00-16:30 UTC; New York 13:00-21:00 UTC -> Overlap 13:00-16:30 UTC
    if 13 * 60 <= mins < 16 * 60 + 30:
        return "london_ny_overlap"
    if 8 * 60 <= mins < 13 * 60:
        return "london"
    if 16 * 60 + 30 <= mins < 21 * 60:
        return "new_york"
    if 0 <= mins < 8 * 60:
        return "asian"
    return "rollover_off_hours"


@dataclass(frozen=True, slots=True)
class MarketStructureSnapshot:
    trend_direction: str  # "bullish" | "bearish" | "neutral"
    market_regime: str  # 10-state regime label matching MarketRegimeLabel
    swing_highs: tuple[float, ...]
    swing_lows: tuple[float, ...]
    nearest_support: float | None
    nearest_resistance: float | None
    demand_zone: tuple[float, float] | None
    supply_zone: tuple[float, float] | None
    break_of_structure: str | None  # "bullish_bos" | "bearish_bos" | None
    change_of_character: str | None  # "bullish_choch" | "bearish_choch" | None
    liquidity_sweep: str | None  # "bullish_low_sweep" | "bearish_high_sweep" | None
    breakout_retest: str | None  # "bullish_retest" | "bearish_retest" | None
    session: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "trend_direction": self.trend_direction,
            "market_regime": self.market_regime,
            "swing_highs": [round(x, 4) for x in self.swing_highs],
            "swing_lows": [round(x, 4) for x in self.swing_lows],
            "nearest_support": round(self.nearest_support, 4)
            if self.nearest_support is not None
            else None,
            "nearest_resistance": round(self.nearest_resistance, 4)
            if self.nearest_resistance is not None
            else None,
            "demand_zone": [round(self.demand_zone[0], 4), round(self.demand_zone[1], 4)]
            if self.demand_zone is not None
            else None,
            "supply_zone": [round(self.supply_zone[0], 4), round(self.supply_zone[1], 4)]
            if self.supply_zone is not None
            else None,
            "break_of_structure": self.break_of_structure,
            "change_of_character": self.change_of_character,
            "liquidity_sweep": self.liquidity_sweep,
            "breakout_retest": self.breakout_retest,
            "session": self.session,
        }


def _find_pivots(
    highs: Sequence[float],
    lows: Sequence[float],
    *,
    wing: int = 2,
) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    n = len(highs)
    piv_highs: list[tuple[int, float]] = []
    piv_lows: list[tuple[int, float]] = []
    # Strictly causal: a pivot at i requires wing bars AFTER i already closed, so i <= n - 1 - wing
    for i in range(wing, n - wing):
        h = highs[i]
        if all(h >= highs[i - k] for k in range(1, wing + 1)) and all(
            h > highs[i + k] for k in range(1, wing + 1)
        ):
            piv_highs.append((i, h))
        lo = lows[i]
        if all(lo <= lows[i - k] for k in range(1, wing + 1)) and all(
            lo < lows[i + k] for k in range(1, wing + 1)
        ):
            piv_lows.append((i, lo))
    return piv_highs, piv_lows


def _last_num(series: Sequence[float | None]) -> float | None:
    return series[-1] if series else None


def compute_full_indicator_snapshot(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
) -> dict[str, float | None]:
    """Compute all programmatic indicators at the latest closed bar."""
    if not closes:
        return {}
    last_close = closes[-1]
    e9 = _last_num(ema(closes, 9))
    e21 = _last_num(ema(closes, 21))
    e50 = _last_num(ema(closes, 50))
    s20 = _last_num(sma(closes, 20))
    s50 = _last_num(sma(closes, 50))
    r14 = _last_num(rsi(closes, 14))
    a14 = _last_num(atr(highs, lows, closes, 14))
    atr_pct = (a14 / last_close * 100.0) if (a14 is not None and last_close > 0) else None
    vwap_60 = _last_num(rolling_vwap(highs, lows, closes, volumes, min(60, max(5, len(closes)))))
    bb_u, bb_m, bb_l, bb_bw, bb_pb = bollinger_bands(closes, 20, 2.0)
    m_line, m_sig, m_hist = macd(closes, 12, 26, 9)
    adx_s, pdi_s, mdi_s = adx(highs, lows, closes, 14)
    st_k, st_d = stochastic(highs, lows, closes, 14, 3)
    mom_5 = _last_num(momentum(closes, 5))
    v_rat = (
        _last_num(volume_ratio(volumes, min(20, max(2, len(volumes) - 1))))
        if len(volumes) > 2
        else None
    )
    rvol_20 = _last_num(realized_volatility(closes, 20))

    def _r(v: float | None) -> float | None:
        return round(v, 6) if v is not None else None

    return {
        "ema_9": _r(e9),
        "ema_21": _r(e21),
        "ema_50": _r(e50),
        "sma_20": _r(s20),
        "sma_50": _r(s50),
        "rsi_14": _r(r14),
        "atr_14": _r(a14),
        "atr_pct": _r(atr_pct),
        "vwap": _r(vwap_60),
        "bb_upper": _r(bb_u[-1]),
        "bb_middle": _r(bb_m[-1]),
        "bb_lower": _r(bb_l[-1]),
        "bb_bandwidth_pct": _r(bb_bw[-1]),
        "bb_pct_b": _r(bb_pb[-1]),
        "macd_line": _r(m_line[-1]),
        "macd_signal": _r(m_sig[-1]),
        "macd_histogram": _r(m_hist[-1]),
        "adx_14": _r(adx_s[-1]),
        "plus_di_14": _r(pdi_s[-1]),
        "minus_di_14": _r(mdi_s[-1]),
        "stoch_k_14": _r(st_k[-1]),
        "stoch_d_3": _r(st_d[-1]),
        "momentum_5": _r(mom_5),
        "volume_ratio_20": _r(v_rat),
        "realized_vol_20": _r(rvol_20),
    }


def analyze_market_structure(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    *,
    ts: datetime,
    spread_bps: float | None = None,
    max_spread_bps: float = 35.0,
) -> MarketStructureSnapshot:
    """Classify SMC price structure, liquidity sweeps, S/R zones, and 10-state market regime."""
    session = classify_gold_session(ts)
    n = len(closes)
    if n < 15:
        return MarketStructureSnapshot(
            trend_direction="neutral",
            market_regime=(
                "no_trade_condition" if session == "weekend_closed" else "uncertain_market"
            ),
            swing_highs=(),
            swing_lows=(),
            nearest_support=min(lows) if lows else None,
            nearest_resistance=max(highs) if highs else None,
            demand_zone=None,
            supply_zone=None,
            break_of_structure=None,
            change_of_character=None,
            liquidity_sweep=None,
            breakout_retest=None,
            session=session,
        )

    ind = compute_full_indicator_snapshot(opens, highs, lows, closes, volumes)
    last_close = closes[-1]
    last_high = highs[-1]
    last_low = lows[-1]
    cur_atr = ind.get("atr_14") or max(0.01, (max(highs[-14:]) - min(lows[-14:])) / 14.0)
    atr_pct = ind.get("atr_pct") or 0.0
    adx_val = ind.get("adx_14")
    bb_bw = ind.get("bb_bandwidth_pct")
    e9 = ind.get("ema_9")
    e21 = ind.get("ema_21")
    e50 = ind.get("ema_50")

    piv_h, piv_l = _find_pivots(highs, lows, wing=2)
    recent_sh = tuple(v for _, v in piv_h[-4:])
    recent_sl = tuple(v for _, v in piv_l[-4:])

    below_pivots = [v for v in recent_sl if v <= last_close]
    above_pivots = [v for v in recent_sh if v >= last_close]
    support = max(below_pivots) if below_pivots else min(lows[-20:])
    resistance = min(above_pivots) if above_pivots else max(highs[-20:])

    zone_half = cur_atr * 0.35
    demand_zone = (support - zone_half, support + zone_half) if support is not None else None
    supply_zone = (
        (resistance - zone_half, resistance + zone_half) if resistance is not None else None
    )

    # Prior structural swing bias
    prior_up = (
        len(recent_sh) >= 2
        and len(recent_sl) >= 2
        and recent_sh[-1] > recent_sh[-2]
        and recent_sl[-1] > recent_sl[-2]
    )
    prior_down = (
        len(recent_sh) >= 2
        and len(recent_sl) >= 2
        and recent_sh[-1] < recent_sh[-2]
        and recent_sl[-1] < recent_sl[-2]
    )

    bos: str | None = None
    choch: str | None = None
    if recent_sh and last_close > recent_sh[-1]:
        if prior_down:
            choch = "bullish_choch"
        else:
            bos = "bullish_bos"
    elif recent_sl and last_close < recent_sl[-1]:
        if prior_up:
            choch = "bearish_choch"
        else:
            bos = "bearish_bos"

    # Liquidity sweep: wick pierces prior swing high/low, but candle closes back inside range
    liq_sweep: str | None = None
    if recent_sl and last_low < recent_sl[-1] and last_close > recent_sl[-1]:
        liq_sweep = "bullish_low_sweep"
    elif recent_sh and last_high > recent_sh[-1] and last_close < recent_sh[-1]:
        liq_sweep = "bearish_high_sweep"

    # Breakout & retest: recent breakout above prior pivot high followed by controlled hold
    retest: str | None = None
    if len(recent_sh) >= 1:
        lvl = recent_sh[-1]
        if (
            any(c > lvl for c in closes[-5:-1])
            and abs(last_low - lvl) <= cur_atr * 0.45
            and last_close >= lvl
        ):
            retest = "bullish_retest"
    if retest is None and len(recent_sl) >= 1:
        lvl_l = recent_sl[-1]
        if (
            any(c < lvl_l for c in closes[-5:-1])
            and abs(last_high - lvl_l) <= cur_atr * 0.45
            and last_close <= lvl_l
        ):
            retest = "bearish_retest"

    # Trend direction
    if e9 is not None and e21 is not None:
        if e9 > e21 and (e50 is None or last_close >= e50):
            trend = "bullish"
        elif e9 < e21 and (e50 is None or last_close <= e50):
            trend = "bearish"
        else:
            trend = "neutral"
    else:
        trend = "neutral"

    # 10-State Market Regime Classification
    if session == "weekend_closed" or (spread_bps is not None and spread_bps > max_spread_bps):
        regime = "no_trade_condition"
    elif atr_pct >= 0.85:
        regime = "high_volatility"
    elif bos is not None or choch is not None:
        regime = "breakout"
    elif (
        trend == "bullish"
        and e9 is not None
        and last_close < e9
        and (e21 is None or last_close >= e21)
    ):
        regime = "pullback"
    elif (
        trend == "bearish"
        and e9 is not None
        and last_close > e9
        and (e21 is None or last_close <= e21)
    ):
        regime = "pullback"
    elif trend == "bullish" and (adx_val is None or adx_val >= 20.0):
        regime = "bullish_trend"
    elif trend == "bearish" and (adx_val is None or adx_val >= 20.0):
        regime = "bearish_trend"
    elif bb_bw is not None and bb_bw <= 0.35:
        regime = "consolidation"
    elif atr_pct <= 0.04:
        regime = "low_volatility"
    elif adx_val is not None and adx_val < 18.0:
        regime = "sideways_market"
    else:
        regime = "uncertain_market"

    return MarketStructureSnapshot(
        trend_direction=trend,
        market_regime=regime,
        swing_highs=recent_sh,
        swing_lows=recent_sl,
        nearest_support=support,
        nearest_resistance=resistance,
        demand_zone=demand_zone,
        supply_zone=supply_zone,
        break_of_structure=bos,
        change_of_character=choch,
        liquidity_sweep=liq_sweep,
        breakout_retest=retest,
        session=session,
    )
