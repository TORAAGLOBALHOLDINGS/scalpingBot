"""Options ML experimentation with purged walk-forward time-series validation and out-of-sample
evaluation (§10).

Never treats model score as guaranteed profitability and never uses pickle serialization."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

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


def _compute_causal_feature_series(
    ordered: Sequence[UnderlyingBar],
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    closes = np.array([float(b.close) for b in ordered], dtype=np.float64)
    opens = np.array([float(b.open) for b in ordered], dtype=np.float64)
    highs = np.array([float(b.high) for b in ordered], dtype=np.float64)
    lows = np.array([float(b.low) for b in ordered], dtype=np.float64)
    vols = np.array([max(0.0, float(b.volume)) for b in ordered], dtype=np.float64)

    ema9 = np.zeros_like(closes)
    ema20 = np.zeros_like(closes)
    ema9[0] = closes[0]
    ema20[0] = closes[0]
    a9, a20 = 2.0 / 10.0, 2.0 / 21.0
    for idx in range(1, len(closes)):
        ema9[idx] = a9 * closes[idx] + (1.0 - a9) * ema9[idx - 1]
        ema20[idx] = a20 * closes[idx] + (1.0 - a20) * ema20[idx - 1]
    return closes, opens, highs, lows, vols, ema9, ema20


def _feature_map_at_index(
    t: int,
    ordered: Sequence[UnderlyingBar],
    closes: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    vols: np.ndarray,
    ema9: np.ndarray,
    ema20: np.ndarray,
) -> dict[str, float] | None:
    px = float(closes[t])
    if px <= 0 or t < 20:
        return None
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
    rvol = float(vols[t]) / prior_vol
    bar_rng = max(1e-6, float(highs[t] - lows[t]))
    dt = ordered[t].ts
    minute_norm = ((dt.hour * 60 + dt.minute) % 1440) / 1440.0

    return {
        "vwap_distance_pct": ((px - vwap) / vwap) * 100.0 if vwap > 0 else 0.0,
        "ema_9_20_spread_pct": ((float(ema9[t]) - float(ema20[t])) / px) * 100.0,
        "relative_volume": min(10.0, rvol),
        "atr_pct": (atr / px) * 100.0,
        "roc_4_pct": ((px - float(closes[t - 4])) / float(closes[t - 4])) * 100.0
        if closes[t - 4] > 0
        else 0.0,
        "bar_range_atr_ratio": bar_rng / atr,
        "candle_body_ratio": (float(closes[t]) - float(opens[t])) / bar_rng,
        "intraday_minute_norm": minute_norm,
    }


_NY_TZ = ZoneInfo("America/New_York")


def _filter_rth_bars_if_sufficient(
    ordered: list[UnderlyingBar], *, min_required: int
) -> list[UnderlyingBar]:
    """Restrict underlying bars to U.S. Regular Trading Hours (09:30-16:00 ET, Mon-Fri)
    whenever extended-hours bars make up >=25% of the feed and enough RTH bars exist."""
    if not ordered:
        return ordered
    rth = [
        b
        for b in ordered
        if (et := b.ts.astimezone(_NY_TZ)).weekday() < 5
        and (9 * 60 + 30) <= (et.hour * 60 + et.minute) < (16 * 60)
    ]
    non_rth_ratio = (len(ordered) - len(rth)) / len(ordered)
    if len(rth) >= min_required and non_rth_ratio >= 0.25:
        return rth
    return ordered


def extract_latest_options_features(bars: Sequence[UnderlyingBar]) -> dict[str, float] | None:
    """Compute causal options ML feature map at the latest finalized bar (zero lookahead)."""
    ordered = _filter_rth_bars_if_sufficient(sorted(bars, key=lambda b: b.ts), min_required=21)
    if len(ordered) < 21:
        return None
    closes, opens, highs, lows, vols, ema9, ema20 = _compute_causal_feature_series(ordered)
    return _feature_map_at_index(
        len(ordered) - 1, ordered, closes, opens, highs, lows, vols, ema9, ema20
    )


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
        ordered = _filter_rth_bars_if_sufficient(
            sorted(raw_bars, key=lambda b: b.ts),
            min_required=25 + horizon_bars,
        )
        if len(ordered) < 25 + horizon_bars:
            continue

        closes, opens, highs, lows, vols, ema9, ema20 = _compute_causal_feature_series(ordered)

        for t in range(20, len(ordered) - horizon_bars):
            fmap = _feature_map_at_index(t, ordered, closes, opens, highs, lows, vols, ema9, ema20)
            if fmap is None:
                continue
            px = float(closes[t])
            trs = np.maximum(
                highs[t - 13 : t + 1] - lows[t - 13 : t + 1],
                np.maximum(
                    np.abs(highs[t - 13 : t + 1] - closes[t - 14 : t]),
                    np.abs(lows[t - 13 : t + 1] - closes[t - 14 : t]),
                ),
            )
            atr = max(1e-6, float(np.mean(trs)))

            # Forward target computed strictly on (t + 1 .. t + horizon_bars]
            fwd_high = float(np.max(highs[t + 1 : t + 1 + horizon_bars]))
            fwd_low = float(np.min(lows[t + 1 : t + 1 + horizon_bars]))
            fwd_close = float(closes[t + horizon_bars])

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

    # Fit pure-JSON inference head (zero pickle!) on full standardized sample
    full_scaler = StandardScaler()
    x_full_s = full_scaler.fit_transform(x)
    pos_rate = max(1e-4, min(1.0 - 1e-4, float(np.mean(y))))
    if len(np.unique(y)) < 2:
        lin_weights = [0.0 for _ in feature_names]
        lin_intercept = round(math.log(pos_rate / (1.0 - pos_rate)), 6)
    else:
        final_est, backend_used = _build_estimator(algorithm, hyperparameters)
        final_est.fit(x_full_s, y)
        if hasattr(final_est, "coef_") and hasattr(final_est, "intercept_"):
            lin_weights = [round(float(w), 6) for w in final_est.coef_[0]]
            lin_intercept = round(float(final_est.intercept_[0]), 6)
        else:
            # Closed-form ridge distillation of tree ensemble log-odds into pure JSON weights
            p_hat = np.clip(final_est.predict_proba(x_full_s)[:, 1], 1e-4, 1.0 - 1e-4)
            logits = np.log(p_hat / (1.0 - p_hat))
            x_aug = np.column_stack([x_full_s, np.ones(len(x_full_s), dtype=np.float64)])
            reg = np.eye(x_aug.shape[1], dtype=np.float64) * 0.1
            reg[-1, -1] = 0.0
            beta = np.linalg.solve(x_aug.T @ x_aug + reg, x_aug.T @ logits)
            lin_weights = [round(float(w), 6) for w in beta[:-1]]
            lin_intercept = round(float(beta[-1]), 6)

    def _build_ref_hist(arr_1d: np.ndarray) -> dict[str, list[float]]:
        if len(arr_1d) == 0:
            return {"cuts": [0.0], "probs": [0.5, 0.5]}
        raw_q = np.quantile(arr_1d, [0.2, 0.4, 0.6, 0.8])
        cuts = sorted({round(float(v), 6) for v in raw_q})
        if len(cuts) <= 1 and float(np.std(arr_1d)) <= 1e-6:
            center = float(np.mean(arr_1d))
            tol = max(1e-4, abs(center) * 0.05)
            cuts = [round(center - tol, 6), round(center + tol, 6)]
        idx = np.searchsorted(np.asarray(cuts, dtype=np.float64), arr_1d, side="right")
        counts = np.bincount(idx, minlength=len(cuts) + 1).astype(np.float64)
        eps = 1e-4
        probs = (counts + eps) / (float(len(arr_1d)) + float(len(cuts) + 1) * eps)
        return {
            "cuts": cuts,
            "probs": [round(float(p), 6) for p in probs],
        }

    ref_feature_quantiles: dict[str, Any] = {
        fname: _build_ref_hist(x[:, col_idx]) for col_idx, fname in enumerate(feature_names)
    }
    z_full = np.clip(x_full_s, -6.0, 6.0)
    json_logits = np.clip(
        z_full @ np.asarray(lin_weights, dtype=np.float64) + float(lin_intercept),
        -20.0,
        20.0,
    )
    json_probs = 1.0 / (1.0 + np.exp(-json_logits))
    pred_ref_hist = _build_ref_hist(json_probs)

    artifact = {
        "format": "options_ml_inference_v2",
        "backend": backend_used,
        "features": feature_names,
        "feature_importances": last_importances,
        "hyperparameters": hyperparameters,
        "scaler_mean": [round(float(m), 6) for m in full_scaler.mean_],
        "scaler_scale": [round(float(s if s > 1e-9 else 1.0), 6) for s in full_scaler.scale_],
        "linear_weights": lin_weights,
        "linear_intercept": lin_intercept,
        "base_positive_rate": round(pos_rate, 4),
        "reference_quantiles": ref_feature_quantiles,
        "prediction_quantiles": pred_ref_hist,
        "oos_brier_baseline": round(oos_brier, 4),
    }
    return TrainedExperimentOutput(
        in_sample_metrics=in_sample,
        out_of_sample_metrics=out_of_sample,
        oos_accuracy=Decimal(str(round(oos_acc, 4))),
        oos_brier=Decimal(str(round(oos_brier, 4))),
        validated=validated,
        artifact_json=artifact,
    )


DIRECTIONAL_ML_TASKS: frozenset[str] = frozenset(
    {"directional_movement", "entry_quality_scoring", "contract_ranking"}
)


def predict_options_model_score(
    artifact_json: dict[str, Any],
    bars: Sequence[UnderlyingBar],
    *,
    task_type: str = "breakout_probability",
    direction: str = "call",
) -> float | None:
    """Evaluate a pure-JSON `OptionsMlModel.artifact_json` against causal `UnderlyingBar` history.

    Returns a score in `[0.0, 1.0]` aligned with `direction` (`"call"` or `"put"`), or `None`
    if fewer than 21 bars are available. Never uses pickle.
    """
    fmap = extract_latest_options_features(bars)
    if fmap is None:
        return None

    feats = list(artifact_json.get("features") or ())
    weights = list(artifact_json.get("linear_weights") or ())
    means = list(artifact_json.get("scaler_mean") or ())
    scales = list(artifact_json.get("scaler_scale") or ())

    if feats and len(feats) == len(weights) == len(means) == len(scales):
        logit = float(artifact_json.get("linear_intercept", 0.0))
        for fname, w, mu, sc in zip(feats, weights, means, scales, strict=True):
            raw_v = float(fmap.get(str(fname), 0.0))
            denom = max(1e-9, abs(float(sc)))
            z = max(-6.0, min(6.0, (raw_v - float(mu)) / denom))
            logit += float(w) * z
        clamped = max(-20.0, min(20.0, logit))
        raw_prob = 1.0 / (1.0 + math.exp(-clamped))
    else:
        raw_prob = float(artifact_json.get("base_positive_rate", 0.5))

    aligned = (
        (1.0 - raw_prob)
        if (task_type in DIRECTIONAL_ML_TASKS and direction.lower() == "put")
        else raw_prob
    )
    return max(0.0, min(1.0, aligned))
