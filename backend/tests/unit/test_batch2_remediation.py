"""Unit tests for Batch 2 remediation (B2-1 & B2-2):
- Feature set v2 (19 features, zero REST-vs-WS taker_buy_volume skew)
- Net-after-fee & exit-slippage triple-barrier labeling + unviable TP training guard
- Daily UTC Sharpe/Sortino annualization (sqrt(365), no intraday sqrt(525600) inflation)
- Model registry in-memory cache hit & missing-file invalidation
"""

from __future__ import annotations

import math
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from scalper.backtest.metrics import EquityPoint, _risk_adjusted_ratios
from scalper.db.models import ModelVersion
from scalper.domain.enums import ModelStatus
from scalper.marketdata.models import Candle, CandleSource
from scalper.ml.bundle import ModelIntegrityError
from scalper.ml.features import (
    FEATURE_NAMES,
    FEATURE_SET_VERSION,
    extract_feature_matrix,
)
from scalper.ml.labeling import LabelSpec, resolve_triple_barrier
from scalper.ml.registry import clear_model_cache, load_model_version
from scalper.ml.training import TrainingConfig, train_model
from tests.unit.test_ml import make_regime_candles

D = Decimal
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _bar(minute: int, o: str, h: str, lo: str, c: str, vol: str = "15") -> Candle:
    return Candle(
        symbol="BTC/USD",
        interval="1m",
        open_time=T0 + timedelta(minutes=minute),
        open=D(o),
        high=D(h),
        low=D(lo),
        close=D(c),
        volume=D(vol),
        quote_volume=D(c) * D(vol),
        trade_count=30,
        taker_buy_volume=D(vol) * D("0.7"),
        source=CandleSource.WS,
    )


def test_feature_set_v2_eliminates_rest_vs_ws_taker_buy_skew() -> None:
    assert FEATURE_SET_VERSION == "v2"
    assert len(FEATURE_NAMES) == 19
    assert "taker_buy_ratio" not in FEATURE_NAMES

    ws_candles = [
        replace(c, taker_buy_volume=c.volume * D("0.85"), source=CandleSource.WS)
        for c in make_regime_candles(140, seed=5)
    ]
    rest_candles = [
        replace(
            c,
            taker_buy_volume=None,
            quote_volume=None,
            trade_count=None,
            source=CandleSource.REST,
        )
        for c in ws_candles
    ]

    idx_ws, x_ws = extract_feature_matrix(ws_candles)
    idx_rest, x_rest = extract_feature_matrix(rest_candles)
    assert idx_ws == idx_rest
    assert np.array_equal(x_ws, x_rest)


def test_triple_barrier_requires_net_profit_after_round_trip_fees_and_exit_slippage() -> None:
    c0 = _bar(0, "50000", "50010", "49990", "50000")
    # Bar 1 opens at 50000 and climbs +0.40% (high 50210), never touching -0.20% SL (49900)
    c1 = _bar(1, "50000", "50210", "49960", "50180")
    c2 = _bar(2, "50180", "50220", "50150", "50200")
    bars = [c0, c1, c2]

    low_fee_spec = LabelSpec(
        take_profit_pct=D("0.30"),
        stop_loss_pct=D("0.20"),
        horizon_bars=2,
        maker_fee_rate=D("0.0000"),
        taker_fee_rate=D("0.0005"),
        slippage_bps=D("2"),
    )
    assert resolve_triple_barrier(bars, 0, low_fee_spec) == (1, 1)

    # Under Coinbase retail fees (0.40% maker + 0.60% taker = 1.00% > 0.30% TP), hitting the
    # +0.30% price target produces a net loss after fees, so the label MUST be 0 (not 1!).
    retail_fee_spec = LabelSpec(
        take_profit_pct=D("0.30"),
        stop_loss_pct=D("0.20"),
        horizon_bars=2,
        maker_fee_rate=D("0.0040"),
        taker_fee_rate=D("0.0060"),
        slippage_bps=D("2"),
    )
    assert resolve_triple_barrier(bars, 0, retail_fee_spec) == (0, 1)

    # Training also rejects unviable TP vs fee specs upfront with an explicit message
    regime_bars = make_regime_candles(320, seed=9)
    with pytest.raises(ValueError, match="does not cover round-trip fees"):
        train_model(
            regime_bars,
            TrainingConfig(algorithm="logreg", label_spec=retail_fee_spec),
        )


def test_daily_sharpe_and_sortino_annualize_by_sqrt_365_and_ignore_short_intraday_windows() -> None:
    # 1. Sub-3-day intraday window returns (None, None) rather than sqrt(525600) inflation
    intraday_curve = [
        EquityPoint(ts=T0 + timedelta(minutes=i), equity=D("10000") + D(i), drawdown_pct=D("0"))
        for i in range(120)
    ]
    assert _risk_adjusted_ratios(intraday_curve, D("10000")) == (None, None)

    # 2. Multi-day UTC curve computes exact daily returns annualized by sqrt(365)
    day_equities = [D("10100"), D("10050"), D("10200"), D("10350")]
    multi_day_curve: list[EquityPoint] = []
    for day_idx, eq in enumerate(day_equities):
        base_ts = T0 + timedelta(days=day_idx)
        # Intra-day points followed by end-of-day close
        multi_day_curve.append(
            EquityPoint(ts=base_ts + timedelta(hours=6), equity=eq - D("10"), drawdown_pct=D("0"))
        )
        multi_day_curve.append(
            EquityPoint(ts=base_ts + timedelta(hours=23), equity=eq, drawdown_pct=D("0"))
        )

    sharpe, sortino = _risk_adjusted_ratios(multi_day_curve, D("10000"))
    assert sharpe is not None and sortino is not None

    expected_series = [10000.0, 10100.0, 10050.0, 10200.0, 10350.0]
    rets = [
        (expected_series[i + 1] - expected_series[i]) / expected_series[i]
        for i in range(len(expected_series) - 1)
    ]
    mean = sum(rets) / len(rets)
    stdev = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
    expected_sharpe = (mean / stdev) * math.sqrt(365.0)
    assert math.isclose(sharpe, expected_sharpe, rel_tol=1e-9)


def test_model_registry_in_memory_cache_hits_and_evicts_if_artifact_removed(
    tmp_path: Path,
) -> None:
    clear_model_cache()
    candles = make_regime_candles(360, seed=4)
    out = train_model(
        candles,
        TrainingConfig(algorithm="logreg", calibration="sigmoid"),
    )
    artifact_path = tmp_path / "cached_v1.json"
    artifact_path.write_bytes(out.bundle_bytes)

    mv = ModelVersion(
        id=uuid.uuid4(),
        name="btc_scalper_meta",
        version=1,
        algorithm="logreg",
        feature_set_hash=out.model.feature_set_hash,
        feature_names=list(out.model.feature_names),
        label_spec=out.cfg.label_spec.to_json(),
        hyperparams=out.cfg.hyperparams_json(),
        train_start=out.split.train_start,
        train_end=out.split.train_end,
        val_start=out.split.val_start,
        val_end=out.split.val_end,
        test_start=out.split.test_start,
        test_end=out.split.test_end,
        metrics=out.metrics_json(),
        calibration=out.applied_calibration,
        artifact_uri=str(artifact_path),
        artifact_sha256=out.bundle_sha256,
        status=ModelStatus.ACTIVE,
    )

    first = load_model_version(mv)
    second = load_model_version(mv)
    assert first is second

    artifact_path.unlink()
    with pytest.raises(ModelIntegrityError):
        load_model_version(mv)
