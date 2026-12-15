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
    OptionsOrder,
    OptionsOrderEvent,
    OptionsPosition,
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

            local.broker_order_id = match.broker_order_id
            local.filled_quantity = min(
                local.quantity, max(local.filled_quantity, match.filled_quantity)
            )
            if match.avg_fill_price is not None:
                local.avg_fill_price = match.avg_fill_price
            if match.fees > 0:
                local.realized_fees = match.fees
            if match.rejection_reason:
                local.rejection_reason = match.rejection_reason[:512]
            if match.raw:
                local.raw_broker = dict(match.raw)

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
