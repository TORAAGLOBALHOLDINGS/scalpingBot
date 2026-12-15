"""Options order & position reconciliation (§4 reqs 8-12 & §8).

Key safety invariant:
* An order whose submission timed out enters ``OptionsOrderStatus.UNKNOWN``.
* ``UNKNOWN`` orders are NEVER blindly re-submitted; ``OptionsReconciler`` resolves them against
  the brokerage's authoritative order list (matched by ``broker_order_id`` or ``client_order_id``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.options.brokers.base import BrokerPosition
from scalper.options.domain.enums import (
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsPositionStatus,
    OptionsTimeInForce,
    OptionsTradingMode,
)
from scalper.options.oms.state_machine import WORKING_ORDER_STATUSES, assert_valid_transition
from scalper.options.persistence.models import (
    OptionsFill,
    OptionsOrder,
    OptionsOrderEvent,
    OptionsPosition,
    OptionsTrade,
)


@dataclass(frozen=True, slots=True)
class BrokerDryRunResult:
    approved: bool
    estimated_fees: Decimal
    buying_power_effect: Decimal | None = None
    warnings: tuple[str, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BrokerOrderSnapshot:
    broker_order_id: str
    client_order_id: str | None
    occ_symbol: str
    action: OptionsOrderAction
    status: OptionsOrderStatus
    quantity: int
    filled_quantity: int
    limit_price: Decimal
    avg_fill_price: Decimal | None = None
    fees: Decimal = Decimal(0)
    rejection_reason: str | None = None
    updated_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class BrokerOrderExecutor(Protocol):
    """Live broker execution contract (implemented by ``TastytradeAdapter`` in M9)."""

    async def dry_run_order(
        self,
        account_number: str,
        *,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerDryRunResult: ...

    async def submit_order(
        self,
        account_number: str,
        *,
        client_order_id: str,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerOrderSnapshot: ...

    async def replace_order(
        self,
        account_number: str,
        broker_order_id: str,
        *,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerOrderSnapshot: ...

    async def cancel_order(
        self, account_number: str, broker_order_id: str
    ) -> BrokerOrderSnapshot: ...

    async def list_orders(self, account_number: str) -> list[BrokerOrderSnapshot]: ...


@dataclass(frozen=True, slots=True)
class PositionDiscrepancy:
    occ_symbol: str
    discrepancy_type: str  # "quantity_mismatch" | "broker_only" | "local_only"
    local_quantity: int
    broker_quantity: int
    detail: str


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    checked_at: datetime
    orders_checked: int
    unknown_orders_resolved: int
    orders_updated: int
    unresolved_unknown_order_ids: tuple[str, ...]
    positions_matched: int
    position_discrepancies: tuple[PositionDiscrepancy, ...]


class OptionsReconciler:
    """Reconciles local ``options_orders`` & ``options_positions`` against broker ground truth."""

    async def apply_live_fill_delta(
        self,
        db: AsyncSession,
        order: OptionsOrder,
        *,
        prev_filled: int,
        new_filled: int,
        fill_price: Decimal,
        delta_fees: Decimal,
        ts: datetime,
    ) -> bool:
        """Materialize incremental ``OptionsFill``, ``OptionsPosition``, and ``OptionsTrade``
        ledger rows when a live order reports newly filled contracts."""
        capped_new = min(order.quantity, max(prev_filled, new_filled))
        delta_qty = capped_new - prev_filled
        if delta_qty <= 0 or fill_price <= 0:
            return False

        fees_slice = max(Decimal(0), delta_fees)
        fill_id = f"brk-{order.broker_order_id or order.client_order_id}-{capped_new}"[:64]
        existing_fill = (
            await db.execute(
                select(OptionsFill).where(
                    OptionsFill.order_id == order.id,
                    OptionsFill.broker_fill_id == fill_id,
                )
            )
        ).scalar_one_or_none()
        if existing_fill is not None:
            return False

        db.add(
            OptionsFill(
                user_id=order.user_id,
                order_id=order.id,
                trading_mode=OptionsTradingMode.LIVE,
                broker_fill_id=fill_id,
                occ_symbol=order.occ_symbol,
                action=order.action,
                quantity=delta_qty,
                fill_price=fill_price,
                commission=fees_slice,
                regulatory_fees=Decimal(0),
                slippage=Decimal(0),
                filled_at=ts,
            )
        )

        open_pos = (
            await db.execute(
                select(OptionsPosition).where(
                    OptionsPosition.user_id == order.user_id,
                    OptionsPosition.trading_mode == OptionsTradingMode.LIVE,
                    OptionsPosition.brokerage_account_id == order.brokerage_account_id,
                    OptionsPosition.occ_symbol == order.occ_symbol,
                    OptionsPosition.status == OptionsPositionStatus.OPEN,
                )
            )
        ).scalar_one_or_none()

        if order.action is OptionsOrderAction.BUY_TO_OPEN:
            if open_pos is None:
                db.add(
                    OptionsPosition(
                        user_id=order.user_id,
                        trading_mode=OptionsTradingMode.LIVE,
                        brokerage_account_id=order.brokerage_account_id,
                        strategy_id=order.strategy_id,
                        entry_order_id=order.id,
                        occ_symbol=order.occ_symbol,
                        underlying_symbol=order.underlying_symbol,
                        option_right=order.option_right,
                        strike=order.strike,
                        expiration_date=order.expiration_date,
                        multiplier=order.multiplier,
                        status=OptionsPositionStatus.OPEN,
                        quantity=delta_qty,
                        initial_quantity=delta_qty,
                        avg_entry_price=fill_price,
                        current_mark=fill_price,
                        entry_fees=fees_slice,
                        exit_fees=Decimal(0),
                        realized_pnl=Decimal(0),
                        unrealized_pnl=Decimal(0),
                        profit_target_pct=order.profit_target_pct,
                        stop_threshold_pct=order.stop_threshold_pct,
                        underlying_invalidation_price=order.underlying_invalidation_price,
                        max_hold_minutes=order.max_hold_minutes,
                        opened_at=ts,
                    )
                )
            else:
                total_qty = open_pos.quantity + delta_qty
                open_pos.avg_entry_price = (
                    open_pos.avg_entry_price * Decimal(open_pos.quantity)
                    + fill_price * Decimal(delta_qty)
                ) / Decimal(total_qty)
                open_pos.quantity = total_qty
                open_pos.initial_quantity += delta_qty
                open_pos.entry_fees += fees_slice
                open_pos.current_mark = fill_price
        elif order.action is OptionsOrderAction.SELL_TO_CLOSE and open_pos is not None:
            close_qty = min(delta_qty, open_pos.quantity)
            if close_qty > 0:
                entry_fee_share = (open_pos.entry_fees * Decimal(close_qty)) / Decimal(
                    max(1, open_pos.initial_quantity)
                )
                total_slice_fees = entry_fee_share + fees_slice
                gross_pnl = (
                    (fill_price - open_pos.avg_entry_price)
                    * Decimal(open_pos.multiplier)
                    * Decimal(close_qty)
                )
                net_pnl = gross_pnl - total_slice_fees
                entry_cost = (
                    open_pos.avg_entry_price * Decimal(open_pos.multiplier) * Decimal(close_qty)
                    + entry_fee_share
                )
                ret_pct = (net_pnl / entry_cost * Decimal(100)) if entry_cost > 0 else Decimal(0)

                open_pos.quantity -= close_qty
                open_pos.exit_fees += fees_slice
                open_pos.realized_pnl += net_pnl
                open_pos.current_mark = fill_price
                if open_pos.quantity <= 0:
                    open_pos.quantity = 0
                    open_pos.status = OptionsPositionStatus.CLOSED
                    open_pos.unrealized_pnl = Decimal(0)
                    open_pos.closed_at = ts
                    open_pos.close_reason = "sell_to_close"

                db.add(
                    OptionsTrade(
                        user_id=order.user_id,
                        trading_mode=OptionsTradingMode.LIVE,
                        position_id=open_pos.id,
                        entry_order_id=open_pos.entry_order_id,
                        exit_order_id=order.id,
                        strategy_id=open_pos.strategy_id,
                        occ_symbol=open_pos.occ_symbol,
                        underlying_symbol=open_pos.underlying_symbol,
                        option_right=open_pos.option_right,
                        strike=open_pos.strike,
                        expiration_date=open_pos.expiration_date,
                        multiplier=open_pos.multiplier,
                        quantity=close_qty,
                        entry_price=open_pos.avg_entry_price,
                        exit_price=fill_price,
                        gross_pnl=gross_pnl,
                        total_fees=total_slice_fees,
                        net_pnl=net_pnl,
                        return_pct=ret_pct,
                        opened_at=open_pos.opened_at,
                        closed_at=ts,
                        exit_reason="sell_to_close",
                    )
                )
        return True

    async def reconcile_live_orders(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        broker_orders: list[BrokerOrderSnapshot],
        *,
        now: datetime | None = None,
    ) -> tuple[int, int, int, tuple[str, ...]]:
        ts = now or datetime.now(UTC)
        local_working = list(
            (
                await db.execute(
                    select(OptionsOrder).where(
                        OptionsOrder.user_id == user_id,
                        OptionsOrder.trading_mode == OptionsTradingMode.LIVE,
                        OptionsOrder.status.in_([s for s in WORKING_ORDER_STATUSES]),
                    )
                )
            ).scalars()
        )
        by_broker_id = {b.broker_order_id: b for b in broker_orders if b.broker_order_id}
        by_client_id = {b.client_order_id: b for b in broker_orders if b.client_order_id}

        resolved_unknown = 0
        updated = 0
        unresolved_unknown: list[str] = []

        for local in local_working:
            was_unknown = local.status is OptionsOrderStatus.UNKNOWN
            match = None
            if local.broker_order_id and local.broker_order_id in by_broker_id:
                match = by_broker_id[local.broker_order_id]
            elif local.client_order_id in by_client_id:
                match = by_client_id[local.client_order_id]

            if match is None:
                if was_unknown:
                    # If broker confirms order list and client_order_id never arrived after grace
                    # window (>60s), keep flagged for operator review rather than auto-retrying!
                    unresolved_unknown.append(str(local.id))
                continue

            prev_filled = local.filled_quantity
            prev_fees = local.realized_fees or Decimal(0)
            new_filled = min(local.quantity, max(prev_filled, match.filled_quantity))
            local.broker_order_id = match.broker_order_id
            local.filled_quantity = new_filled
            if match.avg_fill_price is not None:
                local.avg_fill_price = match.avg_fill_price
            if match.fees > 0:
                local.realized_fees = match.fees
            if match.rejection_reason:
                local.rejection_reason = match.rejection_reason[:512]
            if match.raw:
                local.raw_broker = dict(match.raw)

            fill_recorded = False
            if new_filled > prev_filled:
                eff_fill_px = match.avg_fill_price or local.avg_fill_price or local.limit_price
                delta_fees = max(Decimal(0), match.fees - prev_fees)
                fill_recorded = await self.apply_live_fill_delta(
                    db,
                    local,
                    prev_filled=prev_filled,
                    new_filled=new_filled,
                    fill_price=eff_fill_px,
                    delta_fees=delta_fees,
                    ts=match.updated_at or ts,
                )

            if match.status != local.status:
                prev = local.status
                assert_valid_transition(prev, match.status)
                local.status = match.status
                if match.status.is_terminal:
                    local.completed_at = match.updated_at or ts
                db.add(
                    OptionsOrderEvent(
                        user_id=user_id,
                        order_id=local.id,
                        from_status=prev.value,
                        to_status=match.status.value,
                        event_type="reconciled_from_broker",
                        message=(
                            f"Reconciled broker order {match.broker_order_id}: "
                            f"{prev.value} -> {match.status.value}"
                        ),
                        payload={
                            "broker_order_id": match.broker_order_id,
                            "filled_quantity": local.filled_quantity,
                        },
                    )
                )
                updated += 1
                if was_unknown:
                    resolved_unknown += 1
            elif fill_recorded:
                updated += 1

        if updated > 0:
            await db.flush()
        return len(local_working), resolved_unknown, updated, tuple(unresolved_unknown)

    async def reconcile_live_positions(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        brokerage_account_id: uuid.UUID,
        broker_positions: list[BrokerPosition],
    ) -> tuple[int, tuple[PositionDiscrepancy, ...]]:
        local_open = list(
            (
                await db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user_id,
                        OptionsPosition.trading_mode == OptionsTradingMode.LIVE,
                        OptionsPosition.brokerage_account_id == brokerage_account_id,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        local_by_occ = {p.occ_symbol.strip(): p for p in local_open}
        broker_opt_by_occ: dict[str, int] = {}
        for bp in broker_positions:
            if "option" not in bp.instrument_type.lower():
                continue
            sign = -1 if bp.direction.lower().startswith("short") else 1
            qty = int(bp.quantity) * sign
            if qty != 0:
                broker_opt_by_occ[bp.symbol.strip()] = qty

        matched = 0
        discrepancies: list[PositionDiscrepancy] = []

        for occ, lpos in local_by_occ.items():
            bqty = broker_opt_by_occ.get(occ)
            if bqty is None:
                discrepancies.append(
                    PositionDiscrepancy(
                        occ_symbol=occ,
                        discrepancy_type="local_only",
                        local_quantity=lpos.quantity,
                        broker_quantity=0,
                        detail="Open locally in options_positions but absent at broker.",
                    )
                )
            elif bqty != lpos.quantity:
                discrepancies.append(
                    PositionDiscrepancy(
                        occ_symbol=occ,
                        discrepancy_type="quantity_mismatch",
                        local_quantity=lpos.quantity,
                        broker_quantity=bqty,
                        detail=f"Local quantity {lpos.quantity} != broker quantity {bqty}.",
                    )
                )
            else:
                matched += 1

        for occ, bqty in broker_opt_by_occ.items():
            if occ not in local_by_occ:
                discrepancies.append(
                    PositionDiscrepancy(
                        occ_symbol=occ,
                        discrepancy_type="broker_only",
                        local_quantity=0,
                        broker_quantity=bqty,
                        detail="Held at broker but absent from local options_positions.",
                    )
                )

        return matched, tuple(discrepancies)
