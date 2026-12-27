"""Options Trading Engine runtime (`python -m scalper.options.engine`).

Runs in its own hardened container (`options-engine`, health/metrics port 9103) so options
strategy evaluation, position exit management, paper working-order fills, persistent DXLink
quote streaming, Redis `options:md:*` publishing, and paper-deployed ML signal scoring are
operationally isolated from the scalping `engine` container."""

from __future__ import annotations

import asyncio
import signal
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from prometheus_client import Counter, Gauge, start_http_server
from redis.asyncio import Redis
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.core.config import Settings, get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.errors import AppError
from scalper.core.logging import configure_logging, get_logger
from scalper.core.redis import close_redis, get_redis
from scalper.db.models.identity import User
from scalper.options.brokers.base import QuoteStreamToken
from scalper.options.brokers.registry import build_broker_adapter
from scalper.options.brokers.tastytrade.account_streamer import (
    AccountStreamerEvent,
    AccountStreamSession,
    PersistentAccountStreamer,
)
from scalper.options.brokers.tastytrade.adapter import TastytradeAdapter
from scalper.options.brokers.tastytrade.dxlink import PersistentDxlinkStreamer
from scalper.options.domain.enums import (
    OptionsAccountStatus,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsPositionStatus,
    OptionsTradingMode,
)
from scalper.options.marketdata.bar_store import (
    load_underlying_bars,
    upsert_underlying_bars,
)
from scalper.options.marketdata.quotes import (
    OptionsQuoteCache,
    UnderlyingBar,
    get_options_quote_cache,
)
from scalper.options.marketdata.redis_bus import (
    publish_options_ml_health_to_redis,
    publish_options_quotes_to_redis,
    publish_options_reconcile_status_to_redis,
    read_options_reconcile_status_from_redis,
)
from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
from scalper.options.oms.state_machine import WORKING_ORDER_STATUSES
from scalper.options.persistence.models import (
    OptionsBrokerageAccount,
    OptionsContract,
    OptionsMlModel,
    OptionsModelDeployment,
    OptionsOrder,
    OptionsPerformanceSnapshot,
    OptionsPosition,
    OptionsSignal,
    OptionsStrategy,
    OptionsStrategyVersion,
)
from scalper.options.research.ml import predict_options_model_score
from scalper.options.research.monitoring import (
    OptionsMlHealthReport,
    evaluate_options_model_health,
)
from scalper.options.research.service import collect_realized_ml_signal_outcomes
from scalper.options.risk.engine import (
    OptionsPortfolioState,
    OptionsRiskLimits,
)
from scalper.options.risk.exits import OpenOptionPositionView, evaluate_option_exit
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.digest import (
    has_digest_for_date,
    run_options_post_close_digest,
)
from scalper.options.services.journal_and_analytics import (
    OptionsJournalAndAnalyticsService,
    should_run_post_market_rollup,
)
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService
from scalper.options.services.overview import us_equity_options_session
from scalper.options.strategies.base import OptionsStrategySignalCandidate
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
OPTIONS_DXLINK_STREAMER_UP = Gauge(
    "scalper_options_dxlink_streamer_up",
    "1 when the persistent DXLink WebSocket feed in options-engine is actively streaming",
)
OPTIONS_ACCOUNT_STREAMER_UP = Gauge(
    "scalper_options_account_streamer_up",
    "1 when the tastytrade Account Streamer WebSocket in options-engine is connected",
)
OPTIONS_ACCOUNT_STREAMER_EVENTS = Counter(
    "scalper_options_account_streamer_events_total",
    "tastytrade Account Streamer push notifications received",
    ["event_type"],
)
OPTIONS_RECONCILE_RUNS = Counter(
    "scalper_options_reconcile_runs_total",
    "Automated Options broker reconciliation sweeps",
    ["outcome"],
)
OPTIONS_POSITION_DISCREPANCIES = Gauge(
    "scalper_options_position_discrepancies",
    "Current count of live options position discrepancies between local ledger and broker",
)
OPTIONS_UNRESOLVED_UNKNOWN_ORDERS = Gauge(
    "scalper_options_unresolved_unknown_orders",
    "Current count of unresolved UNKNOWN live options orders",
)
OPTIONS_ML_MAX_FEATURE_PSI = Gauge(
    "scalper_options_ml_max_feature_psi",
    "Max feature Population Stability Index (PSI) for active Options ML deployments",
    ["model_id", "model_name"],
)
OPTIONS_ML_PREDICTION_PSI = Gauge(
    "scalper_options_ml_prediction_psi",
    "Predicted probability Population Stability Index (PSI) for active Options ML deployments",
    ["model_id", "model_name"],
)
OPTIONS_ML_REALIZED_BRIER = Gauge(
    "scalper_options_ml_realized_brier",
    "Realized Brier calibration score for active Options ML deployments",
    ["model_id", "model_name"],
)
OPTIONS_ML_FALLBACK_ACTIVE = Gauge(
    "scalper_options_ml_fallback_active",
    "1 when active Options ML deployment automatically fell back to rule-only scoring",
    ["model_id", "model_name"],
)
OPTIONS_ML_FALLBACK_EVENTS = Counter(
    "scalper_options_ml_fallback_events_total",
    "Options strategy signals evaluated under automatic rule-only ML fallback",
    ["strategy_kind"],
)
OPTIONS_POST_CLOSE_DIGESTS = Counter(
    "scalper_options_post_close_digests_total",
    "Automated 16:05 ET / 13:05 ET post-close RTH readiness & tournament digests",
    ["outcome"],
)
OPTIONS_UNDERLYING_BARS_ARCHIVED = Counter(
    "scalper_options_underlying_bars_archived_total",
    "Underlying 5m OHLCV+volume bars archived to options_underlying_bars",
)


def _portfolio_entry_block_reason(
    pf: OptionsPortfolioState, limits: OptionsRiskLimits
) -> str | None:
    if pf.kill_switch_active:
        return "kill_switch_active"
    if pf.daily_realized_pnl <= -limits.max_daily_loss:
        return "daily_loss_limit_reached"
    if pf.consecutive_losses >= limits.max_consecutive_losses:
        return "max_consecutive_losses_reached"
    if pf.open_positions_count >= limits.max_open_positions:
        return "max_open_positions_reached"
    eff_max_trades = limits.effective_max_trades_per_day(pf.trading_mode)
    if pf.trades_today >= eff_max_trades:
        return f"max_trades_per_day_reached({pf.trades_today}/{eff_max_trades})"
    return None


async def _sync_streamer_subscriptions_for_user(
    db: AsyncSession,
    user: User,
    cfg: OptionsConfigService,
    streamer: PersistentDxlinkStreamer,
    *,
    now: datetime,
) -> None:
    watchlist = await cfg.get_watchlist(user)
    underlyings: list[str] = [s.upper() for s in watchlist]
    for st_syms in (
        await db.execute(
            select(OptionsStrategy.underlyings).where(
                OptionsStrategy.user_id == user.id,
                OptionsStrategy.enabled_paper.is_(True),
            )
        )
    ).scalars():
        for raw_s in st_syms or []:
            su = str(raw_s).upper()
            if su not in underlyings:
                underlyings.append(su)

    open_occs = list(
        (
            await db.execute(
                select(OptionsPosition.occ_symbol).where(
                    OptionsPosition.user_id == user.id,
                    OptionsPosition.status == OptionsPositionStatus.OPEN,
                )
            )
        ).scalars()
    )
    held_opt_map: dict[str, str] = {}
    if open_occs:
        for ct in (
            await db.execute(
                select(OptionsContract).where(OptionsContract.occ_symbol.in_(open_occs))
            )
        ).scalars():
            if ct.streamer_symbol:
                held_opt_map[ct.streamer_symbol] = ct.occ_symbol
            if ct.underlying_symbol.upper() not in underlyings:
                underlyings.append(ct.underlying_symbol.upper())

    from_ms = int((now - timedelta(days=5)).timestamp() * 1000)
    candles = [(sym, "5m", from_ms) for sym in underlyings]
    streamer.set_subscriptions(
        underlying_symbols=underlyings,
        option_streamer_to_occ=held_opt_map if held_opt_map else None,
        candle_symbols=candles,
    )


async def run_options_engine_cycle(
    db: AsyncSession,
    settings: Settings,
    cache: OptionsQuoteCache,
    *,
    streamer: PersistentDxlinkStreamer | None = None,
    account_streamer: PersistentAccountStreamer | None = None,
    redis: Redis | None = None,
    refresh_live_quotes: bool = True,
    reconcile_brokers: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Single deterministic cycle of the Options Engine across users with active options state."""
    ts = now or datetime.now(UTC)
    session_state = us_equity_options_session(ts)
    OPTIONS_ENGINE_TICKS.labels(session_state=session_state).inc()

    keyring = KeyRing.from_settings(settings)
    preview_secret = derive_preview_secret(settings.jwt_secret.get_secret_value())

    # Identify users with open positions, enabled strategies, OR active brokerages
    strat_users = set(
        (
            await db.execute(
                select(OptionsStrategy.user_id).where(
                    or_(
                        OptionsStrategy.enabled_paper.is_(True),
                        OptionsStrategy.enabled_live.is_(True),
                    )
                )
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
    broker_users = (
        set(
            (
                await db.execute(
                    select(OptionsBrokerageAccount.user_id).where(
                        OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE
                    )
                )
            ).scalars()
        )
        if (streamer is not None or reconcile_brokers)
        else set()
    )
    trading_user_ids = strat_users | pos_users
    all_user_ids = trading_user_ids | broker_users
    stats = {
        "users": len(trading_user_ids),
        "exits_submitted": 0,
        "signals": 0,
        "ml_vetoed": 0,
        "entries_submitted": 0,
    }
    recon_orders_checked = 0
    recon_unknown_resolved = 0
    recon_orders_updated = 0
    recon_unresolved_unknown = 0
    recon_positions_matched = 0
    recon_position_discrepancies = 0
    recon_executed = False

    if not all_user_ids:
        return stats

    for uid in all_user_ids:
        user = await db.get(User, uid)
        if user is None:
            continue
        brok = OptionsBrokerageService(db, keyring, build_broker_adapter)
        cfg = OptionsConfigService(db)

        if streamer is not None:
            await _sync_streamer_subscriptions_for_user(db, user, cfg, streamer, now=ts)

        if reconcile_brokers and uid in broker_users:
            try:
                oms_recon = OptionsOrderManager(
                    db,
                    brok,
                    cfg,
                    preview_secret=preview_secret,
                    quote_cache=cache,
                    live_executor=brok.build_live_executor(user),
                    server_live_enabled=settings.options_live_trading_enabled,
                )
                rep = await oms_recon.reconcile_with_broker(user, now=ts)
                recon_executed = True
                recon_orders_checked += rep.orders_checked
                recon_unknown_resolved += rep.unknown_orders_resolved
                recon_orders_updated += rep.orders_updated
                recon_unresolved_unknown += len(rep.unresolved_unknown_order_ids)
                recon_positions_matched += rep.positions_matched
                recon_position_discrepancies += len(rep.position_discrepancies)
                stats["reconciled_users"] = stats.get("reconciled_users", 0) + 1
                stats["orders_reconciled"] = stats.get("orders_reconciled", 0) + rep.orders_updated
                stats["position_discrepancies"] = stats.get("position_discrepancies", 0) + len(
                    rep.position_discrepancies
                )
                OPTIONS_RECONCILE_RUNS.labels(
                    outcome="discrepancy" if rep.position_discrepancies else "ok"
                ).inc()
            except Exception as exc:
                OPTIONS_RECONCILE_RUNS.labels(outcome="error").inc()
                log.warning(
                    "options_engine_reconcile_failed",
                    user_id=str(uid),
                    error=str(exc)[:180],
                )

        if uid not in trading_user_ids:
            continue

        def _discover_cb(opt_map: dict[str, str]) -> None:
            if streamer is not None:
                streamer.set_subscriptions(option_streamer_to_occ=opt_map)

        mr = OptionsMarketAndRiskService(
            db,
            brok,
            cfg,
            quote_cache=cache,
            redis=redis,
            on_option_streamers_discovered=_discover_cb if streamer is not None else None,
            server_live_enabled=settings.options_live_trading_enabled,
        )
        oms = OptionsOrderManager(
            db,
            brok,
            cfg,
            preview_secret=preview_secret,
            quote_cache=cache,
            live_executor=brok.build_live_executor(user),
            server_live_enabled=settings.options_live_trading_enabled,
        )
        prof = await cfg.get_default_profile(user)
        user_watchlist = await cfg.get_watchlist(user)
        cold_syms = [s for s in user_watchlist if not cache.get_bars(s, "5m")]
        if cold_syms:
            persisted_bars = await load_underlying_bars(
                db, cold_syms, timeframe="5m", start_dt=ts - timedelta(days=14)
            )
            for c_sym, c_list in persisted_bars.items():
                if c_list:
                    cache.put_bars(c_sym, "5m", c_list)

        # Refresh live DXLink scanner bars & archive ATM chain quotes during market open
        if session_state == "open" and refresh_live_quotes:
            if streamer is None or not streamer.is_streaming:
                await mr.scan_watchlist(user, refresh_live=True, collect_timeout_s=1.8)
            else:
                live_bars_batch = [
                    b for w_sym in user_watchlist for b in cache.get_bars(w_sym, "5m")[-24:]
                ]
                if live_bars_batch:
                    archived_cnt = await upsert_underlying_bars(
                        db, live_bars_batch, timeframe="5m", source="dxlink"
                    )
                    if archived_cnt > 0:
                        OPTIONS_UNDERLYING_BARS_ARCHIVED.inc(archived_cnt)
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
                        or_(
                            OptionsStrategy.enabled_paper.is_(True),
                            OptionsStrategy.enabled_live.is_(True),
                        ),
                    )
                )
            ).scalars():
                for raw_s in st_syms or []:
                    s = str(raw_s).upper()
                    if s not in active_syms:
                        active_syms.append(s)
            if active_syms:
                batch_sz = min(4, len(active_syms))
                offset = (int(ts.timestamp()) // 15) % len(active_syms)
                rotated_syms = [
                    active_syms[(offset + idx) % len(active_syms)] for idx in range(batch_sz)
                ]
            else:
                rotated_syms = []
            for sym in rotated_syms:
                try:
                    await mr.explore_chain(user, sym, refresh_live=True, collect_timeout_s=1.4)
                except Exception as exc:
                    log.warning(
                        "options_engine_chain_archive_degraded",
                        symbol=sym,
                        error=str(exc)[:160],
                    )

        # Progress working paper orders & contract expirations
        progressed_orders = await oms.paper_broker.evaluate_working_orders(
            db, user.id, prof, cache, now=ts
        )
        expired_positions = await oms.paper_broker.expire_positions(
            db, user.id, prof, cache, now=ts
        )
        if progressed_orders > 0 or expired_positions > 0:
            await db.commit()
            stats["working_orders_progressed"] = (
                stats.get("working_orders_progressed", 0) + progressed_orders
            )

        # 1. Exit management on open positions (active during RTH open regardless of strategy
        # toggle; skipped when exchange session is closed so stale post-close OPRA quotes never
        # spam rejected exit orders overnight)
        if session_state == "open":
            open_positions = list(
                (
                    await db.execute(
                        select(OptionsPosition).where(
                            OptionsPosition.user_id == user.id,
                            OptionsPosition.status == OptionsPositionStatus.OPEN,
                        )
                    )
                ).scalars()
            )
            working_close_symbols = set(
                (
                    await db.execute(
                        select(OptionsOrder.occ_symbol).where(
                            OptionsOrder.user_id == user.id,
                            OptionsOrder.action == OptionsOrderAction.SELL_TO_CLOSE,
                            OptionsOrder.status.in_(tuple(WORKING_ORDER_STATUSES)),
                        )
                    )
                ).scalars()
            )
            for pos in open_positions:
                if pos.occ_symbol in working_close_symbols:
                    stats["exits_already_working"] = stats.get("exits_already_working", 0) + 1
                    continue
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
                            close_reason=exit_sig.reason.value,
                            now=ts,
                        )
                        working_close_symbols.add(pos.occ_symbol)
                        OPTIONS_ENGINE_EXITS.labels(reason=exit_sig.reason.value).inc()
                        stats["exits_submitted"] += 1
                    except Exception as exc:
                        log.warning(
                            "options_engine_exit_failed",
                            occ=pos.occ_symbol,
                            reason=exit_sig.reason.value,
                            error=str(exc)[:160],
                        )

        # 1b. Automated 16:05 ET (or 13:05 ET early-close) daily performance snapshot & RTH digest
        due_rollup, snap_date = should_run_post_market_rollup(ts)
        if due_rollup:
            already_rolled = (
                await db.execute(
                    select(OptionsPerformanceSnapshot.id).where(
                        OptionsPerformanceSnapshot.user_id == user.id,
                        OptionsPerformanceSnapshot.trading_mode == OptionsTradingMode.PAPER,
                        OptionsPerformanceSnapshot.snapshot_date == snap_date,
                    )
                )
            ).scalar_one_or_none()
            if already_rolled is None:
                analytics = OptionsJournalAndAnalyticsService(db)
                await analytics.rollup_daily_performance_snapshot(
                    user,
                    prof,
                    mode=OptionsTradingMode.PAPER,
                    snapshot_date=snap_date,
                    quote_cache=cache,
                )
                stats["snapshots_rolled_up"] = stats.get("snapshots_rolled_up", 0) + 1
            if not has_digest_for_date(user, snap_date):
                try:
                    await run_options_post_close_digest(
                        db,
                        user,
                        settings,
                        cache=cache,
                        redis=redis,
                        session_date=snap_date,
                        send_email=True,
                        now=ts,
                    )
                    stats["digests_generated"] = stats.get("digests_generated", 0) + 1
                    OPTIONS_POST_CLOSE_DIGESTS.labels(outcome="ok").inc()
                except Exception as exc:
                    OPTIONS_POST_CLOSE_DIGESTS.labels(outcome="error").inc()
                    log.warning(
                        "options_engine_post_close_digest_failed",
                        user_id=str(uid),
                        error=str(exc)[:180],
                    )

        # 2. Automated strategy signal -> ML Scorer -> Selector -> 13-Check Risk -> Order
        if session_state != "open":
            continue

        limits = OptionsRiskLimits.from_profile_model(prof)
        pf, _ = await mr.build_portfolio_state(user, prof, now=ts)
        target_env = pf.trading_mode.value

        active_paper_ml = (
            await db.execute(
                select(OptionsMlModel)
                .join(
                    OptionsModelDeployment,
                    OptionsModelDeployment.model_id == OptionsMlModel.id,
                )
                .where(
                    OptionsModelDeployment.user_id == user.id,
                    OptionsModelDeployment.target_environment == target_env,
                    OptionsModelDeployment.active.is_(True),
                )
                .order_by(OptionsModelDeployment.deployed_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        strat_filter = (
            (
                OptionsStrategy.enabled_live.is_(True),
                OptionsStrategy.is_experimental.is_(False),
            )
            if pf.trading_mode is OptionsTradingMode.LIVE
            else (OptionsStrategy.enabled_paper.is_(True),)
        )
        enabled_strats = list(
            (
                await db.execute(
                    select(OptionsStrategy).where(
                        OptionsStrategy.user_id == user.id,
                        *strat_filter,
                    )
                )
            ).scalars()
        )

        ml_health: OptionsMlHealthReport | None = None
        if active_paper_ml is not None:
            eval_bars_map: dict[str, list[UnderlyingBar]] = {}
            watchlist_syms = await cfg.get_watchlist(user)
            cand_syms = list(
                dict.fromkeys(
                    [str(s).upper() for s in watchlist_syms]
                    + [str(s).upper() for st in enabled_strats for s in (st.underlyings or [])]
                )
            )
            for c_sym in cand_syms:
                c_bars = cache.get_bars(c_sym, "5m")
                if c_bars:
                    eval_bars_map[c_sym] = list(c_bars)
            realized_outcomes = await collect_realized_ml_signal_outcomes(
                db, user_id=user.id, model_id=active_paper_ml.id
            )
            ml_health = evaluate_options_model_health(
                model_id=str(active_paper_ml.id),
                model_name=active_paper_ml.name,
                model_version=active_paper_ml.version,
                task_type=active_paper_ml.task_type,
                oos_brier_baseline=float(active_paper_ml.oos_brier),
                artifact_json=dict(active_paper_ml.artifact_json or {}),
                bars_by_symbol=eval_bars_map,
                target_environment=OptionsTradingMode.PAPER.value,
                active=True,
                recent_signal_outcomes=realized_outcomes,
                now=ts,
            )
            mid_lbl = str(active_paper_ml.id)
            mname_lbl = active_paper_ml.name[:48]
            OPTIONS_ML_MAX_FEATURE_PSI.labels(model_id=mid_lbl, model_name=mname_lbl).set(
                ml_health.max_feature_psi
            )
            OPTIONS_ML_PREDICTION_PSI.labels(model_id=mid_lbl, model_name=mname_lbl).set(
                ml_health.prediction_psi
            )
            if ml_health.realized_brier is not None:
                OPTIONS_ML_REALIZED_BRIER.labels(model_id=mid_lbl, model_name=mname_lbl).set(
                    ml_health.realized_brier
                )
            OPTIONS_ML_FALLBACK_ACTIVE.labels(model_id=mid_lbl, model_name=mname_lbl).set(
                1.0 if ml_health.fallback_to_rules_only else 0.0
            )
            await publish_options_ml_health_to_redis(redis, [ml_health.to_json()])

        # Build recent 5m-candle signal deduplication set: (strategy_id, symbol, direction, bar_ts)
        recent_sigs = list(
            (
                await db.execute(
                    select(OptionsSignal)
                    .where(OptionsSignal.user_id == user.id)
                    .order_by(OptionsSignal.created_at.desc())
                    .limit(120)
                )
            ).scalars()
        )
        seen_bar_signals: set[tuple[str, str, str, str]] = set()
        for rs in recent_sigs:
            if rs.strategy_id is None or not isinstance(rs.rationale, dict):
                continue
            bts = str(rs.rationale.get("bar_ts") or "")
            if bts:
                seen_bar_signals.add(
                    (
                        str(rs.strategy_id),
                        rs.underlying_symbol.upper(),
                        rs.direction.value,
                        bts,
                    )
                )

        # Pass 1: Collect & ML-score all deduplicated candidate signals across enabled strategies
        cycle_candidates: list[
            tuple[
                OptionsStrategy,
                Decimal,
                Decimal,
                int,
                bool,
                OptionsStrategySignalCandidate,
                str,
                Decimal,
                float | None,
                str,
                list[str],
            ]
        ] = []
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
            use_inv = bool(exit_rules.get("use_underlying_invalidation", True))
            min_ml_score = float((strat.risk_overrides or {}).get("min_ml_score", 0.45))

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

                ordered_bars = sorted(bars, key=lambda b: b.ts)
                bar_ts_iso = ordered_bars[-1].ts.isoformat() if ordered_bars else ""
                dedup_key = (
                    str(strat.id),
                    cand.underlying_symbol.upper(),
                    cand.direction.value,
                    bar_ts_iso,
                )
                if bar_ts_iso and dedup_key in seen_bar_signals:
                    stats["deduplicated_bar_signals"] = stats.get("deduplicated_bar_signals", 0) + 1
                    continue
                if bar_ts_iso:
                    seen_bar_signals.add(dedup_key)

                stats["signals"] += 1

                effective_quality = cand.signal_quality
                ml_score: float | None = None
                ml_status = "not_deployed"
                ml_fallback_reasons: list[str] = []
                if active_paper_ml is not None:
                    if ml_health is not None and ml_health.fallback_to_rules_only:
                        ml_status = "fallback_rules_only"
                        ml_fallback_reasons = list(ml_health.reasons)
                        stats["ml_fallbacks"] = stats.get("ml_fallbacks", 0) + 1
                        OPTIONS_ML_FALLBACK_EVENTS.labels(
                            strategy_kind=strat.strategy_kind.value
                        ).inc()
                    else:
                        ml_status = "active"
                        ml_score = predict_options_model_score(
                            active_paper_ml.artifact_json,
                            bars,
                            task_type=active_paper_ml.task_type,
                            direction=cand.direction.value,
                        )
                        if ml_score is not None and ml_score < min_ml_score:
                            db.add(
                                OptionsSignal(
                                    user_id=user.id,
                                    strategy_id=strat.id,
                                    strategy_version=strat.active_version,
                                    underlying_symbol=cand.underlying_symbol,
                                    direction=cand.direction,
                                    signal_quality=cand.signal_quality,
                                    underlying_price=cand.underlying_price,
                                    rationale={
                                        **cand.rationale,
                                        "bar_ts": bar_ts_iso,
                                        "outcome": "ml_vetoed",
                                        "ml_status": ml_status,
                                        "raw_signal_quality": str(cand.signal_quality),
                                        "ml_score": round(ml_score, 4),
                                        "min_ml_score": min_ml_score,
                                        "deployed_model_id": str(active_paper_ml.id),
                                    },
                                )
                            )
                            OPTIONS_ENGINE_SIGNALS.labels(
                                strategy_kind=strat.strategy_kind.value,
                                direction=cand.direction.value,
                                outcome="ml_vetoed",
                            ).inc()
                            stats["ml_vetoed"] += 1
                            continue
                        if ml_score is not None:
                            ml_q = Decimal(str(round(ml_score, 4)))
                            effective_quality = min(
                                Decimal("1"),
                                max(
                                    Decimal("0"),
                                    (
                                        Decimal("0.65") * cand.signal_quality
                                        + Decimal("0.35") * ml_q
                                    ).quantize(Decimal("0.0001")),
                                ),
                            )
                cycle_candidates.append(
                    (
                        strat,
                        tp_pct,
                        sl_pct,
                        hold_m,
                        use_inv,
                        cand,
                        bar_ts_iso,
                        effective_quality,
                        ml_score,
                        ml_status,
                        ml_fallback_reasons,
                    )
                )

        # Pass 2: Rank highest-conviction, liquid-ETF candidates first so single-slot capital is
        # never consumed by a weak/wide-spread setup when a better signal fires simultaneously
        liquid_core = {"SPY", "QQQ", "IWM", "XLF"}
        cycle_candidates.sort(
            key=lambda item: (
                item[7],
                1 if item[5].underlying_symbol.upper() in liquid_core else 0,
            ),
            reverse=True,
        )

        for (
            strat,
            tp_pct,
            sl_pct,
            hold_m,
            use_inv,
            cand,
            bar_ts_iso,
            effective_quality,
            ml_score,
            ml_status,
            ml_fallback_reasons,
        ) in cycle_candidates:
            # Pre-chain portfolio short-circuit (avoids redundant chain exploration when daily
            # trade cap, max open positions, daily loss cap, or kill switch is already reached)
            pf_block = _portfolio_entry_block_reason(pf, limits)
            if pf_block is not None:
                db.add(
                    OptionsSignal(
                        user_id=user.id,
                        strategy_id=strat.id,
                        strategy_version=strat.active_version,
                        underlying_symbol=cand.underlying_symbol,
                        direction=cand.direction,
                        signal_quality=effective_quality,
                        underlying_price=cand.underlying_price,
                        rationale={
                            **cand.rationale,
                            "bar_ts": bar_ts_iso,
                            "outcome": "portfolio_limit_reached",
                            "portfolio_block_reason": pf_block,
                            "ml_status": ml_status,
                            "ml_fallback_reasons": ml_fallback_reasons,
                            "raw_signal_quality": str(cand.signal_quality),
                            "ml_score": round(ml_score, 4) if ml_score is not None else None,
                            "deployed_model_id": (
                                str(active_paper_ml.id) if active_paper_ml is not None else None
                            ),
                        },
                    )
                )
                OPTIONS_ENGINE_SIGNALS.labels(
                    strategy_kind=strat.strategy_kind.value,
                    direction=cand.direction.value,
                    outcome="portfolio_limit_reached",
                ).inc()
                stats["portfolio_blocked"] = stats.get("portfolio_blocked", 0) + 1
                continue

            # Rank eligible contracts via Contract Selection Engine (enforces Risk Engine!)
            try:
                rank_rep = await mr.rank_contracts_for_underlying(
                    user,
                    underlying=cand.underlying_symbol,
                    desired_right=cand.direction,
                    signal_quality=effective_quality,
                    planned_stop_loss_pct=sl_pct,
                    refresh_live=refresh_live_quotes,
                    top_n=3,
                    now=ts,
                )
            except AppError as exc:
                db.add(
                    OptionsSignal(
                        user_id=user.id,
                        strategy_id=strat.id,
                        strategy_version=strat.active_version,
                        underlying_symbol=cand.underlying_symbol,
                        direction=cand.direction,
                        signal_quality=effective_quality,
                        underlying_price=cand.underlying_price,
                        rationale={
                            **cand.rationale,
                            "bar_ts": bar_ts_iso,
                            "outcome": "chain_unavailable",
                            "error_code": exc.code,
                            "ml_status": ml_status,
                            "ml_fallback_reasons": ml_fallback_reasons,
                            "raw_signal_quality": str(cand.signal_quality),
                            "ml_score": round(ml_score, 4) if ml_score is not None else None,
                            "deployed_model_id": (
                                str(active_paper_ml.id) if active_paper_ml is not None else None
                            ),
                        },
                    )
                )
                OPTIONS_ENGINE_SIGNALS.labels(
                    strategy_kind=strat.strategy_kind.value,
                    direction=cand.direction.value,
                    outcome="chain_unavailable",
                ).inc()
                continue
            if not rank_rep.ranked:
                top_rejections = dict(
                    sorted(
                        rank_rep.rejection_counts.items(),
                        key=lambda kv: kv[1],
                        reverse=True,
                    )[:6]
                )
                db.add(
                    OptionsSignal(
                        user_id=user.id,
                        strategy_id=strat.id,
                        strategy_version=strat.active_version,
                        underlying_symbol=cand.underlying_symbol,
                        direction=cand.direction,
                        signal_quality=effective_quality,
                        underlying_price=cand.underlying_price,
                        rationale={
                            **cand.rationale,
                            "bar_ts": bar_ts_iso,
                            "outcome": "no_eligible_contract",
                            "contracts_evaluated": rank_rep.evaluated_count,
                            "rejection_counts": top_rejections,
                            "ml_status": ml_status,
                            "ml_fallback_reasons": ml_fallback_reasons,
                            "raw_signal_quality": str(cand.signal_quality),
                            "ml_score": round(ml_score, 4) if ml_score is not None else None,
                            "deployed_model_id": (
                                str(active_paper_ml.id) if active_paper_ml is not None else None
                            ),
                        },
                    )
                )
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
                db.add(
                    OptionsSignal(
                        user_id=user.id,
                        strategy_id=strat.id,
                        strategy_version=strat.active_version,
                        underlying_symbol=cand.underlying_symbol,
                        direction=cand.direction,
                        occ_symbol=top.leg.occ_symbol,
                        signal_quality=effective_quality,
                        underlying_price=cand.underlying_price,
                        rationale={
                            **cand.rationale,
                            "bar_ts": bar_ts_iso,
                            "outcome": "risk_rejected",
                            "reasons": prev.decision.reasons,
                            "raw_signal_quality": str(cand.signal_quality),
                            "ml_score": round(ml_score, 4) if ml_score is not None else None,
                        },
                    )
                )
                OPTIONS_ENGINE_SIGNALS.labels(
                    strategy_kind=strat.strategy_kind.value,
                    direction=cand.direction.value,
                    outcome="risk_rejected",
                ).inc()
                continue

            idem = f"auto-{strat.id}-{top.leg.occ_symbol}-{ts.strftime('%Y%m%d%H%M')}"
            submitted_order, _created = await oms.submit_order(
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
                underlying_invalidation_price=cand.invalidation_price if use_inv else None,
                max_hold_minutes=hold_m,
                now=ts,
            )
            db.add(
                OptionsSignal(
                    user_id=user.id,
                    strategy_id=strat.id,
                    strategy_version=strat.active_version,
                    underlying_symbol=cand.underlying_symbol,
                    direction=cand.direction,
                    occ_symbol=top.leg.occ_symbol,
                    signal_quality=effective_quality,
                    underlying_price=cand.underlying_price,
                    acted_order_id=submitted_order.id,
                    rationale={
                        **cand.rationale,
                        "bar_ts": bar_ts_iso,
                        "outcome": "paper_order_submitted",
                        "ml_status": ml_status,
                        "ml_fallback_reasons": ml_fallback_reasons,
                        "raw_signal_quality": str(cand.signal_quality),
                        "effective_signal_quality": str(effective_quality),
                        "ml_score": round(ml_score, 4) if ml_score is not None else None,
                        "deployed_model_id": (
                            str(active_paper_ml.id) if active_paper_ml is not None else None
                        ),
                    },
                )
            )
            OPTIONS_ENGINE_SIGNALS.labels(
                strategy_kind=strat.strategy_kind.value,
                direction=cand.direction.value,
                outcome="paper_order_submitted",
            ).inc()
            stats["entries_submitted"] += 1
            pf, _ = await mr.build_portfolio_state(user, prof, now=ts)

        await db.commit()

    if recon_executed:
        OPTIONS_POSITION_DISCREPANCIES.set(recon_position_discrepancies)
        OPTIONS_UNRESOLVED_UNKNOWN_ORDERS.set(recon_unresolved_unknown)

    if redis is not None:
        await publish_options_quotes_to_redis(
            redis,
            cache,
            streamer_up=bool(streamer and streamer.is_streaming),
            subscribed_underlyings=streamer.subscribed_underlyings_count if streamer else 0,
            subscribed_options=streamer.subscribed_options_count if streamer else 0,
        )
        if recon_executed:
            await publish_options_reconcile_status_to_redis(
                redis,
                account_streamer_up=bool(account_streamer and account_streamer.is_connected),
                subscribed_accounts=(
                    account_streamer.subscribed_accounts if account_streamer else ()
                ),
                last_account_event_at=(
                    account_streamer.last_event_at if account_streamer else None
                ),
                last_reconciled_at=ts,
                orders_checked=recon_orders_checked,
                unknown_orders_resolved=recon_unknown_resolved,
                orders_updated=recon_orders_updated,
                unresolved_unknown_count=recon_unresolved_unknown,
                positions_matched=recon_positions_matched,
                position_discrepancies_count=recon_position_discrepancies,
            )

    return stats


async def _fetch_primary_quote_token(
    sm: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> QuoteStreamToken | None:
    keyring = KeyRing.from_settings(settings)
    async with sm() as db:
        accts = list(
            (
                await db.execute(
                    select(OptionsBrokerageAccount)
                    .where(
                        OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE,
                        OptionsBrokerageAccount.broker == "tastytrade",
                    )
                    .order_by(
                        (
                            OptionsBrokerageAccount.environment == OptionsEnvironment.PRODUCTION
                        ).desc(),
                        OptionsBrokerageAccount.created_at.asc(),
                    )
                )
            ).scalars()
        )
        if not accts:
            return None
        last_err: Exception | None = None
        for acct in accts:
            brok = OptionsBrokerageService(db, keyring, build_broker_adapter)
            try:
                async with brok._adapter(acct) as adapter:
                    tok = await adapter.get_quote_stream_token()
                await db.commit()
                return tok
            except Exception as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        return None


async def _fetch_primary_account_stream_session(
    sm: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> AccountStreamSession | None:
    keyring = KeyRing.from_settings(settings)
    async with sm() as db:
        accts = list(
            (
                await db.execute(
                    select(OptionsBrokerageAccount)
                    .where(
                        OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE,
                        OptionsBrokerageAccount.broker == "tastytrade",
                    )
                    .order_by(OptionsBrokerageAccount.created_at.asc())
                )
            ).scalars()
        )
        if not accts:
            return None
        primary = accts[0]
        acct_nums = [
            a.broker_account_number
            for a in accts
            if a.user_id == primary.user_id and a.broker_account_number
        ]
        if not acct_nums:
            return None
        brok = OptionsBrokerageService(db, keyring, build_broker_adapter)
        async with brok._adapter(primary) as adapter:
            if not isinstance(adapter, TastytradeAdapter):
                return None
            ws_url, tok, validated_nums, exp_at = await adapter.get_account_stream_token_and_expiry(
                acct_nums
            )
        await db.commit()
        return AccountStreamSession(
            websocket_url=ws_url,
            access_token=tok,
            account_numbers=validated_nums,
            expires_at=exp_at,
        )


async def _wait_for_stop_or_wakeup(
    stop_event: asyncio.Event,
    wakeup_event: asyncio.Event,
    *,
    timeout_s: float,
) -> None:
    stop_task = asyncio.create_task(stop_event.wait())
    wake_task = asyncio.create_task(wakeup_event.wait())
    try:
        await asyncio.wait(
            {stop_task, wake_task},
            timeout=timeout_s,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        for t in (stop_task, wake_task):
            if not t.done():
                t.cancel()
        await asyncio.gather(stop_task, wake_task, return_exceptions=True)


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
    redis = get_redis()

    async def _on_streamer_flush(up: bool, sub_u: int, sub_o: int) -> None:
        OPTIONS_DXLINK_STREAMER_UP.set(1 if up else 0)
        await publish_options_quotes_to_redis(
            redis,
            cache,
            streamer_up=up,
            subscribed_underlyings=sub_u,
            subscribed_options=sub_o,
        )

    async def _on_account_event(ev: AccountStreamerEvent) -> None:
        OPTIONS_ACCOUNT_STREAMER_EVENTS.labels(event_type=ev.event_type).inc()

    async def _on_account_status(up: bool, accounts: tuple[str, ...]) -> None:
        OPTIONS_ACCOUNT_STREAMER_UP.set(1 if up else 0)
        prev = await read_options_reconcile_status_from_redis(redis)
        last_rec = (
            datetime.fromisoformat(str(prev["last_reconciled_at"]))
            if prev and prev.get("last_reconciled_at")
            else None
        )
        await publish_options_reconcile_status_to_redis(
            redis,
            account_streamer_up=up,
            subscribed_accounts=accounts,
            last_account_event_at=account_streamer.last_event_at,
            last_reconciled_at=last_rec,
            orders_checked=int(prev.get("orders_checked") or 0) if prev else 0,
            unknown_orders_resolved=int(prev.get("unknown_orders_resolved") or 0) if prev else 0,
            orders_updated=int(prev.get("orders_updated") or 0) if prev else 0,
            unresolved_unknown_count=int(prev.get("unresolved_unknown_count") or 0) if prev else 0,
            positions_matched=int(prev.get("positions_matched") or 0) if prev else 0,
            position_discrepancies_count=(
                int(prev.get("position_discrepancies_count") or 0) if prev else 0
            ),
        )

    streamer = PersistentDxlinkStreamer(
        lambda: _fetch_primary_quote_token(sm, settings),
        cache,
        on_flush=_on_streamer_flush,
        flush_interval_s=1.0,
    )
    account_streamer = PersistentAccountStreamer(
        lambda: _fetch_primary_account_stream_session(sm, settings),
        on_event=_on_account_event,
        on_status=_on_account_status,
    )
    streamer_task = asyncio.create_task(streamer.run(stop_event), name="options-dxlink-streamer")
    acct_streamer_task = asyncio.create_task(
        account_streamer.run(stop_event), name="options-account-streamer"
    )
    last_reconcile_mono = 0.0
    reconcile_interval_s = 60.0

    try:
        while not stop_event.is_set():
            now_m = time.monotonic()
            woke_by_stream = account_streamer.reconcile_wakeup.is_set()
            if woke_by_stream:
                account_streamer.reconcile_wakeup.clear()
            due_reconcile = woke_by_stream or (now_m - last_reconcile_mono >= reconcile_interval_s)
            try:
                async with sm() as db:
                    await run_options_engine_cycle(
                        db,
                        settings,
                        cache,
                        streamer=streamer,
                        account_streamer=account_streamer,
                        redis=redis,
                        refresh_live_quotes=True,
                        reconcile_brokers=due_reconcile,
                    )
                if due_reconcile:
                    last_reconcile_mono = time.monotonic()
            except Exception as exc:
                log.exception("options_engine_cycle_error", error=str(exc)[:200])
            await _wait_for_stop_or_wakeup(
                stop_event,
                account_streamer.reconcile_wakeup,
                timeout_s=15.0,
            )
    finally:
        stop_event.set()
        streamer_task.cancel()
        acct_streamer_task.cancel()
        for task in (streamer_task, acct_streamer_task):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: S110
                pass
        OPTIONS_ACCOUNT_STREAMER_UP.set(0)
        OPTIONS_DXLINK_STREAMER_UP.set(0)
        OPTIONS_ENGINE_UP.set(0)
        await close_redis()
        await dispose_engine()
        log.info("options_engine_stopped")
    return 0
