"""Incremental (streaming) indicators — O(1) per update, used live by the engine.

Each class mirrors the batch function of the same name in ``batch.py`` and must
produce identical values (enforced by tests). ``update`` returns the current value or
``None`` during warm-up.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from scalper.indicators.batch import _rsi_from_averages


@dataclass
class Ema:
    period: int
    _seed: list[float] = field(default_factory=list)
    value: float | None = None

    def update(self, x: float) -> float | None:
        if self.value is None:
            self._seed.append(x)
            if len(self._seed) == self.period:
                self.value = sum(self._seed) / self.period
                self._seed.clear()
            return self.value
        alpha = 2.0 / (self.period + 1)
        self.value = alpha * x + (1 - alpha) * self.value
        return self.value


@dataclass
class Rsi:
    period: int = 14
    _prev: float | None = None
    _gains: list[float] = field(default_factory=list)
    _losses: list[float] = field(default_factory=list)
    _avg_gain: float | None = None
    _avg_loss: float | None = None
    value: float | None = None

    def update(self, close: float) -> float | None:
        if self._prev is None:
            self._prev = close
            return None
        gain, loss = max(close - self._prev, 0.0), max(self._prev - close, 0.0)
        self._prev = close
        if self._avg_gain is None or self._avg_loss is None:
            self._gains.append(gain)
            self._losses.append(loss)
            if len(self._gains) == self.period:
                self._avg_gain = sum(self._gains) / self.period
                self._avg_loss = sum(self._losses) / self.period
                self.value = _rsi_from_averages(self._avg_gain, self._avg_loss)
            return self.value
        n = self.period
        self._avg_gain = (self._avg_gain * (n - 1) + gain) / n
        self._avg_loss = (self._avg_loss * (n - 1) + loss) / n
        self.value = _rsi_from_averages(self._avg_gain, self._avg_loss)
        return self.value


@dataclass
class Atr:
    period: int = 14
    _prev_close: float | None = None
    _trs: list[float] = field(default_factory=list)
    value: float | None = None

    def update(self, high: float, low: float, close: float) -> float | None:
        if self._prev_close is None:
            tr = high - low
        else:
            pc = self._prev_close
            tr = max(high - low, abs(high - pc), abs(low - pc))
        self._prev_close = close
        if self.value is None:
            self._trs.append(tr)
            if len(self._trs) == self.period:
                self.value = sum(self._trs) / self.period
                self._trs.clear()
            return self.value
        self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value


@dataclass
class RollingVwap:
    window: int = 60
    _bars: deque[tuple[float, float]] = field(default_factory=deque)  # (tp*vol, vol)
    _pv: float = 0.0
    _v: float = 0.0
    value: float | None = None

    def update(self, high: float, low: float, close: float, volume: float) -> float | None:
        tp = (high + low + close) / 3.0
        self._bars.append((tp * volume, volume))
        self._pv += tp * volume
        self._v += volume
        if len(self._bars) > self.window:
            pv, v = self._bars.popleft()
            self._pv -= pv
            self._v -= v
        self.value = (
            self._pv / self._v if len(self._bars) == self.window and self._v > 1e-12 else None
        )
        return self.value


@dataclass
class Momentum:
    lookback: int
    _closes: deque[float] = field(default_factory=deque)
    value: float | None = None

    def update(self, close: float) -> float | None:
        self._closes.append(close)
        if len(self._closes) > self.lookback + 1:
            self._closes.popleft()
        base = self._closes[0]
        self.value = (
            close / base - 1.0 if len(self._closes) == self.lookback + 1 and base > 0 else None
        )
        return self.value


@dataclass
class VolumeRatio:
    lookback: int
    _prev: deque[float] = field(default_factory=deque)
    value: float | None = None

    def update(self, volume: float) -> float | None:
        if len(self._prev) == self.lookback:
            mean = sum(self._prev) / self.lookback
            self.value = volume / mean if mean > 0 else None
        else:
            self.value = None
        self._prev.append(volume)
        if len(self._prev) > self.lookback:
            self._prev.popleft()
        return self.value
