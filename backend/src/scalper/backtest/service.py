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
from scalper.domain.enums import ExchangeEnvironment, RunStatus
from scalper.exchanges.mt5.client import resolve_managed_mt5_credentials
from scalper.exchanges.mt5.market_data import Mt5MarketData
from scalper.exchanges.rules import default_product_rules
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata import store
from scalper.ml.bundle import LoadedModel
from scalper.ml.registry import load_active_model, load_model_version
from scalper.strategies.registry import get_strategy

log = get_logger("backtest.service")

MAX_BACKTEST_DAYS = 366
WORKER_JOB_QUEUE_KEY = "worker:jobs"


async def backfill_mt5_candles_range(
    db: AsyncSession,
    *,
    symbol: str,
    interval: str,
    start: datetime,
    end: datetime,
) -> int:
    """Hydrate missing historical MT5 candles across ``[start, end)`` in paginated chunks."""
    creds = resolve_managed_mt5_credentials()
    if creds is None or end <= start:
        return 0

    step_hours = 12 if interval == "1m" else 72
    md = Mt5MarketData(environment=ExchangeEnvironment.SANDBOX, credentials=creds)
    inserted = 0
    cur = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)
    try:
        while cur < end_utc:
            nxt = min(end_utc, cur + timedelta(hours=step_hours))
            # Skip sub-windows that already have dense coverage in PostgreSQL
            existing = int(
                (
                    await db.execute(
                        select(func.count())
                        .select_from(Candle)
                        .where(
                            Candle.exchange == "mt5",
                            Candle.symbol == symbol,
                            Candle.interval == interval,
                            Candle.open_time >= cur,
                            Candle.open_time < nxt,
                        )
                    )
                ).scalar_one()
            )
            expected_approx = int((nxt - cur).total_seconds() // (60 if interval == "1m" else 300))
            # Account for weekends (~5/7 trading days -> ~65% threshold on multi-day windows)
            if existing < max(1, int(expected_approx * 0.55)):
                try:
                    bars = await md.fetch_candles(symbol, interval, cur, nxt)
                except Exception as exc:
                    log.warning(
                        "mt5_backtest_chunk_backfill_failed",
                        symbol=symbol,
                        interval=interval,
                        chunk_start=cur.isoformat(),
                        error=str(exc),
                    )
                    bars = []
                if bars:
                    inserted += await store.upsert_candles(db, "mt5", bars)
                    await db.commit()
            cur = nxt
    finally:
        await md.close()
    return inserted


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

    spec = get_strategy(cfg.strategy_code)
    eff_raw = spec.effective_raw_params(cfg.strategy_params, symbol=cfg.symbol)
    params = spec.params_model.model_validate(eff_raw)
    f_cfg = params.feature_config()  # type: ignore[attr-defined]
    min_bars = f_cfg.warmup_bars + 2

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
    can_auto_backfill_mt5 = exchange == "mt5" and resolve_managed_mt5_credentials() is not None
    if candle_count < min_bars and not can_auto_backfill_mt5:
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
    if exchange == "mt5" and resolve_managed_mt5_credentials() is not None:
        await backfill_mt5_candles_range(
            db,
            symbol=cfg.symbol,
            interval=cfg.candle_interval,
            start=run.data_start,
            end=run.data_end,
        )
    candles = await store.load_candles(
        db, exchange, cfg.symbol, cfg.candle_interval, run.data_start, run.data_end
    )

    predictor: LoadedModel | None = None
    if cfg.use_ai_filter and run.model_version_id is not None:
        mv = await db.get(ModelVersion, run.model_version_id)
        if mv is not None:
            predictor = await asyncio.to_thread(load_model_version, mv)

    inst = get_instrument_registry().get_by_symbol(cfg.symbol, exchange=exchange)
    rules = inst.to_product_rules() if inst is not None else default_product_rules(cfg.symbol)

    try:
        result = await asyncio.to_thread(
            run_backtest,
            candles,
            cfg,
            rules=rules,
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
