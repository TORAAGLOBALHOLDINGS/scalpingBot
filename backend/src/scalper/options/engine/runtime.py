"""Options Trading Engine runtime (`python -m scalper.options.engine`).

Runs in its own hardened container (`options-engine`, health/metrics port 9102) so options
strategy evaluation, position exit management, paper working-order fills, and quote streaming
are operationally isolated from the scalping `engine` container."""

from __future__ import annotations

import asyncio
import signal
from datetime import UTC, datetime
from decimal import Decimal

from prometheus_client import Counter, Gauge, start_http_server
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.config import Settings, get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.logging import configure_logging, get_logger
from scalper.db.models.identity import User
from scalper.options.brokers.registry import build_broker_adapter
from scalper.options.domain.enums import (
    OptionsOrderAction,
    OptionsPositionStatus,
    OptionsTradingMode,
)
from scalper.options.marketdata.quotes import OptionsQuoteCache, get_options_quote_cache
from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
from scalper.options.persistence.models import (
    OptionsPosition,
    OptionsStrategy,
    OptionsStrategyVersion,
)
from scalper.options.risk.exits import OpenOptionPositionView, evaluate_option_exit
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService
from scalper.options.services.overview import us_equity_options_session
from scalper.options.strategies.implementations import evaluate_strategy_bars
from scalper.security.crypto import KeyRing

log = get_logger("options.engine")

OPTIONS_ENGINE_TICKS = Counter(
    "scalper_options_engine_ticks_total",
    "Options engine loop iterations",
    ["session_state"],
)
OPTIONS_ENGINE_SIGNALS = Counter(
    "scalper_options_engine_signals_total",
    "Options strategy signals evaluated by options-engine",
    ["strategy_kind", "direction", "outcome"],
)
OPTIONS_ENGINE_EXITS = Counter(
    "scalper_options_engine_exits_total",
    "Automated options exit signals triggered",
    ["reason"],
)
OPTIONS_ENGINE_UP = Gauge(
    "scalper_options_engine_up",
    "1 when the dedicated options-engine loop is healthy",
)


async def run_options_engine_cycle(
    db: AsyncSession,
    settings: Settings,
    cache: OptionsQuoteCache,
    *,
    refresh_live_quotes: bool = True,
    now: datetime | None = None,
) -> dict[str, int]:
    """Single deterministic cycle of the Options Engine across users with active options state."""
    ts = now or datetime.now(UTC)
    session_state = us_equity_options_session(ts)
    OPTIONS_ENGINE_TICKS.labels(session_state=session_state).inc()

    keyring = KeyRing.from_settings(settings)
    preview_secret = derive_preview_secret(settings.jwt_secret.get_secret_value())

    # Identify users with open positions OR enabled paper strategies
    strat_users = set(
        (
            await db.execute(
                select(OptionsStrategy.user_id).where(OptionsStrategy.enabled_paper.is_(True))
            )
        ).scalars()
    )
    pos_users = set(
        (
            await db.execute(
                select(OptionsPosition.user_id).where(
                    OptionsPosition.status == OptionsPositionStatus.OPEN
                )
            )
        ).scalars()
    )
    user_ids = strat_users | pos_users
    stats = {"users": len(user_ids), "exits_submitted": 0, "signals": 0, "entries_submitted": 0}
    if not user_ids:
        return stats

    for uid in user_ids:
        user = await db.get(User, uid)
        if user is None:
            continue
        brok = OptionsBrokerageService(db, keyring, build_broker_adapter)
        cfg = OptionsConfigService(db)
        mr = OptionsMarketAndRiskService(
            db,
            brok,
            cfg,
            quote_cache=cache,
            server_live_enabled=settings.options_live_trading_enabled,
        )
        oms = OptionsOrderManager(
            db,
            brok,
            cfg,
            preview_secret=preview_secret,
            quote_cache=cache,
            server_live_enabled=settings.options_live_trading_enabled,
        )
        prof = await cfg.get_default_profile(user)

        # Refresh live DXLink scanner bars & archive ATM chain quotes during market open
        if session_state == "open" and refresh_live_quotes:
            await mr.scan_watchlist(user, refresh_live=True, collect_timeout_s=1.8)
            active_syms: list[str] = []
            for p_open in (
                await db.execute(
                    select(OptionsPosition.underlying_symbol).where(
                        OptionsPosition.user_id == user.id,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars():
                s = str(p_open).upper()
                if s not in active_syms:
                    active_syms.append(s)
            for st_syms in (
                await db.execute(
                    select(OptionsStrategy.underlyings).where(
                        OptionsStrategy.user_id == user.id,
                        OptionsStrategy.enabled_paper.is_(True),
                    )
                )
            ).scalars():
                for raw_s in st_syms or []:
                    s = str(raw_s).upper()
                    if s not in active_syms:
                        active_syms.append(s)
            for sym in active_syms[:3]:
                try:
                    await mr.explore_chain(user, sym, refresh_live=True, collect_timeout_s=1.4)
                except Exception as exc:
                    log.warning(
                        "options_engine_chain_archive_degraded",
                        symbol=sym,
                        error=str(exc)[:160],
                    )

        # Progress working paper orders & contract expirations
        await oms.paper_broker.evaluate_working_orders(db, user.id, prof, cache, now=ts)
        await oms.paper_broker.expire_positions(db, user.id, prof, cache, now=ts)

        # 1. Exit management on open PAPER positions (always active regardless of strategy toggle!)
        open_positions = list(
            (
                await db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user.id,
                        OptionsPosition.trading_mode == OptionsTradingMode.PAPER,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        for pos in open_positions:
            oq = cache.get_option_quote(pos.occ_symbol)
            uq = cache.get_underlying_quote(pos.underlying_symbol)
            view = OpenOptionPositionView(
                occ_symbol=pos.occ_symbol,
                underlying_symbol=pos.underlying_symbol,
                right=pos.option_right,
                quantity=pos.quantity,
                entry_price=pos.avg_entry_price,
                opened_at=pos.opened_at,
                profit_target_pct=pos.profit_target_pct,
                stop_threshold_pct=pos.stop_threshold_pct,
                underlying_invalidation_price=pos.underlying_invalidation_price,
                max_hold_minutes=pos.max_hold_minutes,
            )
            exit_sig = evaluate_option_exit(
                view,
                current_bid=oq.bid if oq is not None else None,
                underlying_price=uq.mark if uq is not None else None,
                now=ts,
                allow_overnight=prof.allow_overnight,
                force_exit_time=prof.force_exit_time,
                timezone=prof.timezone,
            )
            if exit_sig is not None:
                try:
                    await oms.close_position(
                        user,
                        pos.id,
                        limit_price=exit_sig.limit_price,
                        quantity=exit_sig.quantity,
                        now=ts,
                    )
                    OPTIONS_ENGINE_EXITS.labels(reason=exit_sig.reason.value).inc()
                    stats["exits_submitted"] += 1
                except Exception as exc:
                    log.warning(
                        "options_engine_exit_failed",
                        occ=pos.occ_symbol,
                        reason=exit_sig.reason.value,
                        error=str(exc)[:160],
                    )

        # 2. Automated PAPER strategy signal -> Contract Selector -> 13-Check Risk -> Paper Order
        if session_state != "open":
            continue

        enabled_strats = list(
            (
                await db.execute(
                    select(OptionsStrategy).where(
                        OptionsStrategy.user_id == user.id,
                        OptionsStrategy.enabled_paper.is_(True),
                    )
                )
            ).scalars()
        )
        for strat in enabled_strats:
            ver = (
                await db.execute(
                    select(OptionsStrategyVersion).where(
                        OptionsStrategyVersion.strategy_id == strat.id,
                        OptionsStrategyVersion.version == strat.active_version,
                    )
                )
            ).scalar_one_or_none()
            if ver is None:
                continue

            exit_rules = ver.exit_rules or {}
            tp_pct = Decimal(str(exit_rules.get("profit_target_pct", "25")))
            sl_pct = Decimal(str(exit_rules.get("stop_threshold_pct", "30")))
            hold_m = int(exit_rules.get("max_hold_minutes", 120))

            for sym in strat.underlyings:
                bars = cache.get_bars(str(sym), strat.timeframe) or cache.get_bars(str(sym), "5m")
                cand = evaluate_strategy_bars(
                    strat.strategy_kind,
                    str(sym),
                    bars,
                    ver.parameters,
                    timezone=prof.timezone,
                )
                if cand is None:
                    continue
                stats["signals"] += 1

                # Rank eligible contracts via Contract Selection Engine (enforces Risk Engine!)
                rank_rep = await mr.rank_contracts_for_underlying(
                    user,
                    underlying=cand.underlying_symbol,
                    desired_right=cand.direction,
                    signal_quality=cand.signal_quality,
                    planned_stop_loss_pct=sl_pct,
                    refresh_live=refresh_live_quotes,
                    top_n=3,
                )
                if not rank_rep.ranked:
                    OPTIONS_ENGINE_SIGNALS.labels(
                        strategy_kind=strat.strategy_kind.value,
                        direction=cand.direction.value,
                        outcome="no_eligible_contract",
                    ).inc()
                    continue

                top = rank_rep.ranked[0]
                if top.leg.ask is None or top.leg.ask <= 0:
                    continue

                prev = await oms.preview_order(
                    user,
                    occ_symbol=top.leg.occ_symbol,
                    action=OptionsOrderAction.BUY_TO_OPEN.value,
                    quantity=1,
                    limit_price=top.leg.ask,
                    planned_stop_loss_pct=sl_pct,
                    now=ts,
                )
                if not prev.decision.approved or prev.preview_token is None:
                    OPTIONS_ENGINE_SIGNALS.labels(
                        strategy_kind=strat.strategy_kind.value,
                        direction=cand.direction.value,
                        outcome="risk_rejected",
                    ).inc()
                    continue

                idem = f"auto-{strat.id}-{top.leg.occ_symbol}-{ts.strftime('%Y%m%d%H%M')}"
                await oms.submit_order(
                    user,
                    occ_symbol=top.leg.occ_symbol,
                    action=OptionsOrderAction.BUY_TO_OPEN.value,
                    quantity=1,
                    limit_price=top.leg.ask,
                    idempotency_key=idem,
                    preview_token=prev.preview_token,
                    confirmed=True,  # Paper-only loop (live is never auto-triggered here!)
                    strategy_id=strat.id,
                    profit_target_pct=tp_pct,
                    stop_threshold_pct=sl_pct,
                    underlying_invalidation_price=cand.invalidation_price,
                    max_hold_minutes=hold_m,
                    now=ts,
                )
                OPTIONS_ENGINE_SIGNALS.labels(
                    strategy_kind=strat.strategy_kind.value,
                    direction=cand.direction.value,
                    outcome="paper_order_submitted",
                ).inc()
                stats["entries_submitted"] += 1

        await db.commit()

    return stats


async def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    start_http_server(9103, addr="0.0.0.0")  # noqa: S104 - container metrics/healthcheck port
    OPTIONS_ENGINE_UP.set(1)
    log.info(
        "options_engine_started",
        metrics_port=9103,
        options_live_enabled=settings.options_live_trading_enabled,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:  # pragma: no cover
            pass

    sm = get_sessionmaker()
    cache = get_options_quote_cache()
    try:
        while not stop_event.is_set():
            try:
                async with sm() as db:
                    await run_options_engine_cycle(db, settings, cache, refresh_live_quotes=True)
            except Exception as exc:
                log.exception("options_engine_cycle_error", error=str(exc)[:200])
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=15.0)
            except TimeoutError:
                continue
    finally:
        OPTIONS_ENGINE_UP.set(0)
        await dispose_engine()
        log.info("options_engine_stopped")
    return 0
