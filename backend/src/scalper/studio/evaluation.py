"""Comprehensive Studio Model & Trading Economic Evaluation.

Separates statistical prediction quality from net-of-cost trading performance, and enforces
strict out-of-sample (OOS) test isolation (model selection & HPO use validation fold ONLY).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import numpy as np
import numpy.typing as npt
from sklearn.metrics import (
    f1_score,
    mean_absolute_error,
    mean_squared_error,
    precision_score,
    r2_score,
    recall_score,
)

from scalper.core.money import bps, plain
from scalper.marketdata.models import Candle
from scalper.ml.evaluation import evaluate_predictions
from scalper.studio.algorithms import fit_studio_estimator


def evaluate_classification_fold(
    y_true: npt.NDArray[np.int64],
    y_prob: npt.NDArray[np.float64],
    *,
    threshold: float = 0.55,
    vol_column: npt.NDArray[np.float64] | None = None,
) -> dict[str, Any]:
    base = evaluate_predictions(y_true, y_prob, threshold=threshold)
    out = base.to_json()

    probs = np.clip(np.asarray(y_prob, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    labels = np.asarray(y_true, dtype=np.int64)
    preds = (probs >= threshold).astype(np.int64)

    tp = int(np.sum((preds == 1) & (labels == 1)))
    fp = int(np.sum((preds == 1) & (labels == 0)))
    tn = int(np.sum((preds == 0) & (labels == 0)))
    fn = int(np.sum((preds == 0) & (labels == 1)))

    prec = float(precision_score(labels, preds, zero_division=0.0))
    rec = float(recall_score(labels, preds, zero_division=0.0))
    f1 = float(f1_score(labels, preds, zero_division=0.0))

    hist_counts, hist_edges = np.histogram(probs, bins=10, range=(0.0, 1.0))
    pred_dist = [
        {
            "bin_low": round(float(hist_edges[i]), 2),
            "bin_high": round(float(hist_edges[i + 1]), 2),
            "count": int(hist_counts[i]),
        }
        for i in range(len(hist_counts))
    ]

    error_by_regime: list[dict[str, Any]] = []
    if vol_column is not None and len(vol_column) == len(labels) and len(labels) >= 9:
        q33, q66 = np.percentile(vol_column, [33.3, 66.7])
        regimes = [
            ("low_volatility", vol_column <= q33),
            ("normal_volatility", (vol_column > q33) & (vol_column <= q66)),
            ("high_volatility", vol_column > q66),
        ]
        for r_name, mask in regimes:
            cnt = int(np.sum(mask))
            if cnt == 0:
                continue
            err_rate = float(np.mean(preds[mask] != labels[mask]))
            fp_rate = float(np.mean((preds[mask] == 1) & (labels[mask] == 0)))
            fn_rate = float(np.mean((preds[mask] == 0) & (labels[mask] == 1)))
            error_by_regime.append(
                {
                    "regime": r_name,
                    "samples": cnt,
                    "error_rate": round(err_rate, 4),
                    "false_positive_rate": round(fp_rate, 4),
                    "false_negative_rate": round(fn_rate, 4),
                }
            )

    out.update(
        {
            "task_type": "classification",
            "precision": round(prec, 6),
            "recall": round(rec, 6),
            "f1_score": round(f1, 6),
            "confusion_matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
            "prediction_distribution": pred_dist,
            "error_analysis": error_by_regime,
        }
    )
    return out


def evaluate_regression_fold(
    y_true: npt.NDArray[np.float64],
    y_pred: npt.NDArray[np.float64],
) -> dict[str, Any]:
    yt = np.asarray(y_true, dtype=np.float64)
    yp = np.asarray(y_pred, dtype=np.float64)
    rmse = float(math.sqrt(mean_squared_error(yt, yp)))
    mae = float(mean_absolute_error(yt, yp))
    r2 = float(r2_score(yt, yp)) if len(yt) >= 2 and float(np.std(yt)) > 1e-12 else 0.0
    dir_acc = float(np.mean(np.sign(yt) == np.sign(yp)))

    residuals = yt - yp
    hist_counts, hist_edges = np.histogram(yp, bins=10)
    return {
        "task_type": "regression",
        "sample_count": len(yt),
        "rmse": round(rmse, 6),
        "mae": round(mae, 6),
        "r2": round(r2, 6),
        "directional_accuracy": round(dir_acc, 6),
        "residual_mean": round(float(np.mean(residuals)), 6),
        "residual_std": round(float(np.std(residuals)), 6),
        "prediction_distribution": [
            {
                "bin_low": round(float(hist_edges[i]), 4),
                "bin_high": round(float(hist_edges[i + 1]), 4),
                "count": int(hist_counts[i]),
            }
            for i in range(len(hist_counts))
        ],
    }


def evaluate_walk_forward(
    *,
    model_type: str,
    task_type: str,
    X_dev: npt.NDArray[np.float64],
    y_dev: npt.NDArray[Any],
    feature_names: Sequence[str],
    feature_hash: str,
    hyperparams: dict[str, Any],
    embargo_samples: int = 10,
    n_splits: int = 3,
    threshold: float = 0.55,
) -> dict[str, Any]:
    """Expanding-window chronological walk-forward evaluation over development history."""
    n = len(X_dev)
    if n < 60:
        return {"enabled": False, "reason": "insufficient_samples_for_walk_forward", "folds": []}

    chunk = n // (n_splits + 1)
    folds: list[dict[str, Any]] = []
    primary_scores: list[float] = []

    for k in range(1, n_splits + 1):
        tr_end = chunk * k
        va_start = min(n, tr_end + max(1, embargo_samples))
        va_end = min(n, chunk * (k + 1))
        if tr_end < 20 or (va_end - va_start) < 12:
            continue
        X_tr, y_tr = X_dev[:tr_end], y_dev[:tr_end]
        X_va, y_va = X_dev[va_start:va_end], y_dev[va_start:va_end]
        if task_type == "classification" and len(np.unique(y_tr)) < 2:
            continue

        art, _, _ = fit_studio_estimator(
            model_type=model_type,
            task_type=task_type,
            X_train=X_tr,
            y_train=y_tr,
            X_val=X_va,
            y_val=y_va,
            feature_names=feature_names,
            feature_hash=feature_hash,
            hyperparams=hyperparams,
            calibration="none",
        )
        preds = art.predict(X_va)
        if task_type == "classification":
            fm = evaluate_classification_fold(y_va.astype(np.int64), preds, threshold=threshold)
            score = (
                float(fm["roc_auc"])
                if fm["roc_auc"] is not None
                else (1.0 - float(fm["brier_score"]))
            )
            primary_scores.append(score)
            folds.append(
                {
                    "fold": k,
                    "train_samples": len(X_tr),
                    "oos_samples": len(X_va),
                    "roc_auc": fm["roc_auc"],
                    "brier_score": fm["brier_score"],
                    "precision": fm["precision"],
                }
            )
        else:
            rm = evaluate_regression_fold(y_va.astype(np.float64), preds)
            primary_scores.append(float(rm["rmse"]))
            folds.append(
                {
                    "fold": k,
                    "train_samples": len(X_tr),
                    "oos_samples": len(X_va),
                    "rmse": rm["rmse"],
                    "directional_accuracy": rm["directional_accuracy"],
                }
            )

    mean_s = float(np.mean(primary_scores)) if primary_scores else None
    std_s = float(np.std(primary_scores)) if len(primary_scores) >= 2 else 0.0
    return {
        "enabled": True,
        "metric_name": "roc_auc" if task_type == "classification" else "rmse",
        "mean_score": round(mean_s, 6) if mean_s is not None else None,
        "std_score": round(std_s, 6),
        "folds": folds,
    }


def evaluate_oos_trading_economics(
    *,
    candles: Sequence[Candle],
    test_bar_indices: Sequence[int],
    predictions: npt.NDArray[np.float64],
    task_type: str,
    threshold: float,
    horizon_bars: int,
    take_profit_pct: Decimal,
    stop_loss_pct: Decimal,
    fee_rate: Decimal,
    slippage_bps: Decimal,
    initial_capital: Decimal = Decimal("10000"),
    trade_notional: Decimal = Decimal("1000"),
) -> dict[str, Any]:
    """Simulate held-out trading performance net of fees & slippage (distinct from ML metrics)."""
    slip = bps(slippage_bps)
    equity = initial_capital
    peak = initial_capital
    max_dd_pct = Decimal(0)
    baseline_pnl = Decimal(0)

    trade_pnls: list[Decimal] = []
    trade_ret_pcts: list[float] = []
    total_fees = Decimal(0)
    total_slippage = Decimal(0)

    next_allowed_bar = -1

    for pos_idx, bar_i in enumerate(test_bar_indices):
        if bar_i + horizon_bars >= len(candles) or bar_i + 1 >= len(candles):
            continue

        entry_raw = candles[bar_i + 1].open
        if entry_raw <= 0:
            continue
        entry_px = entry_raw * (Decimal(1) + slip)
        tp_px = entry_px * (Decimal(1) + take_profit_pct / Decimal(100))
        sl_px = entry_px * (Decimal(1) - stop_loss_pct / Decimal(100))

        exit_raw = candles[bar_i + horizon_bars].close
        for k in range(bar_i + 1, bar_i + horizon_bars + 1):
            ck = candles[k]
            if ck.low <= sl_px:
                exit_raw = sl_px
                break
            if ck.high >= tp_px:
                exit_raw = tp_px
                break
        exit_px = exit_raw * (Decimal(1) - slip)
        qty = trade_notional / entry_px
        gross = (exit_px - entry_px) * qty
        fee_q = (trade_notional * fee_rate) + (exit_px * qty * fee_rate)
        slip_q = (trade_notional * slip) + (exit_px * qty * slip)
        net = gross - fee_q
        baseline_pnl += net

        take_signal = (
            float(predictions[pos_idx]) >= threshold
            if task_type == "classification"
            else float(predictions[pos_idx]) > float((fee_rate * 2 + slip * 2) * Decimal(10000))
        )
        if not take_signal or bar_i < next_allowed_bar:
            continue

        next_allowed_bar = bar_i + max(1, horizon_bars // 2)
        equity += net
        total_fees += fee_q
        total_slippage += slip_q
        trade_pnls.append(net)
        trade_ret_pcts.append(float((net / trade_notional) * Decimal(100)))

        if equity > peak:
            peak = equity
        if peak > 0:
            dd = (peak - equity) / peak * Decimal(100)
            if dd > max_dd_pct:
                max_dd_pct = dd

    n_trades = len(trade_pnls)
    wins = [p for p in trade_pnls if p > 0]
    losses = [abs(p) for p in trade_pnls if p < 0]
    win_rate = (len(wins) / n_trades) if n_trades > 0 else 0.0
    gp = sum(wins, Decimal(0))
    gl = sum(losses, Decimal(0))
    pf = float(gp / gl) if gl > 0 else (2.0 if gp > 0 else 0.0)
    net_pnl = equity - initial_capital

    if len(trade_ret_pcts) >= 2:
        mr = sum(trade_ret_pcts) / len(trade_ret_pcts)
        sr = math.sqrt(sum((r - mr) ** 2 for r in trade_ret_pcts) / (len(trade_ret_pcts) - 1))
        sharpe = (mr / sr) * math.sqrt(len(trade_ret_pcts)) if sr > 1e-9 else 0.0
    else:
        mr = trade_ret_pcts[0] if trade_ret_pcts else 0.0
        sharpe = 0.0

    return {
        "hypothetical": True,
        "metric_domain": "trading_economics_oos",
        "applied_threshold": round(float(threshold), 4),
        "net_pnl_after_costs": plain(net_pnl),
        "gross_pnl": plain(net_pnl + total_fees),
        "win_rate": round(win_rate, 4),
        "profit_factor": round(pf, 4),
        "max_drawdown_pct": plain(max_dd_pct),
        "sharpe_ratio": round(sharpe, 4),
        "avg_trade_return_pct": round(mr, 4),
        "trade_count": n_trades,
        "fee_impact_quote": plain(total_fees),
        "slippage_impact_quote": plain(total_slippage),
        "baseline_unfiltered_net_pnl": plain(baseline_pnl),
        "net_pnl_lift_vs_unfiltered": plain(net_pnl - baseline_pnl),
    }


def optimize_validation_probability_threshold(
    *,
    candles: Sequence[Candle],
    val_bar_indices: Sequence[int],
    val_predictions: npt.NDArray[np.float64],
    horizon_bars: int,
    take_profit_pct: Decimal,
    stop_loss_pct: Decimal,
    fee_rate: Decimal,
    slippage_bps: Decimal,
    fallback_threshold: float = 0.55,
    trade_notional: Decimal = Decimal("1000"),
) -> tuple[float, dict[str, Any]]:
    """Select the cost-aware probability threshold strictly on the purged validation fold.

    Precomputes net-of-fee-and-slippage validation bar outcomes once in ``O(N_val)`` and sweeps
    candidate quantiles + uniform thresholds without ever touching the locked OOS test split.
    """
    probs = np.asarray(val_predictions, dtype=np.float64)
    if len(probs) < 12 or len(probs) != len(val_bar_indices):
        return round(fallback_threshold, 4), {
            "enabled": False,
            "reason": "insufficient_validation_samples",
            "test_fold_touched": False,
            "configured_threshold": round(fallback_threshold, 4),
            "optimal_threshold": round(fallback_threshold, 4),
        }

    slip = bps(slippage_bps)
    tp_mult = Decimal(1) + take_profit_pct / Decimal(100)
    sl_mult = Decimal(1) - stop_loss_pct / Decimal(100)
    n_candles = len(candles)

    # Precompute realized round-trip net PnL per validation candidate bar once: O(N_val * horizon)
    valid_events: list[tuple[int, float, float]] = []
    for pos_idx, bar_i in enumerate(val_bar_indices):
        if bar_i + horizon_bars >= n_candles or bar_i + 1 >= n_candles:
            continue
        entry_raw = candles[bar_i + 1].open
        if entry_raw <= 0:
            continue
        entry_px = entry_raw * (Decimal(1) + slip)
        tp_px = entry_px * tp_mult
        sl_px = entry_px * sl_mult

        exit_raw = candles[bar_i + horizon_bars].close
        for k in range(bar_i + 1, bar_i + horizon_bars + 1):
            ck = candles[k]
            if ck.low <= sl_px:
                exit_raw = sl_px
                break
            if ck.high >= tp_px:
                exit_raw = tp_px
                break
        exit_px = exit_raw * (Decimal(1) - slip)
        qty = trade_notional / entry_px
        gross = (exit_px - entry_px) * qty
        fee_q = (trade_notional * fee_rate) + (exit_px * qty * fee_rate)
        net_f = float(gross - fee_q)
        valid_events.append((bar_i, float(probs[pos_idx]), net_f))

    if len(valid_events) < 10:
        return round(fallback_threshold, 4), {
            "enabled": False,
            "reason": "insufficient_resolved_validation_bars",
            "test_fold_touched": False,
            "configured_threshold": round(fallback_threshold, 4),
            "optimal_threshold": round(fallback_threshold, 4),
        }

    ev_probs = np.asarray([e[1] for e in valid_events], dtype=np.float64)
    min_trades = min(8, max(3, len(valid_events) // 45))
    cooldown = max(1, horizon_bars // 2)

    quantile_cands = np.percentile(ev_probs, np.linspace(55.0, 97.5, 32)).tolist()
    grid_cands = [0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, fallback_threshold]
    candidates = sorted(
        {round(min(0.92, max(0.15, float(c))), 4) for c in (quantile_cands + grid_cands)}
    )

    best_choice: tuple[float, float, int, float, float] | None = None  # (net_pnl, pf, n, wr, thr)
    p85 = float(np.percentile(ev_probs, 85.0))
    conservative_choice: tuple[float, float, int, float, float] | None = None

    for thr in candidates:
        next_bar = -1
        pnls: list[float] = []
        for bar_i, pr, net_f in valid_events:
            if pr >= thr and bar_i >= next_bar:
                pnls.append(net_f)
                next_bar = bar_i + cooldown
        n_tr = len(pnls)
        if n_tr < min_trades:
            continue
        tot_pnl = sum(pnls)
        wins = [p for p in pnls if p > 0.0]
        losses = [-p for p in pnls if p < 0.0]
        wr = len(wins) / n_tr
        gp = sum(wins)
        gl = sum(losses)
        pf = (gp / gl) if gl > 1e-9 else (2.5 if gp > 0 else 0.0)
        cand_tuple = (tot_pnl, pf, n_tr, wr, thr)
        if best_choice is None or (tot_pnl, pf, thr) > (
            best_choice[0],
            best_choice[1],
            best_choice[4],
        ):
            best_choice = cand_tuple
        if thr >= p85 and (
            conservative_choice is None
            or (tot_pnl, pf, thr)
            > (conservative_choice[0], conservative_choice[1], conservative_choice[4])
        ):
            conservative_choice = cand_tuple

    chosen = best_choice
    if chosen is not None and chosen[0] < 0.0 and conservative_choice is not None:
        chosen = conservative_choice

    if chosen is None:
        opt_thr = round(min(0.90, max(0.18, float(np.percentile(ev_probs, 88.0)))), 4)
        return opt_thr, {
            "enabled": True,
            "method": "purged_validation_percentile_fallback",
            "test_fold_touched": False,
            "configured_threshold": round(fallback_threshold, 4),
            "optimal_threshold": opt_thr,
            "min_trades_guard": min_trades,
        }

    tot_pnl, pf, n_tr, wr, opt_thr = chosen
    return round(opt_thr, 4), {
        "enabled": True,
        "method": "purged_validation_net_pnl_sweep",
        "test_fold_touched": False,
        "configured_threshold": round(fallback_threshold, 4),
        "optimal_threshold": round(opt_thr, 4),
        "min_trades_guard": min_trades,
        "val_trade_count": n_tr,
        "val_net_pnl_after_costs": round(tot_pnl, 4),
        "val_win_rate": round(wr, 4),
        "val_profit_factor": round(pf, 4),
    }
