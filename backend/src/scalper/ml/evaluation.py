"""Statistical, calibration, and promotion-gate evaluation metrics."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import numpy.typing as npt
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    log_loss,
    roc_auc_score,
)


@dataclass(frozen=True, slots=True)
class FoldMetrics:
    sample_count: int
    positive_count: int
    positive_rate: float
    roc_auc: float | None
    pr_auc: float | None
    brier_score: float
    climatology_brier: float
    log_loss: float
    ece: float
    reliability_curve: list[dict[str, float | int]]
    threshold: float
    threshold_pass_rate: float
    threshold_precision: float | None
    threshold_accuracy: float

    def to_json(self) -> dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "positive_count": self.positive_count,
            "positive_rate": round(self.positive_rate, 6),
            "roc_auc": round(self.roc_auc, 6) if self.roc_auc is not None else None,
            "pr_auc": round(self.pr_auc, 6) if self.pr_auc is not None else None,
            "brier_score": round(self.brier_score, 6),
            "climatology_brier": round(self.climatology_brier, 6),
            "log_loss": round(self.log_loss, 6),
            "ece": round(self.ece, 6),
            "reliability_curve": self.reliability_curve,
            "threshold": round(self.threshold, 4),
            "threshold_pass_rate": round(self.threshold_pass_rate, 6),
            "threshold_precision": (
                round(self.threshold_precision, 6) if self.threshold_precision is not None else None
            ),
            "threshold_accuracy": round(self.threshold_accuracy, 6),
        }


@dataclass(frozen=True, slots=True)
class PromotionGateConfig:
    min_test_samples: int = 20
    min_test_roc_auc: float = 0.52
    max_test_ece: float = 0.15
    require_beat_climatology_brier: bool = True
    require_non_negative_economic_lift: bool = True


@dataclass(frozen=True, slots=True)
class PromotionDecision:
    passed: bool
    reasons: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {"passed": self.passed, "reasons": list(self.reasons)}


def evaluate_predictions(
    y_true: npt.NDArray[np.int64],
    y_prob: npt.NDArray[np.float64],
    *,
    threshold: float = 0.55,
    n_bins: int = 10,
) -> FoldMetrics:
    n = len(y_true)
    if n == 0:
        raise ValueError("cannot evaluate empty fold")
    probs = np.clip(np.asarray(y_prob, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    labels = np.asarray(y_true, dtype=np.int64)

    pos = int(np.sum(labels == 1))
    pos_rate = pos / n
    clim_brier = pos_rate * (1.0 - pos_rate)

    has_both = 0 < pos < n
    roc = float(roc_auc_score(labels, probs)) if has_both else None
    pr = float(average_precision_score(labels, probs)) if pos > 0 else None
    brier = float(brier_score_loss(labels, probs))
    ll = float(log_loss(labels, probs, labels=[0, 1]))

    # 10-bin reliability curve & Expected Calibration Error (ECE)
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    curve: list[dict[str, float | int]] = []
    for b in range(n_bins):
        lo, hi = float(edges[b]), float(edges[b + 1])
        mask = (probs >= lo) & (probs <= hi if b == n_bins - 1 else probs < hi)
        cnt = int(np.sum(mask))
        if cnt == 0:
            continue
        mean_p = float(np.mean(probs[mask]))
        emp_y = float(np.mean(labels[mask]))
        ece += (cnt / n) * abs(mean_p - emp_y)
        curve.append(
            {
                "bin_low": round(lo, 2),
                "bin_high": round(hi, 2),
                "count": cnt,
                "mean_predicted": round(mean_p, 6),
                "empirical_rate": round(emp_y, 6),
            }
        )

    passed_mask = probs >= threshold
    passed_cnt = int(np.sum(passed_mask))
    pass_rate = passed_cnt / n
    precision = float(np.mean(labels[passed_mask])) if passed_cnt > 0 else None
    pred_cls = (probs >= threshold).astype(np.int64)
    acc = float(np.mean(pred_cls == labels))

    return FoldMetrics(
        sample_count=n,
        positive_count=pos,
        positive_rate=pos_rate,
        roc_auc=roc,
        pr_auc=pr,
        brier_score=brier,
        climatology_brier=clim_brier,
        log_loss=ll,
        ece=ece,
        reliability_curve=curve,
        threshold=threshold,
        threshold_pass_rate=pass_rate,
        threshold_precision=precision,
        threshold_accuracy=acc,
    )


def evaluate_promotion_gate(
    test_metrics: FoldMetrics,
    gate: PromotionGateConfig,
    *,
    baseline_net_pnl: Decimal | None = None,
    filtered_net_pnl: Decimal | None = None,
) -> PromotionDecision:
    failures: list[str] = []
    if test_metrics.sample_count < gate.min_test_samples:
        failures.append(f"test sample_count {test_metrics.sample_count} < {gate.min_test_samples}")
    if test_metrics.roc_auc is None:
        failures.append("test fold lacks both classes; ROC-AUC undefined")
    elif test_metrics.roc_auc < gate.min_test_roc_auc:
        failures.append(f"test ROC-AUC {test_metrics.roc_auc:.4f} < {gate.min_test_roc_auc:.4f}")
    if (
        gate.require_beat_climatology_brier
        and test_metrics.brier_score > test_metrics.climatology_brier + 1e-4
    ):
        failures.append(
            f"test Brier {test_metrics.brier_score:.5f} worse than climatology "
            f"{test_metrics.climatology_brier:.5f}"
        )
    if test_metrics.ece > gate.max_test_ece:
        failures.append(f"test ECE {test_metrics.ece:.4f} > {gate.max_test_ece:.4f}")
    if (
        gate.require_non_negative_economic_lift
        and baseline_net_pnl is not None
        and filtered_net_pnl is not None
        and filtered_net_pnl < baseline_net_pnl
    ):
        failures.append(
            f"filtered test net P&L ({filtered_net_pnl:.2f}) < baseline ({baseline_net_pnl:.2f})"
        )

    if failures:
        return PromotionDecision(False, tuple(failures))
    return PromotionDecision(
        True, ("passed held-out statistical, calibration, and economic gates",)
    )
