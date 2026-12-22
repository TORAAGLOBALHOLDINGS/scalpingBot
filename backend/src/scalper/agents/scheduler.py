"""Event-driven, candle-deduplicated background AI Agent Scheduler.

Safety & performance invariants:
1. Never executes on raw market ticks: evaluates enabled Gold/Spot/Intelligence/Strategy agents
   strictly once per newly closed candle (``is_closed=True``) on ``(agent_id, symbol, timeframe)``
   and respects ``analysis_frequency_seconds`` plus daily/monthly USD spend caps.
2. Never autonomously places orders: actionable proposals from ``paper`` or ``live`` agents enter
   ``ai_trade_decisions`` with ``approval_status='pending'`` awaiting human confirmation in the
   Trade Approval Gateway.
3. Automatically synchronizes ``TradeJournalEntry`` rows and runs enabled ``trade_review`` agents
   on unreviewed closed trades (advisory only; never mutates live strategy parameters).
"""

from __future__ import annotations

import asyncio
import signal
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.agents.context_builder import MarketDataUnavailableError
from scalper.agents.journal_service import TradeJournalService
from scalper.agents.orchestrator import AgentOrchestrator, AgentThrottledError
from scalper.ai_providers.base import (
    AIProviderBudgetExceededError,
    AIProviderError,
    AIProviderNotConfiguredError,
)
from scalper.ai_providers.service import AIProviderService
from scalper.core.config import Settings, get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.logging import configure_logging, get_logger
from scalper.core.redis import close_redis
from scalper.db.models.ai_agents import (
    AIAgent,
    AIAgentRun,
    AIProviderCredential,
    TradeJournalEntry,
)
from scalper.db.models.identity import User
from scalper.db.models.market import Candle as DbCandle
from scalper.security.crypto import KeyRing

log = get_logger("agents.scheduler")


@dataclass
class ScheduledSweepSummary:
    evaluated_agents: int = 0
    decisions_created: int = 0
    reviews_created: int = 0
    skipped_deduplicated_or_cooldown: int = 0
    skipped_missing_data_or_credentials: int = 0
    errors: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "evaluated_agents": self.evaluated_agents,
            "decisions_created": self.decisions_created,
            "reviews_created": self.reviews_created,
            "skipped_deduplicated_or_cooldown": self.skipped_deduplicated_or_cooldown,
            "skipped_missing_data_or_credentials": self.skipped_missing_data_or_credentials,
            "errors": self.errors,
            "events": list(self.events),
        }


async def _latest_closed_candle(
    db: AsyncSession,
    *,
    symbol: str,
    timeframe: str,
    as_of: datetime,
) -> DbCandle | None:
    norm = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
    return (
        (
            await db.execute(
                select(DbCandle)
                .where(
                    DbCandle.symbol == norm,
                    DbCandle.interval == timeframe,
                    DbCandle.is_closed.is_(True),
                    DbCandle.close_time <= as_of,
                )
                .order_by(desc(DbCandle.open_time))
                .limit(1)
            )
        )
        .scalars()
        .first()
    )


async def _is_candle_already_evaluated(
    db: AsyncSession,
    *,
    agent_id: uuid.UUID,
    symbol: str,
    timeframe: str,
    candle_open_iso: str,
    candle_close_time: datetime,
) -> bool:
    last_run = (
        (
            await db.execute(
                select(AIAgentRun)
                .where(
                    AIAgentRun.agent_id == agent_id,
                    AIAgentRun.symbol == symbol,
                    AIAgentRun.timeframe == timeframe,
                    AIAgentRun.status == "succeeded",
                )
                .order_by(desc(AIAgentRun.created_at))
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if last_run is None:
        return False
    prev_iso = str((last_run.context_summary or {}).get("scheduled_candle_open_time") or "")
    if prev_iso == candle_open_iso:
        return True
    created = (
        last_run.created_at.astimezone(UTC)
        if last_run.created_at.tzinfo
        else last_run.created_at.replace(tzinfo=UTC)
    )
    close_utc = (
        candle_close_time.astimezone(UTC)
        if candle_close_time.tzinfo
        else candle_close_time.replace(tzinfo=UTC)
    )
    return created >= close_utc


async def run_user_scheduled_agents_sweep(
    db: AsyncSession,
    orchestrator: AgentOrchestrator,
    user: User,
    *,
    now: datetime | None = None,
    max_reviews_per_agent: int = 2,
) -> ScheduledSweepSummary:
    """Evaluate all enabled agents for ``user`` with strict candle-close deduplication."""
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    summary = ScheduledSweepSummary()

    journal_svc = TradeJournalService(db)
    await journal_svc.sync_user_trade_journal(user)

    enabled_agents = list(
        (
            await db.execute(
                select(AIAgent)
                .where(AIAgent.user_id == user.id, AIAgent.enabled.is_(True))
                .order_by(AIAgent.created_at.asc())
            )
        ).scalars()
    )
    if not enabled_agents:
        return summary

    active_providers = {
        str(p)
        for p in (
            await db.execute(
                select(AIProviderCredential.provider).where(
                    AIProviderCredential.user_id == user.id,
                    AIProviderCredential.revoked_at.is_(None),
                )
            )
        ).scalars()
    }

    for agent in enabled_agents:
        if agent.provider not in active_providers:
            summary.skipped_missing_data_or_credentials += 1
            summary.events.append(
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "status": "skipped_no_provider_credential",
                }
            )
            continue

        if agent.agent_type == "options_trading" and orchestrator.options_context_provider is None:
            summary.skipped_missing_data_or_credentials += 1
            summary.events.append(
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "status": "skipped_options_context_unavailable",
                }
            )
            continue

        if agent.agent_type == "trade_review":
            unreviewed = list(
                (
                    await db.execute(
                        select(TradeJournalEntry)
                        .where(
                            TradeJournalEntry.user_id == user.id,
                            TradeJournalEntry.review_id.is_(None),
                        )
                        .order_by(desc(TradeJournalEntry.exit_time))
                        .limit(max_reviews_per_agent)
                    )
                ).scalars()
            )
            if not unreviewed:
                summary.skipped_deduplicated_or_cooldown += 1
                summary.events.append(
                    {
                        "agent_id": str(agent.id),
                        "agent_name": agent.name,
                        "status": "skipped_no_unreviewed_trades",
                    }
                )
                continue
            for j_entry in unreviewed:
                try:
                    _, rev, _ = await journal_svc.generate_review(
                        user,
                        j_entry.id,
                        orchestrator,
                        agent_id=agent.id,
                        now=ref_now,
                    )
                    summary.evaluated_agents += 1
                    summary.reviews_created += 1
                    summary.events.append(
                        {
                            "agent_id": str(agent.id),
                            "agent_name": agent.name,
                            "status": "review_created",
                            "review_id": str(rev.id),
                            "symbol": j_entry.symbol,
                        }
                    )
                except (AgentThrottledError, AIProviderBudgetExceededError) as exc:
                    summary.skipped_deduplicated_or_cooldown += 1
                    summary.events.append(
                        {
                            "agent_id": str(agent.id),
                            "agent_name": agent.name,
                            "status": "throttled_or_budget_capped",
                            "detail": str(exc),
                        }
                    )
                    break
                except (AIProviderNotConfiguredError, AIProviderError) as exc:
                    summary.errors += 1
                    summary.events.append(
                        {
                            "agent_id": str(agent.id),
                            "agent_name": agent.name,
                            "status": "provider_error",
                            "detail": str(exc),
                        }
                    )
                    break
            continue

        raw_sym = (
            str(agent.supported_instruments[0])
            if agent.supported_instruments
            else ("SPY" if agent.agent_type == "options_trading" else "XAU/USD")
        )
        sym = "XAU/USD" if raw_sym.strip().upper() == "XAUUSD" else raw_sym.strip().upper()
        tf = str(agent.supported_timeframes[0]) if agent.supported_timeframes else "5m"

        candle_open_iso: str | None = None
        if agent.agent_type != "options_trading":
            latest_bar = await _latest_closed_candle(db, symbol=sym, timeframe=tf, as_of=ref_now)
            if latest_bar is None:
                summary.skipped_missing_data_or_credentials += 1
                summary.events.append(
                    {
                        "agent_id": str(agent.id),
                        "agent_name": agent.name,
                        "symbol": sym,
                        "timeframe": tf,
                        "status": "skipped_no_closed_candles",
                    }
                )
                continue
            candle_open_iso = latest_bar.open_time.astimezone(UTC).isoformat()
            already_ran = await _is_candle_already_evaluated(
                db,
                agent_id=agent.id,
                symbol=sym,
                timeframe=tf,
                candle_open_iso=candle_open_iso,
                candle_close_time=latest_bar.close_time,
            )
            if already_ran:
                summary.skipped_deduplicated_or_cooldown += 1
                summary.events.append(
                    {
                        "agent_id": str(agent.id),
                        "agent_name": agent.name,
                        "symbol": sym,
                        "timeframe": tf,
                        "candle_open_time": candle_open_iso,
                        "status": "deduplicated_same_candle",
                    }
                )
                continue

        try:
            outcome = await orchestrator.run_agent_analysis(
                user,
                agent.id,
                symbol=sym,
                timeframe=tf,
                trigger_type="candle_close",
                now=ref_now,
            )
            if candle_open_iso is not None:
                outcome.run.context_summary = {
                    **dict(outcome.run.context_summary or {}),
                    "scheduled_candle_open_time": candle_open_iso,
                }
                await db.flush()
            summary.evaluated_agents += 1
            if outcome.decision is not None:
                summary.decisions_created += 1
            summary.events.append(
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "symbol": sym,
                    "timeframe": tf,
                    "status": "evaluated",
                    "run_id": str(outcome.run.id),
                    "decision_id": str(outcome.decision.id) if outcome.decision else None,
                    "approval_status": (
                        outcome.decision.approval_status if outcome.decision else None
                    ),
                }
            )
        except (AgentThrottledError, AIProviderBudgetExceededError) as exc:
            summary.skipped_deduplicated_or_cooldown += 1
            summary.events.append(
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "symbol": sym,
                    "status": "throttled_or_budget_capped",
                    "detail": str(exc),
                }
            )
        except MarketDataUnavailableError:
            summary.skipped_missing_data_or_credentials += 1
            summary.events.append(
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "symbol": sym,
                    "status": "skipped_market_data_unavailable",
                }
            )
        except (AIProviderNotConfiguredError, AIProviderError) as exc:
            summary.errors += 1
            summary.events.append(
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "symbol": sym,
                    "status": "provider_error",
                    "detail": str(exc),
                }
            )

    return summary


async def run_global_scheduled_agents_sweep(
    sessions: async_sessionmaker[AsyncSession],
    keyring: KeyRing,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> ScheduledSweepSummary:
    """Bounded-concurrency sweep across all users with at least one enabled ``AIAgent``."""
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    async with sessions() as db:
        user_ids = list(
            (
                await db.execute(
                    select(AIAgent.user_id).where(AIAgent.enabled.is_(True)).distinct()
                )
            ).scalars()
        )
    if not user_ids:
        return ScheduledSweepSummary()

    sem = asyncio.Semaphore(max(1, settings.ai_agent_max_concurrency))
    aggregate = ScheduledSweepSummary()

    async def _run_for_uid(uid: uuid.UUID) -> ScheduledSweepSummary:
        async with sem, sessions() as user_db:
            u = (await user_db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
            if u is None:
                return ScheduledSweepSummary()
            orch = AgentOrchestrator(
                user_db,
                AIProviderService(user_db, keyring),
                live_trading_enabled=settings.live_trading_enabled,
                options_live_trading_enabled=settings.options_live_trading_enabled,
            )
            res = await run_user_scheduled_agents_sweep(user_db, orch, u, now=ref_now)
            await user_db.commit()
            return res

    per_user = await asyncio.gather(
        *(_run_for_uid(uid) for uid in user_ids),
        return_exceptions=True,
    )
    for item in per_user:
        if isinstance(item, BaseException):
            aggregate.errors += 1
            log.error("scheduled_agent_user_sweep_failed", error=repr(item))
            continue
        aggregate.evaluated_agents += item.evaluated_agents
        aggregate.decisions_created += item.decisions_created
        aggregate.reviews_created += item.reviews_created
        aggregate.skipped_deduplicated_or_cooldown += item.skipped_deduplicated_or_cooldown
        aggregate.skipped_missing_data_or_credentials += item.skipped_missing_data_or_credentials
        aggregate.errors += item.errors
        aggregate.events.extend(item.events)
    return aggregate


async def run_scheduler_loop(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    keyring: KeyRing,
    stop: asyncio.Event,
) -> None:
    """Periodic non-blocking background scheduler loop."""
    log.info(
        "ai_agent_scheduler_started",
        interval_s=settings.ai_agent_sweep_interval_s,
        max_concurrency=settings.ai_agent_max_concurrency,
    )
    while not stop.is_set():
        try:
            summary = await run_global_scheduled_agents_sweep(sessions, keyring, settings)
            if (
                summary.evaluated_agents
                or summary.decisions_created
                or summary.reviews_created
                or summary.errors
            ):
                log.info(
                    "ai_agent_scheduler_sweep_complete",
                    evaluated=summary.evaluated_agents,
                    decisions=summary.decisions_created,
                    reviews=summary.reviews_created,
                    errors=summary.errors,
                )
        except Exception as exc:
            log.error("ai_agent_scheduler_cycle_failed", error=repr(exc))
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.ai_agent_sweep_interval_s)
        except TimeoutError:
            pass
    log.info("ai_agent_scheduler_stopped")


async def _cli_main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    keyring = KeyRing.from_settings(settings)
    sessions = get_sessionmaker()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        await run_scheduler_loop(settings, sessions, keyring, stop)
    finally:
        await close_redis()
        await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_cli_main()))
