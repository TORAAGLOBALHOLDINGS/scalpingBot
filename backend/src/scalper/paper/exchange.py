"""Simulated exchange adapter walking the live L2 order book (HYPOTHETICAL execution).

Features:
* Market orders walk live L2 book depth level-by-level, add configurable extra slippage,
  charge taker fees, and simulate partial fills when size exceeds visible depth.
* Limit orders reserve balances on hold, execute marketable slices immediately against the
  book, and rest GTC slices that fill as maker ONLY when the market trades or quotes
  strictly through the limit price (never optimistically on touch).
* Idempotent ``client_order_id`` handling and crash-recovery hydration from PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from scalper.accounting.fees import FeeModel
from scalper.core.ids import uuid7
from scalper.core.money import bps, quantize_db
from scalper.domain.enums import OrderState, OrderType, Side, TimeInForce
from scalper.exchanges.base import (
    ExchangeFill,
    ExchangeOrderRequest,
    ExchangeOrderUpdate,
    ExchangeRejected,
    ExchangeUnavailable,
    ProductRules,
)
from scalper.exchanges.rules import round_quantity
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.session import PaperWallet


@dataclass(frozen=True, slots=True)
class PaperSlippageConfig:
    extra_slippage_bps: Decimal = Decimal("1")
    book_depth_levels: int = 50


@dataclass
class _PaperOrder:
    client_order_id: str
    exchange_order_id: str
    symbol: str
    side: Side
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None
    time_in_force: TimeInForce
    state: OrderState
    created_at: datetime
    updated_at: datetime
    reason: str | None = None
    fills: list[ExchangeFill] = field(default_factory=list)
    held_quote: Decimal = Decimal(0)
    held_base: Decimal = Decimal(0)
    post_only: bool = False

    @property
    def filled_qty(self) -> Decimal:
        return quantize_db(sum((f.quantity for f in self.fills), Decimal(0)))

    @property
    def remaining_qty(self) -> Decimal:
        return max(Decimal(0), quantize_db(self.quantity - self.filled_qty))

    def to_update(self, new_fills: tuple[ExchangeFill, ...] | None = None) -> ExchangeOrderUpdate:
        return ExchangeOrderUpdate(
            client_order_id=self.client_order_id,
            exchange_order_id=self.exchange_order_id,
            state=self.state,
            ts=self.updated_at,
            reason=self.reason,
            fills=tuple(self.fills) if new_fills is None else new_fills,
        )


class PaperExchange:
    """In-process execution simulator implementing ``ExecutionAdapter``."""

    def __init__(
        self,
        *,
        rules: ProductRules,
        fees: FeeModel,
        wallet: PaperWallet,
        book_provider: Callable[[], OrderBook | None],
        slippage: PaperSlippageConfig | None = None,
    ) -> None:
        self.rules = rules
        self.fees = fees
        self.wallet = wallet
        self._book_provider = book_provider
        self.slippage = slippage or PaperSlippageConfig()
        self._orders: dict[str, _PaperOrder] = {}
        self._fill_seq = 0

    @property
    def _contract_mult(self) -> Decimal:
        return (
            self.rules.contract_multiplier if self.rules.contract_multiplier > 0 else Decimal("1")
        )

    def _next_trade_id(self, exchange_order_id: str) -> str:
        self._fill_seq += 1
        return f"{exchange_order_id}-f{self._fill_seq}"

    def restore_open_order(
        self,
        *,
        client_order_id: str,
        exchange_order_id: str,
        symbol: str,
        side: Side,
        order_type: OrderType,
        quantity: Decimal,
        price: Decimal | None,
        time_in_force: TimeInForce | None,
        state: OrderState,
        created_at: datetime,
        fills: list[ExchangeFill],
        reserve_from_available: bool = False,
    ) -> None:
        """Re-register an open resting order after a process restart."""
        po = _PaperOrder(
            client_order_id=client_order_id,
            exchange_order_id=exchange_order_id,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            price=price,
            time_in_force=time_in_force or TimeInForce.GTC,
            state=state,
            created_at=created_at,
            updated_at=created_at,
            fills=list(fills),
        )
        rem = po.remaining_qty
        if rem > 0 and order_type is OrderType.LIMIT and price is not None:
            max_rate = max(self.fees.maker_rate, self.fees.taker_rate)
            if side is Side.BUY:
                hold_q = quantize_db(rem * price * self._contract_mult * (Decimal(1) + max_rate))
                if reserve_from_available:
                    self.wallet.reserve(self.rules.quote_asset, hold_q)
                po.held_quote = min(hold_q, self.wallet.held(self.rules.quote_asset))
            else:
                if reserve_from_available:
                    self.wallet.reserve(self.rules.base_asset, rem)
                po.held_base = min(rem, self.wallet.held(self.rules.base_asset))
        self._orders[client_order_id] = po

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        po = self._orders.get(client_order_id)
        if po is None and exchange_order_id is not None:
            po = next(
                (o for o in self._orders.values() if o.exchange_order_id == exchange_order_id),
                None,
            )
        return po.to_update() if po is not None else None

    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate:
        po = self._orders.get(client_order_id)
        if po is None:
            raise ExchangeRejected(f"paper order {client_order_id} not found")
        if po.state in {
            OrderState.FILLED,
            OrderState.CANCELED,
            OrderState.REJECTED,
            OrderState.EXPIRED,
        }:
            return po.to_update(())
        self._release_holds(po)
        po.state = OrderState.CANCELED
        po.reason = "canceled"
        po.updated_at = datetime.now(UTC)
        return po.to_update(())

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        # Idempotent by client_order_id.
        existing = self._orders.get(req.client_order_id)
        if existing is not None:
            return existing.to_update()

        now = datetime.now(UTC)
        ex_id = f"paper-{uuid7()}"
        tif = req.time_in_force or (
            TimeInForce.IOC if req.order_type is OrderType.MARKET else TimeInForce.GTC
        )
        po = _PaperOrder(
            client_order_id=req.client_order_id,
            exchange_order_id=ex_id,
            symbol=req.symbol,
            side=req.side,
            order_type=req.order_type,
            quantity=req.quantity,
            price=req.price,
            time_in_force=tif,
            state=OrderState.ACCEPTED,
            created_at=now,
            updated_at=now,
            post_only=req.post_only,
        )

        if req.order_type is OrderType.MARKET:
            return self._execute_market(po)
        return self._execute_limit(po)

    def _execute_market(self, po: _PaperOrder) -> ExchangeOrderUpdate:
        book = self._book_provider()
        if book is None or not book.initialized:
            raise ExchangeUnavailable("order book is not initialized for paper market order")
        levels = (
            book.asks(self.slippage.book_depth_levels)
            if po.side is Side.BUY
            else book.bids(self.slippage.book_depth_levels)
        )
        if not levels:
            raise ExchangeUnavailable("order book has no liquidity on opposite side")

        ts = book.last_update or datetime.now(UTC)
        po.updated_at = ts
        slip_frac = bps(self.slippage.extra_slippage_bps)
        new_fills: list[ExchangeFill] = []

        for lvl_price, lvl_qty in levels:
            rem = po.remaining_qty
            if rem <= 0:
                break
            exec_price = (
                quantize_db(lvl_price * (Decimal(1) + slip_frac))
                if po.side is Side.BUY
                else quantize_db(lvl_price * (Decimal(1) - slip_frac))
            )
            if exec_price <= 0:
                continue
            fillable = min(rem, round_quantity(lvl_qty, self.rules))
            if po.side is Side.BUY:
                unit_cost = exec_price * self._contract_mult * (Decimal(1) + self.fees.taker_rate)
                affordable = round_quantity(
                    self.wallet.avail(self.rules.quote_asset) / unit_cost, self.rules
                )
                fillable = min(fillable, affordable)
            else:
                affordable = round_quantity(self.wallet.avail(self.rules.base_asset), self.rules)
                fillable = min(fillable, affordable)

            if fillable <= 0:
                break

            quote_qty = quantize_db(fillable * exec_price * self._contract_mult)
            fee = quantize_db(quote_qty * self.fees.taker_rate)
            if po.side is Side.BUY:
                self.wallet.settle_buy(base_qty=fillable, quote_cost=quote_qty, fee_quote=fee)
            else:
                self.wallet.settle_sell(base_qty=fillable, quote_proceeds=quote_qty, fee_quote=fee)
            ef = ExchangeFill(
                exchange_trade_id=self._next_trade_id(po.exchange_order_id),
                price=exec_price,
                quantity=fillable,
                quote_quantity=quote_qty,
                fee=fee,
                fee_asset=self.rules.quote_asset,
                fee_quote_equiv=fee,
                is_maker=False,
                ts=ts,
            )
            po.fills.append(ef)
            new_fills.append(ef)

        if not new_fills:
            raise ExchangeRejected("insufficient paper balance or liquidity for market order")

        if po.remaining_qty == 0:
            po.state = OrderState.FILLED
        else:
            # Market/IOC order exhausted visible depth or affordable balance: keep partial fills,
            # cancel the unfilled remainder.
            po.state = OrderState.CANCELED
            po.reason = "partial fill: visible depth or balance exhausted"

        self._orders[po.client_order_id] = po
        return po.to_update(tuple(new_fills))

    def _execute_limit(self, po: _PaperOrder) -> ExchangeOrderUpdate:
        if po.price is None or po.price <= 0:
            raise ExchangeRejected("limit order requires a positive price")
        limit_price = po.price
        max_rate = max(self.fees.maker_rate, self.fees.taker_rate)

        # Check FOK / post-only feasibility before mutating wallet holds.
        book = self._book_provider()
        if po.post_only and book is not None and book.initialized:
            top = book.top()
            if top is not None and (
                (po.side is Side.BUY and top.best_ask is not None and limit_price >= top.best_ask)
                or (
                    po.side is Side.SELL
                    and top.best_bid is not None
                    and limit_price <= top.best_bid
                )
            ):
                raise ExchangeRejected("post-only limit order would cross the order book")
        if po.time_in_force is TimeInForce.FOK:
            if book is None or not book.initialized:
                raise ExchangeRejected("FOK cannot fill without live book")
            levels = (
                [(p, q) for p, q in book.asks(self.slippage.book_depth_levels) if p <= limit_price]
                if po.side is Side.BUY
                else [
                    (p, q)
                    for p, q in book.bids(self.slippage.book_depth_levels)
                    if p >= limit_price
                ]
            )
            avail_depth = sum((round_quantity(q, self.rules) for _, q in levels), Decimal(0))
            if avail_depth < po.quantity:
                raise ExchangeRejected("FOK limit order could not fill completely")

        # Reserve hold on wallet.
        try:
            if po.side is Side.BUY:
                hold_q = quantize_db(
                    po.quantity * limit_price * self._contract_mult * (Decimal(1) + max_rate)
                )
                self.wallet.reserve(self.rules.quote_asset, hold_q)
                po.held_quote = hold_q
            else:
                self.wallet.reserve(self.rules.base_asset, po.quantity)
                po.held_base = po.quantity
        except ValueError as exc:
            raise ExchangeRejected(str(exc)) from exc

        new_fills: list[ExchangeFill] = []
        if book is not None and book.initialized:
            ts = book.last_update or datetime.now(UTC)
            po.updated_at = ts
            slip_frac = bps(self.slippage.extra_slippage_bps)
            levels = (
                [(p, q) for p, q in book.asks(self.slippage.book_depth_levels) if p <= limit_price]
                if po.side is Side.BUY
                else [
                    (p, q)
                    for p, q in book.bids(self.slippage.book_depth_levels)
                    if p >= limit_price
                ]
            )
            for lvl_price, lvl_qty in levels:
                rem = po.remaining_qty
                if rem <= 0:
                    break
                fillable = min(rem, round_quantity(lvl_qty, self.rules))
                if fillable <= 0:
                    continue
                if po.side is Side.BUY:
                    exec_price = min(limit_price, quantize_db(lvl_price * (Decimal(1) + slip_frac)))
                else:
                    exec_price = max(limit_price, quantize_db(lvl_price * (Decimal(1) - slip_frac)))
                ef = self._fill_held_order(
                    po,
                    fillable=fillable,
                    exec_price=exec_price,
                    is_maker=False,
                    ts=ts,
                )
                new_fills.append(ef)

        if po.remaining_qty == 0:
            po.state = OrderState.FILLED
        elif po.time_in_force is TimeInForce.IOC:
            self._release_holds(po)
            po.state = OrderState.CANCELED
            po.reason = "IOC unfilled remainder canceled"
        elif po.fills:
            po.state = OrderState.PARTIALLY_FILLED
        else:
            po.state = OrderState.ACCEPTED

        self._orders[po.client_order_id] = po
        return po.to_update(tuple(new_fills))

    def on_trade(self, price: Decimal, size: Decimal, ts: datetime) -> list[ExchangeOrderUpdate]:
        """Match resting GTC limit orders ONLY when market trades strictly through limit price."""
        updates: list[ExchangeOrderUpdate] = []
        remaining_tape = size
        for po in list(self._orders.values()):
            if remaining_tape <= 0:
                break
            if po.state not in {OrderState.ACCEPTED, OrderState.PARTIALLY_FILLED}:
                continue
            if po.order_type is not OrderType.LIMIT or po.price is None:
                continue
            crossed = (po.side is Side.BUY and price < po.price) or (
                po.side is Side.SELL and price > po.price
            )
            if not crossed:
                continue
            fillable = min(po.remaining_qty, round_quantity(remaining_tape, self.rules))
            if fillable <= 0:
                continue
            remaining_tape = max(Decimal(0), remaining_tape - fillable)
            ef = self._fill_held_order(
                po,
                fillable=fillable,
                exec_price=po.price,
                is_maker=True,
                ts=ts,
            )
            po.updated_at = ts
            po.state = OrderState.FILLED if po.remaining_qty == 0 else OrderState.PARTIALLY_FILLED
            updates.append(po.to_update((ef,)))
        return updates

    def on_book(self, ts: datetime) -> list[ExchangeOrderUpdate]:
        """Match resting GTC limit orders when opposite book quotes strictly through limit price."""
        book = self._book_provider()
        if book is None or not book.initialized:
            return []
        updates: list[ExchangeOrderUpdate] = []
        for po in list(self._orders.values()):
            if po.state not in {OrderState.ACCEPTED, OrderState.PARTIALLY_FILLED}:
                continue
            if po.order_type is not OrderType.LIMIT or po.price is None:
                continue
            levels = (
                [(p, q) for p, q in book.asks(self.slippage.book_depth_levels) if p < po.price]
                if po.side is Side.BUY
                else [(p, q) for p, q in book.bids(self.slippage.book_depth_levels) if p > po.price]
            )
            if not levels:
                continue
            new_fills: list[ExchangeFill] = []
            for _, lvl_qty in levels:
                rem = po.remaining_qty
                if rem <= 0:
                    break
                fillable = min(rem, round_quantity(lvl_qty, self.rules))
                if fillable <= 0:
                    continue
                new_fills.append(
                    self._fill_held_order(
                        po,
                        fillable=fillable,
                        exec_price=po.price,
                        is_maker=True,
                        ts=ts,
                    )
                )
            if new_fills:
                po.updated_at = ts
                po.state = (
                    OrderState.FILLED if po.remaining_qty == 0 else OrderState.PARTIALLY_FILLED
                )
                updates.append(po.to_update(tuple(new_fills)))
        return updates

    def _fill_held_order(
        self,
        po: _PaperOrder,
        *,
        fillable: Decimal,
        exec_price: Decimal,
        is_maker: bool,
        ts: datetime,
    ) -> ExchangeFill:
        assert po.price is not None
        rate = self.fees.maker_rate if is_maker else self.fees.taker_rate
        max_rate = max(self.fees.maker_rate, self.fees.taker_rate)
        quote_qty = quantize_db(fillable * exec_price * self._contract_mult)
        fee = quantize_db(quote_qty * rate)

        if po.side is Side.BUY:
            slice_hold = min(
                po.held_quote,
                quantize_db(fillable * po.price * self._contract_mult * (Decimal(1) + max_rate)),
            )
            self.wallet.settle_buy(
                base_qty=fillable,
                quote_cost=quote_qty,
                fee_quote=fee,
                from_hold=slice_hold,
            )
            po.held_quote = max(Decimal(0), quantize_db(po.held_quote - slice_hold))
            if po.remaining_qty - fillable <= 0 and po.held_quote > 0:
                self._release_holds(po)
        else:
            self.wallet.settle_sell(
                base_qty=fillable,
                quote_proceeds=quote_qty,
                fee_quote=fee,
                from_hold=True,
            )
            po.held_base = max(Decimal(0), quantize_db(po.held_base - fillable))
            if po.remaining_qty - fillable <= 0 and po.held_base > 0:
                self._release_holds(po)

        ef = ExchangeFill(
            exchange_trade_id=self._next_trade_id(po.exchange_order_id),
            price=exec_price,
            quantity=fillable,
            quote_quantity=quote_qty,
            fee=fee,
            fee_asset=self.rules.quote_asset,
            fee_quote_equiv=fee,
            is_maker=is_maker,
            ts=ts,
        )
        po.fills.append(ef)
        return ef

    def _release_holds(self, po: _PaperOrder) -> None:
        if po.held_quote > 0:
            self.wallet.release(self.rules.quote_asset, po.held_quote)
            po.held_quote = Decimal(0)
        if po.held_base > 0:
            self.wallet.release(self.rules.base_asset, po.held_base)
            po.held_base = Decimal(0)
