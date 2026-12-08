"""Database-backed backtest queueing and non-blocking worker execution service."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from scalper.core.config import get_settings
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.core.redis import get_redis
from scalper.db.models import BacktestRun, BacktestTrade, Candle, ModelVersion
from scalper.domain.enums import RunStatus
from scalper.exchanges.rules import default_product_rules
from scalper.marketdata import store
from scalper.ml.bundle import LoadedModel
from scalper.ml.registry import load_active_model, load_model_version
from scalper.strategies.ema_scalper import EmaScalperParams
from scalper.strategies.registry import get_strategy

log = get_logger("backtest.service")

MAX_BACKTEST_DAYS = 90
WORKER_JOB_QUEUE_KEY = "worker:jobs"


async def notify_worker_queue(job_type: str, job_id: uuid.UUID) -> None:
    """Best-effort Redis wake-up push so the worker starts queued jobs in <50ms."""
    try:
        redis = get_redis()
        await redis.rpush(
            WORKER_JOB_QUEUE_KEY,
            json.dumps({"type": job_type, "id": str(job_id)}, separators=(",", ":")),
        )
    except Exception as exc:
        log.debug("worker_queue_notify_skipped", job_type=job_type, error=type(exc).__name__)


async def _validate_backtest_request(
    db: AsyncSession,
    *,
    cfg: BacktestConfig,
    data_start: datetime,
    data_end: datetime,
    exchange: str,
    allow_in_sample: bool,
) -> uuid.UUID | None:
    if data_end <= data_start:
        raise AppError(422, "invalid_range", "data_end must be after data_start")
    if (data_end - data_start) > timedelta(days=MAX_BACKTEST_DAYS):
        raise AppError(
            422,
            "range_too_large",
            f"Backtest range cannot exceed {MAX_BACKTEST_DAYS} days.",
        )

    get_strategy(cfg.strategy_code)
    params = EmaScalperParams.model_validate(cfg.strategy_params)
    min_bars = (
        max(
            params.ema_slow + 1,
            params.rsi_period + 1,
            params.atr_period + 1,
            params.vwap_window,
            params.momentum_lookback + 1,
            params.volume_lookback + 1,
        )
        + 2
    )

    candle_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Candle)
                .where(
                    Candle.exchange == exchange,
                    Candle.symbol == cfg.symbol,
                    Candle.interval == cfg.candle_interval,
                    Candle.open_time >= data_start,
                    Candle.open_time < data_end,
                )
            )
        ).scalar_one()
    )
    if candle_count < min_bars:
        raise AppError(
            422,
            "insufficient_market_data",
            f"Found {candle_count} closed {cfg.candle_interval} candles in range; "
            f"at least {min_bars} are required for indicator warm-up and execution.",
        )

    model_version_id: uuid.UUID | None = None
    if cfg.use_ai_filter:
        active = await load_active_model(db, get_settings().ml_default_model_name)
        if active is not None:
            mv, _ = active
            mv_interval = str((mv.label_spec or {}).get("candle_interval", "1m"))
            if mv_interval != cfg.candle_interval:
                raise AppError(
                    422,
                    "model_interval_mismatch",
                    f"Active ML model v{mv.version} was trained on {mv_interval} candles and "
                    f"cannot filter a {cfg.candle_interval} backtest.",
                )
            if not allow_in_sample and data_start <= mv.val_end and data_end > mv.train_start:
                raise AppError(
                    422,
                    "in_sample_model_overlap",
                    f"AI-filtered backtest window ({data_start.isoformat()} .. "
                    f"{data_end.isoformat()}) overlaps active model v{mv.version} train/validation "
                    f"window ({mv.train_start.isoformat()} .. {mv.val_end.isoformat()}); choose "
                    f"data_start >= {mv.test_start.isoformat()} for a leak-free out-of-sample run.",
                )
            model_version_id = mv.id
    return model_version_id


async def enqueue_backtest_run(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    cfg: BacktestConfig,
    data_start: datetime,
    data_end: datetime,
    exchange: str = "coinbase",
    allow_in_sample: bool = False,
) -> BacktestRun:
    model_version_id = await _validate_backtest_request(
        db,
        cfg=cfg,
        data_start=data_start,
        data_end=data_end,
        exchange=exchange,
        allow_in_sample=allow_in_sample,
    )
    cfg_json = cfg.to_config_json()
    cfg_json["exchange"] = exchange
    run = BacktestRun(
        user_id=user_id,
        strategy_code=cfg.strategy_code,
        symbol=cfg.symbol,
        candle_interval=cfg.candle_interval,
        data_start=data_start,
        data_end=data_end,
        config=cfg_json,
        cost_assumptions=cfg.to_costs_json(),
        model_version_id=model_version_id,
        status=RunStatus.PENDING,
        hypothetical=True,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    await notify_worker_queue("backtest", run.id)
    return run


async def process_backtest_run(
    db: AsyncSession,
    run_id: uuid.UUID,
) -> tuple[BacktestRun, list[BacktestTrade], BacktestResult] | None:
    run = (
        await db.execute(
            select(BacktestRun)
            .where(BacktestRun.id == run_id, BacktestRun.status == RunStatus.PENDING)
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if run is None:
        return None

    run.status = RunStatus.RUNNING
    run.started_at = datetime.now(UTC)
    await db.flush()

    cfg = BacktestConfig.from_stored_json(run.config or {}, run.cost_assumptions or {})
    exchange = str((run.config or {}).get("exchange") or get_settings().md_exchange)
    candles = await store.load_candles(
        db, exchange, cfg.symbol, cfg.candle_interval, run.data_start, run.data_end
    )

    predictor: LoadedModel | None = None
    if cfg.use_ai_filter and run.model_version_id is not None:
        mv = await db.get(ModelVersion, run.model_version_id)
        if mv is not None:
            predictor = await asyncio.to_thread(load_model_version, mv)

    try:
        result = await asyncio.to_thread(
            run_backtest,
            candles,
            cfg,
            rules=default_product_rules(cfg.symbol),
            predictor=predictor,
        )
    except Exception as exc:
        run.status = RunStatus.FAILED
        run.error = str(exc)[:2000]
        run.finished_at = datetime.now(UTC)
        await db.commit()
        raise

    trade_rows: list[BacktestTrade] = []
    for t in result.trades:
        row = BacktestTrade(
            backtest_run_id=run.id,
            entry_price=t.entry_price,
            exit_price=t.exit_price,
            quantity=t.quantity,
            entry_time=t.entry_time,
            exit_time=t.exit_time,
            fees_quote=t.fees_quote,
            slippage_quote=t.slippage_quote,
            gross_pnl=t.gross_pnl,
            net_pnl=t.net_pnl,
            outcome=t.outcome,
            exit_reason=t.exit_reason,
            ai_probability=t.ai_probability,
        )
        db.add(row)
        trade_rows.append(row)

    run.metrics = result.metrics.to_json()
    run.equity_curve = result.sampled_curve_json()
    run.status = RunStatus.COMPLETED
    run.finished_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(run)
    return run, trade_rows, result


async def execute_backtest_run(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    cfg: BacktestConfig,
    data_start: datetime,
    data_end: datetime,
    exchange: str = "coinbase",
    allow_in_sample: bool = False,
) -> tuple[BacktestRun, list[BacktestTrade], BacktestResult]:
    run = await enqueue_backtest_run(
        db,
        user_id=user_id,
        cfg=cfg,
        data_start=data_start,
        data_end=data_end,
        exchange=exchange,
        allow_in_sample=allow_in_sample,
    )
    processed = await process_backtest_run(db, run.id)
    assert processed is not None
    return processed
