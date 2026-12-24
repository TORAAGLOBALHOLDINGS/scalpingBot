"""Background maintenance worker runtime.

     Periodic idempotent tasks (no order placement):
1. ``resolve_predictions``: Score pending ``AIPrediction`` rows whose triple-barrier horizon
   has elapsed against finalized 1m candles.
2. ``gap_repair``: Detect and repair missing recent 1m candles from Coinbase REST.
3. ``retention_cleanup``: Prune expired/revoked ``UserSession`` rows and raw high-frequency
   ``MarketTrade`` / ``OrderbookSnapshot`` rows past configured retention windows.
4. ``studio_monitoring``: Evaluate 24h PSI feature/prediction drift & inference telemetry across
   ACTIVE Studio deployments on a 15-minute cadence and dispatch edge-triggered breach alerts.
"""

from __future__ import annotations

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from prometheus_client import start_http_server
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.backtest.service import WORKER_JOB_QUEUE_KEY
from scalper.core.config import Settings, get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.logging import configure_logging, get_logger
from scalper.core.metrics import (
    AI_PREDICTIONS_RESOLVED,
    WORKER_JOB_DURATION,
    WORKER_JOBS,
    WORKER_UP,
)
from scalper.core.redis import close_redis, get_redis
from scalper.db.models import MarketTrade, OrderbookSnapshot, UserSession
from scalper.exchanges.registry import get_spec
from scalper.marketdata.backfill import Backfiller
from scalper.ml.inference import resolve_pending_predictions
from scalper.studio.monitoring import run_scheduled_studio_monitoring
from scalper.worker.jobs import process_pending_jobs

log = get_logger("worker")

WORKER_HEARTBEAT_KEY = "worker:heartbeat"


@dataclass(frozen=True, slots=True)
class RetentionSummary:
    pruned_sessions: int
    pruned_trades: int
    pruned_orderbooks: int


async def _drop_timescale_chunks_if_hypertable(
    db: AsyncSession,
    *,
    table_name: str,
    cutoff: datetime,
) -> int:
    """Use TimescaleDB ``drop_chunks()`` when ``table_name`` is a hypertable (O(1), zero bloat)."""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return 0
    ext = (
        await db.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"))
    ).scalar_one_or_none()
    if ext is None:
        return 0
    is_hyper = (
        await db.execute(
            text(
                "SELECT 1 FROM timescaledb_information.hypertables "
                "WHERE hypertable_schema = 'public' AND hypertable_name = :tbl"
            ),
            {"tbl": table_name},
        )
    ).scalar_one_or_none()
    if is_hyper is None:
        return 0
    dropped = (
        await db.execute(
            text(
                "SELECT count(*) FROM drop_chunks( "
                "CAST(:tbl AS regclass), older_than => CAST(:cutoff AS timestamptz) )"
            ),
            {"tbl": table_name, "cutoff": cutoff},
        )
    ).scalar_one()
    return int(dropped or 0)


async def run_retention_cleanup(
    db: AsyncSession,
    *,
    sessions_days: int = 30,
    trades_days: int = 30,
    orderbook_days: int = 90,
    now: datetime | None = None,
) -> RetentionSummary:
    """Prune expired/revoked sessions and aged high-volume tick/book rows."""
    current = now or datetime.now(UTC)
    sess_cutoff = current - timedelta(days=sessions_days)
    trade_cutoff = current - timedelta(days=trades_days)
    book_cutoff = current - timedelta(days=orderbook_days)

    sess_res = await db.execute(
        delete(UserSession).where(
            or_(
                UserSession.expires_at < sess_cutoff,
                UserSession.revoked_at < sess_cutoff,
            )
        )
    )
    aged_trades = int(
        (
            await db.execute(
                select(func.count()).select_from(MarketTrade).where(MarketTrade.ts < trade_cutoff)
            )
        ).scalar_one()
    )
    aged_books = int(
        (
            await db.execute(
                select(func.count())
                .select_from(OrderbookSnapshot)
                .where(OrderbookSnapshot.ts < book_cutoff)
            )
        ).scalar_one()
    )
    await _drop_timescale_chunks_if_hypertable(db, table_name="market_trades", cutoff=trade_cutoff)
    await _drop_timescale_chunks_if_hypertable(
        db, table_name="orderbook_snapshots", cutoff=book_cutoff
    )
    trade_res = await db.execute(delete(MarketTrade).where(MarketTrade.ts < trade_cutoff))
    book_res = await db.execute(delete(OrderbookSnapshot).where(OrderbookSnapshot.ts < book_cutoff))
    await db.commit()

    return RetentionSummary(
        pruned_sessions=int(sess_res.rowcount or 0),  # type: ignore[attr-defined]
        pruned_trades=max(aged_trades, int(trade_res.rowcount or 0)),  # type: ignore[attr-defined]
        pruned_orderbooks=max(aged_books, int(book_res.rowcount or 0)),  # type: ignore[attr-defined]
    )


async def _timed_job(name: str, fn: Callable[[], Awaitable[None]]) -> None:
    started = time.perf_counter()
    try:
        await fn()
        WORKER_JOBS.labels(name, "ok").inc()
    except Exception as exc:
        WORKER_JOBS.labels(name, "error").inc()
        log.error("worker_job_failed", job=name, error=repr(exc))
    finally:
        WORKER_JOB_DURATION.labels(name).observe(time.perf_counter() - started)


async def run_maintenance_cycle(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    *,
    backfiller: Backfiller | None = None,
) -> None:
    """Execute one deterministic maintenance pass across all scheduled worker jobs."""

    async def _score_predictions() -> None:
        async with sessions() as db:
            total_resolved = 0
            for symbol in settings.md_symbols:
                n = await resolve_pending_predictions(
                    db,
                    exchange=settings.md_exchange,
                    symbol=symbol,
                    interval="1m",
                )
                total_resolved += n
            if total_resolved:
                await db.commit()
                AI_PREDICTIONS_RESOLVED.inc(total_resolved)
                log.info("worker_predictions_resolved", count=total_resolved)

    async def _repair_gaps() -> None:
        if backfiller is None:
            return
        for symbol in settings.md_symbols:
            repaired = await backfiller.detect_and_repair(symbol, timedelta(hours=2))
            if repaired:
                log.info("worker_gaps_repaired", symbol=symbol, ranges=repaired)

    async def _cleanup() -> None:
        async with sessions() as db:
            summary = await run_retention_cleanup(
                db,
                sessions_days=settings.retention_sessions_days,
                trades_days=settings.retention_market_trades_days,
                orderbook_days=settings.retention_orderbook_days,
            )
            if summary.pruned_sessions or summary.pruned_trades or summary.pruned_orderbooks:
                log.info(
                    "worker_retention_pruned",
                    sessions=summary.pruned_sessions,
                    market_trades=summary.pruned_trades,
                    orderbook_snapshots=summary.pruned_orderbooks,
                )

    async def _drain_jobs() -> None:
        count = await process_pending_jobs(sessions, settings)
        if count:
            log.info("worker_async_jobs_processed", count=count)

    async def _monitor_studio_deployments() -> None:
        async with sessions() as db:
            summary = await run_scheduled_studio_monitoring(
                db,
                min_interval_s=settings.studio_monitoring_interval_s,
            )
            if summary.evaluated > 0:
                await db.commit()
                log.info(
                    "worker_studio_monitoring_done",
                    evaluated=summary.evaluated,
                    skipped_recent=summary.skipped_recent,
                    breached=summary.breached_deployments,
                    auto_suspended=summary.auto_suspended,
                    alerts_dispatched=summary.alerts_dispatched,
                    errors=summary.errors,
                )

    async def _sweep_ai_agents() -> None:
        if not settings.ai_agent_scheduler_enabled:
            return
        from scalper.agents.scheduler import run_global_scheduled_agents_sweep
        from scalper.security.crypto import KeyRing

        keyring = KeyRing.from_settings(settings)
        summary = await run_global_scheduled_agents_sweep(sessions, keyring, settings)
        if (
            summary.evaluated_agents
            or summary.decisions_created
            or summary.reviews_created
            or summary.errors
        ):
            log.info(
                "worker_ai_agent_sweep_done",
                evaluated=summary.evaluated_agents,
                decisions=summary.decisions_created,
                reviews=summary.reviews_created,
                errors=summary.errors,
            )

    await _timed_job("async_jobs", _drain_jobs)
    await _timed_job("ai_agent_scheduler", _sweep_ai_agents)
    await _timed_job("resolve_predictions", _score_predictions)
    await _timed_job("gap_repair", _repair_gaps)
    await _timed_job("studio_monitoring", _monitor_studio_deployments)
    await _timed_job("retention_cleanup", _cleanup)


async def _worker_heartbeat(stop: asyncio.Event) -> None:
    redis = get_redis()
    while not stop.is_set():
        try:
            await redis.set(WORKER_HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=20)
        except Exception as exc:
            log.debug("worker_heartbeat_failed", error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass


async def _job_consumer_loop(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    stop: asyncio.Event,
) -> None:
    """Fast background consumer waking immediately via Redis ``BLPOP`` (2s DB fallback)."""
    redis = get_redis()
    while not stop.is_set():
        try:
            await process_pending_jobs(sessions, settings)
        except Exception as exc:
            log.error("worker_job_consumer_failed", error=repr(exc))
        if stop.is_set():
            break
        try:
            # Keep BLPOP timeout (1s) strictly below Redis socket_timeout (2.0s)
            await redis.blpop([WORKER_JOB_QUEUE_KEY], timeout=1)
        except Exception:
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except TimeoutError:
                pass


async def run_worker(settings: Settings, stop: asyncio.Event) -> None:
    spec = get_spec(settings.md_exchange)
    sessions = get_sessionmaker()
    adapter = spec.market_data()
    backfiller = Backfiller(adapter, sessions, spec.id)

    WORKER_UP.set(1)
    hb_task = asyncio.create_task(_worker_heartbeat(stop), name="worker-heartbeat")
    jobs_task = asyncio.create_task(
        _job_consumer_loop(settings, sessions, stop), name="worker-jobs"
    )
    try:
        while not stop.is_set():
            await run_maintenance_cycle(settings, sessions, backfiller=backfiller)
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_interval_s)
            except TimeoutError:
                pass
    finally:
        WORKER_UP.set(0)
        stop.set()
        await asyncio.gather(hb_task, jobs_task, return_exceptions=True)
        await adapter.close()


async def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    start_http_server(settings.worker_metrics_port)
    log.info(
        "worker_starting",
        env=settings.app_env.value,
        interval_s=settings.worker_interval_s,
        metrics_port=settings.worker_metrics_port,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    code = 0
    try:
        await run_worker(settings, stop)
    except Exception as exc:
        log.error("worker_crashed", error=repr(exc))
        code = 1
    finally:
        await close_redis()
        await dispose_engine()
        log.info("worker_stopped", exit_code=code)
    return code
