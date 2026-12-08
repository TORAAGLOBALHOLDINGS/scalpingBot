"""Asynchronous Studio ML Experiment & HPO Runner + Experiment Tracking Service.

Guarantees:
1. Executes CPU-bound training, walk-forward validation, and HPO outside the API event loop
   via background worker jobs (or ``asyncio.to_thread`` inside worker runners).
2. Tracks full lineage: dataset version + SHA-256, feature set version + SHA-256, model type,
   hyperparameters, purged chronological split boundaries, logs, resource usage, and artifacts.
3. Enforces strict OOS test isolation: model selection & HPO optimize ``val_metrics`` ONLY;
   ``test_metrics`` and ``trading_metrics`` are evaluated once on the locked test split.
"""

from __future__ import annotations

import asyncio
import math
import os
import resource
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import numpy.typing as npt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.core.config import Settings
from scalper.core.logging import get_logger
from scalper.db.models import (
    BackgroundJob,
    StudioDataset,
    StudioExperiment,
    StudioFeatureSet,
)
from scalper.domain.enums import RunStatus
from scalper.marketdata.models import Candle
from scalper.ml.labeling import LabelSpec, resolve_triple_barrier
from scalper.ml.splits import purged_chronological_split
from scalper.studio.algorithms import fit_studio_estimator, serialize_studio_artifact
from scalper.studio.datasets import load_dataset_candles
from scalper.studio.evaluation import (
    evaluate_classification_fold,
    evaluate_oos_trading_economics,
    evaluate_regression_fold,
    evaluate_walk_forward,
    optimize_validation_probability_threshold,
)
from scalper.studio.feature_engineering import build_studio_feature_matrix
from scalper.studio.hpo import run_chronological_hpo

log = get_logger("studio.experiments")

JOB_TYPE_STUDIO_EXPERIMENT = "studio_experiment"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _write_studio_artifact(artifacts_dir: str | Path, filename: str, raw_bytes: bytes) -> str:
    out_dir = (Path(artifacts_dir) / "studio").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    final_path = out_dir / filename
    tmp_path = out_dir / f".{filename}.tmp.{os.getpid()}"
    tmp_path.write_bytes(raw_bytes)
    os.replace(tmp_path, final_path)
    return str(final_path)


def _build_targets_for_matrix(
    candles: Sequence[Candle],
    feature_bar_indices: Sequence[int],
    X_raw: npt.NDArray[np.float64],
    *,
    task_type: str,
    target_spec: dict[str, Any],
    candle_interval: str,
) -> tuple[
    npt.NDArray[np.float64], npt.NDArray[Any], list[int], list[int], list[datetime], LabelSpec
]:
    horizon = max(2, min(240, int(target_spec.get("horizon_bars", 15))))
    tp_pct = Decimal(str(target_spec.get("take_profit_pct", "0.35")))
    sl_pct = Decimal(str(target_spec.get("stop_loss_pct", "0.22")))
    spread_bps = Decimal(str(target_spec.get("assumed_spread_bps", "1")))
    slip_bps = Decimal(str(target_spec.get("slippage_bps", "2")))
    maker_fee = Decimal(str(target_spec.get("maker_fee_rate", "0.0000")))
    taker_fee = Decimal(str(target_spec.get("taker_fee_rate", "0.0005")))
    interval_norm = candle_interval if candle_interval in {"1m", "5m"} else "1m"

    lspec = LabelSpec(
        take_profit_pct=tp_pct,
        stop_loss_pct=sl_pct,
        horizon_bars=horizon,
        candle_interval=interval_norm,
        assumed_spread_bps=spread_bps,
        slippage_bps=slip_bps,
        maker_fee_rate=maker_fee,
        taker_fee_rate=taker_fee,
        entry_liquidity=str(target_spec.get("entry_liquidity", "maker")),
    )

    kept_rows: list[int] = []
    y_vals: list[float | int] = []
    bar_idxs: list[int] = []
    ev_ends: list[int] = []
    ts_list: list[datetime] = []

    label_mode = str(target_spec.get("label_mode", "triple_barrier"))

    for row_pos, b_idx in enumerate(feature_bar_indices):
        if b_idx + horizon >= len(candles) or b_idx + 1 >= len(candles):
            continue
        if task_type == "regression":
            c_now = float(candles[b_idx + 1].open)
            c_fut = float(candles[b_idx + horizon].close)
            if c_now <= 0 or c_fut <= 0:
                continue
            ret_bps = math.log(c_fut / c_now) * 10_000.0
            kept_rows.append(row_pos)
            y_vals.append(ret_bps)
            bar_idxs.append(b_idx)
            ev_ends.append(b_idx + horizon)
            ts_list.append(candles[b_idx].close_time)
        else:
            if label_mode == "directional":
                c_now = float(candles[b_idx + 1].open)
                c_fut = float(candles[b_idx + horizon].close)
                min_move = float(target_spec.get("min_return_pct", 0.10)) / 100.0
                lbl = 1 if (c_now > 0 and (c_fut / c_now - 1.0) >= min_move) else 0
                ev_end = b_idx + horizon
            else:
                res = resolve_triple_barrier(candles, b_idx, lspec)
                if res is None:
                    continue
                lbl, ev_end = res
            kept_rows.append(row_pos)
            y_vals.append(int(lbl))
            bar_idxs.append(b_idx)
            ev_ends.append(ev_end)
            ts_list.append(candles[b_idx].close_time)

    X_aligned = X_raw[kept_rows] if kept_rows else np.empty((0, X_raw.shape[1]), dtype=np.float64)
    y_arr = np.asarray(y_vals, dtype=np.float64 if task_type == "regression" else np.int64)
    return X_aligned, y_arr, bar_idxs, ev_ends, ts_list, lspec


async def _optional_mlflow_sync(
    tracking_uri: str | None,
    exp: StudioExperiment,
) -> None:
    """Best-effort non-blocking MLflow REST run sync when SCALPER_MLFLOW_TRACKING_URI is set."""
    if not tracking_uri:
        return
    base = tracking_uri.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{base}/api/2.0/mlflow/runs/create",
                json={
                    "experiment_id": "0",
                    "run_name": exp.run_name,
                    "start_time": int((exp.started_at or datetime.now(UTC)).timestamp() * 1000),
                    "tags": [
                        {"key": "scalper.experiment_id", "value": str(exp.id)},
                        {"key": "scalper.model_type", "value": exp.model_type},
                        {"key": "scalper.code_version", "value": exp.code_version},
                    ],
                },
            )
    except Exception:
        log.debug("mlflow_optional_sync_skipped", uri=base)


async def process_studio_experiment_on_session(
    db: AsyncSession,
    experiment_id: uuid.UUID,
    settings: Settings,
) -> StudioExperiment | None:
    """Process a queued StudioExperiment on an active AsyncSession (CPU work runs in to_thread)."""
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _borrowed_session() -> AsyncIterator[AsyncSession]:
        yield db

    await execute_studio_experiment(_borrowed_session, experiment_id, settings)  # type: ignore[arg-type]
    return await db.get(StudioExperiment, experiment_id)


async def execute_studio_experiment(
    session_factory: async_sessionmaker[AsyncSession],
    experiment_id: uuid.UUID,
    settings: Settings,
) -> None:
    """Execute a Studio training / HPO / walk-forward experiment asynchronously."""
    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()

    async with session_factory() as db:
        exp = await db.get(StudioExperiment, experiment_id)
        if exp is None:
            return
        if exp.cancel_requested or exp.status == RunStatus.CANCELED:
            exp.status = RunStatus.CANCELED
            exp.finished_at = datetime.now(UTC)
            await db.commit()
            return

        ds = await db.get(StudioDataset, exp.dataset_id)
        fs = await db.get(StudioFeatureSet, exp.feature_set_id)
        job = await db.get(BackgroundJob, exp.job_id) if exp.job_id else None
        if ds is None or fs is None:
            exp.status = RunStatus.FAILED
            exp.error = "Dataset or Feature Set referenced by experiment no longer exists."
            exp.finished_at = datetime.now(UTC)
            if job is not None:
                job.status = RunStatus.FAILED
                job.error = exp.error
                job.finished_at = exp.finished_at
            await db.commit()
            return

        if not fs.leakage_check_passed:
            exp.status = RunStatus.FAILED
            exp.error = "Feature set failed anti-leakage validation; training blocked."
            exp.finished_at = datetime.now(UTC)
            if job is not None:
                job.status = RunStatus.FAILED
                job.error = exp.error
                job.finished_at = exp.finished_at
            await db.commit()
            return

        now = datetime.now(UTC)
        exp.status = RunStatus.RUNNING
        exp.started_at = now
        exp.progress = 10
        exp.logs = [
            (
                f"[{_now_iso()}] Starting {exp.run_type} run '{exp.run_name}' "
                f"({exp.model_type} / {exp.task_type})"
            ),
            (
                f"[{_now_iso()}] Loading dataset {ds.name} v{ds.version} "
                f"(sha256={ds.content_sha256[:12]})"
            ),
        ]
        if job is not None:
            job.status = RunStatus.RUNNING
            job.started_at = now
        await db.commit()

        candles = await load_dataset_candles(db, ds)

    try:
        X_raw, f_names, f_bars, f_hash = await build_studio_feature_matrix(
            candles,
            symbol=ds.symbol,
            builtin_features=[str(x) for x in fs.builtin_features],
            custom_transforms=list(fs.custom_transforms),
            timeout_s=settings.studio_sandbox_timeout_s,
        )

        X_all, y_all, bar_idxs, ev_ends, ts_list, lspec = _build_targets_for_matrix(
            candles,
            f_bars,
            X_raw,
            task_type=exp.task_type,
            target_spec=exp.target_spec,
            candle_interval=ds.candle_interval,
        )

        tcfg = dict(exp.training_config or {})
        train_frac = float(tcfg.get("train_frac", 0.60))
        val_frac = float(tcfg.get("val_frac", 0.20))
        embargo = int(tcfg.get("embargo_bars", lspec.horizon_bars))
        threshold = float(tcfg.get("probability_threshold", 0.55))
        calibration = str(tcfg.get("calibration", "auto"))
        seed = int(tcfg.get("random_seed", 42))

        split = purged_chronological_split(
            bar_idxs,
            ev_ends,
            ts_list,
            train_frac=train_frac,
            val_frac=val_frac,
            embargo_bars=embargo,
        )

        X_tr, y_tr = X_all[split.train_idx], y_all[split.train_idx]
        X_va, y_va = X_all[split.val_idx], y_all[split.val_idx]
        X_te, y_te = X_all[split.test_idx], y_all[split.test_idx]

        async with session_factory() as db:
            exp_chk = await db.get(StudioExperiment, experiment_id)
            if exp_chk is None or exp_chk.cancel_requested:
                if exp_chk is not None:
                    exp_chk.status = RunStatus.CANCELED
                    exp_chk.finished_at = datetime.now(UTC)
                    exp_chk.logs = [
                        *list(exp_chk.logs),
                        f"[{_now_iso()}] Run canceled by user prior to model fitting.",
                    ]
                    await db.commit()
                return
            exp_chk.progress = 35
            exp_chk.split_spec = {
                "method": "purged_chronological_embargo",
                "train_samples": len(X_tr),
                "val_samples": len(X_va),
                "test_samples": len(X_te),
                "embargo_bars": split.embargo_bars,
                "purged_train_samples": split.purged_train_samples,
                "purged_val_samples": split.purged_val_samples,
                "train_start": split.train_start.isoformat(),
                "train_end": split.train_end.isoformat(),
                "val_start": split.val_start.isoformat(),
                "val_end": split.val_end.isoformat(),
                "test_start": split.test_start.isoformat(),
                "test_end": split.test_end.isoformat(),
                "model_selection_split": "validation_only_test_locked",
            }
            exp_chk.logs = [
                *list(exp_chk.logs),
                (
                    f"[{_now_iso()}] Extracted {len(f_names)} causal features "
                    f"(hash={f_hash[:12]}) across {len(X_all)} labeled bars."
                ),
                (
                    f"[{_now_iso()}] Purged split: train={len(X_tr)}, val={len(X_va)}, "
                    f"locked_test={len(X_te)} (embargo={split.embargo_bars} bars)."
                ),
            ]
            await db.commit()

        hpo_trials: list[dict[str, Any]] = []
        if exp.run_type == "hpo":
            hspec = dict(exp.hpo_spec or {})
            n_trials = min(
                settings.studio_max_hpo_trials,
                max(2, int(hspec.get("n_trials", 6))),
            )
            objective = str(hspec.get("objective", "val_roc_auc"))
            space = hspec.get("search_space")
            artifact, importances, eff_hp, hpo_trials = await asyncio.to_thread(
                run_chronological_hpo,
                model_type=exp.model_type,
                task_type=exp.task_type,
                X_train=X_tr,
                y_train=y_tr,
                X_val=X_va,
                y_val=y_va,
                feature_names=f_names,
                feature_hash=f_hash,
                search_space=space if isinstance(space, dict) and space else None,
                n_trials=n_trials,
                objective=objective,
                calibration=calibration,
                random_seed=seed,
            )
        else:
            artifact, importances, eff_hp = await asyncio.to_thread(
                fit_studio_estimator,
                model_type=exp.model_type,
                task_type=exp.task_type,
                X_train=X_tr,
                y_train=y_tr,
                X_val=X_va,
                y_val=y_va,
                feature_names=f_names,
                feature_hash=f_hash,
                hyperparams=dict(exp.hyperparams or {}),
                calibration=calibration,
                random_seed=seed,
            )

        # Evaluate train, validation (selection fold), and locked OOS test fold
        preds_tr = artifact.predict(X_tr)
        preds_va = artifact.predict(X_va)
        preds_te = artifact.predict(X_te)

        active_threshold = threshold
        thr_opt_report: dict[str, Any] | None = None
        if exp.task_type == "classification" and bool(tcfg.get("optimize_threshold", True)):
            val_bar_indices = [bar_idxs[int(i)] for i in split.val_idx]
            active_threshold, thr_opt_report = optimize_validation_probability_threshold(
                candles=candles,
                val_bar_indices=val_bar_indices,
                val_predictions=preds_va,
                horizon_bars=lspec.horizon_bars,
                take_profit_pct=lspec.take_profit_pct,
                stop_loss_pct=lspec.stop_loss_pct,
                fee_rate=lspec.taker_fee_rate,
                slippage_bps=lspec.slippage_bps,
                fallback_threshold=threshold,
            )
            eff_hp["recommended_threshold"] = active_threshold
            eff_hp["threshold_optimization"] = thr_opt_report

        vol_col_idx = (
            f_names.index("atr_pct")
            if "atr_pct" in f_names
            else (f_names.index("realized_vol_30") if "realized_vol_30" in f_names else None)
        )
        te_vol = X_te[:, vol_col_idx] if vol_col_idx is not None else None

        if exp.task_type == "classification":
            tr_m = evaluate_classification_fold(
                y_tr.astype(np.int64), preds_tr, threshold=active_threshold
            )
            va_m = evaluate_classification_fold(
                y_va.astype(np.int64), preds_va, threshold=active_threshold
            )
            te_m = evaluate_classification_fold(
                y_te.astype(np.int64), preds_te, threshold=active_threshold, vol_column=te_vol
            )
        else:
            tr_m = evaluate_regression_fold(y_tr.astype(np.float64), preds_tr)
            va_m = evaluate_regression_fold(y_va.astype(np.float64), preds_va)
            te_m = evaluate_regression_fold(y_te.astype(np.float64), preds_te)

        # Walk-forward evaluation on development window (train + val ONLY, keeping test locked!)
        dev_indices = np.concatenate([split.train_idx, split.val_idx])
        dev_indices.sort()
        wf_report = await asyncio.to_thread(
            evaluate_walk_forward,
            model_type=exp.model_type,
            task_type=exp.task_type,
            X_dev=X_all[dev_indices],
            y_dev=y_all[dev_indices],
            feature_names=f_names,
            feature_hash=f_hash,
            hyperparams=eff_hp,
            embargo_samples=max(3, split.embargo_bars // 2),
            n_splits=int(tcfg.get("walk_forward_splits", 3)),
            threshold=active_threshold,
        )

        test_bar_indices = [bar_idxs[int(i)] for i in split.test_idx]
        trading_m = evaluate_oos_trading_economics(
            candles=candles,
            test_bar_indices=test_bar_indices,
            predictions=preds_te,
            task_type=exp.task_type,
            threshold=active_threshold,
            horizon_bars=lspec.horizon_bars,
            take_profit_pct=lspec.take_profit_pct,
            stop_loss_pct=lspec.stop_loss_pct,
            fee_rate=lspec.taker_fee_rate,
            slippage_bps=lspec.slippage_bps,
        )

        # Persist baseline feature quantiles in hyperparams metadata for drift monitoring!
        feature_baselines: dict[str, list[float]] = {}
        for j, fname in enumerate(f_names):
            edges = np.percentile(X_tr[:, j], [0, 20, 40, 60, 80, 100]).tolist()
            feature_baselines[fname] = [round(float(e), 6) for e in edges]
        pred_edges = np.percentile(preds_va, [0, 20, 40, 60, 80, 100]).tolist()
        eff_hp["monitoring_baseline"] = {
            "feature_quintiles": feature_baselines,
            "prediction_quintiles": [round(float(e), 6) for e in pred_edges],
            "val_confidence_mean": round(float(np.mean(preds_va)), 6),
        }

        raw_bytes, sha256 = serialize_studio_artifact(
            name=exp.run_name,
            version=1,
            model_type=exp.model_type,
            task_type=exp.task_type,
            feature_names=f_names,
            feature_hash=f_hash,
            calibrator=artifact.calibrator,
            payload=artifact.payload,
        )
        fname = f"exp_{experiment_id.hex[:12]}_{sha256[:12]}.json"
        art_uri = await asyncio.to_thread(
            _write_studio_artifact, settings.ml_artifacts_dir, fname, raw_bytes
        )

        wall_ms = round((time.perf_counter() - t_wall0) * 1000.0, 2)
        cpu_s = round(time.process_time() - t_cpu0, 4)
        ru = resource.getrusage(resource.RUSAGE_SELF)
        # macOS reports ru_maxrss in bytes; Linux in KiB
        rss_mb = round(
            ru.ru_maxrss / (1024.0 * 1024.0 if ru.ru_maxrss > 10_000_000 else 1024.0),
            2,
        )

        async with session_factory() as db:
            exp_done = await db.get(StudioExperiment, experiment_id)
            if exp_done is None:
                return
            done_ts = datetime.now(UTC)
            exp_done.status = (
                RunStatus.CANCELED if exp_done.cancel_requested else RunStatus.COMPLETED
            )
            exp_done.progress = 100
            exp_done.hyperparams = eff_hp
            exp_done.hpo_trials = hpo_trials
            exp_done.train_metrics = tr_m
            exp_done.val_metrics = va_m
            exp_done.test_metrics = te_m
            exp_done.trading_metrics = trading_m
            exp_done.walk_forward_report = wf_report
            exp_done.feature_importances = {
                k: round(float(v), 6)
                for k, v in sorted(importances.items(), key=lambda kv: kv[1], reverse=True)
            }
            exp_done.artifact_uri = art_uri
            exp_done.artifact_sha256 = sha256
            exp_done.resource_usage = {
                "duration_ms": wall_ms,
                "cpu_time_s": cpu_s,
                "peak_rss_mb": rss_mb,
                "artifact_bytes": len(raw_bytes),
            }
            exp_done.finished_at = done_ts
            exp_done.logs = [
                *list(exp_done.logs),
                (
                    f"[{_now_iso()}] Validation complete "
                    "(selection metric evaluated on purged val fold)."
                ),
                (
                    f"[{_now_iso()}] Out-of-sample trading economics: "
                    f"net_pnl={trading_m['net_pnl_after_costs']}, "
                    f"trades={trading_m['trade_count']}."
                ),
                (
                    f"[{_now_iso()}] Saved pure-JSON artifact sha256={sha256[:16]} "
                    f"({len(raw_bytes)} bytes) in {wall_ms} ms."
                ),
            ]
            if exp_done.job_id:
                job_row = await db.get(BackgroundJob, exp_done.job_id)
                if job_row is not None:
                    job_row.status = exp_done.status
                    job_row.finished_at = done_ts
                    job_row.result = {
                        "experiment_id": str(exp_done.id),
                        "artifact_sha256": sha256,
                        "duration_ms": wall_ms,
                    }
            await db.commit()
            await _optional_mlflow_sync(settings.mlflow_tracking_uri, exp_done)

    except Exception as exc:
        log.warning("studio_experiment_failed", experiment_id=str(experiment_id), error=str(exc))
        async with session_factory() as db:
            exp_err = await db.get(StudioExperiment, experiment_id)
            if exp_err is not None:
                done_ts = datetime.now(UTC)
                exp_err.status = RunStatus.FAILED
                exp_err.error = str(exc)
                exp_err.finished_at = done_ts
                exp_err.logs = [*list(exp_err.logs), f"[{_now_iso()}] ERROR: {exc}"]
                if exp_err.job_id:
                    job_row = await db.get(BackgroundJob, exp_err.job_id)
                    if job_row is not None:
                        job_row.status = RunStatus.FAILED
                        job_row.error = str(exc)
                        job_row.finished_at = done_ts
                await db.commit()


async def compare_experiments(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    experiment_ids: Sequence[uuid.UUID],
) -> dict[str, Any]:
    """Compare tenant-owned experiments side-by-side (ranked strictly by validation fold)."""
    rows = list(
        (
            await db.execute(
                select(StudioExperiment).where(
                    StudioExperiment.user_id == user_id,
                    StudioExperiment.id.in_(list(experiment_ids)),
                )
            )
        ).scalars()
    )

    items: list[dict[str, Any]] = []
    for r in rows:
        val_primary = (
            r.val_metrics.get("roc_auc")
            if r.task_type == "classification"
            else r.val_metrics.get("rmse")
        )
        items.append(
            {
                "experiment_id": str(r.id),
                "run_name": r.run_name,
                "run_type": r.run_type,
                "model_type": r.model_type,
                "task_type": r.task_type,
                "status": r.status.value,
                "dataset_id": str(r.dataset_id),
                "feature_set_id": str(r.feature_set_id),
                "hyperparams": r.hyperparams,
                "selection_metric_name": "val_roc_auc"
                if r.task_type == "classification"
                else "val_rmse",
                "selection_metric_value": val_primary,
                "val_metrics": r.val_metrics,
                "test_metrics_oos": r.test_metrics,
                "trading_metrics_oos": r.trading_metrics,
                "walk_forward": r.walk_forward_report,
                "artifact_sha256": r.artifact_sha256,
            }
        )

    def _rank_key(item: dict[str, Any]) -> float:
        v = item.get("selection_metric_value")
        if v is None:
            return -1e9
        return -float(v) if item["task_type"] == "regression" else float(v)

    items.sort(key=_rank_key, reverse=True)
    recommended_id = items[0]["experiment_id"] if items else None
    return {
        "selection_policy": (
            "Ranked strictly by purged chronological validation fold "
            "(held-out OOS test set excluded from ranking)."
        ),
        "recommended_candidate_experiment_id": recommended_id,
        "runs": items,
    }
