"""Options Paper Trading broker (§9): bid/ask fills, commissions, clearing fees, configurable
slippage, size-aware partial fills, T+1 settled-cash accounting, contract multiplier (100),
position valuation, and option expiration settlement.

Never submits or touches external live brokerage orders."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.options.domain.enums import (
    OptionRight,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsPositionStatus,
    OptionsTimeInForce,
    OptionsTradingMode,
)
from scalper.options.marketdata.quotes import OptionQuote, OptionsQuoteCache
from scalper.options.oms.state_machine import WORKING_ORDER_STATUSES, assert_valid_transition
from scalper.options.persistence.models import (
    OptionsFill,
    OptionsOrder,
    OptionsOrderEvent,
    OptionsPaperAccount,
    OptionsPosition,
    OptionsRiskProfile,
    OptionsTrade,
)
from scalper.options.risk.engine import OptionsRiskLimits

CENT = Decimal("0.01")
BPS = Decimal(10000)
HUNDRED = Decimal(100)
ORPHANED_PENDING_MAX_AGE_SECONDS = 30.0


def _q_cent(val: Decimal) -> Decimal:
    return val.quantize(CENT, rounding=ROUND_HALF_UP)


def _record_event(
    db: AsyncSession,
    order: OptionsOrder,
    to_status: OptionsOrderStatus,
    *,
    event_type: str,
    message: str,
    payload: dict[str, object] | None = None,
) -> None:
    prev = order.status
    if prev != to_status:
        assert_valid_transition(prev, to_status)
        order.status = to_status
    db.add(
        OptionsOrderEvent(
            user_id=order.user_id,
            order_id=order.id,
            from_status=prev.value,
            to_status=to_status.value,
            event_type=event_type,
            message=message[:512],
            payload=dict(payload or {}),
        )
    )


class OptionsPaperBroker:
    """Deterministic options paper execution & settlement engine."""

    async def get_or_create_account(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        profile: OptionsRiskProfile,
        *,
        now: datetime | None = None,
    ) -> OptionsPaperAccount:
        ts = now or datetime.now(UTC)
        acct = (
            await db.execute(
                select(OptionsPaperAccount).where(OptionsPaperAccount.user_id == user_id)
            )
        ).scalar_one_or_none()
        if acct is None:
            cap = Decimal(str(profile.starting_capital))
            acct = OptionsPaperAccount(
                user_id=user_id,
                starting_capital=cap,
                cash_balance=cap,
                settled_cash=cap,
                unsettled_proceeds=Decimal(0),
                last_settlement_date=ts.astimezone(ZoneInfo(profile.timezone)).date(),
                realized_pnl_total=Decimal(0),
                total_fees_paid=Decimal(0),
                slippage_bps=Decimal(25),
                reset_count=0,
            )
            db.add(acct)
            await db.flush()
        else:
            self.roll_settlement_if_due(acct, now=ts, timezone=profile.timezone)
        return acct

    @staticmethod
    async def sync_starting_capital(
        db: AsyncSession,
        user_id: uuid.UUID,
        new_starting_capital: Decimal,
        *,
        timezone: str = "America/New_York",
        now: datetime | None = None,
    ) -> OptionsPaperAccount | None:
        """Non-destructively apply `starting_capital` delta to an existing paper account,
        preserving closed trade history, realized P&L, fees paid, and unsettled T+1 proceeds."""
        acct = (
            await db.execute(
                select(OptionsPaperAccount).where(OptionsPaperAccount.user_id == user_id)
            )
        ).scalar_one_or_none()
        if acct is None:
            return None
        ts = now or datetime.now(UTC)
        OptionsPaperBroker.roll_settlement_if_due(acct, now=ts, timezone=timezone)
        target_cap = _q_cent(Decimal(str(new_starting_capital)))
        delta = _q_cent(target_cap - _q_cent(Decimal(str(acct.starting_capital))))
        if delta != Decimal(0):
            acct.starting_capital = target_cap
            acct.cash_balance = max(Decimal(0), _q_cent(Decimal(str(acct.cash_balance)) + delta))
            acct.settled_cash = max(Decimal(0), _q_cent(Decimal(str(acct.settled_cash)) + delta))
        return acct

    @staticmethod
    def roll_settlement_if_due(
        acct: OptionsPaperAccount, *, now: datetime, timezone: str = "America/New_York"
    ) -> bool:
        """T+1 options settlement: move prior-session unsettled proceeds into ``settled_cash``."""
        local_date = now.astimezone(ZoneInfo(timezone)).date()
        if (
            acct.unsettled_proceeds > 0
            and acct.last_settlement_date is not None
            and local_date > acct.last_settlement_date
        ):
            acct.settled_cash = acct.settled_cash + acct.unsettled_proceeds
            acct.unsettled_proceeds = Decimal(0)
            acct.last_settlement_date = local_date
            return True
        if acct.last_settlement_date is None:
            acct.last_settlement_date = local_date
        return False

    async def reserved_cash_for_working_orders(
        self, db: AsyncSession, user_id: uuid.UUID, limits: OptionsRiskLimits
    ) -> Decimal:
        rows = list(
            (
                await db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user_id,
                        OptionsOrder.trading_mode == OptionsTradingMode.PAPER,
                        OptionsOrder.action == OptionsOrderAction.BUY_TO_OPEN,
                        OptionsOrder.status.in_([s for s in WORKING_ORDER_STATUSES]),
                    )
                )
            ).scalars()
        )
        reserved = Decimal(0)
        fee_per = limits.commission_per_contract_open + limits.fees_per_contract
        for o in rows:
            rem = max(0, o.quantity - o.filled_quantity)
            if rem > 0:
                reserved += o.limit_price * Decimal(o.multiplier) * Decimal(
                    rem
                ) + fee_per * Decimal(rem)
        return reserved

    async def reset_account(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        profile: OptionsRiskProfile,
        *,
        starting_capital: Decimal | None = None,
        slippage_bps: Decimal | None = None,
        now: datetime | None = None,
    ) -> OptionsPaperAccount:
        ts = now or datetime.now(UTC)
        acct = await self.get_or_create_account(db, user_id, profile, now=ts)
        cap = Decimal(
            str(starting_capital if starting_capital is not None else profile.starting_capital)
        )

        # Cancel all working paper orders
        working = list(
            (
                await db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user_id,
                        OptionsOrder.trading_mode == OptionsTradingMode.PAPER,
                        OptionsOrder.status.in_([s for s in WORKING_ORDER_STATUSES]),
                    )
                )
            ).scalars()
        )
        for o in working:
            _record_event(
                db,
                o,
                OptionsOrderStatus.CANCELED,
                event_type="paper_reset_cancel",
                message="Canceled during Options Paper Account reset",
            )
            o.completed_at = ts

        # Close all open paper positions cleanly without touching live records
        open_pos = list(
            (
                await db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user_id,
                        OptionsPosition.trading_mode == OptionsTradingMode.PAPER,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        for pos in open_pos:
            pos.status = OptionsPositionStatus.CLOSED
            pos.quantity = 0
            pos.unrealized_pnl = Decimal(0)
            pos.closed_at = ts
            pos.close_reason = "paper_reset"

        acct.starting_capital = cap
        acct.cash_balance = cap
        acct.settled_cash = cap
        acct.unsettled_proceeds = Decimal(0)
        acct.realized_pnl_total = Decimal(0)
        acct.total_fees_paid = Decimal(0)
        acct.last_settlement_date = ts.astimezone(ZoneInfo(profile.timezone)).date()
        if slippage_bps is not None:
            acct.slippage_bps = slippage_bps
        acct.reset_count += 1
        await db.flush()
        return acct

    async def execute_or_rest_order(
        self,
        db: AsyncSession,
        acct: OptionsPaperAccount,
        order: OptionsOrder,
        quote: OptionQuote | None,
        limits: OptionsRiskLimits,
        *,
        now: datetime | None = None,
    ) -> OptionsOrder:
        """Simulate realistic bid/ask execution for a paper order (never uses ``quote.last``)."""
        ts = now or datetime.now(UTC)
        self.roll_settlement_if_due(acct, now=ts, timezone=limits.timezone)
        rem_qty = order.quantity - order.filled_quantity
        if rem_qty <= 0:
            return order

        if (
            quote is None
            or quote.bid is None
            or quote.ask is None
            or quote.bid <= 0
            or quote.ask <= 0
            or quote.ask < quote.bid
        ):
            _record_event(
                db,
                order,
                OptionsOrderStatus.REJECTED,
                event_type="paper_rejected_no_quote",
                message=(
                    "Paper broker requires executable two-sided bid/ask quote "
                    "(last price is not executable)."
                ),
            )
            order.rejection_reason = "missing_executable_bid_ask"
            order.completed_at = ts
            return order

        if order.action is OptionsOrderAction.BUY_TO_OPEN:
            return await self._try_fill_buy_to_open(db, acct, order, quote, limits, rem_qty, ts)
        return await self._try_fill_sell_to_close(db, acct, order, quote, limits, rem_qty, ts)

    async def _try_fill_buy_to_open(
        self,
        db: AsyncSession,
        acct: OptionsPaperAccount,
        order: OptionsOrder,
        quote: OptionQuote,
        limits: OptionsRiskLimits,
        rem_qty: int,
        ts: datetime,
    ) -> OptionsOrder:
        assert quote.ask is not None
        if order.limit_price < quote.ask:
            if order.time_in_force is OptionsTimeInForce.IOC:
                _record_event(
                    db,
                    order,
                    OptionsOrderStatus.CANCELED,
                    event_type="paper_ioc_unfilled",
                    message=f"IOC limit {order.limit_price} below ask {quote.ask}",
                )
                order.completed_at = ts
                return order
            if order.status is OptionsOrderStatus.PENDING_SUBMIT:
                _record_event(
                    db,
                    order,
                    OptionsOrderStatus.ACCEPTED,
                    event_type="paper_resting",
                    message=f"Resting buy limit {order.limit_price} below current ask {quote.ask}",
                )
            return order

        raw_slip = quote.ask * (acct.slippage_bps / BPS)
        slipped_ask = _q_cent(quote.ask + raw_slip)
        fill_price = min(order.limit_price, max(quote.ask, slipped_ask))
        per_share_slip = max(Decimal(0), fill_price - quote.ask)

        avail_size = (
            int(quote.ask_size)
            if quote.ask_size is not None and int(quote.ask_size) >= 1
            else rem_qty
        )
        fill_qty = min(rem_qty, avail_size)

        comm = limits.commission_per_contract_open * Decimal(fill_qty)
        reg_fee = limits.fees_per_contract * Decimal(fill_qty)
        total_fee = comm + reg_fee
        gross_debit = fill_price * Decimal(order.multiplier) * Decimal(fill_qty)
        total_outflow = gross_debit + total_fee

        usable_cash = acct.settled_cash if limits.settled_cash_only else acct.cash_balance
        if total_outflow > usable_cash or total_outflow > acct.cash_balance:
            _record_event(
                db,
                order,
                OptionsOrderStatus.REJECTED,
                event_type="paper_insufficient_settled_cash",
                message=(
                    f"Insufficient paper settled cash ({usable_cash}) for "
                    f"{total_outflow} debit+fees"
                ),
            )
            order.rejection_reason = "insufficient_paper_settled_cash"
            order.completed_at = ts
            return order

        acct.cash_balance -= total_outflow
        acct.settled_cash = max(
            Decimal(0), min(acct.cash_balance, acct.settled_cash - total_outflow)
        )
        acct.total_fees_paid += total_fee

        prev_filled = order.filled_quantity
        prev_notional = (order.avg_fill_price or Decimal(0)) * Decimal(prev_filled)
        new_filled = prev_filled + fill_qty
        order.filled_quantity = new_filled
        order.avg_fill_price = (prev_notional + fill_price * Decimal(fill_qty)) / Decimal(
            new_filled
        )
        order.realized_fees += total_fee

        db.add(
            OptionsFill(
                user_id=order.user_id,
                order_id=order.id,
                trading_mode=OptionsTradingMode.PAPER,
                broker_fill_id=f"paper-{uuid.uuid4().hex[:12]}",
                occ_symbol=order.occ_symbol,
                action=OptionsOrderAction.BUY_TO_OPEN,
                quantity=fill_qty,
                fill_price=fill_price,
                commission=comm,
                regulatory_fees=reg_fee,
                slippage=per_share_slip * Decimal(order.multiplier) * Decimal(fill_qty),
                filled_at=ts,
            )
        )

        # Upsert open long position for this OCC contract
        pos = (
            await db.execute(
                select(OptionsPosition).where(
                    OptionsPosition.user_id == order.user_id,
                    OptionsPosition.trading_mode == OptionsTradingMode.PAPER,
                    OptionsPosition.occ_symbol == order.occ_symbol,
                    OptionsPosition.status == OptionsPositionStatus.OPEN,
                )
            )
        ).scalar_one_or_none()
        mark = quote.bid if quote.bid is not None else fill_price
        if pos is None:
            unrl = (mark - fill_price) * Decimal(order.multiplier) * Decimal(fill_qty)
            pos = OptionsPosition(
                user_id=order.user_id,
                trading_mode=OptionsTradingMode.PAPER,
                brokerage_account_id=order.brokerage_account_id,
                paper_account_id=acct.id,
                strategy_id=order.strategy_id,
                entry_order_id=order.id,
                occ_symbol=order.occ_symbol,
                underlying_symbol=order.underlying_symbol,
                option_right=order.option_right,
                strike=order.strike,
                expiration_date=order.expiration_date,
                multiplier=order.multiplier,
                status=OptionsPositionStatus.OPEN,
                quantity=fill_qty,
                initial_quantity=fill_qty,
                avg_entry_price=fill_price,
                current_bid=quote.bid,
                current_ask=quote.ask,
                current_mark=mark,
                entry_fees=total_fee,
                exit_fees=Decimal(0),
                realized_pnl=Decimal(0),
                unrealized_pnl=unrl,
                profit_target_pct=order.profit_target_pct,
                stop_threshold_pct=order.stop_threshold_pct,
                underlying_invalidation_price=order.underlying_invalidation_price,
                max_hold_minutes=order.max_hold_minutes,
                opened_at=ts,
            )
            db.add(pos)
        else:
            combined_qty = pos.quantity + fill_qty
            pos.avg_entry_price = (
                pos.avg_entry_price * Decimal(pos.quantity) + fill_price * Decimal(fill_qty)
            ) / Decimal(combined_qty)
            pos.quantity = combined_qty
            pos.initial_quantity += fill_qty
            pos.entry_fees += total_fee
            pos.current_bid = quote.bid
            pos.current_ask = quote.ask
            pos.current_mark = mark
            pos.unrealized_pnl = (
                (mark - pos.avg_entry_price) * Decimal(pos.multiplier) * Decimal(pos.quantity)
            )

        if order.filled_quantity >= order.quantity:
            _record_event(
                db,
                order,
                OptionsOrderStatus.FILLED,
                event_type="paper_filled",
                message=(
                    f"Filled {fill_qty} @ {fill_price} "
                    f"(total {order.filled_quantity}/{order.quantity})"
                ),
                payload={
                    "fill_qty": fill_qty,
                    "fill_price": str(fill_price),
                    "fees": str(total_fee),
                },
            )
            order.completed_at = ts
        else:
            _record_event(
                db,
                order,
                OptionsOrderStatus.PARTIALLY_FILLED,
                event_type="paper_partial_fill",
                message=(
                    f"Partially filled {fill_qty} @ {fill_price} "
                    f"({order.filled_quantity}/{order.quantity})"
                ),
                payload={"fill_qty": fill_qty, "fill_price": str(fill_price)},
            )
            if order.time_in_force is OptionsTimeInForce.IOC:
                _record_event(
                    db,
                    order,
                    OptionsOrderStatus.CANCELED,
                    event_type="paper_ioc_remainder_canceled",
                    message="IOC unfilled remainder canceled after partial fill",
                )
                order.completed_at = ts
        return order

    async def _try_fill_sell_to_close(
        self,
        db: AsyncSession,
        acct: OptionsPaperAccount,
        order: OptionsOrder,
        quote: OptionQuote,
        limits: OptionsRiskLimits,
        rem_qty: int,
        ts: datetime,
    ) -> OptionsOrder:
        assert quote.bid is not None
        pos = (
            await db.execute(
                select(OptionsPosition).where(
                    OptionsPosition.user_id == order.user_id,
                    OptionsPosition.trading_mode == OptionsTradingMode.PAPER,
                    OptionsPosition.occ_symbol == order.occ_symbol,
                    OptionsPosition.status == OptionsPositionStatus.OPEN,
                )
            )
        ).scalar_one_or_none()
        if pos is None or pos.quantity < rem_qty:
            _record_event(
                db,
                order,
                OptionsOrderStatus.REJECTED,
                event_type="paper_no_long_position",
                message=(
                    "Cannot Sell-to-Close more contracts than currently held long "
                    "(short selling prohibited)."
                ),
            )
            order.rejection_reason = "insufficient_long_position"
            order.completed_at = ts
            return order

        if order.limit_price > quote.bid:
            if order.time_in_force is OptionsTimeInForce.IOC:
                _record_event(
                    db,
                    order,
                    OptionsOrderStatus.CANCELED,
                    event_type="paper_ioc_unfilled",
                    message=f"IOC sell limit {order.limit_price} above bid {quote.bid}",
                )
                order.completed_at = ts
                return order
            if order.status is OptionsOrderStatus.PENDING_SUBMIT:
                _record_event(
                    db,
                    order,
                    OptionsOrderStatus.ACCEPTED,
                    event_type="paper_resting",
                    message=f"Resting sell limit {order.limit_price} above current bid {quote.bid}",
                )
            return order

        raw_slip = quote.bid * (acct.slippage_bps / BPS)
        slipped_bid = max(CENT, _q_cent(quote.bid - raw_slip))
        fill_price = max(order.limit_price, min(quote.bid, slipped_bid))
        per_share_slip = max(Decimal(0), quote.bid - fill_price)

        avail_size = (
            int(quote.bid_size)
            if quote.bid_size is not None and int(quote.bid_size) >= 1
            else rem_qty
        )
        fill_qty = min(rem_qty, avail_size, pos.quantity)

        comm = limits.commission_per_contract_close * Decimal(fill_qty)
        reg_fee = limits.fees_per_contract * Decimal(fill_qty)
        close_fee = comm + reg_fee
        gross_proceeds = fill_price * Decimal(order.multiplier) * Decimal(fill_qty)
        net_proceeds = max(Decimal(0), gross_proceeds - close_fee)

        acct.cash_balance += net_proceeds
        if limits.account_type == "cash" and limits.settled_cash_only:
            acct.unsettled_proceeds += net_proceeds
            acct.last_settlement_date = ts.astimezone(ZoneInfo(limits.timezone)).date()
        else:
            acct.settled_cash += net_proceeds
        acct.total_fees_paid += close_fee

        prev_filled = order.filled_quantity
        prev_notional = (order.avg_fill_price or Decimal(0)) * Decimal(prev_filled)
        new_filled = prev_filled + fill_qty
        order.filled_quantity = new_filled
        order.avg_fill_price = (prev_notional + fill_price * Decimal(fill_qty)) / Decimal(
            new_filled
        )
        order.realized_fees += close_fee

        db.add(
            OptionsFill(
                user_id=order.user_id,
                order_id=order.id,
                trading_mode=OptionsTradingMode.PAPER,
                broker_fill_id=f"paper-{uuid.uuid4().hex[:12]}",
                occ_symbol=order.occ_symbol,
                action=OptionsOrderAction.SELL_TO_CLOSE,
                quantity=fill_qty,
                fill_price=fill_price,
                commission=comm,
                regulatory_fees=reg_fee,
                slippage=per_share_slip * Decimal(order.multiplier) * Decimal(fill_qty),
                filled_at=ts,
            )
        )

        # Allocate proportional entry fees to closed slice
        entry_fee_share = (pos.entry_fees * Decimal(fill_qty)) / Decimal(
            max(1, pos.initial_quantity)
        )
        total_slice_fees = entry_fee_share + close_fee
        gross_pnl = (fill_price - pos.avg_entry_price) * Decimal(pos.multiplier) * Decimal(fill_qty)
        net_pnl = gross_pnl - total_slice_fees
        entry_cost = (
            pos.avg_entry_price * Decimal(pos.multiplier) * Decimal(fill_qty) + entry_fee_share
        )
        ret_pct = (net_pnl / entry_cost * HUNDRED) if entry_cost > 0 else Decimal(0)

        pos.quantity -= fill_qty
        pos.exit_fees += close_fee
        pos.realized_pnl += net_pnl
        pos.current_bid = quote.bid
        pos.current_ask = quote.ask
        pos.current_mark = quote.bid
        acct.realized_pnl_total += net_pnl

        resolved_exit_reason = str((order.raw_broker or {}).get("close_reason") or "sell_to_close")[
            :64
        ]

        if pos.quantity <= 0:
            pos.quantity = 0
            pos.status = OptionsPositionStatus.CLOSED
            pos.unrealized_pnl = Decimal(0)
            pos.closed_at = ts
            pos.close_reason = resolved_exit_reason
        else:
            pos.unrealized_pnl = (
                (quote.bid - pos.avg_entry_price) * Decimal(pos.multiplier) * Decimal(pos.quantity)
            )

        db.add(
            OptionsTrade(
                user_id=order.user_id,
                trading_mode=OptionsTradingMode.PAPER,
                position_id=pos.id,
                entry_order_id=pos.entry_order_id,
                exit_order_id=order.id,
                strategy_id=pos.strategy_id,
                occ_symbol=pos.occ_symbol,
                underlying_symbol=pos.underlying_symbol,
                option_right=pos.option_right,
                strike=pos.strike,
                expiration_date=pos.expiration_date,
                multiplier=pos.multiplier,
                quantity=fill_qty,
                entry_price=pos.avg_entry_price,
                exit_price=fill_price,
                gross_pnl=gross_pnl,
                total_fees=total_slice_fees,
                net_pnl=net_pnl,
                return_pct=ret_pct,
                opened_at=pos.opened_at,
                closed_at=ts,
                exit_reason=resolved_exit_reason,
            )
        )

        if order.filled_quantity >= order.quantity:
            _record_event(
                db,
                order,
                OptionsOrderStatus.FILLED,
                event_type="paper_filled",
                message=f"Closed {fill_qty} @ {fill_price} (net P&L {net_pnl:.2f})",
                payload={
                    "fill_qty": fill_qty,
                    "fill_price": str(fill_price),
                    "net_pnl": str(net_pnl),
                },
            )
            order.completed_at = ts
        else:
            _record_event(
                db,
                order,
                OptionsOrderStatus.PARTIALLY_FILLED,
                event_type="paper_partial_fill",
                message=(
                    f"Partially closed {fill_qty} @ {fill_price} "
                    f"({order.filled_quantity}/{order.quantity})"
                ),
            )
            if order.time_in_force is OptionsTimeInForce.IOC:
                _record_event(
                    db,
                    order,
                    OptionsOrderStatus.CANCELED,
                    event_type="paper_ioc_remainder_canceled",
                    message="IOC unfilled remainder canceled after partial close",
                )
                order.completed_at = ts
        return order

    async def evaluate_working_orders(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        profile: OptionsRiskProfile,
        cache: OptionsQuoteCache,
        *,
        now: datetime | None = None,
    ) -> int:
        """Re-evaluate resting ``ACCEPTED``/``PARTIALLY_FILLED`` paper orders, cancel orphaned
        ``PENDING_SUBMIT`` paper rows, and expire lapsed orders."""
        ts = now or datetime.now(UTC)
        limits = OptionsRiskLimits.from_profile_model(profile)
        acct = await self.get_or_create_account(db, user_id, profile, now=ts)
        local_dt = ts.astimezone(ZoneInfo(limits.timezone))
        local_date = local_dt.date()

        working = list(
            (
                await db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user_id,
                        OptionsOrder.trading_mode == OptionsTradingMode.PAPER,
                        OptionsOrder.status.in_(
                            [
                                OptionsOrderStatus.PENDING_SUBMIT,
                                OptionsOrderStatus.ACCEPTED,
                                OptionsOrderStatus.PARTIALLY_FILLED,
                            ]
                        ),
                    )
                )
            ).scalars()
        )
        progressed = 0
        for o in working:
            if o.status is OptionsOrderStatus.PENDING_SUBMIT:
                ref_ts = o.submitted_at or o.created_at
                if ref_ts.tzinfo is None:
                    ref_ts = ref_ts.replace(tzinfo=UTC)
                age_s = (ts - ref_ts).total_seconds()
                lapsed_session = o.expiration_date < local_date or (
                    o.time_in_force is OptionsTimeInForce.DAY
                    and ref_ts.astimezone(ZoneInfo(limits.timezone)).date() < local_date
                )
                if lapsed_session or (
                    o.broker_order_id is None and age_s >= ORPHANED_PENDING_MAX_AGE_SECONDS
                ):
                    _record_event(
                        db,
                        o,
                        OptionsOrderStatus.CANCELED,
                        event_type="paper_orphaned_pending_canceled",
                        message=(
                            f"Canceled orphaned PENDING_SUBMIT paper order "
                            f"(age={age_s:.1f}s, lapsed_session={lapsed_session})"
                        ),
                    )
                    o.completed_at = ts
                    progressed += 1
                continue
            if o.expiration_date < local_date:
                _record_event(
                    db,
                    o,
                    OptionsOrderStatus.EXPIRED,
                    event_type="paper_contract_expired",
                    message="Contract expiration date passed while order remained open",
                )
                o.completed_at = ts
                progressed += 1
                continue
            if (
                o.time_in_force is OptionsTimeInForce.DAY
                and o.created_at.astimezone(ZoneInfo(limits.timezone)).date() < local_date
            ):
                _record_event(
                    db,
                    o,
                    OptionsOrderStatus.EXPIRED,
                    event_type="paper_day_order_expired",
                    message="DAY order expired at end of session",
                )
                o.completed_at = ts
                progressed += 1
                continue

            q = cache.get_option_quote(o.occ_symbol)
            if q is not None and q.bid is not None and q.ask is not None and q.bid > 0:
                prev_filled = o.filled_quantity
                prev_status = o.status
                await self.execute_or_rest_order(db, acct, o, q, limits, now=ts)
                if o.filled_quantity != prev_filled or o.status != prev_status:
                    progressed += 1
        if progressed > 0:
            await db.flush()
        return progressed

    async def expire_positions(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        profile: OptionsRiskProfile,
        cache: OptionsQuoteCache,
        *,
        now: datetime | None = None,
    ) -> int:
        """Settle open paper positions that have reached expiration at intrinsic value."""
        ts = now or datetime.now(UTC)
        limits = OptionsRiskLimits.from_profile_model(profile)
        acct = await self.get_or_create_account(db, user_id, profile, now=ts)
        local_dt = ts.astimezone(ZoneInfo(limits.timezone))
        local_date = local_dt.date()
        after_close = (local_dt.hour * 60 + local_dt.minute) >= 16 * 60

        open_pos = list(
            (
                await db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user_id,
                        OptionsPosition.trading_mode == OptionsTradingMode.PAPER,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        expired_count = 0
        for pos in open_pos:
            is_expired = pos.expiration_date < local_date or (
                pos.expiration_date == local_date and after_close
            )
            if not is_expired:
                continue

            uq = cache.get_underlying_quote(pos.underlying_symbol)
            spot = uq.mark if uq is not None else None
            intrinsic = Decimal(0)
            if spot is not None and spot > 0:
                if pos.option_right is OptionRight.CALL:
                    intrinsic = max(Decimal(0), spot - pos.strike)
                else:
                    intrinsic = max(Decimal(0), pos.strike - spot)

            qty = pos.quantity
            gross_proceeds = intrinsic * Decimal(pos.multiplier) * Decimal(qty)
            acct.cash_balance += gross_proceeds
            if limits.account_type == "cash" and limits.settled_cash_only and gross_proceeds > 0:
                acct.unsettled_proceeds += gross_proceeds
                acct.last_settlement_date = local_date
            else:
                acct.settled_cash += gross_proceeds

            entry_fee_rem = (pos.entry_fees * Decimal(qty)) / Decimal(max(1, pos.initial_quantity))
            gross_pnl = (intrinsic - pos.avg_entry_price) * Decimal(pos.multiplier) * Decimal(qty)
            net_pnl = gross_pnl - entry_fee_rem
            entry_cost = (
                pos.avg_entry_price * Decimal(pos.multiplier) * Decimal(qty) + entry_fee_rem
            )
            ret_pct = (net_pnl / entry_cost * HUNDRED) if entry_cost > 0 else Decimal(0)

            pos.realized_pnl += net_pnl
            pos.unrealized_pnl = Decimal(0)
            pos.quantity = 0
            pos.status = OptionsPositionStatus.EXPIRED
            pos.closed_at = ts
            pos.close_reason = "expiration"
            acct.realized_pnl_total += net_pnl

            db.add(
                OptionsTrade(
                    user_id=pos.user_id,
                    trading_mode=OptionsTradingMode.PAPER,
                    position_id=pos.id,
                    entry_order_id=pos.entry_order_id,
                    exit_order_id=None,
                    strategy_id=pos.strategy_id,
                    occ_symbol=pos.occ_symbol,
                    underlying_symbol=pos.underlying_symbol,
                    option_right=pos.option_right,
                    strike=pos.strike,
                    expiration_date=pos.expiration_date,
                    multiplier=pos.multiplier,
                    quantity=qty,
                    entry_price=pos.avg_entry_price,
                    exit_price=intrinsic,
                    gross_pnl=gross_pnl,
                    total_fees=entry_fee_rem,
                    net_pnl=net_pnl,
                    return_pct=ret_pct,
                    opened_at=pos.opened_at,
                    closed_at=ts,
                    exit_reason="expiration",
                )
            )
            expired_count += 1
        return expired_count

    @staticmethod
    def mark_position_to_quote(pos: OptionsPosition, quote: OptionQuote | None) -> None:
        """Update position mark/unrealized P&L using executable ``bid`` for long options."""
        if pos.status is not OptionsPositionStatus.OPEN or pos.quantity <= 0 or quote is None:
            return
        if quote.bid is not None and quote.bid > 0:
            pos.current_bid = quote.bid
            pos.current_ask = quote.ask
            pos.current_mark = quote.bid
            pos.unrealized_pnl = (
                (quote.bid - pos.avg_entry_price) * Decimal(pos.multiplier) * Decimal(pos.quantity)
            )
