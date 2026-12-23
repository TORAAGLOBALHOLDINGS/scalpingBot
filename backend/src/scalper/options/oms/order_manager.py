"""Options Order Management Service (§7, §8, §9) coordinating pre-trade risk validation, preview
tokens, deterministic idempotency, paper simulation, live triple-gated execution, and broker
reconciliation."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.db.models.identity import User
from scalper.options.brokers.base import BrokerError, BrokerUnavailable
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsPositionStatus,
    OptionsTradingMode,
)
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from scalper.options.marketdata.quotes import (
    OptionQuote,
    OptionsQuoteCache,
    get_options_quote_cache,
)
from scalper.options.oms.reconciler import (
    BrokerOrderExecutor,
    OptionsReconciler,
    ReconciliationReport,
)
from scalper.options.oms.state_machine import (
    WORKING_ORDER_STATUSES,
    OptionsInvalidTransitionError,
    OptionsPreviewTokenError,
    OptionsProhibitedOrderError,
    assert_valid_transition,
    build_client_order_id,
    enforce_long_single_leg_limit_policy,
    issue_preview_token,
    verify_preview_token,
)
from scalper.options.paper.broker import OptionsPaperBroker
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsFill,
    OptionsOrder,
    OptionsOrderEvent,
    OptionsPaperAccount,
    OptionsPosition,
    OptionsRiskEvent,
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
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.overview import active_kill_switches

log = get_logger("options.oms")


@dataclass(frozen=True, slots=True)
class OrderPreviewOutcome:
    trading_mode: OptionsTradingMode
    occ_symbol: str
    underlying_symbol: str
    option_right: OptionRight
    strike: Decimal
    expiration_date: str
    days_to_expiration: int
    action: OptionsOrderAction
    quantity: int
    limit_price: Decimal
    quote: OptionQuote | None
    decision: OptionsRiskDecision
    preview_token: str | None
    preview_expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class PaperAccountSummary:
    account: OptionsPaperAccount
    reserved_cash: Decimal
    available_settled_cash: Decimal
    open_positions_count: int
    working_orders_count: int
    unrealized_pnl: Decimal
    total_equity: Decimal
    realized_pnl_today: Decimal
    trades_today: int


class OptionsOrderManager:
    def __init__(
        self,
        db: AsyncSession,
        brokerage: OptionsBrokerageService,
        config: OptionsConfigService,
        *,
        preview_secret: bytes,
        quote_cache: OptionsQuoteCache | None = None,
        paper_broker: OptionsPaperBroker | None = None,
        reconciler: OptionsReconciler | None = None,
        live_executor: BrokerOrderExecutor | None = None,
        server_live_enabled: bool = False,
        ip: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.db = db
        self.brokerage = brokerage
        self.config = config
        self.preview_secret = preview_secret
        self.cache = quote_cache or get_options_quote_cache()
        self.paper_broker = paper_broker or OptionsPaperBroker()
        self.reconciler = reconciler or OptionsReconciler()
        self.live_executor = live_executor
        self.server_live_enabled = server_live_enabled
        self.risk_engine = OptionsRiskEngine()
        self.ip = ip
        self.request_id = request_id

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

    def _effective_mode(self, acct: OptionsBrokerageAccount | None) -> OptionsTradingMode:
        if (
            acct is not None
            and acct.live_enabled
            and acct.trading_mode is OptionsTradingMode.LIVE
            and self.server_live_enabled
        ):
            return OptionsTradingMode.LIVE
        return OptionsTradingMode.PAPER

    def _is_sandbox_broker_routed(self, acct: OptionsBrokerageAccount | None) -> bool:
        """Return True when PAPER mode has an active connected SANDBOX brokerage account
        (e.g. tastytrade cert ``5WP82027``) and a configured broker order executor."""
        return bool(
            self.live_executor is not None
            and acct is not None
            and acct.environment is OptionsEnvironment.SANDBOX
            and acct.status is OptionsAccountStatus.ACTIVE
            and acct.broker_account_number
        )

    async def build_live_or_paper_portfolio_state(
        self,
        user: User,
        profile: OptionsRiskProfile,
        *,
        for_occ_symbol: str | None = None,
        exclude_working_order_id: uuid.UUID | None = None,
        now: datetime | None = None,
    ) -> tuple[OptionsPortfolioState, OptionsBrokerageAccount | None, OptionsPaperAccount | None]:
        ts = now or datetime.now(UTC)
        limits = OptionsRiskLimits.from_profile_model(profile)
        acct = await self._primary_account(user)
        mode = self._effective_mode(acct)
        ks = await active_kill_switches(self.db, user.id)

        paper_acct: OptionsPaperAccount | None = None
        if mode is OptionsTradingMode.LIVE and acct is not None:
            snap = (
                await self.db.execute(
                    select(OptionsAccountSnapshot)
                    .where(OptionsAccountSnapshot.account_id == acct.id)
                    .order_by(OptionsAccountSnapshot.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            cash = snap.cash_balance if snap is not None else Decimal(0)
            settled = snap.settled_cash_estimate if snap is not None else Decimal(0)
            bp = (
                snap.derivative_buying_power
                if (snap is not None and snap.derivative_buying_power > 0)
                else settled
            )
        else:
            paper_acct = await self.paper_broker.get_or_create_account(
                self.db, user.id, profile, now=ts
            )
            working_orders = list(
                (
                    await self.db.execute(
                        select(OptionsOrder).where(
                            OptionsOrder.user_id == user.id,
                            OptionsOrder.trading_mode == OptionsTradingMode.PAPER,
                            OptionsOrder.action == OptionsOrderAction.BUY_TO_OPEN,
                            OptionsOrder.status.in_([s for s in WORKING_ORDER_STATUSES]),
                        )
                    )
                ).scalars()
            )
            fee_per = limits.commission_per_contract_open + limits.fees_per_contract
            reserved = Decimal(0)
            for wo in working_orders:
                if exclude_working_order_id is not None and wo.id == exclude_working_order_id:
                    continue
                rem = max(0, wo.quantity - wo.filled_quantity)
                if rem > 0:
                    reserved += wo.limit_price * Decimal(wo.multiplier) * Decimal(
                        rem
                    ) + fee_per * Decimal(rem)
            cash = max(Decimal(0), paper_acct.cash_balance - reserved)
            settled = max(Decimal(0), paper_acct.settled_cash - reserved)
            bp = settled if limits.settled_cash_only else cash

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

        working_all = list(
            (
                await self.db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user.id,
                        OptionsOrder.trading_mode == mode,
                        OptionsOrder.status.in_([s for s in WORKING_ORDER_STATUSES]),
                    )
                )
            ).scalars()
        )
        open_pairs = frozenset(
            (o.occ_symbol, o.action.value)
            for o in working_all
            if exclude_working_order_id is None or o.id != exclude_working_order_id
        )

        # Daily realized P&L, trades today, and consecutive loss streak in profile timezone
        tz = ZoneInfo(limits.timezone)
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

        # Count today's executed BUY_TO_OPEN orders (filled or partially filled)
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
            open_positions_count=len(open_positions),
            trades_today=trades_today,
            consecutive_losses=consec_losses,
            held_contracts_for_symbol=held_for_sym,
            open_order_symbols_and_actions=open_pairs,
            kill_switch_active=bool(ks),
            kill_switch_reason=ks[0].reason if ks else None,
        )
        return pf, acct, paper_acct

    def _parse_occ(self, occ_symbol: str) -> OccSymbol:
        try:
            return OccSymbol.parse(occ_symbol)
        except InvalidOccSymbol as exc:
            raise AppError(422, "invalid_occ_symbol", str(exc)) from None

    async def _record_risk_event(
        self,
        user: User,
        mode: OptionsTradingMode,
        occ_symbol: str,
        action: str,
        decision: OptionsRiskDecision,
        *,
        order_id: uuid.UUID | None = None,
    ) -> OptionsRiskEvent:
        failed = [c.name for c in decision.checks if not c.passed]
        ev = OptionsRiskEvent(
            user_id=user.id,
            trading_mode=mode,
            order_id=order_id,
            occ_symbol=occ_symbol,
            action=action,
            approved=decision.approved,
            halt=decision.halt,
            estimated_debit=decision.estimated_debit,
            estimated_fees=decision.estimated_fees,
            max_possible_loss=decision.max_possible_loss,
            failed_checks=failed,
            checks=[
                {
                    "name": c.name,
                    "verdict": c.verdict.value,
                    "passed": c.passed,
                    "message": c.message,
                    "details": dict(c.details),
                }
                for c in decision.checks
            ],
        )
        self.db.add(ev)
        return ev

    async def preview_order(
        self,
        user: User,
        *,
        occ_symbol: str,
        action: str,
        order_type: str = "limit",
        time_in_force: str = "day",
        quantity: int,
        limit_price: Decimal,
        leg_count: int = 1,
        use_margin: bool = False,
        auto_exercise: bool = False,
        planned_stop_loss_pct: Decimal | None = None,
        now: datetime | None = None,
    ) -> OrderPreviewOutcome:
        ts = now or datetime.now(UTC)
        occ = self._parse_occ(occ_symbol)
        try:
            parsed_action, parsed_type, parsed_tif = enforce_long_single_leg_limit_policy(
                action=action,
                order_type=order_type,
                time_in_force=time_in_force,
                quantity=quantity,
                limit_price=limit_price,
                leg_count=leg_count,
                use_margin=use_margin,
                auto_exercise=auto_exercise,
            )
        except OptionsProhibitedOrderError as exc:
            raise AppError(422, "prohibited_options_order", str(exc)) from None

        profile = await self.config.get_default_profile(user)
        limits = OptionsRiskLimits.from_profile_model(profile)
        pf, acct, _ = await self.build_live_or_paper_portfolio_state(
            user, profile, for_occ_symbol=occ.padded(), now=ts
        )
        quote = self.cache.get_option_quote(occ.padded())
        dte = (occ.expiration - ts.astimezone(ZoneInfo(limits.timezone)).date()).days

        dry_run_fees: Decimal | None = None
        if (
            pf.trading_mode is OptionsTradingMode.LIVE
            and self.live_executor is not None
            and acct is not None
            and acct.broker_account_number
        ):
            try:
                dry = await self.live_executor.dry_run_order(
                    acct.broker_account_number,
                    occ_symbol=occ.padded(),
                    action=parsed_action,
                    quantity=quantity,
                    limit_price=limit_price,
                    time_in_force=parsed_tif,
                )
                dry_run_fees = dry.estimated_fees
            except BrokerError as exc:
                log.warning("options_preview_dry_run_failed", error=str(exc)[:160])

        proposal = OptionsOrderProposal(
            occ_symbol=occ.padded(),
            underlying_symbol=occ.root,
            right=occ.right,
            strike=occ.strike,
            days_to_expiration=dte,
            contract_active=dte >= 0,
            action=parsed_action.value,
            order_type=parsed_type.value,
            quantity=quantity,
            limit_price=limit_price,
            leg_count=leg_count,
            use_margin=use_margin,
            planned_stop_loss_pct=planned_stop_loss_pct,
            broker_dry_run_fees=dry_run_fees,
        )
        decision = self.risk_engine.evaluate(
            proposal, quote=quote, limits=limits, portfolio=pf, now=ts
        )
        await self._record_risk_event(
            user, pf.trading_mode, occ.padded(), parsed_action.value, decision
        )
        await self.db.commit()

        token: str | None = None
        expires_at: datetime | None = None
        if decision.approved:
            token, exp_s = issue_preview_token(
                self.preview_secret,
                user_id=user.id,
                trading_mode=pf.trading_mode,
                occ_symbol=occ.padded(),
                action=parsed_action,
                quantity=quantity,
                limit_price=limit_price,
                now_epoch=int(ts.timestamp()),
            )
            expires_at = datetime.fromtimestamp(exp_s, tz=UTC)

        return OrderPreviewOutcome(
            trading_mode=pf.trading_mode,
            occ_symbol=occ.padded(),
            underlying_symbol=occ.root,
            option_right=occ.right,
            strike=occ.strike,
            expiration_date=occ.expiration.isoformat(),
            days_to_expiration=dte,
            action=parsed_action,
            quantity=quantity,
            limit_price=limit_price,
            quote=quote,
            decision=decision,
            preview_token=token,
            preview_expires_at=expires_at,
        )

    async def submit_order(
        self,
        user: User,
        *,
        occ_symbol: str,
        action: str,
        order_type: str = "limit",
        time_in_force: str = "day",
        quantity: int,
        limit_price: Decimal,
        idempotency_key: str,
        preview_token: str | None,
        confirmed: bool,
        strategy_id: uuid.UUID | None = None,
        profit_target_pct: Decimal | None = None,
        stop_threshold_pct: Decimal | None = None,
        underlying_invalidation_price: Decimal | None = None,
        max_hold_minutes: int | None = None,
        close_reason: str | None = None,
        bypass_preview_for_reduce_only: bool = False,
        now: datetime | None = None,
    ) -> tuple[OptionsOrder, bool]:
        """Validate, persist, and execute an options order.

        Returns ``(order, idempotent_replay)``.
        """
        if not confirmed:
            raise AppError(
                400,
                "confirmation_required",
                "Explicit user confirmation is required before submitting an options order.",
            )

        ts = now or datetime.now(UTC)
        occ = self._parse_occ(occ_symbol)
        try:
            parsed_action, parsed_type, parsed_tif = enforce_long_single_leg_limit_policy(
                action=action,
                order_type=order_type,
                time_in_force=time_in_force,
                quantity=quantity,
                limit_price=limit_price,
            )
        except OptionsProhibitedOrderError as exc:
            raise AppError(422, "prohibited_options_order", str(exc)) from None

        client_order_id = build_client_order_id(
            user_id=user.id,
            occ_symbol=occ.padded(),
            action=parsed_action,
            idempotency_key=idempotency_key,
        )

        # Idempotency check BEFORE risk/execution so retries return the original order cleanly
        existing = (
            await self.db.execute(
                select(OptionsOrder).where(OptionsOrder.client_order_id == client_order_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.user_id != user.id:
                raise AppError(409, "duplicate_client_order_id", "Client order id collision.")
            return existing, True

        profile = await self.config.get_default_profile(user)
        limits = OptionsRiskLimits.from_profile_model(profile)
        pf, acct, paper_acct = await self.build_live_or_paper_portfolio_state(
            user, profile, for_occ_symbol=occ.padded(), now=ts
        )

        tok_hash: str | None = None
        if not (
            bypass_preview_for_reduce_only and parsed_action is OptionsOrderAction.SELL_TO_CLOSE
        ):
            try:
                tok_hash = verify_preview_token(
                    self.preview_secret,
                    preview_token or "",
                    user_id=user.id,
                    trading_mode=pf.trading_mode,
                    occ_symbol=occ.padded(),
                    action=parsed_action,
                    quantity=quantity,
                    limit_price=limit_price,
                    now_epoch=int(ts.timestamp()),
                )
            except OptionsPreviewTokenError as exc:
                raise AppError(409, "invalid_preview_token", str(exc)) from None

        quote = self.cache.get_option_quote(occ.padded())
        dte = (occ.expiration - ts.astimezone(ZoneInfo(limits.timezone)).date()).days
        proposal = OptionsOrderProposal(
            occ_symbol=occ.padded(),
            underlying_symbol=occ.root,
            right=occ.right,
            strike=occ.strike,
            days_to_expiration=dte,
            contract_active=dte >= 0,
            action=parsed_action.value,
            order_type=parsed_type.value,
            quantity=quantity,
            limit_price=limit_price,
            planned_stop_loss_pct=stop_threshold_pct,
        )
        decision = self.risk_engine.evaluate(
            proposal, quote=quote, limits=limits, portfolio=pf, now=ts
        )
        if not decision.approved:
            await self._record_risk_event(
                user, pf.trading_mode, occ.padded(), parsed_action.value, decision
            )
            await self.db.commit()
            failed = [c.name for c in decision.checks if not c.passed]
            raise AppError(
                422,
                "options_risk_rejected",
                f"Options pre-trade risk engine rejected order: {', '.join(failed)}",
            )

        sandbox_routed = (
            pf.trading_mode is OptionsTradingMode.PAPER and self._is_sandbox_broker_routed(acct)
        )
        # Persist order in PENDING_SUBMIT inside a SAVEPOINT so any unhandled exception rolls back
        # ONLY the half-submitted order/events without expiring outer ORM objects in engine loops!
        async with self.db.begin_nested():
            order = OptionsOrder(
                user_id=user.id,
                trading_mode=pf.trading_mode,
                brokerage_account_id=(
                    acct.id
                    if (
                        acct is not None
                        and (pf.trading_mode is OptionsTradingMode.LIVE or sandbox_routed)
                    )
                    else None
                ),
                paper_account_id=(
                    paper_acct.id
                    if pf.trading_mode is OptionsTradingMode.PAPER and paper_acct
                    else None
                ),
                strategy_id=strategy_id,
                client_order_id=client_order_id,
                preview_token_hash=tok_hash,
                occ_symbol=occ.padded(),
                underlying_symbol=occ.root,
                option_right=occ.right,
                strike=occ.strike,
                expiration_date=occ.expiration,
                multiplier=100,
                action=parsed_action,
                order_type=parsed_type,
                time_in_force=parsed_tif,
                quantity=quantity,
                filled_quantity=0,
                limit_price=limit_price,
                estimated_fees=decision.estimated_fees,
                realized_fees=Decimal(0),
                status=OptionsOrderStatus.PENDING_SUBMIT,
                profit_target_pct=profit_target_pct,
                stop_threshold_pct=stop_threshold_pct,
                underlying_invalidation_price=underlying_invalidation_price,
                max_hold_minutes=max_hold_minutes,
                submitted_at=ts,
                raw_broker={"close_reason": close_reason} if close_reason else {},
            )
            self.db.add(order)
            await self.db.flush()

            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=None,
                    to_status=OptionsOrderStatus.PENDING_SUBMIT.value,
                    event_type="order_created",
                    message=(
                        f"Persisted {pf.trading_mode.value} {parsed_action.value} "
                        f"{quantity}x {occ.padded()} @ {limit_price}"
                    ),
                    payload={"client_order_id": client_order_id},
                )
            )
            await self._record_risk_event(
                user,
                pf.trading_mode,
                occ.padded(),
                parsed_action.value,
                decision,
                order_id=order.id,
            )
            await self.db.flush()

            if pf.trading_mode is OptionsTradingMode.PAPER:
                assert paper_acct is not None
                proceed_paper = True
                if sandbox_routed and acct is not None:
                    proceed_paper = await self._execute_sandbox_broker_order(
                        user, acct, order, parsed_tif, ts
                    )
                if proceed_paper:
                    await self.paper_broker.execute_or_rest_order(
                        self.db, paper_acct, order, quote, limits, now=ts
                    )
            else:
                await self._execute_live_order(user, acct, order, parsed_tif, ts)

            record_audit(
                self.db,
                action="options.order.submit",
                user_id=user.id,
                entity_type="options_order",
                entity_id=order.id,
                ip_address=self.ip,
                request_id=self.request_id,
                details={
                    "trading_mode": pf.trading_mode.value,
                    "occ_symbol": occ.padded(),
                    "action": parsed_action.value,
                    "quantity": quantity,
                    "limit_price": str(limit_price),
                    "status": order.status.value,
                    "broker_order_id": order.broker_order_id,
                },
            )
        await self.db.commit()
        await self.db.refresh(order)
        return order, False

    async def _execute_sandbox_broker_order(
        self,
        user: User,
        acct: OptionsBrokerageAccount,
        order: OptionsOrder,
        tif: Any,
        ts: datetime,
    ) -> bool:
        """Route PAPER orders through the connected SANDBOX brokerage account (dry-run + submit).

        Returns ``True`` when local OPRA paper fill evaluation may proceed, or ``False`` when the
        sandbox broker rejected or timed out the submission (leaving ``order`` in ``REJECTED`` or
        ``UNKNOWN``).
        """
        assert self.live_executor is not None and acct.broker_account_number
        acct_num = acct.broker_account_number

        if order.action is OptionsOrderAction.SELL_TO_CLOSE:
            # Check if the sandbox broker holds the filled contract (dry-run approved); if the
            # sandbox cert engine left the earlier BUY_TO_OPEN resting Live (unfilled on cert),
            # cancel that resting entry on the sandbox account so no orphan remains on close.
            can_submit_close = False
            try:
                dry_close = await self.live_executor.dry_run_order(
                    acct_num,
                    occ_symbol=order.occ_symbol,
                    action=order.action,
                    quantity=order.quantity,
                    limit_price=order.limit_price,
                    time_in_force=tif,
                )
                can_submit_close = dry_close.approved
            except (TimeoutError, BrokerError):
                can_submit_close = False

            if can_submit_close:
                try:
                    snap_close = await self.live_executor.submit_order(
                        acct_num,
                        client_order_id=order.client_order_id,
                        occ_symbol=order.occ_symbol,
                        action=order.action,
                        quantity=order.quantity,
                        limit_price=order.limit_price,
                        time_in_force=tif,
                    )
                    order.broker_order_id = snap_close.broker_order_id
                    order.raw_broker = {
                        **dict(order.raw_broker or {}),
                        **dict(snap_close.raw),
                        "sandbox_account_number": acct_num,
                        "sandbox_broker_status": snap_close.status.value,
                    }
                    self.db.add(
                        OptionsOrderEvent(
                            user_id=user.id,
                            order_id=order.id,
                            from_status=order.status.value,
                            to_status=order.status.value,
                            event_type="sandbox_broker_order_submitted",
                            message=(
                                f"Submitted SELL_TO_CLOSE to {acct.broker} sandbox account "
                                f"{acct_num} (broker_order_id={snap_close.broker_order_id})"
                            ),
                            payload={
                                "broker_order_id": snap_close.broker_order_id,
                                "account_number": acct_num,
                                "broker_status": snap_close.status.value,
                            },
                        )
                    )
                except (TimeoutError, BrokerError):
                    pass
                return True

            canceled_ids: list[str] = []
            try:
                open_brk = await self.live_executor.list_orders(acct_num)
                for bo in open_brk:
                    if (
                        bo.occ_symbol.strip() == order.occ_symbol.strip()
                        and bo.action is OptionsOrderAction.BUY_TO_OPEN
                        and not bo.status.is_terminal
                        and bo.broker_order_id
                    ):
                        await self.live_executor.cancel_order(acct_num, bo.broker_order_id)
                        canceled_ids.append(bo.broker_order_id)
            except (TimeoutError, BrokerError):
                pass
            if canceled_ids:
                order.raw_broker = {
                    **dict(order.raw_broker or {}),
                    "sandbox_account_number": acct_num,
                    "sandbox_canceled_entry_order_ids": canceled_ids,
                }
                self.db.add(
                    OptionsOrderEvent(
                        user_id=user.id,
                        order_id=order.id,
                        from_status=order.status.value,
                        to_status=order.status.value,
                        event_type="sandbox_working_entry_canceled_on_close",
                        message=(
                            f"Canceled resting sandbox BUY_TO_OPEN order(s) {canceled_ids} on "
                            f"{acct_num} upon paper position exit"
                        ),
                        payload={"canceled_broker_order_ids": canceled_ids},
                    )
                )
            return True

        # BUY_TO_OPEN: mandatory sandbox dry-run preflight followed by actual order submission
        try:
            dry = await self.live_executor.dry_run_order(
                acct_num,
                occ_symbol=order.occ_symbol,
                action=order.action,
                quantity=order.quantity,
                limit_price=order.limit_price,
                time_in_force=tif,
            )
        except (TimeoutError, BrokerError) as exc:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = f"sandbox_dry_run_failed:{str(exc)[:180]}"
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="sandbox_broker_dry_run_failed",
                    message=str(exc)[:512],
                    payload={"account_number": acct_num},
                )
            )
            return False

        if not dry.approved:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = "sandbox_broker_dry_run_rejected"
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="sandbox_broker_dry_run_rejected",
                    message="; ".join(dry.warnings)[:512] or "Sandbox broker dry-run rejected",
                    payload={"warnings": list(dry.warnings), "account_number": acct_num},
                )
            )
            return False

        try:
            snap = await self.live_executor.submit_order(
                acct_num,
                client_order_id=order.client_order_id,
                occ_symbol=order.occ_symbol,
                action=order.action,
                quantity=order.quantity,
                limit_price=order.limit_price,
                time_in_force=tif,
            )
        except (TimeoutError, BrokerUnavailable) as exc:
            prev = order.status
            assert_valid_transition(prev, OptionsOrderStatus.UNKNOWN)
            order.status = OptionsOrderStatus.UNKNOWN
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.UNKNOWN.value,
                    event_type="sandbox_broker_submit_timeout_unknown",
                    message=(
                        f"Sandbox submission outcome uncertain ({type(exc).__name__}: "
                        f"{str(exc)[:160]}). Marked UNKNOWN."
                    ),
                    payload={"account_number": acct_num},
                )
            )
            return False
        except BrokerError as exc:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = str(exc)[:512]
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="sandbox_broker_submit_rejected",
                    message=str(exc)[:512],
                    payload={"account_number": acct_num},
                )
            )
            return False

        order.broker_order_id = snap.broker_order_id
        order.raw_broker = {
            **dict(order.raw_broker or {}),
            **dict(snap.raw),
            "sandbox_account_number": acct_num,
            "sandbox_broker_status": snap.status.value,
        }
        self.db.add(
            OptionsOrderEvent(
                user_id=user.id,
                order_id=order.id,
                from_status=order.status.value,
                to_status=order.status.value,
                event_type="sandbox_broker_order_submitted",
                message=(
                    f"Submitted to {acct.broker} sandbox account {acct_num}: "
                    f"broker_order_id={snap.broker_order_id} ({snap.status.value})"
                ),
                payload={
                    "broker_order_id": snap.broker_order_id,
                    "account_number": acct_num,
                    "broker_status": snap.status.value,
                },
            )
        )
        if snap.status is OptionsOrderStatus.REJECTED:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = snap.rejection_reason or "sandbox_broker_rejected"
            order.completed_at = snap.updated_at or ts
            return False
        return True

    async def _execute_live_order(
        self,
        user: User,
        acct: OptionsBrokerageAccount | None,
        order: OptionsOrder,
        tif: Any,
        ts: datetime,
    ) -> None:
        # Triple live execution gate
        if (
            not self.server_live_enabled
            or acct is None
            or not acct.live_enabled
            or acct.trading_mode is not OptionsTradingMode.LIVE
            or not acct.broker_account_number
        ):
            assert_valid_transition(order.status, OptionsOrderStatus.REJECTED)
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = "live_execution_gate_closed"
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="live_gate_blocked",
                    message="Live options execution gate is closed.",
                    payload={},
                )
            )
            return

        if self.live_executor is None:
            assert_valid_transition(order.status, OptionsOrderStatus.REJECTED)
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = "live_executor_not_configured"
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="live_executor_missing",
                    message="Live broker order executor is not enabled.",
                    payload={},
                )
            )
            return

        # Mandatory dry-run gate in the same request before POST /orders
        try:
            dry = await self.live_executor.dry_run_order(
                acct.broker_account_number,
                occ_symbol=order.occ_symbol,
                action=order.action,
                quantity=order.quantity,
                limit_price=order.limit_price,
                time_in_force=tif,
            )
        except (TimeoutError, BrokerError) as exc:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = f"dry_run_failed:{str(exc)[:180]}"
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="broker_dry_run_failed",
                    message=str(exc)[:512],
                    payload={},
                )
            )
            return

        if not dry.approved:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = "broker_dry_run_rejected"
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="broker_dry_run_rejected",
                    message="; ".join(dry.warnings)[:512] or "Broker dry-run rejected order",
                    payload={"warnings": list(dry.warnings)},
                )
            )
            return

        # Actual submission: NEVER blindly retry on timeout! Mark UNKNOWN for reconciliation.
        try:
            snap = await self.live_executor.submit_order(
                acct.broker_account_number,
                client_order_id=order.client_order_id,
                occ_symbol=order.occ_symbol,
                action=order.action,
                quantity=order.quantity,
                limit_price=order.limit_price,
                time_in_force=tif,
            )
        except (TimeoutError, BrokerUnavailable) as exc:
            prev = order.status
            assert_valid_transition(prev, OptionsOrderStatus.UNKNOWN)
            order.status = OptionsOrderStatus.UNKNOWN
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.UNKNOWN.value,
                    event_type="broker_submit_timeout_unknown",
                    message=(
                        f"Submission outcome uncertain ({type(exc).__name__}: {str(exc)[:160]}). "
                        "Marked UNKNOWN; automatic retry is prohibited until reconciled."
                    ),
                    payload={},
                )
            )
            return
        except BrokerError as exc:
            prev = order.status
            order.status = OptionsOrderStatus.REJECTED
            order.rejection_reason = str(exc)[:512]
            order.completed_at = ts
            self.db.add(
                OptionsOrderEvent(
                    user_id=user.id,
                    order_id=order.id,
                    from_status=prev.value,
                    to_status=OptionsOrderStatus.REJECTED.value,
                    event_type="broker_submit_rejected",
                    message=str(exc)[:512],
                    payload={},
                )
            )
            return

        prev = order.status
        assert_valid_transition(prev, snap.status)
        order.broker_order_id = snap.broker_order_id
        order.status = snap.status
        order.filled_quantity = snap.filled_quantity
        order.avg_fill_price = snap.avg_fill_price
        order.realized_fees = snap.fees
        order.rejection_reason = snap.rejection_reason
        order.raw_broker = dict(snap.raw)
        if snap.status.is_terminal:
            order.completed_at = snap.updated_at or ts
        if snap.filled_quantity > 0:
            await self.reconciler.apply_live_fill_delta(
                self.db,
                order,
                prev_filled=0,
                new_filled=snap.filled_quantity,
                fill_price=snap.avg_fill_price or order.limit_price,
                delta_fees=snap.fees,
                ts=snap.updated_at or ts,
            )
        self.db.add(
            OptionsOrderEvent(
                user_id=user.id,
                order_id=order.id,
                from_status=prev.value,
                to_status=snap.status.value,
                event_type="broker_submit_response",
                message=f"Broker order {snap.broker_order_id} -> {snap.status.value}",
                payload={"broker_order_id": snap.broker_order_id},
            )
        )

    async def modify_order(
        self,
        user: User,
        order_id: uuid.UUID,
        *,
        new_limit_price: Decimal,
        now: datetime | None = None,
    ) -> OptionsOrder:
        ts = now or datetime.now(UTC)
        if new_limit_price <= 0:
            raise AppError(422, "invalid_limit_price", "New limit price must be positive.")
        order = await self.db.get(OptionsOrder, order_id)
        if order is None or order.user_id != user.id:
            raise AppError(404, "order_not_found", "Options order not found.")
        if order.status is OptionsOrderStatus.UNKNOWN:
            raise AppError(
                409,
                "order_unknown_requires_reconcile",
                "Order status is UNKNOWN; reconcile with broker before modifying.",
            )
        if order.status not in {OptionsOrderStatus.ACCEPTED, OptionsOrderStatus.PARTIALLY_FILLED}:
            raise AppError(
                409,
                "order_not_modifiable",
                f"Cannot modify order in status '{order.status.value}'.",
            )

        profile = await self.config.get_default_profile(user)
        limits = OptionsRiskLimits.from_profile_model(profile)
        rem_qty = order.quantity - order.filled_quantity

        if order.action is OptionsOrderAction.BUY_TO_OPEN:
            pf, _, _ = await self.build_live_or_paper_portfolio_state(
                user,
                profile,
                for_occ_symbol=order.occ_symbol,
                exclude_working_order_id=order.id,
                now=ts,
            )
            new_debit = new_limit_price * Decimal(order.multiplier) * Decimal(rem_qty)
            rem_fees = (limits.commission_per_contract_open + limits.fees_per_contract) * Decimal(
                rem_qty
            )
            if new_debit > limits.max_premium_per_trade:
                raise AppError(
                    422,
                    "exceeds_premium_ceiling",
                    f"Modified debit {new_debit} exceeds max_premium_per_trade "
                    f"{limits.max_premium_per_trade}.",
                )
            if new_debit + rem_fees > limits.max_loss_per_trade:
                raise AppError(
                    422,
                    "exceeds_max_loss",
                    f"Modified max loss {new_debit + rem_fees} exceeds max_loss_per_trade "
                    f"{limits.max_loss_per_trade}.",
                )
            usable = pf.settled_cash if limits.settled_cash_only else pf.cash_balance
            if new_debit + rem_fees > usable:
                raise AppError(
                    422,
                    "insufficient_settled_cash",
                    f"Modified order cost {new_debit + rem_fees} exceeds available settled "
                    f"cash {usable}.",
                )

        old_price = order.limit_price
        acct_for_mod = await self._primary_account(user) if order.broker_order_id else None
        if (
            order.trading_mode is OptionsTradingMode.LIVE
            and self.live_executor is not None
            and order.broker_order_id
        ):
            if acct_for_mod is None or not acct_for_mod.broker_account_number:
                raise AppError(409, "broker_disconnected", "Live brokerage account unavailable.")
            snap = await self.live_executor.replace_order(
                acct_for_mod.broker_account_number,
                order.broker_order_id,
                quantity=order.quantity,
                limit_price=new_limit_price,
                time_in_force=order.time_in_force,
            )
            order.broker_order_id = snap.broker_order_id
            order.limit_price = snap.limit_price
            order.status = snap.status
        elif (
            order.trading_mode is OptionsTradingMode.PAPER
            and self.live_executor is not None
            and order.broker_order_id
            and self._is_sandbox_broker_routed(acct_for_mod)
        ):
            assert acct_for_mod is not None and acct_for_mod.broker_account_number
            try:
                snap = await self.live_executor.replace_order(
                    acct_for_mod.broker_account_number,
                    order.broker_order_id,
                    quantity=order.quantity,
                    limit_price=new_limit_price,
                    time_in_force=order.time_in_force,
                )
                order.broker_order_id = snap.broker_order_id
            except (TimeoutError, BrokerError):
                pass
            order.limit_price = new_limit_price
        else:
            order.limit_price = new_limit_price

        self.db.add(
            OptionsOrderEvent(
                user_id=user.id,
                order_id=order.id,
                from_status=order.status.value,
                to_status=order.status.value,
                event_type="order_modified",
                message=f"Modified limit price {old_price} -> {order.limit_price}",
                payload={
                    "old_limit_price": str(old_price),
                    "new_limit_price": str(order.limit_price),
                },
            )
        )

        if order.trading_mode is OptionsTradingMode.PAPER:
            paper_acct = await self.paper_broker.get_or_create_account(
                self.db, user.id, profile, now=ts
            )
            q = self.cache.get_option_quote(order.occ_symbol)
            if q is not None and q.bid is not None and q.ask is not None and q.bid > 0:
                await self.paper_broker.execute_or_rest_order(
                    self.db, paper_acct, order, q, limits, now=ts
                )

        await self.db.commit()
        await self.db.refresh(order)
        return order

    async def cancel_order(
        self, user: User, order_id: uuid.UUID, *, now: datetime | None = None
    ) -> OptionsOrder:
        ts = now or datetime.now(UTC)
        order = await self.db.get(OptionsOrder, order_id)
        if order is None or order.user_id != user.id:
            raise AppError(404, "order_not_found", "Options order not found.")
        if order.status is OptionsOrderStatus.UNKNOWN:
            raise AppError(
                409,
                "order_unknown_requires_reconcile",
                "Order status is UNKNOWN; reconcile with broker before canceling.",
            )
        if order.status.is_terminal:
            raise AppError(
                409,
                "order_already_terminal",
                f"Order is already terminal ({order.status.value}).",
            )

        acct_for_cancel = await self._primary_account(user) if order.broker_order_id else None
        if (
            order.trading_mode is OptionsTradingMode.LIVE
            and self.live_executor is not None
            and order.broker_order_id
        ):
            if acct_for_cancel is None or not acct_for_cancel.broker_account_number:
                raise AppError(409, "broker_disconnected", "Live brokerage account unavailable.")
            await self.live_executor.cancel_order(
                acct_for_cancel.broker_account_number, order.broker_order_id
            )
        elif (
            order.trading_mode is OptionsTradingMode.PAPER
            and self.live_executor is not None
            and order.broker_order_id
            and self._is_sandbox_broker_routed(acct_for_cancel)
        ):
            assert acct_for_cancel is not None and acct_for_cancel.broker_account_number
            try:
                await self.live_executor.cancel_order(
                    acct_for_cancel.broker_account_number, order.broker_order_id
                )
            except (TimeoutError, BrokerError):
                pass

        prev = order.status
        try:
            assert_valid_transition(prev, OptionsOrderStatus.CANCELED)
        except OptionsInvalidTransitionError as exc:
            raise AppError(409, "invalid_order_transition", str(exc)) from None
        order.status = OptionsOrderStatus.CANCELED
        order.completed_at = ts
        self.db.add(
            OptionsOrderEvent(
                user_id=user.id,
                order_id=order.id,
                from_status=prev.value,
                to_status=OptionsOrderStatus.CANCELED.value,
                event_type="order_canceled",
                message="Order canceled by user",
                payload={},
            )
        )
        record_audit(
            self.db,
            action="options.order.cancel",
            user_id=user.id,
            entity_type="options_order",
            entity_id=order.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={"occ_symbol": order.occ_symbol},
        )
        await self.db.commit()
        await self.db.refresh(order)
        return order

    async def close_position(
        self,
        user: User,
        position_id: uuid.UUID,
        *,
        limit_price: Decimal | None = None,
        quantity: int | None = None,
        close_reason: str | None = None,
        now: datetime | None = None,
    ) -> OptionsOrder:
        """Submit a reduce-only ``SELL_TO_CLOSE`` limit order (allowed when Kill Switch active)."""
        ts = now or datetime.now(UTC)
        pos = await self.db.get(OptionsPosition, position_id)
        if pos is None or pos.user_id != user.id:
            raise AppError(404, "position_not_found", "Options position not found.")
        if pos.status is not OptionsPositionStatus.OPEN or pos.quantity <= 0:
            raise AppError(409, "position_not_open", "Options position is already closed.")

        close_qty = quantity if quantity is not None else pos.quantity
        if close_qty <= 0 or close_qty > pos.quantity:
            raise AppError(422, "invalid_close_quantity", "Invalid close quantity for position.")

        q = self.cache.get_option_quote(pos.occ_symbol)
        px = limit_price
        if px is None:
            if q is None or q.bid is None or q.bid <= 0:
                raise AppError(
                    409,
                    "missing_executable_bid",
                    "No executable bid quote available to price close order; specify an "
                    "explicit limit_price or refresh quotes.",
                )
            px = q.bid

        idem = f"close-{pos.id}-{int(ts.timestamp())}-{close_qty}"
        order, _ = await self.submit_order(
            user,
            occ_symbol=pos.occ_symbol,
            action=OptionsOrderAction.SELL_TO_CLOSE.value,
            order_type="limit",
            time_in_force="day",
            quantity=close_qty,
            limit_price=px,
            idempotency_key=idem,
            preview_token=None,
            confirmed=True,
            close_reason=close_reason,
            bypass_preview_for_reduce_only=True,
            now=ts,
        )
        return order

    async def close_all_positions(
        self, user: User, *, now: datetime | None = None
    ) -> list[OptionsOrder]:
        ts = now or datetime.now(UTC)
        acct = await self._primary_account(user)
        mode = self._effective_mode(acct)
        open_pos = list(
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
        orders: list[OptionsOrder] = []
        for pos in open_pos:
            q = self.cache.get_option_quote(pos.occ_symbol)
            px = q.bid if (q is not None and q.bid is not None and q.bid > 0) else pos.current_bid
            if px is None or px <= 0:
                continue
            ord_row = await self.close_position(user, pos.id, limit_price=px, now=ts)
            orders.append(ord_row)
        return orders

    async def list_orders(
        self, user: User, *, limit: int = 100, status_filter: str | None = None
    ) -> list[OptionsOrder]:
        stmt = (
            select(OptionsOrder)
            .where(OptionsOrder.user_id == user.id)
            .order_by(OptionsOrder.created_at.desc())
            .limit(min(250, max(1, limit)))
        )
        if status_filter:
            stmt = stmt.where(OptionsOrder.status == OptionsOrderStatus(status_filter))
        return list((await self.db.execute(stmt)).scalars())

    async def get_order_events(
        self, user: User, order_id: uuid.UUID
    ) -> tuple[OptionsOrder, list[OptionsOrderEvent], list[OptionsFill]]:
        order = await self.db.get(OptionsOrder, order_id)
        if order is None or order.user_id != user.id:
            raise AppError(404, "order_not_found", "Options order not found.")
        events = list(
            (
                await self.db.execute(
                    select(OptionsOrderEvent)
                    .where(OptionsOrderEvent.order_id == order.id)
                    .order_by(OptionsOrderEvent.created_at.asc())
                )
            ).scalars()
        )
        fills = list(
            (
                await self.db.execute(
                    select(OptionsFill)
                    .where(OptionsFill.order_id == order.id)
                    .order_by(OptionsFill.created_at.asc())
                )
            ).scalars()
        )
        return order, events, fills

    async def list_positions(
        self, user: User, *, include_closed: bool = False
    ) -> list[OptionsPosition]:
        stmt = (
            select(OptionsPosition)
            .where(OptionsPosition.user_id == user.id)
            .order_by(OptionsPosition.opened_at.desc())
            .limit(200)
        )
        if not include_closed:
            stmt = stmt.where(OptionsPosition.status == OptionsPositionStatus.OPEN)
        rows = list((await self.db.execute(stmt)).scalars())
        changed = False
        for pos in rows:
            if pos.status is OptionsPositionStatus.OPEN:
                q = self.cache.get_option_quote(pos.occ_symbol)
                if q is not None and q.bid is not None and q.bid > 0:
                    self.paper_broker.mark_position_to_quote(pos, q)
                    changed = True
        if changed:
            await self.db.commit()
        return rows

    async def list_trades(self, user: User, *, limit: int = 100) -> list[OptionsTrade]:
        return list(
            (
                await self.db.execute(
                    select(OptionsTrade)
                    .where(OptionsTrade.user_id == user.id)
                    .order_by(OptionsTrade.closed_at.desc())
                    .limit(min(500, max(1, limit)))
                )
            ).scalars()
        )

    async def list_risk_events(self, user: User, *, limit: int = 50) -> list[OptionsRiskEvent]:
        return list(
            (
                await self.db.execute(
                    select(OptionsRiskEvent)
                    .where(OptionsRiskEvent.user_id == user.id)
                    .order_by(OptionsRiskEvent.created_at.desc())
                    .limit(min(200, max(1, limit)))
                )
            ).scalars()
        )

    async def paper_account_summary(
        self, user: User, *, now: datetime | None = None
    ) -> PaperAccountSummary:
        ts = now or datetime.now(UTC)
        profile = await self.config.get_default_profile(user)
        limits = OptionsRiskLimits.from_profile_model(profile)
        await self.paper_broker.evaluate_working_orders(
            self.db, user.id, profile, self.cache, now=ts
        )
        await self.paper_broker.expire_positions(self.db, user.id, profile, self.cache, now=ts)
        acct = await self.paper_broker.get_or_create_account(self.db, user.id, profile, now=ts)
        reserved = await self.paper_broker.reserved_cash_for_working_orders(
            self.db, user.id, limits
        )

        open_pos = list(
            (
                await self.db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user.id,
                        OptionsPosition.trading_mode == OptionsTradingMode.PAPER,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        working = list(
            (
                await self.db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user.id,
                        OptionsOrder.trading_mode == OptionsTradingMode.PAPER,
                        OptionsOrder.status.in_([s for s in WORKING_ORDER_STATUSES]),
                    )
                )
            ).scalars()
        )

        pos_market_value = Decimal(0)
        unrealized = Decimal(0)
        for p in open_pos:
            q = self.cache.get_option_quote(p.occ_symbol)
            if q is not None:
                self.paper_broker.mark_position_to_quote(p, q)
            mark = p.current_mark if p.current_mark is not None else p.avg_entry_price
            pos_market_value += mark * Decimal(p.multiplier) * Decimal(p.quantity)
            unrealized += p.unrealized_pnl

        tz = ZoneInfo(limits.timezone)
        today_local = ts.astimezone(tz).date()
        recent_trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade)
                    .where(
                        OptionsTrade.user_id == user.id,
                        OptionsTrade.trading_mode == OptionsTradingMode.PAPER,
                    )
                    .order_by(OptionsTrade.closed_at.desc())
                    .limit(100)
                )
            ).scalars()
        )
        realized_today = sum(
            (t.net_pnl for t in recent_trades if t.closed_at.astimezone(tz).date() == today_local),
            Decimal(0),
        )
        trades_today = sum(
            1 for t in recent_trades if t.closed_at.astimezone(tz).date() == today_local
        )

        await self.db.commit()
        return PaperAccountSummary(
            account=acct,
            reserved_cash=reserved,
            available_settled_cash=max(Decimal(0), acct.settled_cash - reserved),
            open_positions_count=len(open_pos),
            working_orders_count=len(working),
            unrealized_pnl=unrealized,
            total_equity=acct.cash_balance + pos_market_value,
            realized_pnl_today=realized_today,
            trades_today=trades_today,
        )

    async def reset_paper_account(
        self,
        user: User,
        *,
        starting_capital: Decimal | None = None,
        slippage_bps: Decimal | None = None,
        now: datetime | None = None,
    ) -> PaperAccountSummary:
        ts = now or datetime.now(UTC)
        profile = await self.config.get_default_profile(user)
        await self.paper_broker.reset_account(
            self.db,
            user.id,
            profile,
            starting_capital=starting_capital,
            slippage_bps=slippage_bps,
            now=ts,
        )
        record_audit(
            self.db,
            action="options.paper.reset",
            user_id=user.id,
            entity_type="options_paper_account",
            ip_address=self.ip,
            request_id=self.request_id,
            details={
                "starting_capital": str(starting_capital)
                if starting_capital
                else "profile_default",
                "slippage_bps": str(slippage_bps) if slippage_bps is not None else "unchanged",
            },
        )
        await self.db.commit()
        return await self.paper_account_summary(user, now=ts)

    async def reconcile_with_broker(
        self, user: User, *, now: datetime | None = None
    ) -> ReconciliationReport:
        ts = now or datetime.now(UTC)
        acct = await self._primary_account(user)
        if acct is None or not acct.broker_account_number:
            return ReconciliationReport(
                checked_at=ts,
                orders_checked=0,
                unknown_orders_resolved=0,
                orders_updated=0,
                unresolved_unknown_order_ids=(),
                positions_matched=0,
                position_discrepancies=(),
            )

        broker_positions = await self.brokerage.positions(user, acct.id)
        broker_orders = (
            await self.live_executor.list_orders(acct.broker_account_number)
            if self.live_executor is not None
            else []
        )
        checked, resolved_unk, updated, unresolved = await self.reconciler.reconcile_live_orders(
            self.db, user.id, broker_orders, now=ts
        )
        pos_matched, pos_disc = await self.reconciler.reconcile_live_positions(
            self.db, user.id, acct.id, broker_positions
        )
        await self.db.commit()
        return ReconciliationReport(
            checked_at=ts,
            orders_checked=checked,
            unknown_orders_resolved=resolved_unk,
            orders_updated=updated,
            unresolved_unknown_order_ids=unresolved,
            positions_matched=pos_matched,
            position_discrepancies=pos_disc,
        )


def derive_preview_secret(raw_secret: str) -> bytes:
    return hashlib.sha256(f"options-preview-v1:{raw_secret}".encode()).digest()
