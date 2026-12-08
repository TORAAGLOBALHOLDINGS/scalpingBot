"""Chronological Hyperparameter Optimization (Optuna TPE when installed + built-in
adaptive TPE/Random search engine).

Anti-leakage guarantee:
Every trial fits strictly on ``train_idx`` and evaluates the optimization objective strictly
on the purged chronological ``val_idx``. The held-out ``test_idx`` is NEVER passed to HPO!
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import numpy.typing as npt
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    mean_squared_error,
    roc_auc_score,
)

from scalper.studio.algorithms import HAS_OPTUNA, StudioLoadedArtifact, fit_studio_estimator

DEFAULT_SEARCH_SPACES: dict[str, dict[str, dict[str, Any]]] = {
    "logreg": {
        "C": {"type": "float", "low": 0.02, "high": 10.0, "log": True},
    },
    "random_forest": {
        "n_estimators": {"type": "int", "low": 30, "high": 140},
        "max_depth": {"type": "int", "low": 3, "high": 9},
        "min_samples_leaf": {"type": "int", "low": 4, "high": 24},
    },
    "xgboost": {
        "n_estimators": {"type": "int", "low": 50, "high": 220},
        "max_depth": {"type": "int", "low": 2, "high": 6},
        "learning_rate": {"type": "float", "low": 0.01, "high": 0.15, "log": True},
        "subsample": {"type": "float", "low": 0.6, "high": 1.0},
        "reg_lambda": {"type": "float", "low": 0.5, "high": 8.0, "log": True},
    },
    "lightgbm": {
        "n_estimators": {"type": "int", "low": 50, "high": 220},
        "max_leaves": {"type": "int", "low": 7, "high": 31},
        "learning_rate": {"type": "float", "low": 0.01, "high": 0.15, "log": True},
        "subsample": {"type": "float", "low": 0.6, "high": 1.0},
        "reg_lambda": {"type": "float", "low": 0.5, "high": 8.0, "log": True},
    },
    "pytorch_mlp": {
        "alpha": {"type": "float", "low": 0.0005, "high": 0.2, "log": True},
        "learning_rate_init": {"type": "float", "low": 0.0008, "high": 0.01, "log": True},
        "activation": {"type": "categorical", "choices": ["relu", "tanh"]},
    },
}


def _sample_param(
    rng: random.Random,
    spec: dict[str, Any],
    best_val: Any | None = None,
    exploit: bool = False,
) -> Any:
    ptype = str(spec.get("type", "float"))
    if ptype == "categorical":
        choices = list(spec.get("choices") or ["relu"])
        if exploit and best_val in choices and rng.random() < 0.7:
            return best_val
        return rng.choice(choices)

    lo = float(spec.get("low", 0.1))
    hi = float(spec.get("high", 1.0))
    is_log = bool(spec.get("log", False)) and lo > 0 and hi > 0

    if exploit and best_val is not None:
        center = math.log(float(best_val)) if is_log else float(best_val)
        span = (math.log(hi) - math.log(lo)) if is_log else (hi - lo)
        cand = rng.gauss(center, span * 0.18)
        raw = math.exp(cand) if is_log else cand
        raw = max(lo, min(hi, raw))
    else:
        if is_log:
            raw = math.exp(rng.uniform(math.log(lo), math.log(hi)))
        else:
            raw = rng.uniform(lo, hi)

    if ptype == "int":
        return round(raw)
    return round(raw, 6)


def _score_validation_objective(
    *,
    task_type: str,
    objective: str,
    y_val: npt.NDArray[Any],
    preds_val: npt.NDArray[np.float64],
) -> tuple[float, bool]:
    """Return ``(objective_value, maximize)`` computed strictly on chronological ``y_val``."""
    if task_type == "regression":
        rmse = float(math.sqrt(mean_squared_error(y_val.astype(np.float64), preds_val)))
        return round(rmse, 6), False

    labels = y_val.astype(np.int64)
    has_both = 0 < int(np.sum(labels == 1)) < len(labels)
    if objective == "val_brier":
        return round(float(brier_score_loss(labels, preds_val)), 6), False
    if objective == "val_pr_auc" and int(np.sum(labels == 1)) > 0:
        return round(float(average_precision_score(labels, preds_val)), 6), True
    # Default: val_roc_auc
    if has_both:
        return round(float(roc_auc_score(labels, preds_val)), 6), True
    return round(1.0 - float(brier_score_loss(labels, preds_val)), 6), True


def run_chronological_hpo(
    *,
    model_type: str,
    task_type: str,
    X_train: npt.NDArray[np.float64],
    y_train: npt.NDArray[Any],
    X_val: npt.NDArray[np.float64],
    y_val: npt.NDArray[Any],
    feature_names: Sequence[str],
    feature_hash: str,
    search_space: dict[str, dict[str, Any]] | None = None,
    n_trials: int = 8,
    objective: str = "val_roc_auc",
    calibration: str = "auto",
    random_seed: int = 42,
    on_trial_callback: Callable[[int, int, dict[str, Any]], bool] | None = None,
) -> tuple[StudioLoadedArtifact, dict[str, float], dict[str, Any], list[dict[str, Any]]]:
    """Execute chronological HPO over ``(X_train, X_val)`` and return the best validated model.

    ``on_trial_callback(trial_num, total_trials, trial_record)`` returns ``False`` if cancellation
    was requested by the user.
    """
    space = dict(search_space or DEFAULT_SEARCH_SPACES.get(model_type, {}))
    capped_trials = max(2, min(50, int(n_trials)))
    trials_out: list[dict[str, Any]] = []

    best_artifact: StudioLoadedArtifact | None = None
    best_importances: dict[str, float] = {}
    best_hp: dict[str, Any] = {}
    best_score: float | None = None
    maximize_flag = True

    if HAS_OPTUNA:
        import optuna

        optuna.logging.set_verbosity(optuna.logging.WARNING)
        direction = (
            "minimize" if (task_type == "regression" or objective == "val_brier") else "maximize"
        )
        study = optuna.create_study(
            direction=direction,
            sampler=optuna.samplers.TPESampler(seed=random_seed),
        )
        for t_idx in range(capped_trials):
            trial = study.ask()
            cand_params: dict[str, Any] = {}
            for pname, pspec in space.items():
                ptype = str(pspec.get("type", "float"))
                if ptype == "categorical":
                    cand_params[pname] = trial.suggest_categorical(
                        pname, list(pspec.get("choices") or ["relu"])
                    )
                elif ptype == "int":
                    cand_params[pname] = trial.suggest_int(
                        pname, int(pspec["low"]), int(pspec["high"])
                    )
                else:
                    cand_params[pname] = trial.suggest_float(
                        pname,
                        float(pspec["low"]),
                        float(pspec["high"]),
                        log=bool(pspec.get("log", False)),
                    )
            t0 = time.perf_counter()
            art, imp, eff_hp = fit_studio_estimator(
                model_type=model_type,
                task_type=task_type,
                X_train=X_train,
                y_train=y_train,
                X_val=X_val,
                y_val=y_val,
                feature_names=feature_names,
                feature_hash=feature_hash,
                hyperparams=cand_params,
                calibration=calibration,
                random_seed=random_seed + t_idx,
            )
            preds_v = art.predict(X_val)
            score, maximize_flag = _score_validation_objective(
                task_type=task_type, objective=objective, y_val=y_val, preds_val=preds_v
            )
            study.tell(trial, score)
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            rec = {
                "trial_number": t_idx + 1,
                "params": cand_params,
                "objective_name": objective if task_type == "classification" else "val_rmse",
                "objective_value": score,
                "direction": "maximize" if maximize_flag else "minimize",
                "duration_ms": dur_ms,
                "sampler": "optuna_tpe",
                "status": "completed",
            }
            trials_out.append(rec)
            is_better = (
                best_score is None
                or (maximize_flag and score > best_score)
                or (not maximize_flag and score < best_score)
            )
            if is_better:
                best_score = score
                best_artifact = art
                best_importances = imp
                best_hp = eff_hp
            if on_trial_callback is not None and not on_trial_callback(
                t_idx + 1, capped_trials, rec
            ):
                break
    else:
        rng = random.Random(random_seed)  # noqa: S311 - deterministic ML seed, not crypto
        warmup_explore = max(2, capped_trials // 2)
        best_raw_params: dict[str, Any] = {}

        for t_idx in range(capped_trials):
            exploit = t_idx >= warmup_explore and bool(best_raw_params)
            cand_params = {
                pname: _sample_param(rng, pspec, best_raw_params.get(pname), exploit=exploit)
                for pname, pspec in space.items()
            }
            t0 = time.perf_counter()
            art, imp, eff_hp = fit_studio_estimator(
                model_type=model_type,
                task_type=task_type,
                X_train=X_train,
                y_train=y_train,
                X_val=X_val,
                y_val=y_val,
                feature_names=feature_names,
                feature_hash=feature_hash,
                hyperparams=cand_params,
                calibration=calibration,
                random_seed=random_seed + t_idx,
            )
            preds_v = art.predict(X_val)
            score, maximize_flag = _score_validation_objective(
                task_type=task_type, objective=objective, y_val=y_val, preds_val=preds_v
            )
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            rec = {
                "trial_number": t_idx + 1,
                "params": cand_params,
                "objective_name": objective if task_type == "classification" else "val_rmse",
                "objective_value": score,
                "direction": "maximize" if maximize_flag else "minimize",
                "duration_ms": dur_ms,
                "sampler": "adaptive_tpe_chronological",
                "status": "completed",
            }
            trials_out.append(rec)
            is_better = (
                best_score is None
                or (maximize_flag and score > best_score)
                or (not maximize_flag and score < best_score)
            )
            if is_better:
                best_score = score
                best_raw_params = dict(cand_params)
                best_artifact = art
                best_importances = imp
                best_hp = eff_hp
            if on_trial_callback is not None and not on_trial_callback(
                t_idx + 1, capped_trials, rec
            ):
                break

    if best_artifact is None:
        raise RuntimeError("HPO completed zero valid trials.")
    best_hp["best_trial_objective"] = best_score
    best_hp["total_trials_run"] = len(trials_out)
    return best_artifact, best_importances, best_hp, trials_out
