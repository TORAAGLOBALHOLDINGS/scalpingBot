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


def bollinger_bands(
    closes: Sequence[float],
    period: int = 20,
    num_std: float = 2.0,
) -> tuple[Series, Series, Series, Series, Series]:
    """Return ``(upper, middle, lower, bandwidth_pct, pct_b)`` over ``period`` bars."""
    _check_period(period)
    n = len(closes)
    upper: Series = [None] * n
    middle = sma(closes, period)
    lower: Series = [None] * n
    bw_pct: Series = [None] * n
    pct_b: Series = [None] * n
    for i in range(period - 1, n):
        mid = middle[i]
        if mid is None:
            continue
        window = closes[i - period + 1 : i + 1]
        variance = sum((x - mid) ** 2 for x in window) / period
        sd = math.sqrt(variance)
        up = mid + num_std * sd
        lo = mid - num_std * sd
        upper[i] = up
        lower[i] = lo
        if mid > 1e-12:
            bw_pct[i] = ((up - lo) / mid) * 100.0
        band_span = up - lo
        pct_b[i] = (closes[i] - lo) / band_span if band_span > 1e-12 else 0.5
    return upper, middle, lower, bw_pct, pct_b


def macd(
    closes: Sequence[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[Series, Series, Series]:
    """Return ``(macd_line, signal_line, histogram)``."""
    _check_period(fast)
    _check_period(slow)
    _check_period(signal)
    n = len(closes)
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    macd_line: Series = [None] * n
    defined_indices: list[int] = []
    defined_vals: list[float] = []
    for i in range(n):
        f_val, s_val = fast_ema[i], slow_ema[i]
        if f_val is not None and s_val is not None:
            val = f_val - s_val
            macd_line[i] = val
            defined_indices.append(i)
            defined_vals.append(val)

    sig_line: Series = [None] * n
    hist: Series = [None] * n
    if len(defined_vals) >= signal:
        sig_sub = ema(defined_vals, signal)
        for idx, s_sub in zip(defined_indices, sig_sub, strict=True):
            m_val = macd_line[idx]
            if s_sub is not None and m_val is not None:
                sig_line[idx] = s_sub
                hist[idx] = m_val - s_sub
    return macd_line, sig_line, hist


def adx(
    high: Sequence[float],
    low: Sequence[float],
    close: Sequence[float],
    period: int = 14,
) -> tuple[Series, Series, Series]:
    """Wilder ``(adx, plus_di, minus_di)``."""
    _check_period(period)
    n = len(close)
    if not (len(high) == len(low) == n):
        raise ValueError("high/low/close must have equal length")
    adx_out: Series = [None] * n
    pdi_out: Series = [None] * n
    mdi_out: Series = [None] * n
    if n <= period * 2:
        return adx_out, pdi_out, mdi_out

    tr_list: list[float] = [0.0] * n
    pdm_list: list[float] = [0.0] * n
    mdm_list: list[float] = [0.0] * n
    for i in range(1, n):
        up_move = high[i] - high[i - 1]
        down_move = low[i - 1] - low[i]
        pdm_list[i] = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        mdm_list[i] = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        pc = close[i - 1]
        tr_list[i] = max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc))

    sm_tr = sum(tr_list[1 : period + 1])
    sm_pdm = sum(pdm_list[1 : period + 1])
    sm_mdm = sum(mdm_list[1 : period + 1])

    dx_vals: list[tuple[int, float]] = []
    for i in range(period, n):
        if i > period:
            sm_tr = sm_tr - (sm_tr / period) + tr_list[i]
            sm_pdm = sm_pdm - (sm_pdm / period) + pdm_list[i]
            sm_mdm = sm_mdm - (sm_mdm / period) + mdm_list[i]
        pdi = (100.0 * sm_pdm / sm_tr) if sm_tr > 1e-12 else 0.0
        mdi = (100.0 * sm_mdm / sm_tr) if sm_tr > 1e-12 else 0.0
        pdi_out[i] = pdi
        mdi_out[i] = mdi
        denom = pdi + mdi
        dx = (100.0 * abs(pdi - mdi) / denom) if denom > 1e-12 else 0.0
        dx_vals.append((i, dx))

    if len(dx_vals) >= period:
        adx_val = sum(d for _, d in dx_vals[:period]) / period
        first_idx = dx_vals[period - 1][0]
        adx_out[first_idx] = adx_val
        for bar_idx, dx in dx_vals[period:]:
            adx_val = (adx_val * (period - 1) + dx) / period
            adx_out[bar_idx] = adx_val

    return adx_out, pdi_out, mdi_out


def stochastic(
    high: Sequence[float],
    low: Sequence[float],
    close: Sequence[float],
    k_period: int = 14,
    d_period: int = 3,
) -> tuple[Series, Series]:
    """Stochastic oscillator ``(pct_k, pct_d)`` in ``[0, 100]``."""
    _check_period(k_period)
    _check_period(d_period)
    n = len(close)
    if not (len(high) == len(low) == n):
        raise ValueError("high/low/close must have equal length")
    pct_k: Series = [None] * n
    pct_d: Series = [None] * n
    k_defined_idx: list[int] = []
    k_defined_vals: list[float] = []
    for i in range(k_period - 1, n):
        hh = max(high[i - k_period + 1 : i + 1])
        ll = min(low[i - k_period + 1 : i + 1])
        span = hh - ll
        k_val = ((close[i] - ll) / span) * 100.0 if span > 1e-12 else 50.0
        pct_k[i] = k_val
        k_defined_idx.append(i)
        k_defined_vals.append(k_val)

    if len(k_defined_vals) >= d_period:
        d_sub = sma(k_defined_vals, d_period)
        for idx, dv in zip(k_defined_idx, d_sub, strict=True):
            pct_d[idx] = dv
    return pct_k, pct_d
