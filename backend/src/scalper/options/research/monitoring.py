"""Options ML Signal Drift (PSI), Brier Calibration & Automatic Rule-Only Fallback Monitor.

AST Isolation Invariant:
This module lives inside ``scalper.options.research`` and MUST NEVER import from
``scalper.options.oms``, ``scalper.options.paper``, ``scalper.options.brokers``, or any
scalping packages. It is a pure statistical monitoring & fallback advisory evaluator:
when feature distribution drift (Population Stability Index), predicted probability shift,
or realized Brier calibration degrades beyond safety thresholds, ``options-engine`` bypasses
ML scoring/vetoing and falls back cleanly to deterministic rule-only strategy signal quality
while keeping ``OptionsRiskEngine`` 100% active.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import numpy as np

from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.research.ml import (
    AVAILABLE_OPTIONS_FEATURES,
    _filter_rth_bars_if_sufficient,
    build_options_feature_dataset,
    predict_options_model_score,
)

# Standard Normal quintile z-scores (20th, 40th, 60th, 80th percentiles) used as fallback
# reference cutpoints for v2 JSON artifacts trained before explicit quintile persistence.
_NORM_QUINTILE_Z: tuple[float, float, float, float] = (-0.841621, -0.253347, 0.253347, 0.841621)
_LAPLACE_EPS = 1e-4

DEFAULT_MAX_FEATURE_PSI = 0.25
DEFAULT_MAX_PREDICTION_PSI = 0.25
DEFAULT_MAX_BRIER_SCORE = 0.28
DEFAULT_MAX_BRIER_DEGRADATION = 0.06
MIN_DRIFT_SAMPLES = 15
MIN_BRIER_SAMPLES = 8
# Deterministic wall-clock time-of-day covariate: reported in `feature_psi` for observability
# but excluded from `max_feature_psi` breach triggers because a rolling intraday window
# naturally covers only the current session slice (e.g. morning vs afternoon).
DIURNAL_CLOCK_FEATURES: frozenset[str] = frozenset({"intraday_minute_norm"})

MlHealthStatus = Literal["healthy", "warning", "fallback_rules_only", "insufficient_data"]


@dataclass(frozen=True, slots=True)
class OptionsMlHealthReport:
    model_id: str
    model_name: str
    model_version: int
    task_type: str
    target_environment: str
    active: bool
    evaluated_at: datetime
    status: MlHealthStatus
    fallback_to_rules_only: bool
    evaluation_samples: int
    realized_samples: int
    max_feature_psi: float
    prediction_psi: float
    oos_brier_baseline: float
    realized_brier: float | None
    brier_ceiling: float
    feature_psi: dict[str, float]
    drifted_features: tuple[str, ...]
    reasons: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "task_type": self.task_type,
            "target_environment": self.target_environment,
            "active": self.active,
            "evaluated_at": self.evaluated_at.isoformat(),
            "status": self.status,
            "fallback_to_rules_only": self.fallback_to_rules_only,
            "evaluation_samples": self.evaluation_samples,
            "realized_samples": self.realized_samples,
            "max_feature_psi": round(self.max_feature_psi, 4),
            "prediction_psi": round(self.prediction_psi, 4),
            "oos_brier_baseline": round(self.oos_brier_baseline, 4),
            "realized_brier": (
                round(self.realized_brier, 4) if self.realized_brier is not None else None
            ),
            "brier_ceiling": round(self.brier_ceiling, 4),
            "feature_psi": {k: round(v, 4) for k, v in self.feature_psi.items()},
            "drifted_features": list(self.drifted_features),
            "reasons": list(self.reasons),
        }


def compute_psi_from_quantiles(
    values: Sequence[float] | np.ndarray,
    quintile_cutpoints: Sequence[float],
    expected_probs: Sequence[float] | None = None,
) -> float:
    """Compute Population Stability Index (PSI) of ``values`` against reference buckets
    defined by interior ``quintile_cutpoints`` and optional ``expected_probs``."""
    arr = np.asarray(values, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if len(arr) == 0 or len(quintile_cutpoints) == 0:
        return 0.0

    cuts = [float(c) for c in quintile_cutpoints]
    n_bins = len(cuts) + 1
    bucket_idx = np.searchsorted(np.asarray(cuts, dtype=np.float64), arr, side="right")
    counts = np.bincount(bucket_idx, minlength=n_bins).astype(np.float64)
    p_actual = (counts + _LAPLACE_EPS) / (float(len(arr)) + float(n_bins) * _LAPLACE_EPS)

    if expected_probs is not None and len(expected_probs) == n_bins:
        p_exp_raw = np.maximum(_LAPLACE_EPS, np.asarray(expected_probs, dtype=np.float64))
        p_expected = p_exp_raw / float(np.sum(p_exp_raw))
    else:
        p_expected = np.full(n_bins, 1.0 / float(n_bins), dtype=np.float64)

    psi = float(np.sum((p_actual - p_expected) * np.log(p_actual / p_expected)))
    return round(max(0.0, psi), 6)


def _reference_feature_quintiles(
    artifact_json: dict[str, Any],
) -> dict[str, tuple[list[float], list[float] | None]]:
    stored = artifact_json.get("reference_quantiles")
    feats = [str(f) for f in (artifact_json.get("features") or ())]
    means = list(artifact_json.get("scaler_mean") or ())
    scales = list(artifact_json.get("scaler_scale") or ())

    out: dict[str, tuple[list[float], list[float] | None]] = {}
    if isinstance(stored, dict):
        for fname, raw_spec in stored.items():
            if isinstance(raw_spec, dict) and isinstance(raw_spec.get("cuts"), list):
                cuts = [float(x) for x in raw_spec["cuts"]]
                probs_raw = raw_spec.get("probs")
                probs = (
                    [float(p) for p in probs_raw]
                    if isinstance(probs_raw, list) and len(probs_raw) == len(cuts) + 1
                    else None
                )
                if cuts:
                    out[str(fname)] = (cuts, probs)
            elif isinstance(raw_spec, list) and len(raw_spec) >= 1:
                out[str(fname)] = ([float(x) for x in raw_spec], None)

    if len(feats) == len(means) == len(scales):
        for fname, mu, sc in zip(feats, means, scales, strict=True):
            if fname not in out:
                sigma = max(1e-6, abs(float(sc)))
                out[fname] = ([float(mu) + z * sigma for z in _NORM_QUINTILE_Z], None)
    return out


def _reference_prediction_quintiles(
    artifact_json: dict[str, Any],
) -> tuple[list[float], list[float] | None]:
    stored = artifact_json.get("prediction_quantiles")
    if isinstance(stored, dict) and isinstance(stored.get("cuts"), list) and stored["cuts"]:
        cuts = [float(x) for x in stored["cuts"]]
        probs_raw = stored.get("probs")
        probs = (
            [float(p) for p in probs_raw]
            if isinstance(probs_raw, list) and len(probs_raw) == len(cuts) + 1
            else None
        )
        return cuts, probs
    if isinstance(stored, list) and len(stored) >= 1:
        return [float(x) for x in stored], None
    base = max(0.05, min(0.95, float(artifact_json.get("base_positive_rate", 0.5))))
    spread = 0.22
    return (
        [
            max(0.01, base - spread),
            max(0.02, base - spread * 0.4),
            min(0.98, base + spread * 0.4),
            min(0.99, base + spread),
        ],
        None,
    )


def _predict_matrix_probabilities(
    artifact_json: dict[str, Any],
    x: np.ndarray,
    used_features: Sequence[str],
) -> np.ndarray:
    feats = [str(f) for f in (artifact_json.get("features") or ())]
    weights = list(artifact_json.get("linear_weights") or ())
    means = list(artifact_json.get("scaler_mean") or ())
    scales = list(artifact_json.get("scaler_scale") or ())
    if not (feats and len(feats) == len(weights) == len(means) == len(scales)):
        base = float(artifact_json.get("base_positive_rate", 0.5))
        return np.full(len(x), base, dtype=np.float64)

    col_lookup = {name: idx for idx, name in enumerate(used_features)}
    logits = np.full(len(x), float(artifact_json.get("linear_intercept", 0.0)), dtype=np.float64)
    for fname, w, mu, sc in zip(feats, weights, means, scales, strict=True):
        c_idx = col_lookup.get(fname)
        if c_idx is None:
            continue
        denom = max(1e-9, abs(float(sc)))
        z = np.clip((x[:, c_idx] - float(mu)) / denom, -6.0, 6.0)
        logits = logits + float(w) * z
    clamped = np.clip(logits, -20.0, 20.0)
    return 1.0 / (1.0 + np.exp(-clamped))


def evaluate_options_model_health(
    *,
    model_id: str,
    model_name: str,
    model_version: int,
    task_type: str,
    oos_brier_baseline: float,
    artifact_json: dict[str, Any],
    bars_by_symbol: Mapping[str, Sequence[UnderlyingBar]],
    target_environment: str = "paper",
    active: bool = True,
    recent_signal_outcomes: Sequence[tuple[float, int]] = (),
    horizon_bars: int = 3,
    max_window_samples: int = 180,
    max_feature_psi_threshold: float = DEFAULT_MAX_FEATURE_PSI,
    prediction_psi_threshold: float = DEFAULT_MAX_PREDICTION_PSI,
    max_brier_score_threshold: float = DEFAULT_MAX_BRIER_SCORE,
    max_brier_degradation: float = DEFAULT_MAX_BRIER_DEGRADATION,
    now: datetime | None = None,
) -> OptionsMlHealthReport:
    """Evaluate feature PSI, prediction PSI, and realized Brier calibration for an Options ML model.

    Determines whether ``options-engine`` should keep ML scoring active or automatically fall back
    to deterministic rule-only strategy signal quality.
    """
    ts = now or datetime.now(UTC)
    baseline_brier = max(
        0.0,
        float(artifact_json.get("oos_brier_baseline", oos_brier_baseline)),
    )
    brier_ceiling = min(
        max_brier_score_threshold,
        max(0.20, baseline_brier + max_brier_degradation),
    )

    feats = [
        str(f)
        for f in (artifact_json.get("features") or AVAILABLE_OPTIONS_FEATURES)
        if str(f) in AVAILABLE_OPTIONS_FEATURES
    ]
    if not feats or not isinstance(artifact_json.get("linear_weights"), list):
        return OptionsMlHealthReport(
            model_id=model_id,
            model_name=model_name,
            model_version=model_version,
            task_type=task_type,
            target_environment=target_environment,
            active=active,
            evaluated_at=ts,
            status="fallback_rules_only",
            fallback_to_rules_only=True,
            evaluation_samples=0,
            realized_samples=0,
            max_feature_psi=0.0,
            prediction_psi=0.0,
            oos_brier_baseline=baseline_brier,
            realized_brier=None,
            brier_ceiling=brier_ceiling,
            feature_psi={},
            drifted_features=(),
            reasons=("invalid_or_incomplete_model_artifact",),
        )

    # Verify latest-bar inference works cleanly without NaNs on any symbol with >= 21 bars
    for sym, sym_bars in sorted(bars_by_symbol.items()):
        if len(sym_bars) >= 21:
            probe = predict_options_model_score(
                artifact_json, sym_bars, task_type=task_type, direction="call"
            )
            if probe is None or not math.isfinite(probe):
                return OptionsMlHealthReport(
                    model_id=model_id,
                    model_name=model_name,
                    model_version=model_version,
                    task_type=task_type,
                    target_environment=target_environment,
                    active=active,
                    evaluated_at=ts,
                    status="fallback_rules_only",
                    fallback_to_rules_only=True,
                    evaluation_samples=0,
                    realized_samples=0,
                    max_feature_psi=0.0,
                    prediction_psi=0.0,
                    oos_brier_baseline=baseline_brier,
                    realized_brier=None,
                    brier_ceiling=brier_ceiling,
                    feature_psi={},
                    drifted_features=(),
                    reasons=(f"inference_probe_failed:{sym}",),
                )

    # Slice each symbol proportionally before building `x_eval` so multi-symbol models compare
    # a balanced cross-symbol recent window rather than only the last alphabetical symbol's tail.
    # Evaluate a full RTH session (~78 5m bars) per symbol by default so intraday U-shaped
    # volatility (high 09:30-10:30 ET open vs quiet 12:00-13:30 ET midday) does not trigger
    # false lunch-hour `atr_pct` drift halts, while still detecting genuine regime shifts.
    rth_by_sym: dict[str, list[UnderlyingBar]] = {
        s: _filter_rth_bars_if_sufficient(
            sorted(b, key=lambda bar: bar.ts),
            min_required=25 + horizon_bars,
        )
        for s, b in sorted(bars_by_symbol.items())
    }
    non_empty_syms = [s for s, b in rth_by_sym.items() if len(b) >= 25 + horizon_bars]
    if non_empty_syms and max_window_samples > 0:
        per_sym_samples = max(78, math.ceil(max_window_samples / len(non_empty_syms)))
        per_sym_bar_cap = per_sym_samples + 21 + horizon_bars
        sliced_bars: dict[str, Sequence[UnderlyingBar]] = {
            s: b[-per_sym_bar_cap:] for s, b in rth_by_sym.items()
        }
    else:
        sliced_bars = dict(rth_by_sym)

    x_eval, y_eval, used_feats = build_options_feature_dataset(
        sliced_bars,
        feats,
        task_type=task_type,
        horizon_bars=horizon_bars,
    )

    n_eval = len(x_eval)
    valid_outcomes = [
        (max(0.0, min(1.0, float(p))), 1 if int(y) > 0 else 0)
        for p, y in recent_signal_outcomes
        if math.isfinite(float(p))
    ]

    if n_eval < MIN_DRIFT_SAMPLES and len(valid_outcomes) < MIN_BRIER_SAMPLES:
        return OptionsMlHealthReport(
            model_id=model_id,
            model_name=model_name,
            model_version=model_version,
            task_type=task_type,
            target_environment=target_environment,
            active=active,
            evaluated_at=ts,
            status="insufficient_data",
            fallback_to_rules_only=False,
            evaluation_samples=n_eval,
            realized_samples=len(valid_outcomes),
            max_feature_psi=0.0,
            prediction_psi=0.0,
            oos_brier_baseline=baseline_brier,
            realized_brier=None,
            brier_ceiling=brier_ceiling,
            feature_psi={},
            drifted_features=(),
            reasons=(
                f"awaiting_intraday_window ({n_eval}/{MIN_DRIFT_SAMPLES} bars, "
                f"{len(valid_outcomes)}/{MIN_BRIER_SAMPLES} outcomes)",
            ),
        )

    ref_f_quants = _reference_feature_quintiles(artifact_json)
    ref_p_quants = _reference_prediction_quintiles(artifact_json)

    feature_psi: dict[str, float] = {}
    drifted: list[str] = []
    if n_eval >= MIN_DRIFT_SAMPLES:
        for col_idx, fname in enumerate(used_feats):
            f_spec = ref_f_quants.get(fname)
            if not f_spec:
                continue
            f_cuts, f_probs = f_spec
            psi_v = compute_psi_from_quantiles(x_eval[:, col_idx], f_cuts, f_probs)
            feature_psi[fname] = round(psi_v, 4)
            if fname not in DIURNAL_CLOCK_FEATURES and psi_v > max_feature_psi_threshold:
                drifted.append(fname)
        probs = _predict_matrix_probabilities(artifact_json, x_eval, used_feats)
        p_cuts, p_probs = ref_p_quants
        pred_psi = round(compute_psi_from_quantiles(probs, p_cuts, p_probs), 4)
    else:
        probs = np.empty((0,), dtype=np.float64)
        pred_psi = 0.0

    stationary_psis = [v for k, v in feature_psi.items() if k not in DIURNAL_CLOCK_FEATURES]
    max_f_psi = max(stationary_psis, default=0.0)

    # Realized Brier: prefer actual resolved signal/trade outcomes when >= MIN_BRIER_SAMPLES exist;
    # otherwise evaluate causal forward bar labels from the live intraday window.
    realized_brier: float | None = None
    realized_samples = 0
    if len(valid_outcomes) >= MIN_BRIER_SAMPLES:
        p_sig = np.asarray([o[0] for o in valid_outcomes], dtype=np.float64)
        y_sig = np.asarray([o[1] for o in valid_outcomes], dtype=np.float64)
        realized_brier = round(float(np.mean((p_sig - y_sig) ** 2)), 4)
        realized_samples = len(valid_outcomes)
    elif n_eval >= MIN_DRIFT_SAMPLES and len(probs) == len(y_eval):
        realized_brier = round(float(np.mean((probs - y_eval.astype(np.float64)) ** 2)), 4)
        realized_samples = n_eval

    reasons: list[str] = []
    if max_f_psi > max_feature_psi_threshold:
        reasons.append(
            f"feature_drift_high: max_psi={max_f_psi:.3f} > {max_feature_psi_threshold:.2f} "
            f"({', '.join(drifted[:4])})"
        )
    if pred_psi > prediction_psi_threshold:
        reasons.append(
            f"prediction_drift_high: psi={pred_psi:.3f} > {prediction_psi_threshold:.2f}"
        )
    if realized_brier is not None and realized_brier > brier_ceiling:
        reasons.append(
            f"brier_calibration_degraded: realized={realized_brier:.4f} > "
            f"ceiling={brier_ceiling:.4f} (baseline={baseline_brier:.4f})"
        )

    if reasons:
        status: MlHealthStatus = "fallback_rules_only"
        fallback = True
    elif (
        max_f_psi > max_feature_psi_threshold * 0.65
        or pred_psi > prediction_psi_threshold * 0.65
        or (realized_brier is not None and realized_brier > brier_ceiling * 0.92)
    ):
        status = "warning"
        fallback = False
    else:
        status = "healthy"
        fallback = False

    return OptionsMlHealthReport(
        model_id=model_id,
        model_name=model_name,
        model_version=model_version,
        task_type=task_type,
        target_environment=target_environment,
        active=active,
        evaluated_at=ts,
        status=status,
        fallback_to_rules_only=fallback,
        evaluation_samples=n_eval,
        realized_samples=realized_samples,
        max_feature_psi=max_f_psi,
        prediction_psi=pred_psi,
        oos_brier_baseline=baseline_brier,
        realized_brier=realized_brier,
        brier_ceiling=brier_ceiling,
        feature_psi=feature_psi,
        drifted_features=tuple(drifted),
        reasons=tuple(reasons),
    )
