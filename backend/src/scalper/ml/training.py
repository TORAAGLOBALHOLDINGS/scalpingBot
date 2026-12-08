"""Chronological ML training, validation-fold probability calibration, and evaluation."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
import xgboost as xgb
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from scalper.core.money import bps, plain
from scalper.marketdata.models import Candle
from scalper.ml.bundle import (
    CalibratorSpec,
    LoadedModel,
    _logit,
    deserialize_bundle,
    serialize_bundle,
)
from scalper.ml.evaluation import (
    FoldMetrics,
    PromotionDecision,
    PromotionGateConfig,
    evaluate_predictions,
    evaluate_promotion_gate,
)
from scalper.ml.features import FEATURE_NAMES, FEATURE_SET_HASH
from scalper.ml.labeling import LabelSpec, build_labeled_dataset
from scalper.ml.splits import PurgedSplit, purged_chronological_split


@dataclass(frozen=True, slots=True)
class TrainingConfig:
    model_name: str = "btc_scalper_meta"
    symbol: str = "BTC/USD"
    candle_interval: str = "1m"
    algorithm: Literal["xgboost", "logreg"] = "xgboost"
    calibration: Literal["auto", "sigmoid", "isotonic", "none"] = "auto"
    label_spec: LabelSpec = field(default_factory=LabelSpec)
    strategy_code: str = "ema_scalper"
    strategy_params: dict[str, Any] = field(default_factory=dict)
    confidence_threshold: Decimal = Decimal("0.55")
    train_frac: float = 0.60
    val_frac: float = 0.20
    embargo_bars: int | None = None
    auto_promote: bool = True
    gate: PromotionGateConfig = field(default_factory=PromotionGateConfig)
    random_seed: int = 42

    # Conservative shallow tree defaults for noisy high-frequency financial tabular data
    xgb_n_estimators: int = 120
    xgb_max_depth: int = 3
    xgb_learning_rate: float = 0.05
    xgb_min_child_weight: float = 5.0
    xgb_subsample: float = 0.8
    xgb_colsample_bytree: float = 0.8
    xgb_reg_lambda: float = 2.0

    # Economic evaluation fee assumptions on held-out test window (HYPOTHETICAL).
    # When None, inherits directly from label_spec.{maker_fee_rate,taker_fee_rate}.
    eval_maker_fee_rate: Decimal | None = None
    eval_taker_fee_rate: Decimal | None = None

    def hyperparams_json(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "algorithm": self.algorithm,
            "requested_calibration": self.calibration,
            "confidence_threshold": plain(self.confidence_threshold),
            "train_frac": self.train_frac,
            "val_frac": self.val_frac,
            "embargo_bars": (
                self.embargo_bars if self.embargo_bars is not None else self.label_spec.horizon_bars
            ),
            "random_seed": self.random_seed,
        }
        if self.algorithm == "xgboost":
            base.update(
                {
                    "n_estimators": self.xgb_n_estimators,
                    "max_depth": self.xgb_max_depth,
                    "learning_rate": self.xgb_learning_rate,
                    "min_child_weight": self.xgb_min_child_weight,
                    "subsample": self.xgb_subsample,
                    "colsample_bytree": self.xgb_colsample_bytree,
                    "reg_lambda": self.xgb_reg_lambda,
                }
            )
        return base


@dataclass(frozen=True, slots=True)
class EconomicEvalSummary:
    hypothetical: bool
    baseline_trades: int
    filtered_trades: int
    baseline_net_pnl: Decimal
    filtered_net_pnl: Decimal
    net_pnl_lift: Decimal

    def to_json(self) -> dict[str, Any]:
        return {
            "hypothetical": True,
            "baseline_trades": self.baseline_trades,
            "filtered_trades": self.filtered_trades,
            "baseline_net_pnl": plain(self.baseline_net_pnl),
            "filtered_net_pnl": plain(self.filtered_net_pnl),
            "net_pnl_lift": plain(self.net_pnl_lift),
        }


@dataclass(frozen=True, slots=True)
class TrainingOutput:
    cfg: TrainingConfig
    split: PurgedSplit
    applied_calibration: str
    train_metrics: FoldMetrics
    val_metrics: FoldMetrics
    test_metrics: FoldMetrics
    economic: EconomicEvalSummary
    promotion: PromotionDecision
    feature_importances: dict[str, float]
    bundle_bytes: bytes
    bundle_sha256: str
    model: LoadedModel

    def metrics_json(self) -> dict[str, Any]:
        return {
            "hypothetical": True,
            "train": self.train_metrics.to_json(),
            "val": self.val_metrics.to_json(),
            "test": self.test_metrics.to_json(),
            "economic_test": self.economic.to_json(),
            "promotion_gate": self.promotion.to_json(),
            "purged_split": {
                "embargo_bars": self.split.embargo_bars,
                "purged_train_samples": self.split.purged_train_samples,
                "purged_val_samples": self.split.purged_val_samples,
            },
            "feature_importances": {k: round(v, 6) for k, v in self.feature_importances.items()},
        }


def train_model(
    candles: Sequence[Candle],
    cfg: TrainingConfig,
    *,
    version: int = 1,
) -> TrainingOutput:
    aligned_spec = (
        replace(cfg.label_spec, candle_interval=cfg.candle_interval)
        if cfg.label_spec.candle_interval != cfg.candle_interval
        else cfg.label_spec
    )
    if aligned_spec is not cfg.label_spec:
        cfg = replace(cfg, label_spec=aligned_spec)

    # Pre-check that take_profit_pct can yield a strictly positive net return after fees/slippage
    entry_fee = (
        aligned_spec.maker_fee_rate
        if aligned_spec.entry_liquidity == "maker"
        else aligned_spec.taker_fee_rate
    )
    exit_fee = aligned_spec.taker_fee_rate
    slip = bps(aligned_spec.slippage_bps)
    half_sp = bps(aligned_spec.assumed_spread_bps) / Decimal(2)
    entry_mult = (
        (Decimal(1) + half_sp) * (Decimal(1) + slip)
        if aligned_spec.entry_liquidity == "taker"
        else Decimal(1)
    )
    tp_gross_mult = Decimal(1) + aligned_spec.take_profit_pct / Decimal(100)
    if entry_mult * tp_gross_mult * (Decimal(1) - slip) * (Decimal(1) - exit_fee) <= entry_mult * (
        Decimal(1) + entry_fee
    ):
        raise ValueError(
            f"take_profit_pct ({plain(aligned_spec.take_profit_pct)}%) does not cover round-trip "
            f"fees + exit slippage (entry_fee={plain(entry_fee)}, exit_fee={plain(exit_fee)}, "
            f"slippage_bps={plain(aligned_spec.slippage_bps)}); increase take_profit_pct or lower "
            "fee tier assumptions"
        )

    ds = build_labeled_dataset(
        candles,
        cfg.label_spec,
        symbol=cfg.symbol,
        strategy_code=cfg.strategy_code,
        strategy_params=cfg.strategy_params,
    )
    embargo = cfg.embargo_bars if cfg.embargo_bars is not None else cfg.label_spec.horizon_bars
    try:
        split = purged_chronological_split(
            ds.bar_indices,
            ds.event_end_indices,
            ds.timestamps,
            train_frac=cfg.train_frac,
            val_frac=cfg.val_frac,
            embargo_bars=embargo,
        )
    except ValueError as exc:
        if cfg.label_spec.candidate_only:
            raise ValueError(
                f"{exc} (candidate_only=true matched {len(ds.y)} candidate strategy bars; "
                "backfill a longer lookback window or set candidate_only=false)"
            ) from exc
        raise

    X_train, y_train = ds.X[split.train_idx], ds.y[split.train_idx]
    X_val, y_val = ds.X[split.val_idx], ds.y[split.val_idx]
    X_test, y_test = ds.X[split.test_idx], ds.y[split.test_idx]

    train_pos = int(np.sum(y_train == 1))
    if train_pos == 0 or train_pos == len(y_train):
        raise ValueError(
            f"training fold is degenerate (positives={train_pos}/{len(y_train)}); "
            "adjust label barriers/horizon or supply more historical data"
        )

    payload: dict[str, Any]
    importances: dict[str, float]
    if cfg.algorithm == "xgboost":
        payload, raw_val, importances = _fit_xgboost(X_train, y_train, X_val, y_val, cfg)
    elif cfg.algorithm == "logreg":
        payload, raw_val, importances = _fit_logreg(X_train, y_train, X_val, cfg)
    else:
        raise ValueError(f"unsupported algorithm {cfg.algorithm!r}")

    calibrator = _fit_calibrator(raw_val, y_val, cfg.calibration)
    bundle_bytes, sha256 = serialize_bundle(
        name=cfg.model_name,
        version=version,
        algorithm=cfg.algorithm,
        feature_names=FEATURE_NAMES,
        feature_set_hash=FEATURE_SET_HASH,
        calibrator=calibrator,
        model_payload=payload,
    )
    # Round-trip load from JSON bytes guarantees artifact integrity & exact serving parity.
    loaded = deserialize_bundle(bundle_bytes, expected_sha256=sha256)

    thr = float(cfg.confidence_threshold)
    m_train = evaluate_predictions(y_train, loaded.predict_proba_batch(X_train), threshold=thr)
    m_val = evaluate_predictions(y_val, loaded.predict_proba_batch(X_val), threshold=thr)
    m_test = evaluate_predictions(y_test, loaded.predict_proba_batch(X_test), threshold=thr)

    economic = _run_economic_test(candles, split, cfg, loaded)
    promotion = evaluate_promotion_gate(
        m_test,
        cfg.gate,
        baseline_net_pnl=economic.baseline_net_pnl,
        filtered_net_pnl=economic.filtered_net_pnl,
    )

    return TrainingOutput(
        cfg=cfg,
        split=split,
        applied_calibration=calibrator.method,
        train_metrics=m_train,
        val_metrics=m_val,
        test_metrics=m_test,
        economic=economic,
        promotion=promotion,
        feature_importances=importances,
        bundle_bytes=bundle_bytes,
        bundle_sha256=sha256,
        model=loaded,
    )


def _fit_xgboost(
    X_train: npt.NDArray[np.float64],
    y_train: npt.NDArray[np.int64],
    X_val: npt.NDArray[np.float64],
    y_val: npt.NDArray[np.int64],
    cfg: TrainingConfig,
) -> tuple[
    dict[str, Any],
    npt.NDArray[np.float64],
    dict[str, float],
]:
    pos = float(np.sum(y_train == 1))
    neg = float(np.sum(y_train == 0))
    scale_pos = max(0.2, min(10.0, neg / pos)) if pos > 0 else 1.0

    val_has_both = 0 < int(np.sum(y_val == 1)) < len(y_val)
    clf = xgb.XGBClassifier(
        n_estimators=cfg.xgb_n_estimators,
        max_depth=cfg.xgb_max_depth,
        learning_rate=cfg.xgb_learning_rate,
        min_child_weight=cfg.xgb_min_child_weight,
        subsample=cfg.xgb_subsample,
        colsample_bytree=cfg.xgb_colsample_bytree,
        reg_lambda=cfg.xgb_reg_lambda,
        scale_pos_weight=scale_pos,
        objective="binary:logistic",
        eval_metric="logloss",
        early_stopping_rounds=20 if val_has_both else None,
        random_state=cfg.random_seed,
        n_jobs=1,  # deterministic single-thread tree construction
    )
    if val_has_both:
        clf.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)
    else:
        clf.fit(X_train, y_train, verbose=False)

    booster = clf.get_booster()
    booster_json = json.loads(booster.save_raw("json").decode("utf-8"))
    raw_val = np.asarray(clf.predict_proba(X_val)[:, 1], dtype=np.float64)

    imp_vals = np.asarray(clf.feature_importances_, dtype=np.float64)
    importances = {name: float(imp_vals[i]) for i, name in enumerate(FEATURE_NAMES)}
    return {"booster": booster_json}, raw_val, importances


def _fit_logreg(
    X_train: npt.NDArray[np.float64],
    y_train: npt.NDArray[np.int64],
    X_val: npt.NDArray[np.float64],
    cfg: TrainingConfig,
) -> tuple[
    dict[str, Any],
    npt.NDArray[np.float64],
    dict[str, float],
]:
    scaler = StandardScaler()
    Xs_train = scaler.fit_transform(X_train)
    scale = np.where(scaler.scale_ > 1e-12, scaler.scale_, 1.0)
    mean = scaler.mean_

    clf = LogisticRegression(
        C=0.5,
        class_weight="balanced",
        max_iter=500,
        random_state=cfg.random_seed,
    )
    clf.fit(Xs_train, y_train)

    coef = np.asarray(clf.coef_[0], dtype=np.float64)
    intercept = float(clf.intercept_[0])
    payload = {
        "mean": [float(x) for x in mean],
        "scale": [float(x) for x in scale],
        "coef": [float(x) for x in coef],
        "intercept": intercept,
    }
    raw_val = np.asarray(clf.predict_proba((X_val - mean) / scale)[:, 1], dtype=np.float64)
    abs_sum = float(np.sum(np.abs(coef))) or 1.0
    importances = {name: float(abs(coef[i]) / abs_sum) for i, name in enumerate(FEATURE_NAMES)}
    return payload, raw_val, importances


def _fit_calibrator(
    raw_val: npt.NDArray[np.float64],
    y_val: npt.NDArray[np.int64],
    requested: Literal["auto", "sigmoid", "isotonic", "none"],
) -> CalibratorSpec:
    if requested == "none":
        return CalibratorSpec(method="none")

    val_pos = int(np.sum(y_val == 1))
    if val_pos == 0 or val_pos == len(y_val):
        return CalibratorSpec(method="none")

    method = requested
    if method == "auto":
        method = "isotonic" if (len(y_val) >= 200 and val_pos >= 25) else "sigmoid"

    if method == "isotonic":
        iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
        iso.fit(np.clip(raw_val, 1e-6, 1.0 - 1e-6), y_val.astype(np.float64))
        return CalibratorSpec(
            method="isotonic",
            x_thresholds=tuple(float(x) for x in iso.X_thresholds_),
            y_thresholds=tuple(float(y) for y in iso.y_thresholds_),
        )

    # Platt sigmoid calibration on validation log-odds
    logits = _logit(raw_val).reshape(-1, 1)
    platt = LogisticRegression(C=1.0, max_iter=300)
    platt.fit(logits, y_val)
    coef = float(platt.coef_[0][0])
    intercept = float(platt.intercept_[0])
    # Guard against negative Platt slope on noisy small validation folds (monotonicity!).
    if coef <= 0:
        return CalibratorSpec(method="none")
    return CalibratorSpec(method="sigmoid", coef=coef, intercept=intercept)


def _run_economic_test(
    candles: Sequence[Candle],
    split: PurgedSplit,
    cfg: TrainingConfig,
    predictor: LoadedModel,
) -> EconomicEvalSummary:
    from scalper.backtest.engine import BacktestConfig, run_backtest

    # Include 65 bars prior to the test embargo boundary so indicators are warmed up when
    # the held-out test window begins (zero overlap with train fold!).
    first_test_bar = max(0, split.test_boundary_bar + split.embargo_bars - 65)
    test_slice = candles[first_test_bar:]
    if len(test_slice) < 65:
        return EconomicEvalSummary(
            hypothetical=True,
            baseline_trades=0,
            filtered_trades=0,
            baseline_net_pnl=Decimal(0),
            filtered_net_pnl=Decimal(0),
            net_pnl_lift=Decimal(0),
        )

    maker_fee = (
        cfg.eval_maker_fee_rate
        if cfg.eval_maker_fee_rate is not None
        else cfg.label_spec.maker_fee_rate
    )
    taker_fee = (
        cfg.eval_taker_fee_rate
        if cfg.eval_taker_fee_rate is not None
        else cfg.label_spec.taker_fee_rate
    )
    params = dict(cfg.strategy_params)
    params.setdefault("entry_liquidity", cfg.label_spec.entry_liquidity)
    common = dict(
        symbol=cfg.symbol,
        candle_interval=cfg.candle_interval,
        strategy_code=cfg.strategy_code,
        strategy_params=params,
        maker_fee_rate=maker_fee,
        taker_fee_rate=taker_fee,
        assumed_spread_bps=cfg.label_spec.assumed_spread_bps,
        slippage_bps=cfg.label_spec.slippage_bps,
        take_profit_pct=cfg.label_spec.take_profit_pct,
        stop_loss_pct=cfg.label_spec.stop_loss_pct,
        min_ai_confidence=cfg.confidence_threshold,
    )
    baseline = run_backtest(
        test_slice,
        BacktestConfig(**common, use_ai_filter=False),  # type: ignore[arg-type]
    )
    filtered = run_backtest(
        test_slice,
        BacktestConfig(**common, use_ai_filter=True),  # type: ignore[arg-type]
        predictor=predictor,
    )
    b_net = baseline.metrics.net_pnl
    f_net = filtered.metrics.net_pnl
    return EconomicEvalSummary(
        hypothetical=True,
        baseline_trades=baseline.metrics.trade_count,
        filtered_trades=filtered.metrics.trade_count,
        baseline_net_pnl=b_net,
        filtered_net_pnl=f_net,
        net_pnl_lift=f_net - b_net,
    )
