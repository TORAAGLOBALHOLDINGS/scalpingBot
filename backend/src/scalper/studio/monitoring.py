"""Model Monitoring — Prediction Latency, Frequency, Confidence, PSI Feature & Prediction
Drift, Realized Model vs Trading Performance, Configurable Alerts & Safe Auto-Suspension.

Crucial safety invariant:
Model drift, inference errors, or monitoring suspension NEVER weaken or disable independent
``RiskEngine`` pre-trade checks or ``KillSwitch`` protections.
"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.core.metrics import (
    STUDIO_DEPLOYMENT_FEATURE_PSI,
    STUDIO_DEPLOYMENT_PREDICTION_PSI,
    STUDIO_MONITORING_BREACHES,
    STUDIO_MONITORING_EVALUATIONS,
)
from scalper.core.money import plain
from scalper.core.notifications import NotificationDispatcher, NotificationEvent
from scalper.db.models import (
    AIPrediction,
    Bot,
    RiskEvent,
    StudioDataset,
    StudioDeployment,
    StudioFeatureSet,
    StudioMonitoringAlertConfig,
    StudioRegisteredModel,
    Trade,
)
from scalper.domain.enums import BotStatus, DeploymentStatus, RiskResult
from scalper.marketdata import store
from scalper.risk import kill_switch as ks
from scalper.studio.algorithms import deserialize_studio_artifact
from scalper.studio.feature_engineering import build_studio_feature_matrix

log = get_logger("studio.monitoring")


@dataclass(frozen=True, slots=True)
class StudioMonitoringSweepSummary:
    evaluated: int
    skipped_recent: int
    breached_deployments: int
    auto_suspended: int
    alerts_dispatched: int
    errors: int


def compute_psi_from_quintiles(
    values: npt.NDArray[np.float64],
    quintile_edges: Sequence[float],
) -> float:
    """Compute Population Stability Index (PSI) against 5 baseline quintiles (20% each)."""
    if len(values) < 5 or len(quintile_edges) < 6:
        return 0.0
    edges = [float(x) for x in quintile_edges]
    # Guard degenerate constant-value baselines
    if edges[-1] - edges[0] <= 1e-12:
        return 0.0

    n = float(len(values))
    expected_p = 1.0 / 5.0
    psi = 0.0
    for b in range(5):
        lo = -1e18 if b == 0 else edges[b]
        hi = 1e18 if b == 4 else edges[b + 1]
        if b == 4:
            cnt = float(np.sum((values >= lo) & (values <= hi)))
        else:
            cnt = float(np.sum((values >= lo) & (values < hi)))
        actual_p = max(1e-4, cnt / n)
        psi += (actual_p - expected_p) * math.log(actual_p / expected_p)
    return round(max(0.0, psi), 6)


async def evaluate_deployment_monitoring(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    deployment_id: uuid.UUID,
    now: datetime | None = None,
) -> dict[str, Any]:
    dep = (
        await db.execute(
            select(StudioDeployment).where(
                StudioDeployment.id == deployment_id,
                StudioDeployment.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if dep is None:
        raise AppError(404, "deployment_not_found", "Deployment not found.")

    model = await db.get(StudioRegisteredModel, dep.registered_model_id)
    if model is None:
        raise AppError(404, "model_not_found", "Deployed model version not found.")

    alert_cfg = (
        await db.execute(
            select(StudioMonitoringAlertConfig).where(
                StudioMonitoringAlertConfig.deployment_id == dep.id
            )
        )
    ).scalar_one_or_none()
    if alert_cfg is None:
        alert_cfg = StudioMonitoringAlertConfig(
            user_id=user_id,
            deployment_id=dep.id,
        )
        db.add(alert_cfg)
        await db.flush()

    now_ts = now or datetime.now(UTC)
    window_start = now_ts - timedelta(hours=24)

    # 1. Load live artifact & measure inference latency + recent feature/prediction drift
    inference_errors = 0
    latency_ms = 0.0
    feature_drift: list[dict[str, Any]] = []
    max_feat_psi = 0.0
    pred_psi = 0.0
    live_conf_mean: float | None = None
    live_preds_arr = np.empty((0,), dtype=np.float64)

    hp = ((model.training_params or {}).get("hyperparams")) or {}
    baseline = hp.get("monitoring_baseline") or {}
    feat_quintiles: dict[str, list[float]] = baseline.get("feature_quintiles") or {}
    pred_quintiles: list[float] = baseline.get("prediction_quintiles") or []
    f_names = [str(x) for x in ((model.feature_config or {}).get("feature_names") or [])]
    fs = await db.get(StudioFeatureSet, model.feature_set_id) if model.feature_set_id else None
    builtin_f = [str(x) for x in fs.builtin_features] if fs is not None else f_names
    custom_t = list(fs.custom_transforms) if fs is not None else []

    ds = await db.get(StudioDataset, model.dataset_id) if model.dataset_id else None
    if ds is not None and ds.candle_interval in {"1m", "5m"}:
        mon_interval = ds.candle_interval
    else:
        mon_interval = dep.inference_frequency if dep.inference_frequency in {"1m", "5m"} else "1m"
    # Sample a full 24h diurnal window (+ 40-bar warmup) so cyclical features (hour_sin/cos)
    # do not trigger false-positive short-window PSI spikes.
    mon_limit = 328 if mon_interval == "5m" else 1480
    recent_candles = await store.latest_candles(
        db,
        dep.exchange,
        dep.symbol,
        mon_interval,
        limit=mon_limit,
    )

    try:
        raw_bytes = await asyncio.to_thread(Path(model.artifact_uri).read_bytes)
        t0 = time.perf_counter()
        loaded = deserialize_studio_artifact(raw_bytes, expected_sha256=model.artifact_sha256)
        if len(recent_candles) >= 40 and f_names:
            X_live, _, _, _ = await build_studio_feature_matrix(
                recent_candles,
                symbol=dep.symbol,
                builtin_features=builtin_f,
                custom_transforms=custom_t,
            )
            if len(X_live) > 0:
                t_inf0 = time.perf_counter()
                live_preds_arr = loaded.predict(X_live)
                latency_ms = round((time.perf_counter() - t_inf0) * 1000.0, 3)
                live_conf_mean = round(float(np.mean(live_preds_arr)), 4)
                for j, fname in enumerate(f_names[: len(X_live[0])]):
                    col = X_live[:, j]
                    q_edges = feat_quintiles.get(fname) or []
                    f_psi = compute_psi_from_quintiles(col, q_edges) if q_edges else 0.0
                    max_feat_psi = max(max_feat_psi, f_psi)
                    feature_drift.append(
                        {
                            "feature": fname,
                            "live_mean": round(float(np.mean(col)), 5),
                            "live_std": round(float(np.std(col)), 5),
                            "psi": f_psi,
                            "status": (
                                "critical"
                                if f_psi >= float(alert_cfg.max_feature_psi)
                                else ("watch" if f_psi >= 0.10 else "stable")
                            ),
                        }
                    )
                if pred_quintiles:
                    pred_psi = compute_psi_from_quintiles(live_preds_arr, pred_quintiles)
            else:
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        else:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    except Exception:
        inference_errors += 1

    # 2. Query recorded AIPrediction rows for linked bot (if any)
    preds_rows: list[AIPrediction] = []
    if dep.bot_id:
        preds_rows = list(
            (
                await db.execute(
                    select(AIPrediction)
                    .where(AIPrediction.bot_id == dep.bot_id, AIPrediction.ts >= window_start)
                    .order_by(AIPrediction.ts.desc())
                    .limit(300)
                )
            ).scalars()
        )

    pred_count = len(preds_rows) if preds_rows else len(live_preds_arr)
    preds_per_hour = round(pred_count / 24.0, 2)
    if preds_rows:
        probs_f = [float(p.probability) for p in preds_rows]
        conf_mean = round(sum(probs_f) / len(probs_f), 4)
        realized = [p for p in preds_rows if p.realized_label is not None]
        if realized:
            acc = sum(
                1 for p in realized if (1 if p.passed else 0) == int(p.realized_label or 0)
            ) / len(realized)
            brier = sum(
                (float(p.probability) - float(p.realized_label or 0)) ** 2 for p in realized
            ) / len(realized)
        else:
            acc = None
            brier = None
    else:
        conf_mean = (
            live_conf_mean
            if live_conf_mean is not None
            else float(baseline.get("val_confidence_mean", 0.55))
        )
        acc = ((model.evaluation_metrics or {}).get("test") or {}).get("threshold_accuracy")
        brier = ((model.evaluation_metrics or {}).get("test") or {}).get("brier_score")

    # 3. Trading performance & independent risk violations for linked Bot
    trades: list[Trade] = []
    risk_violations = 0
    if dep.bot_id:
        trades = list(
            (
                await db.execute(
                    select(Trade)
                    .where(Trade.bot_id == dep.bot_id)
                    .order_by(Trade.exit_time.desc())
                    .limit(200)
                )
            ).scalars()
        )
        risk_violations = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(RiskEvent)
                    .where(
                        RiskEvent.bot_id == dep.bot_id,
                        RiskEvent.result.in_([RiskResult.REJECT, RiskResult.HALT]),
                    )
                )
            ).scalar_one()
            or 0
        )

    net_pnl = sum((t.net_pnl for t in trades), Decimal(0))
    fees_total = sum((t.fees_quote for t in trades), Decimal(0))
    wins = sum(1 for t in trades if t.net_pnl > 0)
    win_rate = round(wins / len(trades), 4) if trades else None

    total_attempts = max(1, pred_count + inference_errors)
    error_rate = round(inference_errors / total_attempts, 4)

    # 4. Evaluate configurable alert thresholds
    breaches: list[dict[str, Any]] = []
    max_f_psi_lim = float(alert_cfg.max_feature_psi)
    max_p_psi_lim = float(alert_cfg.max_prediction_psi)
    min_conf_lim = float(alert_cfg.min_confidence_mean)
    max_lat_lim = float(alert_cfg.max_latency_ms)
    max_err_lim = float(alert_cfg.max_error_rate)

    if max_feat_psi > max_f_psi_lim:
        breaches.append(
            {
                "code": "feature_drift_exceeded",
                "severity": "high",
                "message": (
                    f"Max feature PSI ({max_feat_psi:.3f}) exceeded "
                    f"threshold ({max_f_psi_lim:.3f})."
                ),
            }
        )
    if pred_psi > max_p_psi_lim:
        breaches.append(
            {
                "code": "prediction_drift_exceeded",
                "severity": "high",
                "message": (
                    f"Prediction PSI ({pred_psi:.3f}) exceeded threshold ({max_p_psi_lim:.3f})."
                ),
            }
        )
    if model.task_type == "classification" and conf_mean < min_conf_lim:
        breaches.append(
            {
                "code": "low_model_confidence",
                "severity": "medium",
                "message": (
                    f"Mean model confidence ({conf_mean:.3f}) dropped below "
                    f"minimum ({min_conf_lim:.3f})."
                ),
            }
        )
    if latency_ms > max_lat_lim:
        breaches.append(
            {
                "code": "inference_latency_high",
                "severity": "medium",
                "message": (
                    f"Inference latency ({latency_ms:.2f} ms) exceeded "
                    f"budget ({max_lat_lim:.1f} ms)."
                ),
            }
        )
    if error_rate > max_err_lim:
        breaches.append(
            {
                "code": "inference_error_rate_high",
                "severity": "critical",
                "message": (
                    f"Inference error rate ({error_rate:.2%}) exceeded maximum ({max_err_lim:.2%})."
                ),
            }
        )

    auto_suspended = False
    if breaches and alert_cfg.auto_suspend_on_breach and dep.status == DeploymentStatus.ACTIVE:
        dep.status = DeploymentStatus.PAUSED
        dep.logs = [
            *list(dep.logs),
            (
                f"[{now_ts.isoformat()}] Auto-suspended by Model Monitoring alert breach "
                f"({breaches[0]['code']}). Independent RiskEngine controls remain active."
            ),
        ]
        if dep.bot_id:
            bot = await db.get(Bot, dep.bot_id)
            if bot is not None:
                bot.status = BotStatus.STOPPED
                bot.status_reason = f"Monitoring alert suspension: {breaches[0]['code']}"
        auto_suspended = True

    active_ks = await ks.active_switches(db, user_id=user_id, bot_id=dep.bot_id)

    snapshot = {
        "deployment_id": str(dep.id),
        "deployment_name": dep.name,
        "deployment_status": dep.status.value,
        "symbol": dep.symbol,
        "mode": dep.mode.value,
        "model": {
            "id": str(model.id),
            "name": model.name,
            "version": model.version,
            "model_type": model.model_type,
            "task_type": model.task_type,
        },
        "telemetry": {
            "prediction_count_24h": pred_count,
            "predictions_per_hour": preds_per_hour,
            "inference_latency_ms": latency_ms,
            "mean_confidence": round(conf_mean, 4),
            "inference_errors": inference_errors,
            "error_rate": error_rate,
        },
        "drift": {
            "max_feature_psi": max_feat_psi,
            "prediction_psi": pred_psi,
            "feature_distributions": sorted(
                feature_drift, key=lambda d: float(d["psi"]), reverse=True
            )[:12],
        },
        "model_performance": {
            "realized_or_oos_accuracy": round(float(acc), 4) if acc is not None else None,
            "realized_or_oos_brier": round(float(brier), 4) if brier is not None else None,
        },
        "trading_performance": {
            "hypothetical": dep.mode != "live",
            "trade_count": len(trades),
            "win_rate": win_rate,
            "net_pnl_quote": plain(net_pnl),
            "fees_quote": plain(fees_total),
            "risk_violations_blocked": risk_violations,
        },
        "independent_risk_controls": {
            "active": True,
            "kill_switch_engaged": len(active_ks) > 0,
            "risk_parameters": dep.risk_parameters,
            "note": (
                "Independent pre-trade RiskEngine & KillSwitch protections remain enforced "
                "regardless of model state."
            ),
        },
        "alerts": {
            "thresholds": {
                "max_feature_psi": float(alert_cfg.max_feature_psi),
                "max_prediction_psi": float(alert_cfg.max_prediction_psi),
                "min_confidence_mean": float(alert_cfg.min_confidence_mean),
                "max_latency_ms": float(alert_cfg.max_latency_ms),
                "max_error_rate": float(alert_cfg.max_error_rate),
                "auto_suspend_on_breach": alert_cfg.auto_suspend_on_breach,
            },
            "active_breaches": breaches,
            "auto_suspended": auto_suspended,
        },
        "evaluated_at": now_ts.isoformat(),
    }

    STUDIO_DEPLOYMENT_FEATURE_PSI.labels(str(dep.id), dep.symbol).set(max_feat_psi)
    STUDIO_DEPLOYMENT_PREDICTION_PSI.labels(str(dep.id), dep.symbol).set(pred_psi)

    alert_cfg.active_breaches = breaches
    alert_cfg.latest_snapshot = snapshot
    alert_cfg.last_evaluated_at = now_ts
    await db.flush()
    return snapshot


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def run_scheduled_studio_monitoring(
    db: AsyncSession,
    *,
    min_interval_s: int = 900,
    now: datetime | None = None,
    notifier: NotificationDispatcher | None = None,
) -> StudioMonitoringSweepSummary:
    """Periodic worker sweep across all ACTIVE Studio deployments with edge-triggered alerts."""
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    dispatcher = notifier or NotificationDispatcher()

    active_deps = list(
        (
            await db.execute(
                select(StudioDeployment)
                .where(StudioDeployment.status == DeploymentStatus.ACTIVE)
                .order_by(StudioDeployment.created_at.asc())
            )
        ).scalars()
    )
    if not active_deps:
        return StudioMonitoringSweepSummary(0, 0, 0, 0, 0, 0)

    dep_ids = [d.id for d in active_deps]
    cfg_rows = list(
        (
            await db.execute(
                select(StudioMonitoringAlertConfig).where(
                    StudioMonitoringAlertConfig.deployment_id.in_(dep_ids)
                )
            )
        ).scalars()
    )
    cfg_by_dep = {c.deployment_id: c for c in cfg_rows}

    evaluated = 0
    skipped_recent = 0
    breached_deployments = 0
    auto_suspended_count = 0
    alerts_dispatched = 0
    errors = 0

    for dep in active_deps:
        cfg = cfg_by_dep.get(dep.id)
        if cfg is not None and cfg.last_evaluated_at is not None:
            elapsed_s = (current - _as_utc(cfg.last_evaluated_at)).total_seconds()
            if elapsed_s < min_interval_s:
                skipped_recent += 1
                continue

        prev_codes = {
            str(b.get("code"))
            for b in ((cfg.active_breaches if cfg is not None else None) or [])
            if isinstance(b, dict) and b.get("code")
        }

        try:
            snap = await evaluate_deployment_monitoring(
                db,
                user_id=dep.user_id,
                deployment_id=dep.id,
                now=current,
            )
        except Exception as exc:
            errors += 1
            STUDIO_MONITORING_EVALUATIONS.labels("error").inc()
            log.warning(
                "studio_monitoring_sweep_item_failed",
                deployment_id=str(dep.id),
                error=repr(exc),
            )
            continue

        evaluated += 1
        curr_breaches: list[dict[str, Any]] = list(snap["alerts"]["active_breaches"])
        auto_suspended = bool(snap["alerts"]["auto_suspended"])

        if curr_breaches:
            breached_deployments += 1
            STUDIO_MONITORING_EVALUATIONS.labels("breach").inc()
        else:
            STUDIO_MONITORING_EVALUATIONS.labels("ok").inc()

        if auto_suspended:
            auto_suspended_count += 1

        new_breaches = [b for b in curr_breaches if str(b.get("code")) not in prev_codes]
        for b in new_breaches:
            STUDIO_MONITORING_BREACHES.labels(
                str(b.get("code", "unknown")),
                str(b.get("severity", "medium")),
            ).inc()

        if new_breaches or auto_suspended:
            action = (
                "studio.monitoring.auto_suspended"
                if auto_suspended
                else "studio.monitoring.breach_detected"
            )
            record_audit(
                db,
                action=action,
                user_id=dep.user_id,
                entity_type="studio_deployment",
                entity_id=dep.id,
                details={
                    "deployment_name": dep.name,
                    "symbol": dep.symbol,
                    "mode": dep.mode.value,
                    "new_breaches": [b["code"] for b in new_breaches],
                    "max_feature_psi": snap["drift"]["max_feature_psi"],
                    "prediction_psi": snap["drift"]["prediction_psi"],
                    "auto_suspended": auto_suspended,
                },
            )
            has_critical = auto_suspended or any(
                b.get("severity") == "critical" for b in (new_breaches or curr_breaches)
            )
            sev = "critical" if has_critical else "warning"
            title = (
                f"Studio Deployment '{dep.name}' ({dep.symbol}) Auto-Suspended on Drift Breach"
                if auto_suspended
                else f"Studio Model Drift / Telemetry Alert: '{dep.name}' ({dep.symbol})"
            )
            report_items = new_breaches or curr_breaches
            bullets = "\n".join(f"- [{b['severity'].upper()}] {b['message']}" for b in report_items)
            msg = (
                f"Scheduled Studio Model Monitoring detected {len(report_items)} alert breach(es) "
                f"on {dep.mode.value.upper()} deployment '{dep.name}' ({dep.symbol}):\n\n"
                f"{bullets}\n\n"
                f"Max Feature PSI: {snap['drift']['max_feature_psi']:.4f} | "
                f"Prediction PSI: {snap['drift']['prediction_psi']:.4f} | "
                f"Mean Confidence: {snap['telemetry']['mean_confidence']:.4f}\n"
                "Independent pre-trade RiskEngine & KillSwitch protections remain strictly active."
            )
            res = await dispatcher.notify_user(
                db,
                user_id=dep.user_id,
                event=NotificationEvent(
                    event_type="studio_model_monitoring_breach",
                    title=title,
                    message=msg,
                    severity=sev,
                    bot_id=dep.bot_id,
                    details={
                        "deployment_id": str(dep.id),
                        "symbol": dep.symbol,
                        "mode": dep.mode.value,
                        "auto_suspended": auto_suspended,
                        "breaches": report_items,
                    },
                ),
            )
            if res.get("email") or res.get("webhook"):
                alerts_dispatched += 1

    return StudioMonitoringSweepSummary(
        evaluated=evaluated,
        skipped_recent=skipped_recent,
        breached_deployments=breached_deployments,
        auto_suspended=auto_suspended_count,
        alerts_dispatched=alerts_dispatched,
        errors=errors,
    )
