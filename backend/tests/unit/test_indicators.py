"""Indicator unit tests: textbook reference values, independent naive implementations,
and incremental == batch equivalence on recorded/synthetic series."""

from __future__ import annotations

import math
import random

import pytest

from scalper.indicators import batch
from scalper.indicators.incremental import Atr, Ema, Momentum, RollingVwap, Rsi, VolumeRatio

# Wilder RSI worked example (StockCharts "RSI" ChartSchool table, 14-period).
RSI_CLOSES = [
    44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
    46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64, 46.21,
]  # fmt: skip
RSI_EXPECTED = [70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93]


def test_rsi_matches_published_reference_values() -> None:
    """The published table was computed from closes with 4 decimals; the 2-decimal closes
    reproduced here shift every value by a constant ~0.07, so allow 0.1 absolute. Exact
    correctness is checked against an independent implementation below."""
    out = batch.rsi(RSI_CLOSES, 14)
    assert out[:14] == [None] * 14
    got = [v for v in out[14:] if v is not None]
    assert got == pytest.approx(RSI_EXPECTED, abs=0.1)


def naive_rsi(closes: list[float], n: int) -> list[float | None]:
    """Wilder's definition, recomputed from scratch at every index (no shared state)."""
    out: list[float | None] = [None] * len(closes)
    ch = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    for i in range(n, len(closes)):
        g = sum(max(x, 0) for x in ch[:n]) / n
        lo = sum(max(-x, 0) for x in ch[:n]) / n
        for x in ch[n:i]:
            g = (g * (n - 1) + max(x, 0)) / n
            lo = (lo * (n - 1) + max(-x, 0)) / n
        out[i] = 100.0 if lo == 0 else 100 - 100 / (1 + g / lo)
    return out


def test_rsi_matches_naive_definition() -> None:
    _, _, c, _ = ohlcv(80)
    fast, slow = batch.rsi(c, 14), naive_rsi(c, 14)
    for a, b in zip(fast, slow, strict=True):
        assert (a is None and b is None) or a == pytest.approx(b, rel=1e-12)


def test_ema_hand_computed() -> None:
    # period 3: seed = mean(1,2,3) = 2; alpha = 0.5
    assert batch.ema([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]


def test_sma_and_short_inputs() -> None:
    assert batch.sma([1, 2, 3, 4], 2) == [None, 1.5, 2.5, 3.5]
    assert batch.ema([1.0], 3) == [None]
    assert batch.rsi([1.0, 2.0], 14) == [None, None]
    with pytest.raises(ValueError):
        batch.ema([1.0], 0)


def test_rsi_edge_cases() -> None:
    up = [float(i) for i in range(20)]
    assert batch.rsi(up, 14)[-1] == 100.0
    flat = [5.0] * 20
    assert batch.rsi(flat, 14)[-1] == 50.0
    down = [float(20 - i) for i in range(20)]
    assert batch.rsi(down, 14)[-1] == 0.0


def naive_atr(h: list[float], lo: list[float], c: list[float], n: int) -> list[float | None]:
    """Independent implementation straight from Wilder's definition."""
    tr = [h[0] - lo[0]] + [
        max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))
    ]
    out: list[float | None] = [None] * len(c)
    for i in range(n - 1, len(c)):
        a = sum(tr[:n]) / n
        for j in range(n, i + 1):
            a = (a * (n - 1) + tr[j]) / n
        out[i] = a
    return out


def ohlcv(n: int, seed: int = 7) -> tuple[list[float], list[float], list[float], list[float]]:
    rnd = random.Random(seed)
    c, h, lo, v = [], [], [], []
    price = 47_000.0
    for _ in range(n):
        o = price
        price *= math.exp(rnd.gauss(0, 0.0008))
        hi = max(o, price) * (1 + abs(rnd.gauss(0, 0.0003)))
        low = min(o, price) * (1 - abs(rnd.gauss(0, 0.0003)))
        c.append(price)
        h.append(hi)
        lo.append(low)
        v.append(abs(rnd.gauss(30, 10)) if rnd.random() > 0.02 else 0.0)  # some zero-volume bars
    return h, lo, c, v


def test_atr_matches_naive_definition() -> None:
    h, lo, c, _ = ohlcv(60)
    fast, slow = batch.atr(h, lo, c, 14), naive_atr(h, lo, c, 14)
    for a, b in zip(fast, slow, strict=True):
        assert (a is None and b is None) or a == pytest.approx(b, rel=1e-12)


def test_vwap_constant_price_equals_price_and_zero_volume_window_undefined() -> None:
    n = 10
    out = batch.rolling_vwap([10.0] * n, [10.0] * n, [10.0] * n, [1.0] * n, window=5)
    assert out[:4] == [None] * 4 and all(v == pytest.approx(10.0) for v in out[4:])
    assert batch.rolling_vwap([1.0] * 5, [1.0] * 5, [1.0] * 5, [0.0] * 5, window=3)[-1] is None


def test_momentum_and_volume_ratio() -> None:
    assert batch.momentum([100, 101, 102, 110], 2)[-1] == pytest.approx(110 / 101 - 1)
    assert batch.volume_ratio([1, 1, 1, 3], 3)[-1] == pytest.approx(3.0)
    assert batch.volume_ratio([0, 0, 0, 3], 3)[-1] is None


def _eq(a: list[float | None], b: list[float | None]) -> None:
    assert len(a) == len(b)
    for x, y in zip(a, b, strict=True):
        assert (x is None and y is None) or (x is not None and y is not None and
                                            x == pytest.approx(y, rel=1e-9, abs=1e-12))  # fmt: skip


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_incremental_equals_batch(seed: int) -> None:
    h, lo, c, v = ohlcv(300, seed)
    for p in (9, 21):
        e = Ema(p)
        _eq([e.update(x) for x in c], batch.ema(c, p))
    r = Rsi(14)
    _eq([r.update(x) for x in c], batch.rsi(c, 14))
    a = Atr(14)
    _eq([a.update(*bar) for bar in zip(h, lo, c, strict=True)], batch.atr(h, lo, c, 14))
    w = RollingVwap(60)
    _eq([w.update(*bar) for bar in zip(h, lo, c, v, strict=True)],
        batch.rolling_vwap(h, lo, c, v, 60))  # fmt: skip
    m = Momentum(5)
    _eq([m.update(x) for x in c], batch.momentum(c, 5))
    vr = VolumeRatio(20)
    _eq([vr.update(x) for x in v], batch.volume_ratio(v, 20))


def test_realized_volatility() -> None:
    closes = [100.0 * math.exp(0.001 * (i % 2)) for i in range(30)]
    out = batch.realized_volatility(closes, 10)
    assert out[9] is None and out[10] is not None and out[10] > 0
