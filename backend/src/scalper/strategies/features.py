"""Incremental feature engine: closed candles + latest book → ``MarketContext``.

Look-ahead safety: the context for bar *t* uses only candles with close time <= *t*
and the order book as of the evaluation moment. The engine never sees future bars.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from scalper.indicators.incremental import Atr, Ema, Momentum, RollingVwap, Rsi, VolumeRatio
from scalper.marketdata.models import Candle
from scalper.marketdata.orderbook import BookTop
from scalper.strategies.base import MarketContext


@dataclass(frozen=True, slots=True)
class FeatureConfig:
    ema_fast: int = 9
    ema_slow: int = 21
    rsi_period: int = 14
    atr_period: int = 14
    vwap_window: int = 60
    momentum_lookback: int = 5
    volume_lookback: int = 20
    ema_trend: int = 0
    history_window: int = 0

    @property
    def warmup_bars(self) -> int:
        return max(
            self.ema_slow,
            self.ema_trend,
            self.rsi_period + 1,
            self.atr_period,
            self.vwap_window,
            self.momentum_lookback + 1,
            self.volume_lookback + 1,
            min(self.history_window, 55),
        )


@dataclass
class FeatureEngine:
    symbol: str
    cfg: FeatureConfig = field(default_factory=FeatureConfig)
    bars: int = 0
    last: Candle | None = None
    last_complete: bool = False

    def __post_init__(self) -> None:
        c = self.cfg
        self._ema_fast = Ema(c.ema_fast)
        self._ema_slow = Ema(c.ema_slow)
        self._ema_trend: Ema | None = Ema(c.ema_trend) if c.ema_trend > 0 else None
        self._prev_ema_slow: float | None = None
        self._ema_slow_slope: float | None = None
        self._rsi = Rsi(c.rsi_period)
        self._atr = Atr(c.atr_period)
        self._vwap = RollingVwap(c.vwap_window)
        self._mom = Momentum(c.momentum_lookback)
        self._vol = VolumeRatio(c.volume_lookback)
        self._history: deque[Candle] | None = (
            deque(maxlen=c.history_window) if c.history_window > 0 else None
        )

    def update(self, candle: Candle) -> None:
        if self.last is not None and candle.open_time <= self.last.open_time:
            raise ValueError("candles must be fed in strictly increasing time order")
        h, lo, c, v = (float(candle.high), float(candle.low), float(candle.close),
                       float(candle.volume))  # fmt: skip
        prev_slow = self._ema_slow.value
        self._ema_fast.update(c)
        cur_slow = self._ema_slow.update(c)
        if self._ema_trend is not None:
            self._ema_trend.update(c)
        if prev_slow is not None and cur_slow is not None and prev_slow > 0:
            self._ema_slow_slope = (cur_slow - prev_slow) / prev_slow
        self._prev_ema_slow = cur_slow
        self._rsi.update(c)
        self._atr.update(h, lo, c)
        self._vwap.update(h, lo, c, v)
        self._mom.update(c)
        self._vol.update(v)
        self.bars += 1
        self.last = candle
        self.last_complete = candle.complete
        if self._history is not None:
            self._history.append(candle)

    def context(self, book: BookTop | None, *, feed_live: bool, now: datetime) -> MarketContext:
        if self.last is None:
            raise ValueError("no candles yet")
        age = (now - book.ts).total_seconds() if book is not None and book.ts else None
        return MarketContext(
            symbol=self.symbol, ts=self.last.close_time, bars=self.bars, close=self.last.close,
            candle_complete=self.last_complete, feed_live=feed_live,
            ema_fast=self._ema_fast.value, ema_slow=self._ema_slow.value, rsi=self._rsi.value,
            atr=self._atr.value, vwap=self._vwap.value, momentum=self._mom.value,
            volume_ratio=self._vol.value,
            best_bid=book.best_bid if book else None, best_ask=book.best_ask if book else None,
            spread_bps=book.spread_bps if book else None,
            imbalance=book.imbalance if book else None, book_age_seconds=age,
            ema_trend=self._ema_trend.value if self._ema_trend is not None else None,
            ema_slow_slope=self._ema_slow_slope,
            recent_candles=tuple(self._history) if self._history is not None else (),
        )  # fmt: skip
