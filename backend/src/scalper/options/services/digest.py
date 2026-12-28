"""Automated Post-Close (`16:05 ET` / `13:05 ET` early-close) RTH Readiness, Drift &
Qualified Walk-Forward Tournament Digest Service.

Runs idempotently once per U.S. options session close inside `options-engine` (and on-demand via
`POST /api/options/readiness/digest`):
1. Rolls up `OptionsPerformanceSnapshot` for the session date.
2. Re-calibrates 6-factor `ContractScoringWeights` across archived RTH multi-strike chains.
3. Evaluates deployed Options ML PSI & Brier health (`scalper.options.research.monitoring`).
4. Runs the 4-strategy purged walk-forward tournament on covered RTH option chain archives
   (`qualified_historical_chains` with `is_approximation=False` whenever multi-strike quotes exist).
5. Evaluates the 8-Gate Micro-Live Readiness Scorecard (`evaluate_options_live_readiness`).
6. Persists the daily digest in `user.preferences["options_daily_digests"]` (retaining 14 sessions)
   and delivers a plain-text operator summary email via `EmailSender` (zero secrets/tokens).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from scalper.core.audit import record_audit
from scalper.core.config import Settings
from scalper.core.email import EmailSender, OutgoingEmail, build_email_sender
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.db.models.identity import User
from scalper.options.backtest.service import OptionsBacktestService
from scalper.options.brokers.registry import build_broker_adapter
from scalper.options.domain.enums import OptionsTradingMode
from scalper.options.marketdata.calendar import NY
from scalper.options.marketdata.quotes import OptionsQuoteCache, get_options_quote_cache
from scalper.options.marketdata.redis_bus import hydrate_options_cache_from_redis
from scalper.options.research.service import OptionsResearchService
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.journal_and_analytics import OptionsJournalAndAnalyticsService
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService
from scalper.options.services.readiness import evaluate_options_live_readiness
from scalper.security.crypto import KeyRing

log = get_logger("options.digest")

DAILY_DIGESTS_PREF_KEY = "options_daily_digests"
MAX_STORED_DIGESTS = 14
AFFORDABLE_MICRO_SYMBOLS: frozenset[str] = frozenset(
    {"F", "SOFI", "SLV", "XLF", "AAL", "PLTR", "BAC", "T", "NIO", "SNAP", "INTC"}
)


def list_daily_digests(user: User, *, limit: int = MAX_STORED_DIGESTS) -> list[dict[str, Any]]:
    raw = (user.preferences or {}).get(DAILY_DIGESTS_PREF_KEY)
    if not isinstance(raw, list):
        return []
    clean = [dict(item) for item in raw if isinstance(item, dict) and item.get("session_date")]
    clean.sort(key=lambda d: str(d.get("session_date") or ""), reverse=True)
    return clean[: max(1, min(MAX_STORED_DIGESTS, limit))]


def has_digest_for_date(user: User, session_date: date) -> bool:
    target = session_date.isoformat()
    return any(d.get("session_date") == target for d in list_daily_digests(user))


def _format_digest_email_body(digest: dict[str, Any]) -> str:
    lines = [
        f"Scalper Options RTH Post-Close Digest — {digest['session_date']}",
        "=" * 62,
        "",
        "1. Paper Account & Session Performance",
        f"   Equity:            ${digest['equity']}",
        f"   Session Net P&L:   ${digest['realized_pnl_day']} (Fees: ${digest['fees_day']})",
        f"   Total Closed Trades (Soak): {digest['completed_paper_trades']} / "
        f"{digest['min_required_paper_trades']} required",
        f"   Cumulative Paper Net P&L:   ${digest['paper_net_pnl']} "
        f"(Expectancy: {digest['paper_net_expectancy'] or 'N/A'}, "
        f"Fee Drag: {digest['paper_fee_drag_pct'] or 'N/A'}%)",
        "",
        "2. 8-Gate Micro-Live Readiness Scorecard",
        (
            f"   Gates Passed:      {digest['readiness_passed_count']} / "
            f"{digest['readiness_total_count']}"
        ),
        f"   Ready for Live:    {'YES' if digest['ready_for_live'] else 'NO (Paper Soak Active)'}",
    ]
    if digest.get("blocking_reasons"):
        lines.append("   Blocking Gates:")
        for b in list(digest["blocking_reasons"])[:6]:
            lines.append(f"     - {b}")
    lines.extend(
        [
            "",
            "3. Contract-Scoring Weights & Pure-RTH ML Drift Monitor",
            f"   Weights Validated: {digest['weights_empirically_validated']} "
            f"(Snapshots: {digest['calibration_snapshots']}, "
            f"OOS Edge: {digest['calibrated_oos_edge_pct'] or 'N/A'}%)",
            f"   ML Scorer Status:  {digest['ml_status']} "
            f"(Max Feature PSI: {digest['ml_max_feature_psi']}, "
            f"Realized Brier: "
            f"{digest['ml_realized_brier'] if digest['ml_realized_brier'] is not None else 'N/A'})",
            "",
            "4. 4-Strategy Purged Walk-Forward Tournament",
            f"   Data Qualification: {digest['tournament_data_quality']} "
            f"(Approximation: {digest['tournament_is_approximation']})",
            f"   Underlyings:        {', '.join(digest['tournament_underlyings']) or 'N/A'}",
            f"   Top OOS Variant:    {digest['tournament_top_variant'] or 'N/A'} "
            f"({digest['tournament_top_strategy_kind'] or 'N/A'}) "
            f"OOS Net P&L: ${digest['tournament_top_oos_net_pnl'] or '0.00'}",
            "",
            "Safety Notice: Live options execution remains disabled unless all gates pass",
            "and explicit TOTP MFA + confirmation phrase authorization are completed.",
        ]
    )
    return "\n".join(lines)


async def run_options_post_close_digest(
    db: AsyncSession,
    user: User,
    settings: Settings,
    *,
    cache: OptionsQuoteCache | None = None,
    redis: Redis | None = None,
    email_sender: EmailSender | None = None,
    session_date: date | None = None,
    send_email: bool = True,
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Generate, persist, and optionally email the daily Options RTH post-close digest."""
    ts = now or datetime.now(UTC)
    snap_date = session_date or ts.astimezone(NY).date()

    if not force:
        for existing in list_daily_digests(user):
            if existing.get("session_date") == snap_date.isoformat():
                return existing

    qcache = cache or get_options_quote_cache()
    cfg = OptionsConfigService(db)
    prof = await cfg.get_default_profile(user)
    watchlist = await cfg.get_watchlist(user)
    await hydrate_options_cache_from_redis(
        redis, qcache, underlying_symbols=watchlist, include_bars=True
    )

    # 1. Daily performance snapshot rollup
    analytics = OptionsJournalAndAnalyticsService(db)
    perf_snap = await analytics.rollup_daily_performance_snapshot(
        user,
        prof,
        mode=OptionsTradingMode.PAPER,
        snapshot_date=snap_date,
        quote_cache=qcache,
    )

    # 2. 6-Factor contract-scoring weight calibration
    keyring = KeyRing.from_settings(settings)
    brok = OptionsBrokerageService(db, keyring, build_broker_adapter)
    mr = OptionsMarketAndRiskService(
        db,
        brok,
        cfg,
        quote_cache=qcache,
        redis=redis,
        server_live_enabled=settings.options_live_trading_enabled,
    )
    cal_res, _applied = await mr.calibrate_scoring_weights(
        user,
        underlyings=watchlist,
        lookback_days=30,
        apply_if_validated=True,
    )

    # 3. Deployed Options ML drift & Brier calibration check (+ guarded PAPER self-heal on drift)
    res_svc = OptionsResearchService(
        db,
        cfg,
        quote_cache=qcache,
        server_live_enabled=settings.options_live_trading_enabled,
    )
    ml_reports = await res_svc.evaluate_models_health(user, now=ts)
    top_ml = ml_reports[0] if ml_reports else None
    if top_ml is not None and top_ml.fallback_to_rules_only:
        try:
            retrain_res = await res_svc.run_champion_challenger_retrain(
                user,
                underlyings=watchlist,
                auto_deploy_paper=True,
                skip_if_unchanged=True,
                now=ts,
            )
            if retrain_res.promoted_to_paper:
                ml_reports = await res_svc.evaluate_models_health(user, now=ts)
                top_ml = ml_reports[0] if ml_reports else top_ml
        except (AppError, ValueError) as exc:
            log.info("options_digest_ml_self_heal_skipped", reason=str(exc)[:160])

    # 4. Qualified 4-strategy walk-forward tournament on covered RTH chain archives
    bt_svc = OptionsBacktestService(db, cfg, mr, quote_cache=qcache)
    cov = await bt_svc.list_quote_coverage()
    cov_by_sym = {c.underlying_symbol: c for c in cov if c.quote_rows >= 15}
    deep_cov_set = {
        sym for sym, c in cov_by_sym.items() if (c.max_ts - c.min_ts) >= timedelta(minutes=90)
    }
    covered_watchlist = [s for s in watchlist if s in deep_cov_set] or [
        s for s in watchlist if s in cov_by_sym
    ]
    affordable_covered = [s for s in covered_watchlist if s in AFFORDABLE_MICRO_SYMBOLS]

    if prof.starting_capital <= Decimal("200") and affordable_covered:
        t_syms = affordable_covered
        t_cap = prof.starting_capital
        t_prem = min(t_cap, max(prof.max_premium_per_trade, Decimal("15")))
    elif covered_watchlist:
        t_syms = covered_watchlist
        needs_etf = any(s in {"SPY", "QQQ", "IWM"} for s in t_syms)
        t_cap = Decimal("1000") if needs_etf else prof.starting_capital
        t_prem = Decimal("300") if needs_etf else min(t_cap, prof.max_premium_per_trade)
    else:
        t_syms = watchlist[:4]
        t_cap = prof.starting_capital
        t_prem = min(t_cap, prof.max_premium_per_trade)

    sym_min_dates = [cov_by_sym[s].min_ts.astimezone(NY).date() for s in t_syms if s in cov_by_sym]
    t_start_date = (
        max(snap_date - timedelta(days=5), min(sym_min_dates))
        if sym_min_dates
        else (snap_date - timedelta(days=5))
    )

    t_quality = "awaiting_intraday_bars"
    t_approx = True
    t_top_variant: str | None = None
    t_top_kind: str | None = None
    t_top_oos_pnl: str | None = None
    t_top_oos_trades = 0
    try:
        t_sum, _smap, _wrun = await bt_svc.run_tournament(
            user,
            underlyings=t_syms,
            start_date=t_start_date,
            end_date=snap_date,
            starting_capital=t_cap,
            max_premium_per_trade=t_prem,
            train_ratio=0.70,
            purge_bars=2,
            persist_winner_run=True,
        )
        t_quality = t_sum.data_quality
        t_approx = t_sum.is_approximation
        if t_sum.entries:
            w = t_sum.entries[0]
            t_top_variant = w.variant_label
            t_top_kind = w.strategy_kind.value
            t_top_oos_pnl = f"{w.oos_net_pnl:.2f}"
            t_top_oos_trades = w.oos_trades
    except (AppError, ValueError) as exc:
        log.info("options_digest_tournament_skipped", reason=str(exc)[:160])

    # 5. 8-Gate Micro-Live Readiness Scorecard
    readiness = await evaluate_options_live_readiness(
        db,
        user,
        prof,
        server_live_enabled=settings.options_live_trading_enabled,
        redis=redis,
        now=ts,
    )

    digest: dict[str, Any] = {
        "session_date": snap_date.isoformat(),
        "generated_at": ts.isoformat(),
        "equity": f"{perf_snap.equity:.2f}",
        "realized_pnl_day": f"{perf_snap.realized_pnl_day:.2f}",
        "fees_day": f"{perf_snap.fees_day:.2f}",
        "trades_day": perf_snap.trades_count,
        "readiness_passed_count": readiness.passed_count,
        "readiness_total_count": readiness.total_count,
        "ready_for_live": readiness.ready_for_live,
        "soak_ready": readiness.soak_ready,
        "completed_paper_trades": readiness.completed_paper_trades,
        "min_required_paper_trades": readiness.min_required_paper_trades,
        "paper_net_pnl": f"{readiness.paper_net_pnl:.2f}",
        "paper_net_expectancy": (
            f"{readiness.paper_net_expectancy:.2f}"
            if readiness.paper_net_expectancy is not None
            else None
        ),
        "paper_fee_drag_pct": (
            f"{readiness.paper_fee_drag_pct:.1f}"
            if readiness.paper_fee_drag_pct is not None
            else None
        ),
        "blocking_reasons": list(readiness.blocking_reasons),
        "weights_empirically_validated": cal_res.empirically_validated,
        "calibration_snapshots": cal_res.snapshots_evaluated,
        "calibrated_oos_edge_pct": (
            f"{cal_res.calibrated_oos_edge_pct:.2f}" if cal_res.snapshots_evaluated > 0 else None
        ),
        "ml_status": top_ml.status if top_ml is not None else "no_model_registered",
        "ml_fallback_active": bool(top_ml.fallback_to_rules_only) if top_ml is not None else False,
        "ml_max_feature_psi": round(top_ml.max_feature_psi, 4) if top_ml is not None else 0.0,
        "ml_realized_brier": (
            round(top_ml.realized_brier, 4)
            if (top_ml is not None and top_ml.realized_brier is not None)
            else None
        ),
        "tournament_data_quality": t_quality,
        "tournament_is_approximation": t_approx,
        "tournament_underlyings": t_syms,
        "tournament_top_variant": t_top_variant,
        "tournament_top_strategy_kind": t_top_kind,
        "tournament_top_oos_net_pnl": t_top_oos_pnl,
        "tournament_top_oos_trades": t_top_oos_trades,
        "email_delivered": False,
    }

    if send_email and user.email:
        sender = email_sender or build_email_sender(settings)
        subject = (
            f"[Scalper Options] {snap_date.isoformat()} RTH Digest — "
            f"{readiness.passed_count}/{readiness.total_count} Gates · "
            f"Soak {readiness.completed_paper_trades}/{readiness.min_required_paper_trades}"
        )
        try:
            await sender.send(
                OutgoingEmail(
                    to=user.email,
                    subject=subject,
                    body=_format_digest_email_body(digest),
                )
            )
            digest["email_delivered"] = True
        except Exception as exc:
            log.warning("options_digest_email_failed", error=str(exc)[:160])

    # Persist into user.preferences["options_daily_digests"] (upserting by session_date)
    prior = [
        d
        for d in list_daily_digests(user, limit=MAX_STORED_DIGESTS)
        if d.get("session_date") != snap_date.isoformat()
    ]
    updated_list = [digest, *prior][:MAX_STORED_DIGESTS]
    prefs = dict(user.preferences or {})
    prefs[DAILY_DIGESTS_PREF_KEY] = updated_list
    user.preferences = prefs
    flag_modified(user, "preferences")

    record_audit(
        db,
        action="options.post_close.digest",
        user_id=user.id,
        entity_type="options_daily_digest",
        details={
            "session_date": snap_date.isoformat(),
            "readiness_passed": readiness.passed_count,
            "tournament_data_quality": t_quality,
            "email_delivered": digest["email_delivered"],
        },
    )
    await db.commit()
    return digest
