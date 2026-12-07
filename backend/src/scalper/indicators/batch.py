"""Technical indicators — batch (vectorised over a series) implementations.

Indicator math uses ``float``: these are statistical features, not accounting values.
Prices are converted from ``Decimal`` at the boundary and nothing computed here is ever
used for balances, fees or P&L.

Conventions:
* Every function returns a list the same length as its input; positions where the
  indicator is not yet defined (warm-up) are ``None``.
* EMA is seeded with the SMA of the first ``period`` values.
* RSI and ATR use Wilder's smoothing (alpha = 1/period), seeded with simple averages.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

Series = list[float | None]


def _check_period(period: int) -> None:
    if period < 1:
        raise ValueError("period must be >= 1")


def sma(values: Sequence[float], period: int) -> Series:
    _check_period(period)
    out: Series = [None] * len(values)
    window = 0.0
    for i, v in enumerate(values):
        window += v
        if i >= period:
            window -= values[i - period]
        if i >= period - 1:
            out[i] = window / period
    return out


def ema(values: Sequence[float], period: int) -> Series:
    _check_period(period)
    out: Series = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev = alpha * values[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def _rsi_from_averages(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def rsi(closes: Sequence[float], period: int = 14) -> Series:
    """Wilder RSI. First value at index ``period`` (needs ``period`` price changes)."""
    _check_period(period)
    out: Series = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out[period] = _rsi_from_averages(avg_gain, avg_loss)
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i + 1] = _rsi_from_averages(avg_gain, avg_loss)
    return out


def true_range(high: Sequence[float], low: Sequence[float], close: Sequence[float]) -> list[float]:
    tr = []
    for i in range(len(close)):
        if i == 0:
            tr.append(high[0] - low[0])
        else:
            pc = close[i - 1]
            tr.append(max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc)))
    return tr


def atr(
    high: Sequence[float], low: Sequence[float], close: Sequence[float], period: int = 14
) -> Series:
    """Wilder ATR. First value at index ``period - 1`` (SMA of the first ``period`` TRs)."""
    _check_period(period)
    if not (len(high) == len(low) == len(close)):
        raise ValueError("high/low/close must have equal length")
    tr = true_range(high, low, close)
    out: Series = [None] * len(tr)
    if len(tr) < period:
        return out
    prev = sum(tr[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(tr)):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return out


def rolling_vwap(
    high: Sequence[float],
    low: Sequence[float],
    close: Sequence[float],
    volume: Sequence[float],
    window: int = 60,
) -> Series:
    """VWAP of typical price over the trailing ``window`` bars (no midnight reset jump).
    Undefined until ``window`` bars exist or while the window has zero volume."""
    _check_period(window)
    out: Series = [None] * len(close)
    pv_sum = 0.0
    v_sum = 0.0
    for i in range(len(close)):
        tp = (high[i] + low[i] + close[i]) / 3.0
        pv_sum += tp * volume[i]
        v_sum += volume[i]
        if i >= window:
            j = i - window
            tpj = (high[j] + low[j] + close[j]) / 3.0
            pv_sum -= tpj * volume[j]
            v_sum -= volume[j]
        if i >= window - 1 and v_sum > 1e-12:
            out[i] = pv_sum / v_sum
    return out


def momentum(closes: Sequence[float], lookback: int) -> Series:
    """Rate of change: close / close[lookback bars ago] - 1."""
    _check_period(lookback)
    out: Series = [None] * len(closes)
    for i in range(lookback, len(closes)):
        base = closes[i - lookback]
        if base > 0:
            out[i] = closes[i] / base - 1.0
    return out


def volume_ratio(volumes: Sequence[float], lookback: int) -> Series:
    """Current volume divided by the mean of the previous ``lookback`` volumes."""
    _check_period(lookback)
    out: Series = [None] * len(volumes)
    for i in range(lookback, len(volumes)):
        mean = sum(volumes[i - lookback : i]) / lookback
        if mean > 0:
            out[i] = volumes[i] / mean
    return out


def realized_volatility(closes: Sequence[float], window: int) -> Series:
    """Sample std-dev of log returns over ``window`` returns (per bar, not annualised)."""
    _check_period(window)
    out: Series = [None] * len(closes)
    rets: list[float | None] = [None]
    rets.extend(
        math.log(closes[i] / closes[i - 1]) if closes[i - 1] > 0 and closes[i] > 0 else None
        for i in range(1, len(closes))
    )
    for i in range(window, len(closes)):
        w = [r for r in rets[i - window + 1 : i + 1] if r is not None]
        if len(w) == window and window > 1:
            m = sum(w) / window
            out[i] = math.sqrt(sum((r - m) ** 2 for r in w) / (window - 1))
    return out
