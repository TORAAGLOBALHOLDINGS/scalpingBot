"""Options ML experimentation with purged walk-forward time-series validation and out-of-sample
evaluation (§10).

Never treats model score as guaranteed profitability and never uses pickle serialization."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, brier_score_loss, roc_auc_score
from sklearn.preprocessing import StandardScaler

from scalper.options.marketdata.quotes import UnderlyingBar

MODEL_DISCLAIMER = (
    "Out-of-sample statistical score from purged walk-forward time-series validation only. "
    "Model confidence is NOT a probability of guaranteed profitability and never overrides "
    "deterministic OptionsRiskEngine controls."
)

AVAILABLE_OPTIONS_FEATURES: tuple[str, ...] = (
    "vwap_distance_pct",
    "ema_9_20_spread_pct",
    "relative_volume",
    "atr_pct",
    "roc_4_pct",
    "bar_range_atr_ratio",
    "candle_body_ratio",
    "intraday_minute_norm",
)

SUPPORTED_TASKS: frozenset[str] = frozenset(
    {
        "directional_movement",
        "breakout_probability",
        "regime_classification",
        "volatility_forecasting",
        "entry_quality_scoring",
        "contract_ranking",
    }
)

SUPPORTED_ALGORITHMS: frozenset[str] = frozenset(
    {
        "logistic_regression",
        "random_forest",
        "xgboost",
        "lightgbm",
    }
)


@dataclass(frozen=True, slots=True)
class TrainedExperimentOutput:
    in_sample_metrics: dict[str, Any]
    out_of_sample_metrics: dict[str, Any]
    oos_accuracy: Decimal
    oos_brier: Decimal
    validated: bool
    artifact_json: dict[str, Any]


def purged_walk_forward_splits(
    n_samples: int,
    *,
    n_splits: int = 4,
    purge_bars: int = 3,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Expanding-window walk-forward time-series splits with an explicit ``purge_bars`` gap
    between training end and validation start to eliminate forward-horizon label leakage."""
    if n_samples < max(24, (n_splits + 1) * 6):
        raise ValueError(
            f"Need at least {(n_splits + 1) * 6} samples for {n_splits}-fold purged CV."
        )
    fold_size = n_samples // (n_splits + 1)
    splits: list[tuple[np.ndarray, np.ndarray]] = []
    for k in range(1, n_splits + 1):
        train_end = k * fold_size
        val_start = train_end + purge_bars
        val_end = min(n_samples, (k + 1) * fold_size)
        if val_start >= val_end or train_end < 10:
            continue
        splits.append((np.arange(0, train_end), np.arange(val_start, val_end)))
    if not splits:
        raise ValueError("Insufficient samples after applying purge gap.")
    return splits


def build_options_feature_dataset(
    bars_by_symbol: dict[str, Sequence[UnderlyingBar]],
    selected_features: Sequence[str],
    *,
    task_type: str,
    horizon_bars: int = 3,
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Build causal features at bar ``t`` and forward target over ``(t, t + horizon_bars]``."""
    feats = [f for f in selected_features if f in AVAILABLE_OPTIONS_FEATURES]
    if not feats:
        feats = list(AVAILABLE_OPTIONS_FEATURES[:6])

    rows_x: list[list[float]] = []
    rows_y: list[int] = []

    for _sym, raw_bars in sorted(bars_by_symbol.items()):
        ordered = sorted(raw_bars, key=lambda b: b.ts)
        if len(ordered) < 25 + horizon_bars:
            continue

        closes = np.array([float(b.close) for b in ordered], dtype=np.float64)
        opens = np.array([float(b.open) for b in ordered], dtype=np.float64)
        highs = np.array([float(b.high) for b in ordered], dtype=np.float64)
        lows = np.array([float(b.low) for b in ordered], dtype=np.float64)
        vols = np.array([max(0.0, float(b.volume)) for b in ordered], dtype=np.float64)

        # Causal rolling EMAs & VWAP
        ema9 = np.zeros_like(closes)
        ema20 = np.zeros_like(closes)
        ema9[0] = closes[0]
        ema20[0] = closes[0]
        a9, a20 = 2.0 / 10.0, 2.0 / 21.0
        for idx in range(1, len(closes)):
            ema9[idx] = a9 * closes[idx] + (1.0 - a9) * ema9[idx - 1]
            ema20[idx] = a20 * closes[idx] + (1.0 - a20) * ema20[idx - 1]

        for t in range(20, len(ordered) - horizon_bars):
            px = closes[t]
            if px <= 0:
                continue
            tp_win = (highs[t - 19 : t + 1] + lows[t - 19 : t + 1] + closes[t - 19 : t + 1]) / 3.0
            v_win = vols[t - 19 : t + 1]
            vwap = float(np.sum(tp_win * v_win) / np.sum(v_win)) if np.sum(v_win) > 0 else px

            trs = np.maximum(
                highs[t - 13 : t + 1] - lows[t - 13 : t + 1],
                np.maximum(
                    np.abs(highs[t - 13 : t + 1] - closes[t - 14 : t]),
                    np.abs(lows[t - 13 : t + 1] - closes[t - 14 : t]),
                ),
            )
            atr = max(1e-6, float(np.mean(trs)))
            prior_vol = float(np.mean(vols[t - 15 : t])) if np.mean(vols[t - 15 : t]) > 0 else 1.0
            rvol = vols[t] / prior_vol
            bar_rng = max(1e-6, highs[t] - lows[t])
            dt = ordered[t].ts
            minute_norm = ((dt.hour * 60 + dt.minute) % 1440) / 1440.0

            fmap = {
                "vwap_distance_pct": ((px - vwap) / vwap) * 100.0 if vwap > 0 else 0.0,
                "ema_9_20_spread_pct": ((ema9[t] - ema20[t]) / px) * 100.0,
                "relative_volume": min(10.0, rvol),
                "atr_pct": (atr / px) * 100.0,
                "roc_4_pct": ((px - closes[t - 4]) / closes[t - 4]) * 100.0
                if closes[t - 4] > 0
                else 0.0,
                "bar_range_atr_ratio": bar_rng / atr,
                "candle_body_ratio": (closes[t] - opens[t]) / bar_rng,
                "intraday_minute_norm": minute_norm,
            }

            # Forward target computed strictly on (t + 1 .. t + horizon_bars]
            fwd_high = float(np.max(highs[t + 1 : t + 1 + horizon_bars]))
            fwd_low = float(np.min(lows[t + 1 : t + 1 + horizon_bars]))
            fwd_close = closes[t + horizon_bars]

            if task_type == "breakout_probability":
                label = 1 if max(fwd_high - px, px - fwd_low) >= 0.85 * atr else 0
            elif task_type in {"regime_classification", "volatility_forecasting"}:
                label = 1 if (fwd_high - fwd_low) >= 1.25 * atr else 0
            elif task_type in {"entry_quality_scoring", "contract_ranking"}:
                label = 1 if (fwd_high - px) > (px - fwd_low) and fwd_close > px else 0
            else:  # directional_movement
                label = 1 if fwd_close > px else 0

            rows_x.append([float(fmap[name]) for name in feats])
            rows_y.append(label)

    if not rows_x:
        return np.empty((0, len(feats))), np.empty((0,), dtype=np.int64), feats
    return np.asarray(rows_x, dtype=np.float64), np.asarray(rows_y, dtype=np.int64), feats


def _build_estimator(algorithm: str, hyperparams: dict[str, Any]) -> tuple[Any, str]:
    if algorithm == "logistic_regression":
        c_val = float(hyperparams.get("C", 1.0))
        return LogisticRegression(C=c_val, max_iter=400, random_state=42), "sklearn_logreg"
    if algorithm == "random_forest":
        n_est = min(200, max(10, int(hyperparams.get("n_estimators", 60))))
        max_d = min(12, max(2, int(hyperparams.get("max_depth", 5))))
        return (
            RandomForestClassifier(n_estimators=n_est, max_depth=max_d, random_state=42),
            "sklearn_rf",
        )
    if algorithm == "xgboost":
        from xgboost import XGBClassifier

        n_est = min(200, max(10, int(hyperparams.get("n_estimators", 50))))
        max_d = min(8, max(2, int(hyperparams.get("max_depth", 4))))
        lr = float(hyperparams.get("learning_rate", 0.08))
        return (
            XGBClassifier(
                n_estimators=n_est,
                max_depth=max_d,
                learning_rate=lr,
                eval_metric="logloss",
                random_state=42,
                verbosity=0,
            ),
            "xgboost_classifier",
        )
    if algorithm == "lightgbm":
        try:
            from lightgbm import LGBMClassifier  # type: ignore[import-not-found]

            n_est = min(200, max(10, int(hyperparams.get("n_estimators", 50))))
            return (
                LGBMClassifier(n_estimators=n_est, max_depth=4, random_state=42, verbose=-1),
                "lightgbm_classifier",
            )
        except ImportError:
            max_iter = min(200, max(15, int(hyperparams.get("n_estimators", 50))))
            return (
                HistGradientBoostingClassifier(max_iter=max_iter, max_depth=4, random_state=42),
                "sklearn_hist_gbdt_lgbm_compat",
            )
    raise ValueError(f"Unsupported options ML algorithm: {algorithm}")


def train_and_evaluate_options_experiment(
    x: np.ndarray,
    y: np.ndarray,
    feature_names: list[str],
    *,
    algorithm: str,
    hyperparameters: dict[str, Any],
    cv_splits: int = 4,
    purge_bars: int = 3,
) -> TrainedExperimentOutput:
    if algorithm not in SUPPORTED_ALGORITHMS:
        raise ValueError(f"Unsupported algorithm '{algorithm}'")
    splits = purged_walk_forward_splits(len(x), n_splits=cv_splits, purge_bars=purge_bars)

    fold_reports: list[dict[str, Any]] = []
    oos_probs_all: list[float] = []
    oos_true_all: list[int] = []
    is_accs: list[float] = []
    last_importances: dict[str, float] = {}
    backend_used = algorithm

    for fold_idx, (tr_idx, val_idx) in enumerate(splits, start=1):
        x_tr, y_tr = x[tr_idx], y[tr_idx]
        x_val, y_val = x[val_idx], y[val_idx]

        # Guard single-class edge folds cleanly
        if len(np.unique(y_tr)) < 2:
            const_p = float(np.mean(y_tr))
            probs = np.full(len(y_val), const_p, dtype=np.float64)
            preds = (probs >= 0.5).astype(int)
            tr_acc = 1.0
        else:
            scaler = StandardScaler()
            x_tr_s = scaler.fit_transform(x_tr)
            x_val_s = scaler.transform(x_val)

            est, backend_used = _build_estimator(algorithm, hyperparameters)
            est.fit(x_tr_s, y_tr)
            tr_preds = est.predict(x_tr_s)
            tr_acc = float(accuracy_score(y_tr, tr_preds))
            probs = est.predict_proba(x_val_s)[:, 1]
            preds = (probs >= 0.5).astype(int)

            if hasattr(est, "feature_importances_"):
                imp = np.asarray(est.feature_importances_, dtype=np.float64)
                tot = float(np.sum(np.abs(imp))) or 1.0
                last_importances = {
                    fname: round(float(abs(v) / tot), 4)
                    for fname, v in zip(feature_names, imp, strict=True)
                }
            elif hasattr(est, "coef_"):
                coef = np.asarray(est.coef_[0], dtype=np.float64)
                tot = float(np.sum(np.abs(coef))) or 1.0
                last_importances = {
                    fname: round(float(abs(v) / tot), 4)
                    for fname, v in zip(feature_names, coef, strict=True)
                }

        is_accs.append(tr_acc)
        val_acc = float(accuracy_score(y_val, preds))
        val_brier = float(brier_score_loss(y_val, probs))
        val_auc = float(roc_auc_score(y_val, probs)) if len(np.unique(y_val)) >= 2 else 0.5
        oos_probs_all.extend(float(p) for p in probs)
        oos_true_all.extend(int(t) for t in y_val)

        fold_reports.append(
            {
                "fold": fold_idx,
                "train_samples": len(tr_idx),
                "val_samples": len(val_idx),
                "purge_bars": purge_bars,
                "val_accuracy": round(val_acc, 4),
                "val_brier": round(val_brier, 4),
                "val_roc_auc": round(val_auc, 4),
            }
        )

    y_true_arr = np.asarray(oos_true_all, dtype=np.int64)
    y_prob_arr = np.asarray(oos_probs_all, dtype=np.float64)
    oos_acc = float(accuracy_score(y_true_arr, (y_prob_arr >= 0.5).astype(int)))
    oos_brier = float(brier_score_loss(y_true_arr, y_prob_arr))
    oos_auc = (
        float(roc_auc_score(y_true_arr, y_prob_arr)) if len(np.unique(y_true_arr)) >= 2 else 0.5
    )
    if math.isnan(oos_brier):
        oos_brier = 0.25

    in_sample = {
        "total_samples": len(x),
        "positive_rate": round(float(np.mean(y)), 4),
        "mean_train_accuracy": round(float(np.mean(is_accs)), 4),
    }
    out_of_sample = {
        "cv_method": "purged_walk_forward_expanding",
        "folds_evaluated": len(fold_reports),
        "purge_bars": purge_bars,
        "oos_samples": len(y_true_arr),
        "oos_accuracy": round(oos_acc, 4),
        "oos_brier": round(oos_brier, 4),
        "oos_roc_auc": round(oos_auc, 4),
        "feature_importances": last_importances,
        "folds": fold_reports,
    }
    validated = len(fold_reports) >= 2 and oos_brier <= 0.26

    artifact = {
        "format": "options_ml_summary_v1",
        "backend": backend_used,
        "features": feature_names,
        "feature_importances": last_importances,
        "hyperparameters": hyperparameters,
    }
    return TrainedExperimentOutput(
        in_sample_metrics=in_sample,
        out_of_sample_metrics=out_of_sample,
        oos_accuracy=Decimal(str(round(oos_acc, 4))),
        oos_brier=Decimal(str(round(oos_brier, 4))),
        validated=validated,
        artifact_json=artifact,
    )
