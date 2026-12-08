"""Background worker job queue for CPU-bound historical backtests and ML retraining."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.backtest.service import notify_worker_queue, process_backtest_run
from scalper.core.audit import record_audit
from scalper.core.config import Settings
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.core.money import bps, plain
from scalper.db.models import BackgroundJob, BacktestRun, Candle
from scalper.domain.enums import RunStatus
from scalper.marketdata import store
from scalper.ml.labeling import LabelSpec
from scalper.ml.registry import register_trained_model
from scalper.ml.training import TrainingConfig, train_model
from scalper.studio.experiments import JOB_TYPE_STUDIO_EXPERIMENT, execute_studio_experiment

log = get_logger("worker.jobs")

JOB_TYPE_AI_RETRAIN = "ai_retrain"
MAX_RETRAIN_DAYS = 180


def _validate_tp_covers_fees(spec: LabelSpec) -> None:
    entry_fee = spec.maker_fee_rate if spec.entry_liquidity == "maker" else spec.taker_fee_rate
    exit_fee = spec.taker_fee_rate
    slip = bps(spec.slippage_bps)
    half_sp = bps(spec.assumed_spread_bps) / Decimal(2)
    entry_mult = (
        (Decimal(1) + half_sp) * (Decimal(1) + slip)
        if spec.entry_liquidity == "taker"
        else Decimal(1)
    )
    tp_gross_mult = Decimal(1) + spec.take_profit_pct / Decimal(100)
    if entry_mult * tp_gross_mult * (Decimal(1) - slip) * (Decimal(1) - exit_fee) <= entry_mult * (
        Decimal(1) + entry_fee
    ):
        raise AppError(
            422,
            "training_failed",
            f"take_profit_pct ({plain(spec.take_profit_pct)}%) does not cover round-trip "
            f"fees + exit slippage (entry_fee={plain(entry_fee)}, exit_fee={plain(exit_fee)}, "
            f"slippage_bps={plain(spec.slippage_bps)}); increase take_profit_pct or lower "
            "fee tier assumptions",
        )


def _training_config_from_payload(payload: dict[str, Any], settings: Settings) -> TrainingConfig:
    interval = str(payload.get("candle_interval", "1m"))
    entry_liq = str(payload.get("entry_liquidity", "maker"))
    maker_fee = Decimal(str(payload.get("maker_fee_rate", "0.0000")))
    taker_fee = Decimal(str(payload.get("taker_fee_rate", "0.0005")))
    algo = cast(Literal["xgboost", "logreg"], str(payload.get("algorithm", "xgboost")))
    calib = cast(
        Literal["auto", "sigmoid", "isotonic", "none"],
        str(payload.get("calibration", "auto")),
    )
    return TrainingConfig(
        model_name=str(payload.get("model_name") or settings.ml_default_model_name),
        symbol=str(payload.get("symbol", "BTC/USD")),
        candle_interval=interval,
        algorithm=algo,
        calibration=calib,
        strategy_params={"entry_liquidity": entry_liq},
        label_spec=LabelSpec(
            take_profit_pct=Decimal(str(payload.get("take_profit_pct", "0.30"))),
            stop_loss_pct=Decimal(str(payload.get("stop_loss_pct", "0.20"))),
            horizon_bars=int(payload.get("horizon_bars", 15)),
            candle_interval=interval,
            assumed_spread_bps=Decimal(str(payload.get("assumed_spread_bps", "1"))),
            slippage_bps=Decimal(str(payload.get("slippage_bps", "2"))),
            maker_fee_rate=maker_fee,
            taker_fee_rate=taker_fee,
            entry_liquidity=entry_liq,
            candidate_only=bool(payload.get("candidate_only", True)),
        ),
        confidence_threshold=Decimal(str(payload.get("confidence_threshold", "0.55"))),
        auto_promote=bool(payload.get("auto_promote", True)),
        eval_maker_fee_rate=maker_fee,
        eval_taker_fee_rate=taker_fee,
    )


async def enqueue_retrain_job(
    db: AsyncSession,
    *,
    admin_id: uuid.UUID,
    ip_address: str | None,
    payload: dict[str, Any],
    settings: Settings,
) -> BackgroundJob:
    start = datetime.fromisoformat(str(payload["data_start"]))
    end = datetime.fromisoformat(str(payload["data_end"]))
    if end <= start:
        raise AppError(422, "invalid_range", "data_end must be after data_start")
    if (end - start) > timedelta(days=MAX_RETRAIN_DAYS):
        raise AppError(
            422,
            "range_too_large",
            f"Training range cannot exceed {MAX_RETRAIN_DAYS} days.",
        )

    tcfg = _training_config_from_payload(payload, settings)
    _validate_tp_covers_fees(tcfg.label_spec)

    candle_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Candle)
                .where(
                    Candle.exchange == settings.md_exchange,
                    Candle.symbol == tcfg.symbol,
                    Candle.interval == tcfg.candle_interval,
                    Candle.open_time >= start,
                    Candle.open_time < end,
                )
            )
        ).scalar_one()
    )
    if candle_count < 120:
        raise AppError(
            422,
            "insufficient_market_data",
            f"Found {candle_count} closed {tcfg.candle_interval} candles; at least 120 are "
            "required to build purged train/validation/test splits.",
        )

    stored_payload = {
        **payload,
        "ip_address": ip_address,
        "model_name": settings.ml_default_model_name,
    }
    job = BackgroundJob(
        user_id=admin_id,
        job_type=JOB_TYPE_AI_RETRAIN,
        status=RunStatus.PENDING,
        payload=stored_payload,
        result={},
    )
    db.add(job)
    await db.flush()
    record_audit(
        db,
        action="ai_model_retrain_queued",
        user_id=admin_id,
        entity_type="background_job",
        entity_id=job.id,
        ip_address=ip_address,
        details={
            "symbol": tcfg.symbol,
            "interval": tcfg.candle_interval,
            "algorithm": tcfg.algorithm,
        },
    )
    await db.commit()
    await db.refresh(job)
    await notify_worker_queue(JOB_TYPE_AI_RETRAIN, job.id)
    return job


async def process_retrain_job(
    db: AsyncSession,
    job_id: uuid.UUID,
    *,
    settings: Settings,
) -> BackgroundJob | None:
    job = (
        await db.execute(
            select(BackgroundJob)
            .where(BackgroundJob.id == job_id, BackgroundJob.status == RunStatus.PENDING)
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if job is None:
        return None

    job.status = RunStatus.RUNNING
    job.started_at = datetime.now(UTC)
    await db.flush()

    payload = job.payload or {}
    try:
        start = datetime.fromisoformat(str(payload["data_start"]))
        end = datetime.fromisoformat(str(payload["data_end"]))
        tcfg = _training_config_from_payload(payload, settings)
        candles = await store.load_candles(
            db, settings.md_exchange, tcfg.symbol, tcfg.candle_interval, start, end
        )
        output = await asyncio.to_thread(train_model, candles, tcfg)
        mv, _ = await register_trained_model(
            db,
            output,
            artifacts_dir=settings.ml_artifacts_dir,
            force_promote=bool(payload.get("force_promote", False)),
        )
        job.model_version_id = mv.id
        job.status = RunStatus.COMPLETED
        job.finished_at = datetime.now(UTC)
        job.result = {
            "model_version_id": str(mv.id),
            "name": mv.name,
            "version": mv.version,
            "status": mv.status.value,
            "promotion_passed": output.promotion.passed,
        }
        record_audit(
            db,
            action="ai_model_retrained",
            user_id=job.user_id,
            entity_type="model_version",
            entity_id=mv.id,
            ip_address=payload.get("ip_address"),
            details={
                "job_id": str(job.id),
                "name": mv.name,
                "version": mv.version,
                "algorithm": mv.algorithm,
                "status": mv.status.value,
                "promotion_passed": output.promotion.passed,
            },
        )
        await db.commit()
        await db.refresh(job)
        return job
    except Exception as exc:
        job.status = RunStatus.FAILED
        job.error = str(exc)[:2000]
        job.finished_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(job)
        log.warning("retrain_job_failed", job_id=str(job.id), error=repr(exc))
        return job


async def process_pending_jobs(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    limit: int = 10,
) -> int:
    """Drain up to ``limit`` pending backtest runs and background ML jobs."""
    processed = 0

    async with sessions() as db:
        bt_ids = list(
            (
                await db.execute(
                    select(BacktestRun.id)
                    .where(BacktestRun.status == RunStatus.PENDING)
                    .order_by(BacktestRun.created_at.asc())
                    .limit(limit)
                )
            ).scalars()
        )
        job_rows = list(
            (
                await db.execute(
                    select(BackgroundJob.id, BackgroundJob.job_type, BackgroundJob.payload)
                    .where(BackgroundJob.status == RunStatus.PENDING)
                    .order_by(BackgroundJob.created_at.asc())
                    .limit(limit)
                )
            ).all()
        )

    for run_id in bt_ids:
        try:
            async with sessions() as db:
                res = await process_backtest_run(db, run_id)
                if res is not None:
                    processed += 1
        except Exception as exc:
            processed += 1
            log.warning("worker_backtest_job_failed", run_id=str(run_id), error=repr(exc))

    for job_id, j_type, j_payload in job_rows:
        if j_type == JOB_TYPE_STUDIO_EXPERIMENT:
            exp_id_raw = (j_payload or {}).get("experiment_id")
            if exp_id_raw:
                await execute_studio_experiment(sessions, uuid.UUID(str(exp_id_raw)), settings)
                processed += 1
        else:
            async with sessions() as db:
                job = await process_retrain_job(db, job_id, settings=settings)
                if job is not None:
                    processed += 1

    return processed
