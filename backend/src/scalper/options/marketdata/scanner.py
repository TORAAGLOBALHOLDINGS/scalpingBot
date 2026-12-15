"""Options Market Scanner analytics (§3.3).

Computes underlying price, daily % change, intraday VWAP, 9 EMA, 20 EMA, relative volume (RVOL),
14-bar ATR, support & resistance levels, market direction, trend strength (0-100), breakout
signals, and market regime using domain-local ``Decimal`` math (no scalping imports).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from scalper.options.marketdata.quotes import UnderlyingBar, UnderlyingQuote

ZERO = Decimal(0)
TWO = Decimal(2)
THREE = Decimal(3)
HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class UnderlyingScanRow:
    symbol: str
    underlying_price: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    daily_change_pct: Decimal | None
    vwap: Decimal | None
    ema_9: Decimal | None
    ema_20: Decimal | None
    relative_volume: Decimal | None
    atr_14: Decimal | None
    support_level: Decimal | None
    resistance_level: Decimal | None
    market_direction: str  # "bullish" | "bearish" | "neutral" | "awaiting_data"
    trend_strength: int  # 0..100
    breakout_signal: str
    market_regime: str
    bars_count: int
    as_of: datetime | None
    data_source: str


def _ema(closes: Sequence[Decimal], period: int) -> Decimal | None:
    if len(closes) < period or period <= 0:
        return None
    mult = TWO / Decimal(period + 1)
    val = sum(closes[:period], ZERO) / Decimal(period)
    for px in closes[period:]:
        val = (px - val) * mult + val
    return val


def _atr(bars: Sequence[UnderlyingBar], period: int = 14) -> Decimal | None:
    if len(bars) < 2:
        return None
    trs: list[Decimal] = []
    for idx in range(1, len(bars)):
        cur = bars[idx]
        prev_c = bars[idx - 1].close
        tr = max(cur.high - cur.low, abs(cur.high - prev_c), abs(cur.low - prev_c))
        trs.append(tr)
    window = trs[-period:] if len(trs) >= period else trs
    return sum(window, ZERO) / Decimal(len(window)) if window else None


def _vwap(bars: Sequence[UnderlyingBar]) -> Decimal | None:
    if not bars:
        return None
    pv = ZERO
    vol_sum = ZERO
    for b in bars:
        tp = b.vwap if (b.vwap is not None and b.vwap > 0) else (b.high + b.low + b.close) / THREE
        if b.volume > 0:
            pv += tp * b.volume
            vol_sum += b.volume
    if vol_sum > 0:
        return pv / vol_sum
    return bars[-1].close


def _rvol(bars: Sequence[UnderlyingBar], lookback: int = 20) -> Decimal | None:
    if len(bars) < 3:
        return None
    prior = [b.volume for b in bars[-(lookback + 1) : -1] if b.volume > 0]
    if not prior:
        return None
    avg_vol = sum(prior, ZERO) / Decimal(len(prior))
    if avg_vol <= 0:
        return None
    return bars[-1].volume / avg_vol


def compute_underlying_scan(
    symbol: str,
    quote: UnderlyingQuote | None,
    bars: Sequence[UnderlyingBar],
) -> UnderlyingScanRow:
    sym = symbol.strip().upper()
    ordered = sorted(bars, key=lambda b: b.ts)
    closes = [b.close for b in ordered]

    px = (
        quote.mark
        if (quote is not None and quote.mark is not None)
        else (closes[-1] if closes else None)
    )
    daily_chg = quote.daily_change_pct if quote is not None else None
    if daily_chg is None and px is not None and ordered and ordered[0].open > 0:
        daily_chg = ((px - ordered[0].open) / ordered[0].open) * HUNDRED

    if not ordered and px is None:
        return UnderlyingScanRow(
            symbol=sym,
            underlying_price=None,
            bid=quote.bid if quote else None,
            ask=quote.ask if quote else None,
            daily_change_pct=None,
            vwap=None,
            ema_9=None,
            ema_20=None,
            relative_volume=None,
            atr_14=None,
            support_level=None,
            resistance_level=None,
            market_direction="awaiting_data",
            trend_strength=0,
            breakout_signal="none",
            market_regime="awaiting_data",
            bars_count=0,
            as_of=quote.ts if quote else None,
            data_source=quote.source if quote else "none",
        )

    vwap = _vwap(ordered[-78:])  # up to one full 6.5h session of 5m bars
    ema9 = _ema(closes, 9)
    ema20 = _ema(closes, 20)
    atr14 = _atr(ordered, 14)
    rvol = _rvol(ordered, 20)

    # Support & resistance from prior swing window (excluding the latest 1-2 bars so genuine
    # breakouts above resistance or breakdowns below support are observable).
    ref_window = ordered[-26:-2] if len(ordered) > 6 else ordered[:-1]
    support = min((b.low for b in ref_window), default=ordered[-1].low if ordered else px)
    resistance = max((b.high for b in ref_window), default=ordered[-1].high if ordered else px)

    direction = "neutral"
    if px is not None and vwap is not None and ema9 is not None and ema20 is not None:
        if px > vwap and ema9 > ema20:
            direction = "bullish"
        elif px < vwap and ema9 < ema20:
            direction = "bearish"
    elif daily_chg is not None:
        if daily_chg >= Decimal("0.35"):
            direction = "bullish"
        elif daily_chg <= Decimal("-0.35"):
            direction = "bearish"

    # Trend strength 0..100
    strength = 20 if px is not None else 0
    if (
        px is not None
        and ema9 is not None
        and ema20 is not None
        and atr14 is not None
        and atr14 > 0
    ):
        ema_gap_atr = min(Decimal(3), abs(ema9 - ema20) / atr14)
        strength += int((ema_gap_atr / Decimal(3)) * Decimal(45))
        if vwap is not None:
            vwap_gap_atr = min(Decimal(2), abs(px - vwap) / atr14)
            strength += int((vwap_gap_atr / Decimal(2)) * Decimal(20))
        if rvol is not None and rvol > Decimal(1):
            rvol_boost = min(Decimal(15), (rvol - Decimal(1)) * Decimal(15))
            strength += int(rvol_boost)
    elif daily_chg is not None:
        strength = min(85, 25 + int(abs(daily_chg) * Decimal(15)))
    strength = max(0, min(100, strength))

    # Breakout / retest detection
    vol_ok = rvol is None or rvol >= Decimal("1.10")
    breakout = "none"
    if px is not None and resistance is not None and support is not None:
        tol = (
            (atr14 * Decimal("0.25"))
            if (atr14 is not None and atr14 > 0)
            else (px * Decimal("0.0015"))
        )
        if px > resistance and direction == "bullish" and vol_ok:
            breakout = "resistance_breakout"
        elif (
            len(ordered) >= 3
            and ordered[-2].high > resistance
            and abs(ordered[-1].low - resistance) <= tol
            and px >= resistance
            and direction == "bullish"
        ):
            breakout = "bullish_retest"
        elif px < support and direction == "bearish" and vol_ok:
            breakout = "support_breakdown"
        elif (
            len(ordered) >= 3
            and ordered[-2].low < support
            and abs(ordered[-1].high - support) <= tol
            and px <= support
            and direction == "bearish"
        ):
            breakout = "bearish_retest"

    # Market regime classification
    atr_pct = (atr14 / px * HUNDRED) if (atr14 is not None and px is not None and px > 0) else None
    if atr_pct is not None and atr_pct >= Decimal("0.90"):
        regime = "high_volatility"
    elif direction == "bullish" and strength >= 55:
        regime = "trending_up"
    elif direction == "bearish" and strength >= 55:
        regime = "trending_down"
    else:
        regime = "range_bound"

    as_of = (
        quote.ts
        if (quote is not None and quote.ts is not None)
        else (ordered[-1].ts if ordered else None)
    )
    return UnderlyingScanRow(
        symbol=sym,
        underlying_price=px,
        bid=quote.bid if quote else None,
        ask=quote.ask if quote else None,
        daily_change_pct=daily_chg,
        vwap=vwap,
        ema_9=ema9,
        ema_20=ema20,
        relative_volume=rvol,
        atr_14=atr14,
        support_level=support,
        resistance_level=resistance,
        market_direction=direction,
        trend_strength=strength,
        breakout_signal=breakout,
        market_regime=regime,
        bars_count=len(ordered),
        as_of=as_of,
        data_source=quote.source if quote else "dxlink_candles",
    )
