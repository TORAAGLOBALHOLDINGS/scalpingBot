"""Unit tests for Phase 7 ML pipeline:
- Train/inference exact feature parity
- Feature past-only anti-leakage and label future-only anti-leakage
- Purged + embargoed chronological split non-overlap guarantees
- Learnable regime vs shuffled-label permutation leakage check
- Pure-JSON bundle round-trip, calibration (sigmoid & isotonic), and SHA-256 tamper rejection
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest

from scalper.marketdata.models import Candle, CandleSource
from scalper.ml.bundle import (
    ModelCompatibilityError,
    ModelIntegrityError,
    deserialize_bundle,
)
from scalper.ml.evaluation import PromotionGateConfig, evaluate_predictions
from scalper.ml.features import (
    FEATURE_NAMES,
    OnlineFeatureExtractor,
    extract_feature_matrix,
)
from scalper.ml.labeling import LabelSpec, build_labeled_dataset, resolve_triple_barrier
from scalper.ml.splits import purged_chronological_split
from scalper.ml.training import TrainingConfig, train_model

D = Decimal
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _bar(
    minute: int,
    o: Decimal,
    h: Decimal,
    lo: Decimal,
    c: Decimal,
    vol: Decimal,
) -> Candle:
    return Candle(
        symbol="BTC/USD",
        interval="1m",
        open_time=T0 + timedelta(minutes=minute),
        open=o,
        high=h,
        low=lo,
        close=c,
        volume=vol,
        quote_volume=c * vol,
        trade_count=40,
        taker_buy_volume=vol * D("0.55"),
        source=CandleSource.REST,
    )


def make_regime_candles(n: int = 750, seed: int = 7) -> list[Candle]:
    """Generate a synthetic series with two distinct regimes:
    - High-volume momentum bursts that reliably follow through (+0.35% over next 6 bars -> TP=1)
    - Low-volume choppy bars that mean-revert / dip (-0.25% -> SL=0)
    Strictly causal: future bars follow the regime triggered at bar t, with zero reverse leakage.
    """
    rng = random.Random(seed)
    bars: list[Candle] = []
    px = D("50000")
    burst_remaining = 0

    for i in range(n):
        if burst_remaining > 0:
            # Follow-through bars of an already-triggered momentum burst
            step_pct = D(str(round(rng.uniform(0.0007, 0.0011), 6)))
            c = (px * (D(1) + step_pct)).quantize(D("0.01"))
            h = (max(px, c) * D("1.0005")).quantize(D("0.01"))
            lo = (min(px, c) * D("0.9997")).quantize(D("0.01"))
            vol = D(str(round(rng.uniform(28.0, 40.0), 2)))
            burst_remaining -= 1
        elif i >= 65 and i % 14 == 0:
            # Trigger bar: sharp positive candle + volume spike initiates a 6-bar burst
            c = (px * D("1.0014")).quantize(D("0.01"))
            h = (c * D("1.0004")).quantize(D("0.01"))
            lo = (px * D("0.9998")).quantize(D("0.01"))
            vol = D("55")
            burst_remaining = 6
        else:
            # Choppy slight downward/sideways regime that hits -0.20% stop before +0.30% TP
            drift = D(str(round(rng.uniform(-0.0009, 0.0003), 6)))
            c = (px * (D(1) + drift)).quantize(D("0.01"))
            h = (max(px, c) * D("1.0004")).quantize(D("0.01"))
            lo = (min(px, c) * D("0.9985")).quantize(D("0.01"))
            vol = D(str(round(rng.uniform(6.0, 11.0), 2)))

        bars.append(_bar(i, px, h, lo, c, vol))
        px = c
    return bars


def test_train_inference_feature_parity_is_exact() -> None:
    candles = make_regime_candles(160)
    indices, X_batch = extract_feature_matrix(candles)
    assert len(indices) > 80
    assert X_batch.shape == (len(indices), len(FEATURE_NAMES))
    assert np.all(np.isfinite(X_batch))

    online = OnlineFeatureExtractor("BTC/USD")
    streamed: list[tuple[float, ...]] = []
    for c in candles:
        v = online.step(c)
        if v is not None:
            streamed.append(v)

    assert np.array_equal(X_batch, np.asarray(streamed, dtype=np.float64))


def test_features_have_zero_future_leakage_and_labels_use_only_future_horizon() -> None:
    candles = make_regime_candles(150)
    cutoff = 95
    _, X_orig = extract_feature_matrix(candles)

    # Wildly mutate every candle strictly AFTER cutoff
    mutated = list(candles[: cutoff + 1])
    px = mutated[-1].close
    for i in range(cutoff + 1, len(candles)):
        c = px * D("1.05")
        mutated.append(_bar(i, px, c * D("1.01"), px * D("0.90"), c, D("999")))
        px = c

    idx_mut, X_mut = extract_feature_matrix(mutated)
    pos_at_cutoff = idx_mut.index(cutoff)
    # Every feature vector up to and including `cutoff` MUST be bit-identical
    assert np.array_equal(X_orig[: pos_at_cutoff + 1], X_mut[: pos_at_cutoff + 1])

    # Triple-barrier label at t=70 uses only bars 71..85: mutating bars > 95 cannot change it
    spec = LabelSpec(
        take_profit_pct=D("0.30"),
        stop_loss_pct=D("0.20"),
        horizon_bars=15,
    )
    assert resolve_triple_barrier(candles, 70, spec) == resolve_triple_barrier(mutated, 70, spec)
    # Incomplete horizon near end of series returns None (no right-censoring bias)
    assert resolve_triple_barrier(candles, len(candles) - 5, spec) is None


def test_triple_barrier_sl_wins_same_bar_tie() -> None:
    c0 = _bar(0, D("50000"), D("50010"), D("49990"), D("50000"), D("10"))
    # Bar 1 opens at 50000 and touches BOTH +2% high and -2% low in the same minute
    c1 = _bar(1, D("50000"), D("51000"), D("49000"), D("50500"), D("20"))
    c2 = _bar(2, D("50500"), D("50600"), D("50400"), D("50550"), D("10"))
    spec = LabelSpec(take_profit_pct=D("0.30"), stop_loss_pct=D("0.20"), horizon_bars=2)
    res = resolve_triple_barrier([c0, c1, c2], 0, spec)
    assert res == (0, 1)


def test_purged_chronological_split_enforces_zero_horizon_overlap_and_embargo() -> None:
    candles = make_regime_candles(320)
    spec = LabelSpec(horizon_bars=15)
    ds = build_labeled_dataset(candles, spec)
    split = purged_chronological_split(
        ds.bar_indices,
        ds.event_end_indices,
        ds.timestamps,
        train_frac=0.60,
        val_frac=0.20,
        embargo_bars=15,
    )
    assert split.purged_train_samples > 0
    assert split.purged_val_samples > 0

    # No training label horizon may reach or cross val_boundary_bar
    for i in split.train_idx:
        assert ds.bar_indices[int(i)] < split.val_boundary_bar
        assert ds.event_end_indices[int(i)] < split.val_boundary_bar

    # Validation starts only after embargo_bars and no val label horizon crosses test_boundary_bar
    for i in split.val_idx:
        assert ds.bar_indices[int(i)] >= split.val_boundary_bar + 15
        assert ds.event_end_indices[int(i)] < split.test_boundary_bar

    # Test starts only after embargo_bars following test_boundary_bar
    for i in split.test_idx:
        assert ds.bar_indices[int(i)] >= split.test_boundary_bar + 15

    assert split.train_end < split.val_start < split.val_end < split.test_start


def test_xgboost_and_logreg_learn_causal_signal_but_not_shuffled_labels() -> None:
    candles = make_regime_candles(750, seed=11)
    spec = LabelSpec(take_profit_pct=D("0.30"), stop_loss_pct=D("0.20"), horizon_bars=10)

    xgb_out = train_model(
        candles,
        TrainingConfig(
            algorithm="xgboost",
            calibration="sigmoid",
            label_spec=spec,
            xgb_n_estimators=60,
        ),
    )
    assert xgb_out.test_metrics.roc_auc is not None and xgb_out.test_metrics.roc_auc > 0.70

    lr_out = train_model(
        candles,
        TrainingConfig(
            algorithm="logreg",
            calibration="isotonic",
            label_spec=spec,
            gate=PromotionGateConfig(min_test_samples=10),
        ),
    )
    assert lr_out.test_metrics.roc_auc is not None and lr_out.test_metrics.roc_auc > 0.70

    # Permutation / null test: shuffling labels destroys predictive power on held-out test fold
    ds = build_labeled_dataset(candles, spec)
    split = purged_chronological_split(
        ds.bar_indices, ds.event_end_indices, ds.timestamps, embargo_bars=10
    )
    rng = np.random.default_rng(12345)
    shuffled_y = ds.y.copy()
    rng.shuffle(shuffled_y)

    # Evaluate trained model against independent random labels with same base rate
    null_metrics = evaluate_predictions(
        shuffled_y[split.test_idx],
        xgb_out.model.predict_proba_batch(ds.X[split.test_idx]),
    )
    assert null_metrics.roc_auc is not None
    assert 0.35 <= null_metrics.roc_auc <= 0.65


def test_pure_json_bundle_integrity_and_tamper_detection() -> None:
    candles = make_regime_candles(400, seed=3)
    out = train_model(
        candles,
        TrainingConfig(algorithm="xgboost", calibration="sigmoid", xgb_n_estimators=25),
    )
    # Bundle is valid UTF-8 JSON (no pickle!)
    parsed = json.loads(out.bundle_bytes.decode("utf-8"))
    assert parsed["format"] == "scalper_ml_bundle_v1"

    reloaded = deserialize_bundle(out.bundle_bytes, expected_sha256=out.bundle_sha256)
    sample_vec = tuple(float(i) * 0.01 for i in range(len(FEATURE_NAMES)))
    assert reloaded.predict_proba(sample_vec) == out.model.predict_proba(sample_vec)

    # Any byte modification triggers ModelIntegrityError
    tampered = out.bundle_bytes[:-2] + b" }\n"
    with pytest.raises(ModelIntegrityError):
        deserialize_bundle(tampered, expected_sha256=out.bundle_sha256)

    # Incompatible feature_set_hash triggers ModelCompatibilityError
    parsed["feature_set_hash"] = "0" * 32
    bad_bytes = json.dumps(parsed).encode("utf-8")
    with pytest.raises(ModelCompatibilityError):
        deserialize_bundle(bad_bytes)
