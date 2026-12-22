"""Application service orchestrating M3 (Market Scanner, DXLink quote refresh, Options Chain
Explorer) and M4 (Contract Selection scorer & 13-check pre-trade ``OptionsRiskEngine``)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.db.models.identity import User
from scalper.options.brokers.base import BrokerError, ChainExpiration, OptionChain
from scalper.options.brokers.tastytrade.dxlink import (
    WsConnectFn,
    collect_dxlink_snapshot,
    default_dxlink_connect,
)
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsPositionStatus,
    OptionsTradingMode,
)
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from scalper.options.marketdata.bar_store import (
    load_underlying_bars,
    upsert_underlying_bars,
)
from scalper.options.marketdata.chains import (
    ChainFilterSpec,
    EnrichedOptionChain,
    EnrichedOptionLeg,
    build_enriched_chain,
    select_target_expiration,
)
from scalper.options.marketdata.quotes import (
    OptionQuote,
    OptionsQuoteCache,
    get_options_quote_cache,
)
from scalper.options.marketdata.redis_bus import hydrate_options_cache_from_redis
from scalper.options.marketdata.scanner import UnderlyingScanRow, compute_underlying_scan
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsContract,
    OptionsMarketQuote,
    OptionsOrder,
    OptionsPaperAccount,
    OptionsPosition,
    OptionsRiskProfile,
    OptionsTrade,
)
from scalper.options.risk.engine import (
    OptionsOrderProposal,
    OptionsPortfolioState,
    OptionsRiskDecision,
    OptionsRiskEngine,
    OptionsRiskLimits,
)
from scalper.options.selection.calibrator import (
    WeightCalibrationResult,
    calibrate_contract_scoring_weights,
)
from scalper.options.selection.selector import (
    ContractScoringWeights,
    ContractSelectionReport,
    OptionsContractSelector,
)
from scalper.options.services.brokerage import OptionsBrokerageService, map_broker_error
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.overview import active_kill_switches

log = get_logger("options.market_and_risk")

WEIGHTS_PREF_KEY = "options_scoring_weights"


def _pick_strikes_for_streaming(
    exp: ChainExpiration,
    underlying_price: Decimal | None,
    *,
    max_strikes: int = 36,
) -> dict[str, str]:
    """Return ``{streamer_symbol: occ_symbol}`` for strikes nearest ATM (or centered in chain)."""
    strikes = list(exp.strikes)
    if not strikes:
        return {}
    if underlying_price is not None and underlying_price > 0:
        strikes.sort(key=lambda s: abs(s.strike - underlying_price))
        chosen = strikes[:max_strikes]
    else:
        mid_i = len(strikes) // 2
        half = max_strikes // 2
        chosen = strikes[max(0, mid_i - half) : mid_i + half]

    mapping: dict[str, str] = {}
    for s in chosen:
        if s.call_symbol and s.call_streamer_symbol:
            mapping[s.call_streamer_symbol] = s.call_symbol
        if s.put_symbol and s.put_streamer_symbol:
            mapping[s.put_streamer_symbol] = s.put_symbol
    return mapping


class OptionsMarketAndRiskService:
    def __init__(
        self,
        db: AsyncSession,
        brokerage: OptionsBrokerageService,
        config: OptionsConfigService,
        *,
        quote_cache: OptionsQuoteCache | None = None,
        redis: Redis | None = None,
        on_option_streamers_discovered: Callable[[dict[str, str]], None] | None = None,
        dxlink_connect: WsConnectFn = default_dxlink_connect,
        server_live_enabled: bool = False,
        ip: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.db = db
        self.brokerage = brokerage
        self.config = config
        self.cache = quote_cache or get_options_quote_cache()
        self.redis = redis
        self.on_option_streamers_discovered = on_option_streamers_discovered
        self.dxlink_connect = dxlink_connect
        self.server_live_enabled = server_live_enabled
        self.ip = ip
        self.request_id = request_id
        self.risk_engine = OptionsRiskEngine()
        self.selector = OptionsContractSelector(self.risk_engine)

    async def _primary_account(self, user: User) -> OptionsBrokerageAccount | None:
        return (
            await self.db.execute(
                select(OptionsBrokerageAccount)
                .where(
                    OptionsBrokerageAccount.user_id == user.id,
                    OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE,
                )
                .order_by(
                    OptionsBrokerageAccount.live_enabled.desc(),
                    OptionsBrokerageAccount.created_at,
                )
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _latest_snapshot(
        self, acct: OptionsBrokerageAccount | None
    ) -> OptionsAccountSnapshot | None:
        if acct is None:
            return None
        return (
            await self.db.execute(
                select(OptionsAccountSnapshot)
                .where(OptionsAccountSnapshot.account_id == acct.id)
                .order_by(OptionsAccountSnapshot.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def build_portfolio_state(
        self,
        user: User,
        profile: OptionsRiskProfile,
        *,
        for_occ_symbol: str | None = None,
        now: datetime | None = None,
    ) -> tuple[OptionsPortfolioState, Decimal]:
        ts = now or datetime.now(UTC)
        acct = await self._primary_account(user)
        snap = await self._latest_snapshot(acct)
        ks = await active_kill_switches(self.db, user.id)

        mode = (
            OptionsTradingMode.LIVE
            if (
                acct is not None
                and acct.live_enabled
                and acct.trading_mode is OptionsTradingMode.LIVE
                and self.server_live_enabled
            )
            else OptionsTradingMode.PAPER
        )

        working_statuses = (
            OptionsOrderStatus.PENDING_SUBMIT,
            OptionsOrderStatus.SUBMITTED,
            OptionsOrderStatus.ACCEPTED,
            OptionsOrderStatus.PARTIALLY_FILLED,
            OptionsOrderStatus.UNKNOWN,
        )
        working_all = list(
            (
                await self.db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user.id,
                        OptionsOrder.trading_mode == mode,
                        OptionsOrder.status.in_(working_statuses),
                    )
                )
            ).scalars()
        )

        if mode is OptionsTradingMode.LIVE and snap is not None:
            cash = snap.cash_balance
            settled = snap.settled_cash_estimate
            bp = (
                snap.derivative_buying_power
                if snap.derivative_buying_power > 0
                else snap.settled_cash_estimate
            )
        else:
            paper_acct = (
                await self.db.execute(
                    select(OptionsPaperAccount).where(OptionsPaperAccount.user_id == user.id)
                )
            ).scalar_one_or_none()
            if paper_acct is not None:
                fee_per = profile.commission_per_contract_open + profile.fees_per_contract
                reserved = Decimal(0)
                for wo in working_all:
                    if wo.action is not OptionsOrderAction.BUY_TO_OPEN:
                        continue
                    rem = max(0, wo.quantity - wo.filled_quantity)
                    if rem > 0:
                        reserved += wo.limit_price * Decimal(wo.multiplier) * Decimal(
                            rem
                        ) + fee_per * Decimal(rem)
                cash = max(Decimal(0), paper_acct.cash_balance - reserved)
                settled = max(Decimal(0), paper_acct.settled_cash - reserved)
                bp = settled if profile.settled_cash_only else cash
            else:
                cash = profile.starting_capital
                settled = profile.starting_capital
                bp = profile.starting_capital

        open_positions = list(
            (
                await self.db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user.id,
                        OptionsPosition.trading_mode == mode,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        held_for_sym = 0
        if for_occ_symbol:
            for p in open_positions:
                if p.occ_symbol == for_occ_symbol:
                    held_for_sym += p.quantity

        open_pairs = frozenset((o.occ_symbol, o.action.value) for o in working_all)

        tz = ZoneInfo(profile.timezone)
        today_local = ts.astimezone(tz).date()
        recent_trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade)
                    .where(
                        OptionsTrade.user_id == user.id,
                        OptionsTrade.trading_mode == mode,
                    )
                    .order_by(OptionsTrade.closed_at.desc())
                    .limit(100)
                )
            ).scalars()
        )
        daily_realized = Decimal(0)
        for tr in recent_trades:
            if tr.closed_at.astimezone(tz).date() == today_local:
                daily_realized += tr.net_pnl

        consec_losses = 0
        for tr in recent_trades:
            if tr.closed_at.astimezone(tz).date() != today_local:
                continue
            if tr.net_pnl < 0:
                consec_losses += 1
            else:
                break

        bto_orders = list(
            (
                await self.db.execute(
                    select(OptionsOrder)
                    .where(
                        OptionsOrder.user_id == user.id,
                        OptionsOrder.trading_mode == mode,
                        OptionsOrder.action == OptionsOrderAction.BUY_TO_OPEN,
                        OptionsOrder.filled_quantity > 0,
                    )
                    .order_by(OptionsOrder.created_at.desc())
                    .limit(100)
                )
            ).scalars()
        )
        trades_today = sum(
            1 for o in bto_orders if o.created_at.astimezone(tz).date() == today_local
        )

        usable_cap = settled if profile.settled_cash_only else cash
        pf = OptionsPortfolioState(
            trading_mode=mode,
            broker_account_status=(
                acct.status if acct is not None else OptionsAccountStatus.ACTIVE
            ),
            account_live_enabled=bool(acct.live_enabled) if acct is not None else False,
            server_live_enabled=self.server_live_enabled,
            cash_balance=cash,
            settled_cash=settled,
            derivative_buying_power=bp,
            daily_realized_pnl=daily_realized,
            trades_today=trades_today,
            open_positions_count=len(open_positions),
            consecutive_losses=consec_losses,
            open_order_symbols_and_actions=open_pairs,
            held_contracts_for_symbol=held_for_sym,
            kill_switch_active=bool(ks),
            kill_switch_reason=ks[0].reason if ks else None,
        )
        return pf, min(usable_cap, bp)

    # -------------------------------------------------------------- M3 Scanner
    async def scan_watchlist(
        self,
        user: User,
        *,
        refresh_live: bool = True,
        collect_timeout_s: float = 2.0,
    ) -> tuple[list[UnderlyingScanRow], str]:
        symbols = await self.config.get_watchlist(user)
        acct = await self._primary_account(user)
        data_status = "no_broker_connected"
        bus_health = await hydrate_options_cache_from_redis(
            self.redis, self.cache, underlying_symbols=symbols
        )

        now_utc = datetime.now(UTC)
        missing_bar_syms = [s for s in symbols if not self.cache.get_bars(s, "5m")]
        if missing_bar_syms:
            db_bars = await load_underlying_bars(
                self.db,
                missing_bar_syms,
                timeframe="5m",
                start_dt=now_utc - timedelta(days=14),
            )
            for s, s_bars in db_bars.items():
                if s_bars:
                    self.cache.put_bars(s, "5m", s_bars)

        bus_fresh = bool(
            bus_health
            and bus_health.get("streamer_up")
            and symbols
            and all(
                (q := self.cache.get_underlying_quote(s)) is not None
                and q.ts is not None
                and (now_utc - q.ts).total_seconds() <= 15.0
                and bool(self.cache.get_bars(s, "5m"))
                for s in symbols
            )
        )

        if acct is not None and refresh_live and bus_fresh:
            data_status = "dxlink_persistent_redis"
        elif acct is not None and refresh_live:
            from_ms = int((now_utc - timedelta(days=5)).timestamp() * 1000)
            candle_reqs = [(s, "5m", from_ms) for s in symbols]
            try:
                async with self.brokerage._adapter(acct) as adapter:
                    snap_fn: Any = getattr(adapter, "refresh_market_snapshot", None)
                    if snap_fn is not None:
                        events = int(
                            await snap_fn(
                                self.cache,
                                underlying_symbols=symbols,
                                include_bars=True,
                            )
                        )
                        data_status = f"{acct.broker}_rest_events_{events}"
                        qtok = None
                    else:
                        qtok = await adapter.get_quote_stream_token()
                if qtok is not None:
                    events = await collect_dxlink_snapshot(
                        qtok,
                        self.cache,
                        underlying_symbols=symbols,
                        candle_symbols=candle_reqs,
                        collect_timeout_s=collect_timeout_s,
                        connect=self.dxlink_connect,
                    )
                    data_status = f"dxlink_{qtok.level or 'live'}_events_{events}"
                await self.db.commit()
            except (AppError, BrokerError) as exc:
                log.warning("options_scanner_dxlink_degraded", error=str(exc)[:160])
                data_status = f"{acct.broker}_degraded_cached"
        elif acct is not None:
            data_status = "cached"

        if acct is not None and refresh_live:
            bars_to_archive = [b for sym in symbols for b in self.cache.get_bars(sym, "5m")[-96:]]
            if bars_to_archive:
                await upsert_underlying_bars(
                    self.db,
                    bars_to_archive,
                    timeframe="5m",
                    source=acct.broker,
                )
                await self.db.commit()

        rows = [
            compute_underlying_scan(
                sym,
                self.cache.get_underlying_quote(sym),
                self.cache.get_bars(sym, "5m"),
            )
            for sym in symbols
        ]
        return rows, data_status

    # --------------------------------------------------------- M3 Chain Explorer
    async def _persist_chain_contracts_and_quotes(
        self,
        broker: str,
        chain: EnrichedOptionChain,
        now: datetime,
    ) -> None:
        contract_rows: list[dict[str, Any]] = []
        quote_rows: list[dict[str, Any]] = []
        for row in chain.rows:
            for leg in (row.call, row.put):
                if leg is None:
                    continue
                contract_rows.append(
                    {
                        "occ_symbol": leg.occ_symbol,
                        "underlying_symbol": leg.underlying_symbol,
                        "root_symbol": leg.underlying_symbol,
                        "expiration_date": leg.expiration,
                        "option_right": leg.right.value,
                        "strike": leg.strike,
                        "multiplier": leg.multiplier,
                        "streamer_symbol": leg.streamer_symbol,
                        "active": True,
                        "source_broker": broker,
                    }
                )
                if leg.bid is not None and leg.ask is not None and leg.bid >= 0 and leg.ask >= 0:
                    cached_q = self.cache.get_option_quote(leg.occ_symbol)
                    q_src = (
                        cached_q.source
                        if cached_q is not None and cached_q.source
                        else ("dxlink" if broker == "tastytrade" else broker)
                    )
                    quote_rows.append(
                        {
                            "occ_symbol": leg.occ_symbol,
                            "ts": now,
                            "bid": leg.bid,
                            "ask": leg.ask,
                            "last": leg.last,
                            "volume": leg.volume,
                            "open_interest": leg.open_interest,
                            "implied_volatility": leg.implied_volatility,
                            "delta": leg.delta,
                            "gamma": leg.gamma,
                            "theta": leg.theta,
                            "vega": leg.vega,
                            "underlying_price": chain.underlying_price,
                            "source": q_src,
                        }
                    )
        if contract_rows:
            stmt = pg_insert(OptionsContract).values(contract_rows)
            stmt = stmt.on_conflict_do_update(
                index_elements=["occ_symbol"],
                set_={"streamer_symbol": stmt.excluded.streamer_symbol, "active": True},
            )
            await self.db.execute(stmt)
        if quote_rows:
            qstmt = pg_insert(OptionsMarketQuote).values(quote_rows).on_conflict_do_nothing()
            await self.db.execute(qstmt)

    async def explore_chain(
        self,
        user: User,
        underlying: str,
        *,
        filters: ChainFilterSpec | None = None,
        refresh_live: bool = True,
        collect_timeout_s: float = 2.2,
    ) -> tuple[EnrichedOptionChain, str]:
        sym = underlying.strip().upper()
        profile = await self.config.get_default_profile(user)
        _, avail_cap = await self.build_portfolio_state(user, profile)

        acct = await self._primary_account(user)
        if acct is None:
            raise AppError(
                409,
                "broker_not_connected",
                "Connect an options brokerage account under Options → Brokerage Settings first.",
            )

        flt = filters or ChainFilterSpec()
        qtok = None
        rest_refreshed_status: str | None = None
        try:
            async with self.brokerage._adapter(acct) as adapter:
                raw_chain: OptionChain = await adapter.get_option_chain(sym)
                target_exp = select_target_expiration(raw_chain, profile, flt.expiration)
                if refresh_live:
                    snap_fn: Any = getattr(adapter, "refresh_market_snapshot", None)
                    if snap_fn is not None:
                        ev_rest = int(
                            await snap_fn(
                                self.cache,
                                underlying_symbols=[sym],
                                include_bars=False,
                                chain_underlying=sym,
                                chain_expiration=(
                                    target_exp.expiration if target_exp is not None else None
                                ),
                            )
                        )
                        rest_refreshed_status = f"{acct.broker}_rest_events_{ev_rest}"
                    else:
                        qtok = await adapter.get_quote_stream_token()
        except BrokerError as exc:
            raise map_broker_error(exc) from None

        await hydrate_options_cache_from_redis(
            self.redis, self.cache, underlying_symbols=[sym], include_bars=False
        )
        data_status = rest_refreshed_status or "chain_only"

        if target_exp is not None:
            uq_cur = self.cache.get_underlying_quote(sym)
            discovered = _pick_strikes_for_streaming(
                target_exp, uq_cur.mark if uq_cur is not None else None, max_strikes=40
            )
            if self.on_option_streamers_discovered is not None and discovered:
                self.on_option_streamers_discovered(discovered)
            if discovered:
                await hydrate_options_cache_from_redis(
                    self.redis,
                    self.cache,
                    occ_symbols=list(discovered.values()),
                    include_bars=False,
                )

        if qtok is not None and target_exp is not None and refresh_live:
            # First ensure underlying quote is known (or fetched concurrently with center strikes)
            uq = self.cache.get_underlying_quote(sym)
            opt_map = _pick_strikes_for_streaming(
                target_exp, uq.mark if uq is not None else None, max_strikes=40
            )
            now_chk = datetime.now(UTC)
            fresh_stream_hits = sum(
                1
                for occ in opt_map.values()
                if (oq := self.cache.get_option_quote(occ)) is not None
                and oq.quote_ts is not None
                and (now_chk - oq.quote_ts).total_seconds() <= float(profile.max_quote_age_seconds)
            )
            if opt_map and fresh_stream_hits >= max(4, len(opt_map) // 2):
                data_status = f"dxlink_persistent_quotes_{fresh_stream_hits}"
            else:
                try:
                    ev_count = await collect_dxlink_snapshot(
                        qtok,
                        self.cache,
                        underlying_symbols=[sym],
                        option_streamer_to_occ=opt_map,
                        collect_timeout_s=collect_timeout_s,
                        connect=self.dxlink_connect,
                    )
                    # Refine centered strikes if underlying price first arrived during this batch
                    uq_after = self.cache.get_underlying_quote(sym)
                    if uq is None and uq_after is not None and uq_after.mark is not None:
                        refined = _pick_strikes_for_streaming(
                            target_exp, uq_after.mark, max_strikes=30
                        )
                        if self.on_option_streamers_discovered is not None and refined:
                            self.on_option_streamers_discovered(refined)
                        missing = {
                            k: v
                            for k, v in refined.items()
                            if self.cache.get_option_quote(v) is None
                        }
                        if missing:
                            ev_count += await collect_dxlink_snapshot(
                                qtok,
                                self.cache,
                                option_streamer_to_occ=missing,
                                collect_timeout_s=1.2,
                                connect=self.dxlink_connect,
                            )
                    data_status = f"dxlink_{qtok.level or 'live'}_events_{ev_count}"
                except (AppError, BrokerError) as exc:
                    log.warning("options_chain_dxlink_degraded", symbol=sym, error=str(exc)[:160])
                    data_status = "dxlink_degraded_cached"

        now = datetime.now(UTC)
        enriched = build_enriched_chain(
            raw_chain,
            self.cache,
            profile,
            filters=flt,
            available_capital=avail_cap,
            now=now,
        )
        await self._persist_chain_contracts_and_quotes(acct.broker, enriched, now)
        await self.db.commit()
        return enriched, data_status

    # ------------------------------------------------ M4 Weights & Contract Selector
    def get_scoring_weights_with_note(self, user: User) -> tuple[ContractScoringWeights, str]:
        default_note = (
            "Default heuristic weights — not yet empirically calibrated against qualified "
            "historical options chain backtests."
        )
        raw = (user.preferences or {}).get(WEIGHTS_PREF_KEY)
        if not isinstance(raw, dict):
            return ContractScoringWeights(), default_note
        try:
            emp = bool(raw.get("empirically_validated", False))
            w = ContractScoringWeights(
                liquidity=Decimal(str(raw.get("liquidity", "20"))),
                spread=Decimal(str(raw.get("spread", "20"))),
                strategy_alignment=Decimal(str(raw.get("strategy_alignment", "20"))),
                delta_suitability=Decimal(str(raw.get("delta_suitability", "15"))),
                affordability=Decimal(str(raw.get("affordability", "15"))),
                iv_suitability=Decimal(str(raw.get("iv_suitability", "10"))),
                empirically_validated=emp,
            )
            w.validate()
            note = str(raw.get("validation_note") or default_note) if emp else default_note
            return w, note
        except (ValueError, ArithmeticError):
            return ContractScoringWeights(), default_note

    def get_scoring_weights(self, user: User) -> ContractScoringWeights:
        w, _ = self.get_scoring_weights_with_note(user)
        return w

    async def update_scoring_weights(
        self,
        user: User,
        weights: ContractScoringWeights,
        *,
        validation_note: str | None = None,
    ) -> ContractScoringWeights:
        try:
            weights.validate()
        except ValueError as exc:
            raise AppError(422, "invalid_scoring_weights", str(exc)) from None
        prefs = dict(user.preferences or {})
        payload = weights.to_json()
        if validation_note:
            payload["validation_note"] = validation_note
        prefs[WEIGHTS_PREF_KEY] = payload
        user.preferences = prefs
        flag_modified(user, "preferences")
        record_audit(
            self.db,
            action="options.selection_weights.update",
            user_id=user.id,
            entity_type="options_selection_weights",
            ip_address=self.ip,
            request_id=self.request_id,
            details=payload,
        )
        await self.db.commit()
        return weights

    async def calibrate_scoring_weights(
        self,
        user: User,
        *,
        underlyings: list[str] | None = None,
        lookback_days: int = 30,
        apply_if_validated: bool = True,
    ) -> tuple[WeightCalibrationResult, bool]:
        profile = await self.config.get_default_profile(user)
        res = await calibrate_contract_scoring_weights(
            self.db,
            profile,
            underlyings=underlyings,
            lookback_days=lookback_days,
        )
        applied = False
        if apply_if_validated and res.empirically_validated:
            await self.update_scoring_weights(
                user,
                res.weights,
                validation_note=res.validation_note,
            )
            applied = True
        else:
            record_audit(
                self.db,
                action="options.selection_weights.calibrate",
                user_id=user.id,
                entity_type="options_selection_weights",
                ip_address=self.ip,
                request_id=self.request_id,
                details={
                    "empirically_validated": res.empirically_validated,
                    "snapshots_evaluated": res.snapshots_evaluated,
                    "applied": False,
                },
            )
            await self.db.commit()
        return res, applied

    async def rank_contracts_for_underlying(
        self,
        user: User,
        *,
        underlying: str,
        expiration: date | None = None,
        desired_right: OptionRight | None = None,
        weights_override: ContractScoringWeights | None = None,
        signal_quality: Decimal = Decimal("0.75"),
        planned_stop_loss_pct: Decimal | None = Decimal("30"),
        refresh_live: bool = True,
        top_n: int = 10,
        now: datetime | None = None,
    ) -> ContractSelectionReport:
        eval_now = now or datetime.now(UTC)
        sym = underlying.strip().upper()
        enriched, _ = await self.explore_chain(
            user,
            sym,
            filters=ChainFilterSpec(expiration=expiration, max_strike_distance_pct=Decimal("20")),
            refresh_live=refresh_live,
        )
        profile = await self.config.get_default_profile(user)
        limits = OptionsRiskLimits.from_profile_model(profile)
        portfolio, _ = await self.build_portfolio_state(user, profile, now=eval_now)
        weights = weights_override or self.get_scoring_weights(user)
        try:
            weights.validate()
        except ValueError as exc:
            raise AppError(422, "invalid_scoring_weights", str(exc)) from None

        scan = compute_underlying_scan(
            sym,
            self.cache.get_underlying_quote(sym),
            self.cache.get_bars(sym, "5m"),
        )
        candidates: list[EnrichedOptionLeg] = []
        quotes_by_occ: dict[str, OptionQuote] = {}
        for row in enriched.rows:
            for leg in (row.call, row.put):
                if leg is not None:
                    candidates.append(leg)
                    q = self.cache.get_option_quote(leg.occ_symbol)
                    if q is not None:
                        quotes_by_occ[leg.occ_symbol] = q

        return self.selector.rank_contracts(
            candidates,
            limits=limits,
            portfolio=portfolio,
            quotes_by_occ=quotes_by_occ,
            weights=weights,
            underlying_scan=scan,
            desired_right=desired_right,
            signal_quality=signal_quality,
            planned_stop_loss_pct=planned_stop_loss_pct,
            now=eval_now,
            top_n=top_n,
        )

    # ------------------------------------------------ M4 Pre-Trade Risk Validation
    async def validate_order(
        self,
        user: User,
        *,
        occ_symbol: str,
        action: str,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
        planned_stop_loss_pct: Decimal | None = None,
        leg_count: int = 1,
        use_margin: bool = False,
        quote_override: OptionQuote | None = None,
        now_override: datetime | None = None,
    ) -> OptionsRiskDecision:
        try:
            occ = OccSymbol.parse(occ_symbol)
        except InvalidOccSymbol as exc:
            raise AppError(422, "invalid_occ_symbol", str(exc)) from None

        now = now_override or datetime.now(UTC)
        profile = await self.config.get_default_profile(user)
        limits = OptionsRiskLimits.from_profile_model(profile)
        padded = occ.padded()
        portfolio, _ = await self.build_portfolio_state(
            user, profile, for_occ_symbol=padded, now=now
        )
        quote = (
            quote_override
            or self.cache.get_option_quote(padded)
            or self.cache.get_option_quote(occ.compact())
        )
        dte = occ.days_to_expiration(now.date())
        proposal = OptionsOrderProposal(
            occ_symbol=padded,
            underlying_symbol=occ.root,
            right=occ.right,
            strike=occ.strike,
            days_to_expiration=dte,
            contract_active=True,
            action=action,
            order_type=order_type,
            quantity=quantity,
            limit_price=limit_price,
            multiplier=100,
            leg_count=leg_count,
            use_margin=use_margin,
            planned_stop_loss_pct=planned_stop_loss_pct,
        )
        return self.risk_engine.evaluate(proposal, limits, portfolio, quote, now=now)
