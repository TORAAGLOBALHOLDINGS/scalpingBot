"""Write-ahead OrderManager: idempotent submission, fill ingestion, and reconciliation.

Design invariants:
1. Every order row is committed in ``PENDING_SUBMIT`` with a deterministic
   ``client_order_id`` BEFORE ``adapter.submit_order`` is called.
2. Position/balance changes occur ONLY from confirmed ``OrderFill`` rows (deduplicated by
   ``(order_id, exchange_trade_id)``). An adapter ``ACCEPTED`` ack never creates a position,
   and an adapter ``FILLED`` status without matching fill quantity cannot mark an order
   ``FILLED``.
3. Duplicate entry/exit orders for the same bot+symbol are prevented before submission.
4. Network timeouts / ``ExchangeUnavailable`` move the order to ``UNKNOWN`` (never blindly
   re-POSTed) and block new entries until ``reconcile_open_orders`` queries the adapter by
   ``client_order_id``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.ids import client_order_id, uuid7
from scalper.core.logging import get_logger
from scalper.core.metrics import ORDER_FILLS_INGESTED, ORDERS_SUBMITTED
from scalper.core.money import quantize_db
from scalper.db.models import Order, OrderEvent, OrderFill, Position, Trade
from scalper.domain.enums import (
    ExitReason,
    OrderEventSource,
    OrderState,
    OrderType,
    PositionStatus,
    Side,
    TimeInForce,
    TradingMode,
)
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeFill,
    ExchangeOrderRequest,
    ExchangeOrderUpdate,
    ExchangeRejected,
    ExchangeUnavailable,
    ExecutionAdapter,
    ProductRules,
)
from scalper.exchanges.rules import validate_order
from scalper.execution.ledger import (
    apply_fill_to_position,
    get_active_position,
    reconcile_position_on_order_close,
)
from scalper.execution.state_machine import (
    OPEN_STATES,
    TERMINAL_STATES,
    UNRESOLVED_STATES,
    can_transition,
    encode_purpose,
    validate_transition,
)
from scalper.risk.models import IntentPurpose

log = get_logger("execution.orders")


class DuplicateOrderError(Exception):
    """Raised when an overlapping active order or position already exists."""


@dataclass(frozen=True, slots=True)
class OrderSubmission:
    bot_id: uuid.UUID
    mode: TradingMode
    symbol: str
    side: Side
    order_type: OrderType
    quantity: Decimal
    expected_price: Decimal
    purpose: IntentPurpose
    strategy_code: str
    price: Decimal | None = None
    time_in_force: TimeInForce | None = None
    post_only: bool = False
    exit_reason: ExitReason | None = None
    signal_id: uuid.UUID | None = None
    position_id: uuid.UUID | None = None
    exchange_account_id: uuid.UUID | None = None
    stop_price: Decimal | None = None
    take_profit_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OrderResult:
    order: Order
    position: Position | None
    trade: Trade | None


class OrderManager:
    def __init__(
        self,
        adapter: ExecutionAdapter,
        rules: ProductRules,
        *,
        event_source: OrderEventSource = OrderEventSource.ENGINE,
    ) -> None:
        self.adapter = adapter
        self.rules = rules
        self.event_source = event_source

    async def submit(self, db: AsyncSession, spec: OrderSubmission) -> OrderResult:
        await self._check_no_duplicate(db, spec)

        now = datetime.now(UTC)
        oid = uuid7()
        cid = client_order_id(oid)
        purpose_str = encode_purpose(spec.purpose, spec.exit_reason)

        pos: Position | None = None
        if spec.purpose is IntentPurpose.EXIT:
            pos = (
                await db.get(Position, spec.position_id)
                if spec.position_id is not None
                else await get_active_position(db, spec.bot_id, spec.symbol)
            )
            if pos is None or pos.status is PositionStatus.CLOSED or pos.quantity <= 0:
                raise DuplicateOrderError("no open position to exit")
            pos.status = PositionStatus.CLOSING

        order = Order(
            id=oid,
            client_order_id=cid,
            bot_id=spec.bot_id,
            exchange_account_id=spec.exchange_account_id,
            signal_id=spec.signal_id,
            position_id=pos.id if pos is not None else spec.position_id,
            mode=spec.mode,
            symbol=spec.symbol,
            side=spec.side,
            type=spec.order_type,
            time_in_force=spec.time_in_force,
            purpose=purpose_str,
            price=spec.price,
            quantity=quantize_db(spec.quantity),
            filled_qty=Decimal(0),
            filled_quote=Decimal(0),
            fee_total=Decimal(0),
            expected_price=quantize_db(spec.expected_price),
            state=OrderState.PENDING_SUBMIT,
        )
        db.add(order)
        self._add_event(
            db,
            order=order,
            from_state=None,
            to_state=OrderState.PENDING_SUBMIT,
            source=OrderEventSource.ENGINE,
            payload={
                "stop_price": str(spec.stop_price) if spec.stop_price is not None else None,
                "take_profit_price": (
                    str(spec.take_profit_price) if spec.take_profit_price is not None else None
                ),
                "strategy_code": spec.strategy_code,
            },
        )

        # Local precision / min-notional guard before write-ahead network submission.
        ref_price = spec.price if spec.price is not None else spec.expected_price
        violations = validate_order(order.quantity, ref_price, self.rules)
        if violations:
            msg = "; ".join(f"{v.code}: {v.message}" for v in violations)
            self._transition(
                db,
                order,
                OrderState.REJECTED,
                source=OrderEventSource.ENGINE,
                reason=msg,
                ts=now,
            )
            await reconcile_position_on_order_close(
                db, order, rules=self.rules, strategy_code=spec.strategy_code
            )
            await db.commit()
            ORDERS_SUBMITTED.labels(
                order.mode.value, order.side.value, order.type.value, "local_rejected"
            ).inc()
            return OrderResult(order=order, position=pos, trade=None)

        # Write-ahead commit: order intent is durable before any external call.
        await db.commit()

        # Mark SUBMITTED prior to calling the execution adapter.
        submit_ts = datetime.now(UTC)
        self._transition(
            db,
            order,
            OrderState.SUBMITTED,
            source=OrderEventSource.ENGINE,
            reason=None,
            ts=submit_ts,
        )
        order.submitted_at = submit_ts
        await db.commit()

        req = ExchangeOrderRequest(
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            order_type=order.type,
            quantity=order.quantity,
            price=order.price,
            time_in_force=order.time_in_force,
            post_only=spec.post_only,
        )
        try:
            update = await self.adapter.submit_order(req)
        except (ExchangeRejected, ExchangeAuthError) as exc:
            self._transition(
                db,
                order,
                OrderState.REJECTED,
                source=self.event_source,
                reason=str(exc)[:512],
                ts=datetime.now(UTC),
            )
            await reconcile_position_on_order_close(
                db, order, rules=self.rules, strategy_code=spec.strategy_code
            )
            await db.commit()
            label = "auth_rejected" if isinstance(exc, ExchangeAuthError) else "exchange_rejected"
            ORDERS_SUBMITTED.labels(
                order.mode.value, order.side.value, order.type.value, label
            ).inc()
            return OrderResult(order=order, position=pos, trade=None)
        except (TimeoutError, ExchangeUnavailable, ExchangeError) as exc:
            log.warning(
                "order_submit_unknown",
                order_id=str(order.id),
                client_order_id=order.client_order_id,
                error=repr(exc),
            )
            self._transition(
                db,
                order,
                OrderState.UNKNOWN,
                source=OrderEventSource.ENGINE,
                reason=f"submit uncertain: {type(exc).__name__}: {exc}"[:512],
                ts=datetime.now(UTC),
            )
            await db.commit()
            ORDERS_SUBMITTED.labels(
                order.mode.value, order.side.value, order.type.value, "unknown"
            ).inc()
            return OrderResult(order=order, position=pos, trade=None)

        result = await self.apply_update(
            db,
            order,
            update,
            strategy_code=spec.strategy_code,
            stop_price=spec.stop_price,
            take_profit_price=spec.take_profit_price,
            source=self.event_source,
        )
        ORDERS_SUBMITTED.labels(
            order.mode.value, order.side.value, order.type.value, result.order.state.value
        ).inc()
        return result

    async def apply_update(
        self,
        db: AsyncSession,
        order: Order,
        update: ExchangeOrderUpdate,
        *,
        strategy_code: str,
        stop_price: Decimal | None = None,
        take_profit_price: Decimal | None = None,
        source: OrderEventSource | None = None,
    ) -> OrderResult:
        src = source or self.event_source
        if update.exchange_order_id and not order.exchange_order_id:
            order.exchange_order_id = update.exchange_order_id
        order.last_exchange_update_at = update.ts

        if stop_price is None or take_profit_price is None or not strategy_code:
            meta_sp, meta_tp, meta_sc = await self._load_intent_meta(db, order.id)
            stop_price = stop_price if stop_price is not None else meta_sp
            take_profit_price = take_profit_price if take_profit_price is not None else meta_tp
            strategy_code = strategy_code or meta_sc or "ema_scalper"

        pos: Position | None = (
            await db.get(Position, order.position_id) if order.position_id else None
        )
        trade: Trade | None = None

        for ef in update.fills:
            fill_row = await self._ingest_fill(db, order, ef)
            if fill_row is not None:
                pos, maybe_trade = await apply_fill_to_position(
                    db,
                    order=order,
                    fill=fill_row,
                    strategy_code=strategy_code,
                    stop_price=stop_price,
                    take_profit_price=take_profit_price,
                    rules=self.rules,
                )
                if maybe_trade is not None:
                    trade = maybe_trade

        # Derive true fill-consistent target state: NEVER mark FILLED without 100% confirmed fills.
        target = self._resolve_state(order, update.state)
        if target != order.state:
            if order.state in TERMINAL_STATES:
                # Duplicate / late event on an already terminal order: ignore safely.
                await db.commit()
                return OrderResult(order=order, position=pos, trade=trade)
            # Ensure ACCEPTED is recorded when jumping directly from SUBMITTED/UNKNOWN to fill.
            if (
                order.state in {OrderState.SUBMITTED, OrderState.UNKNOWN}
                and target in {OrderState.PARTIALLY_FILLED, OrderState.FILLED}
                and order.accepted_at is None
            ):
                order.accepted_at = update.ts
            self._transition(
                db,
                order,
                target,
                source=src,
                reason=update.reason,
                ts=update.ts,
            )

        if order.state in {OrderState.CANCELED, OrderState.REJECTED, OrderState.EXPIRED}:
            await reconcile_position_on_order_close(
                db, order, rules=self.rules, strategy_code=strategy_code
            )

        await db.commit()
        return OrderResult(order=order, position=pos, trade=trade)

    async def cancel(
        self,
        db: AsyncSession,
        order: Order,
        *,
        strategy_code: str = "ema_scalper",
        reason: str = "canceled",
    ) -> OrderResult:
        if order.state in TERMINAL_STATES:
            pos = await db.get(Position, order.position_id) if order.position_id else None
            return OrderResult(order=order, position=pos, trade=None)
        update = await self.adapter.cancel_order(
            client_order_id=order.client_order_id,
            exchange_order_id=order.exchange_order_id,
        )
        if update.reason is None:
            update = ExchangeOrderUpdate(
                client_order_id=update.client_order_id,
                exchange_order_id=update.exchange_order_id,
                state=update.state,
                ts=update.ts,
                reason=reason,
                fills=update.fills,
            )
        return await self.apply_update(
            db, order, update, strategy_code=strategy_code, source=self.event_source
        )

    async def reconcile_open_orders(
        self,
        db: AsyncSession,
        *,
        bot_id: uuid.UUID,
        strategy_code: str = "ema_scalper",
        unknown_grace: timedelta = timedelta(seconds=0),
        now: datetime | None = None,
    ) -> list[OrderResult]:
        """Recover all non-terminal orders for ``bot_id`` against the execution adapter."""
        open_orders = list(
            (
                await db.execute(
                    select(Order)
                    .where(Order.bot_id == bot_id, Order.state.in_(list(OPEN_STATES)))
                    .order_by(Order.created_at)
                )
            ).scalars()
        )
        results: list[OrderResult] = []
        current = now or datetime.now(UTC)
        for order in open_orders:
            try:
                update = await self.adapter.get_order(
                    client_order_id=order.client_order_id,
                    exchange_order_id=order.exchange_order_id,
                )
            except (TimeoutError, ExchangeUnavailable, ExchangeError) as exc:
                log.warning(
                    "order_reconcile_unavailable",
                    order_id=str(order.id),
                    client_order_id=order.client_order_id,
                    error=repr(exc),
                )
                continue

            if update is None:
                # Crash occurred before reaching the adapter, or UNKNOWN was confirmed absent.
                if order.state is OrderState.PENDING_SUBMIT:
                    self._transition(
                        db,
                        order,
                        OrderState.CANCELED,
                        source=OrderEventSource.RECONCILER,
                        reason="aborted before submission on crash recovery",
                        ts=current,
                    )
                elif order.state in {OrderState.SUBMITTED, OrderState.UNKNOWN}:
                    ref_ts = order.submitted_at or order.created_at
                    if (
                        unknown_grace > timedelta(0)
                        and ref_ts is not None
                        and (current - ref_ts) < unknown_grace
                    ):
                        if order.state is OrderState.SUBMITTED:
                            self._transition(
                                db,
                                order,
                                OrderState.UNKNOWN,
                                source=OrderEventSource.RECONCILER,
                                reason="awaiting exchange visibility within grace period",
                                ts=current,
                            )
                            await db.commit()
                        pos = (
                            await db.get(Position, order.position_id) if order.position_id else None
                        )
                        results.append(OrderResult(order=order, position=pos, trade=None))
                        continue
                    self._transition(
                        db,
                        order,
                        OrderState.REJECTED,
                        source=OrderEventSource.RECONCILER,
                        reason="order not found on adapter during reconciliation",
                        ts=current,
                    )
                await reconcile_position_on_order_close(
                    db, order, rules=self.rules, strategy_code=strategy_code
                )
                await db.commit()
                pos = await db.get(Position, order.position_id) if order.position_id else None
                results.append(OrderResult(order=order, position=pos, trade=None))
                continue

            if order.state is OrderState.PENDING_SUBMIT:
                # Crashed right after adapter received the order before SUBMITTED commit completed.
                self._transition(
                    db,
                    order,
                    OrderState.SUBMITTED,
                    source=OrderEventSource.RECONCILER,
                    reason="recovered submitted state",
                    ts=update.ts,
                )
            res = await self.apply_update(
                db,
                order,
                update,
                strategy_code=strategy_code,
                source=OrderEventSource.RECONCILER,
            )
            results.append(res)
        return results

    async def _check_no_duplicate(self, db: AsyncSession, spec: OrderSubmission) -> None:
        open_orders = list(
            (
                await db.execute(
                    select(Order).where(
                        Order.bot_id == spec.bot_id,
                        Order.symbol == spec.symbol,
                        Order.state.in_(list(OPEN_STATES)),
                    )
                )
            ).scalars()
        )
        if any(o.state in UNRESOLVED_STATES for o in open_orders):
            raise DuplicateOrderError("bot has unresolved order(s); reconcile before placing more")
        if spec.purpose is IntentPurpose.ENTRY:
            if any(o.side is Side.BUY for o in open_orders):
                raise DuplicateOrderError("an entry order is already open for this bot and symbol")
            active_pos = await get_active_position(db, spec.bot_id, spec.symbol)
            if active_pos is not None:
                raise DuplicateOrderError("a position is already open for this bot and symbol")
        else:
            if any(o.side is Side.SELL for o in open_orders):
                raise DuplicateOrderError("an exit order is already open for this position")

    async def _ingest_fill(
        self, db: AsyncSession, order: Order, ef: ExchangeFill
    ) -> OrderFill | None:
        dup = (
            await db.execute(
                select(OrderFill).where(
                    OrderFill.order_id == order.id,
                    OrderFill.exchange_trade_id == ef.exchange_trade_id,
                )
            )
        ).scalar_one_or_none()
        if dup is not None:
            return None

        remaining = quantize_db(order.quantity - order.filled_qty)
        if ef.quantity <= 0 or ef.quantity > remaining:
            raise ValueError(
                f"invalid fill quantity {ef.quantity} for remaining {remaining} on order {order.id}"
            )

        fill_row = OrderFill(
            order_id=order.id,
            exchange_trade_id=ef.exchange_trade_id,
            price=quantize_db(ef.price),
            quantity=quantize_db(ef.quantity),
            quote_quantity=quantize_db(ef.quote_quantity),
            fee=quantize_db(ef.fee),
            fee_asset=ef.fee_asset,
            fee_quote_equiv=quantize_db(ef.fee_quote_equiv),
            is_maker=ef.is_maker,
            ts=ef.ts,
        )
        db.add(fill_row)
        order.filled_qty = quantize_db(order.filled_qty + fill_row.quantity)
        order.filled_quote = quantize_db(order.filled_quote + fill_row.quote_quantity)
        order.avg_fill_price = quantize_db(order.filled_quote / order.filled_qty)
        order.fee_total = quantize_db(order.fee_total + fill_row.fee_quote_equiv)
        order.fee_asset = self.rules.quote_asset
        await db.flush()
        ORDER_FILLS_INGESTED.labels(
            order.mode.value, "maker" if fill_row.is_maker else "taker"
        ).inc()
        return fill_row

    @staticmethod
    def _resolve_state(order: Order, reported: OrderState) -> OrderState:
        """Enforce fill consistency: never trust ``FILLED`` without matching ``OrderFill`` sum."""
        if order.filled_qty >= order.quantity:
            return OrderState.FILLED
        if order.filled_qty > 0:
            if reported in {OrderState.CANCELED, OrderState.EXPIRED}:
                return reported
            return OrderState.PARTIALLY_FILLED
        # filled_qty == 0
        if reported in {OrderState.FILLED, OrderState.PARTIALLY_FILLED}:
            return OrderState.ACCEPTED
        return reported

    def _transition(
        self,
        db: AsyncSession,
        order: Order,
        to_state: OrderState,
        *,
        source: OrderEventSource,
        reason: str | None,
        ts: datetime,
    ) -> None:
        from_state = order.state
        if from_state == to_state and not can_transition(from_state, to_state):
            return
        validate_transition(from_state, to_state)
        order.state = to_state
        if reason is not None:
            order.state_reason = reason[:512]
        if to_state is OrderState.ACCEPTED and order.accepted_at is None:
            order.accepted_at = ts
        if to_state in TERMINAL_STATES:
            order.closed_at = ts
        self._add_event(
            db,
            order=order,
            from_state=from_state,
            to_state=to_state,
            source=source,
            payload={"reason": reason} if reason else {},
        )

    @staticmethod
    def _add_event(
        db: AsyncSession,
        *,
        order: Order,
        from_state: OrderState | None,
        to_state: OrderState,
        source: OrderEventSource,
        payload: dict[str, str | None],
    ) -> None:
        db.add(
            OrderEvent(
                order_id=order.id,
                from_state=from_state,
                to_state=to_state,
                source=source,
                payload=payload,
            )
        )

    @staticmethod
    async def _load_intent_meta(
        db: AsyncSession, order_id: uuid.UUID
    ) -> tuple[Decimal | None, Decimal | None, str | None]:
        ev = (
            await db.execute(
                select(OrderEvent)
                .where(
                    OrderEvent.order_id == order_id,
                    OrderEvent.to_state == OrderState.PENDING_SUBMIT,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if ev is None or not ev.payload:
            return None, None, None
        sp = Decimal(ev.payload["stop_price"]) if ev.payload.get("stop_price") else None
        tp = (
            Decimal(ev.payload["take_profit_price"])
            if ev.payload.get("take_profit_price")
            else None
        )
        sc = ev.payload.get("strategy_code")
        return sp, tp, str(sc) if sc else None
