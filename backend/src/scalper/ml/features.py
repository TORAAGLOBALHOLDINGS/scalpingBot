"""Shared streaming and batch ML feature pipeline.

Train/inference parity & anti-leakage guarantees:
1. ``OnlineFeatureExtractor`` consumes closed candles in strictly increasing ``open_time``
   order and emits a 20-dimensional scale-invariant feature vector using ONLY bars ``<= t``.
2. ``extract_feature_matrix`` calls ``OnlineFeatureExtractor.step`` bar-by-bar, guaranteeing
   zero divergence between offline training features and live/paper/backtest inference.
"""

from __future__ import annotations

import hashlib
import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from scalper.marketdata.models import Candle
from scalper.strategies.features import FeatureConfig, FeatureEngine

FEATURE_SET_VERSION = "v1"

FEATURE_NAMES: tuple[str, ...] = (
    "ema_spread_pct",
    "close_to_ema_fast_pct",
    "close_to_ema_slow_pct",
    "close_to_vwap_pct",
    "rsi_14",
    "rsi_slope_3",
    "atr_pct",
    "ret_1",
    "ret_3",
    "ret_5",
    "ret_15",
    "realized_vol_30",
    "vol_ratio_20",
    "vol_zscore_20",
    "body_to_range",
    "upper_wick_ratio",
    "lower_wick_ratio",
    "taker_buy_ratio",
    "hour_sin",
    "hour_cos",
)

FEATURE_SET_HASH: str = hashlib.sha256(
    f"{FEATURE_SET_VERSION}:{','.join(FEATURE_NAMES)}".encode()
).hexdigest()[:32]


def _finite(val: float, fallback: float = 0.0) -> float:
    return val if math.isfinite(val) else fallback


@dataclass
class OnlineFeatureExtractor:
    """Streaming O(1)-per-bar feature extractor shared by training and live inference."""

    symbol: str = "BTC/USD"
    cfg: FeatureConfig = field(default_factory=FeatureConfig)

    def __post_init__(self) -> None:
        self._engine = FeatureEngine(self.symbol, self.cfg)
        self._closes: deque[float] = deque(maxlen=32)
        self._rsis: deque[float] = deque(maxlen=5)
        self._vols: deque[float] = deque(maxlen=21)
        self._log_rets: deque[float] = deque(maxlen=30)

    @property
    def warmup_bars(self) -> int:
        return max(self.cfg.warmup_bars, 31)

    @property
    def bars(self) -> int:
        return self._engine.bars

    @property
    def engine(self) -> FeatureEngine:
        return self._engine

    def step(self, candle: Candle) -> tuple[float, ...] | None:
        """Advance state by one closed candle and return the feature vector at ``candle`` close,
        or ``None`` if warm-up is not yet complete."""
        prev_close = self._closes[-1] if self._closes else None
        self._engine.update(candle)

        c = float(candle.close)
        o = float(candle.open)
        h = float(candle.high)
        lo = float(candle.low)
        v = float(candle.volume)

        if prev_close is not None and prev_close > 0 and c > 0:
            self._log_rets.append(math.log(c / prev_close))
        self._closes.append(c)
        self._vols.append(v)

        rsi_val = self._engine._rsi.value
        if rsi_val is not None:
            self._rsis.append(rsi_val)

        if self._engine.bars < self.warmup_bars:
            return None

        ema_f = self._engine._ema_fast.value
        ema_s = self._engine._ema_slow.value
        atr_v = self._engine._atr.value
        vwap_v = self._engine._vwap.value
        vol_ratio = self._engine._vol.value

        if (
            ema_f is None
            or ema_s is None
            or rsi_val is None
            or atr_v is None
            or vwap_v is None
            or vol_ratio is None
            or len(self._closes) < 16
            or len(self._rsis) < 4
            or len(self._log_rets) < 10
            or c <= 0
        ):
            return None

        ema_spread_pct = (ema_f - ema_s) / c * 100.0
        close_to_ema_fast_pct = (c - ema_f) / c * 100.0
        close_to_ema_slow_pct = (c - ema_s) / c * 100.0
        close_to_vwap_pct = (c - vwap_v) / c * 100.0
        rsi_slope_3 = rsi_val - self._rsis[-4]
        atr_pct = atr_v / c * 100.0

        def pct_ret(lag: int) -> float:
            past = self._closes[-1 - lag]
            return ((c / past) - 1.0) * 100.0 if past > 0 else 0.0

        ret_1 = pct_ret(1)
        ret_3 = pct_ret(3)
        ret_5 = pct_ret(5)
        ret_15 = pct_ret(15)

        rets = list(self._log_rets)
        mean_r = sum(rets) / len(rets)
        var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        realized_vol_30 = math.sqrt(max(0.0, var_r)) * 100.0

        # Volume z-score against trailing 20 bars (excluding current bar so spikes stand out).
        hist_vols = list(self._vols)[:-1]
        if len(hist_vols) >= 2:
            mv = sum(hist_vols) / len(hist_vols)
            sv = math.sqrt(sum((x - mv) ** 2 for x in hist_vols) / max(1, len(hist_vols) - 1))
            vol_zscore_20 = (v - mv) / sv if sv > 1e-9 else 0.0
        else:
            vol_zscore_20 = 0.0

        bar_range = h - lo
        if bar_range > 1e-9:
            body_to_range = (c - o) / bar_range
            upper_wick_ratio = (h - max(o, c)) / bar_range
            lower_wick_ratio = (min(o, c) - lo) / bar_range
        else:
            body_to_range = 0.0
            upper_wick_ratio = 0.0
            lower_wick_ratio = 0.0

        if candle.taker_buy_volume is not None and v > 1e-12:
            taker_buy_ratio = min(1.0, max(0.0, float(candle.taker_buy_volume) / v))
        else:
            taker_buy_ratio = 0.5

        ts = candle.close_time
        frac_hour = ts.hour + ts.minute / 60.0
        angle = 2.0 * math.pi * frac_hour / 24.0
        hour_sin = math.sin(angle)
        hour_cos = math.cos(angle)

        vec = (
            _finite(ema_spread_pct),
            _finite(close_to_ema_fast_pct),
            _finite(close_to_ema_slow_pct),
            _finite(close_to_vwap_pct),
            _finite(rsi_val, 50.0),
            _finite(rsi_slope_3),
            _finite(atr_pct),
            _finite(ret_1),
            _finite(ret_3),
            _finite(ret_5),
            _finite(ret_15),
            _finite(realized_vol_30),
            _finite(vol_ratio, 1.0),
            _finite(vol_zscore_20),
            _finite(body_to_range),
            _finite(upper_wick_ratio),
            _finite(lower_wick_ratio),
            _finite(taker_buy_ratio, 0.5),
            _finite(hour_sin),
            _finite(hour_cos),
        )
        return vec


def extract_feature_matrix(
    candles: Sequence[Candle],
    *,
    symbol: str = "BTC/USD",
    cfg: FeatureConfig | None = None,
) -> tuple[list[int], npt.NDArray[np.float64]]:
    """Run ``OnlineFeatureExtractor`` chronologically over ``candles`` and return
    ``(bar_indices, X)`` where ``X.shape == (N, len(FEATURE_NAMES))``."""
    extractor = OnlineFeatureExtractor(symbol=symbol, cfg=cfg or FeatureConfig())
    indices: list[int] = []
    rows: list[tuple[float, ...]] = []
    for idx, candle in enumerate(candles):
        vec = extractor.step(candle)
        if vec is not None:
            indices.append(idx)
            rows.append(vec)
    if not rows:
        return [], np.empty((0, len(FEATURE_NAMES)), dtype=np.float64)
    return indices, np.asarray(rows, dtype=np.float64)
