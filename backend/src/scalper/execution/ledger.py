"""Confirmed-fill position and trade ledger (exact Decimal accounting).

Positions and trades are mutated ONLY from persisted ``OrderFill`` records — never from
an order submission acknowledgment.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.pnl import Fill, long_round_trip
from scalper.core.metrics import TRADES_CLOSED
from scalper.core.money import quantize_db
from scalper.db.models import Order, OrderFill, Position, Trade, TradePerformance
from scalper.domain.enums import (
    PositionStatus,
    Side,
    TradeOutcome,
    TradingMode,
)
from scalper.execution.state_machine import OPEN_STATES, UNRESOLVED_STATES, decode_exit_reason


class LedgerError(Exception):
    """Accounting invariant violation."""


@dataclass(frozen=True, slots=True)
class LedgerStats:
    open_positions: int
    exposure_quote: Decimal
    realized_pnl_today: Decimal
    trades_today: int
    consecutive_losses: int
    last_loss_at: datetime | None
    unresolved_orders: int


async def get_active_position(db: AsyncSession, bot_id: uuid.UUID, symbol: str) -> Position | None:
    res = await db.execute(
        select(Position).where(
            Position.bot_id == bot_id,
            Position.symbol == symbol,
            Position.status != PositionStatus.CLOSED,
        )
    )
    return res.scalar_one_or_none()


async def apply_fill_to_position(
    db: AsyncSession,
    *,
    order: Order,
    fill: OrderFill,
    strategy_code: str,
    stop_price: Decimal | None = None,
    take_profit_price: Decimal | None = None,
) -> tuple[Position, Trade | None]:
    """Update the bot's open position from a confirmed ``OrderFill``.

    When an exit fill reduces remaining position quantity to zero, closes the ``Position``,
    computes round-trip P&L across all entry and exit fills for that position, writes the
    immutable ``Trade`` record, and updates ``TradePerformance``.
    """
    pos: Position | None = None
    if order.position_id is not None:
        pos = await db.get(Position, order.position_id)
    if pos is None:
        pos = await get_active_position(db, order.bot_id, order.symbol)

    if order.side is Side.BUY:
        if pos is None:
            pos = Position(
                bot_id=order.bot_id,
                mode=order.mode,
                symbol=order.symbol,
                status=PositionStatus.OPEN,
                quantity=Decimal(0),
                avg_entry_price=None,
                cost_basis_quote=Decimal(0),
                entry_fees_quote=Decimal(0),
                stop_price=stop_price,
                take_profit_price=take_profit_price,
                opened_at=fill.ts,
            )
            db.add(pos)
            await db.flush()
        order.position_id = pos.id
        pos.quantity = quantize_db(pos.quantity + fill.quantity)
        pos.cost_basis_quote = quantize_db(pos.cost_basis_quote + fill.quote_quantity)
        pos.entry_fees_quote = quantize_db(pos.entry_fees_quote + fill.fee_quote_equiv)
        pos.avg_entry_price = quantize_db(pos.cost_basis_quote / pos.quantity)
        if stop_price is not None and pos.stop_price is None:
            pos.stop_price = stop_price
        if take_profit_price is not None and pos.take_profit_price is None:
            pos.take_profit_price = take_profit_price
        await db.flush()
        return pos, None

    # Side.SELL (spot exit)
    if pos is None or pos.status is PositionStatus.CLOSED:
        raise LedgerError(f"sell fill {fill.id} has no open position for bot {order.bot_id}")
    if fill.quantity > pos.quantity:
        raise LedgerError(f"sell fill qty {fill.quantity} exceeds open position qty {pos.quantity}")
    order.position_id = pos.id
    prev_qty = pos.quantity
    remaining = quantize_db(prev_qty - fill.quantity)
    if remaining > 0:
        pos.cost_basis_quote = quantize_db(pos.cost_basis_quote * remaining / prev_qty)
        pos.quantity = remaining
        pos.status = PositionStatus.CLOSING
        await db.flush()
        return pos, None

    # Position fully closed -> compute exact round-trip P&L from all confirmed fills
    pos.quantity = Decimal(0)
    pos.cost_basis_quote = Decimal(0)
    pos.status = PositionStatus.CLOSED
    pos.closed_at = max(fill.ts, pos.opened_at)
    await db.flush()

    trade = await _record_closed_trade(db, pos=pos, exit_order=order, strategy_code=strategy_code)
    await _upsert_daily_performance(db, trade=trade)
    return pos, trade


async def _record_closed_trade(
    db: AsyncSession,
    *,
    pos: Position,
    exit_order: Order,
    strategy_code: str,
) -> Trade:
    existing = (
        await db.execute(select(Trade).where(Trade.position_id == pos.id))
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    rows = (
        await db.execute(
            select(Order, OrderFill)
            .join(OrderFill, OrderFill.order_id == Order.id)
            .where(Order.position_id == pos.id)
            .order_by(OrderFill.ts, OrderFill.created_at)
        )
    ).all()

    entry_fills: list[Fill] = []
    exit_fills: list[Fill] = []
    entry_order_id: uuid.UUID | None = None
    for ord_row, fill_row in rows:
        item = Fill(
            price=fill_row.price,
            quantity=fill_row.quantity,
            fee_quote=fill_row.fee_quote_equiv,
        )
        if ord_row.side is Side.BUY:
            if entry_order_id is None:
                entry_order_id = ord_row.id
            entry_fills.append(item)
        else:
            exit_fills.append(item)

    pnl = long_round_trip(entry_fills, exit_fills)
    exit_time = pos.closed_at or datetime.now(UTC)
    if exit_time < pos.opened_at:
        exit_time = pos.opened_at

    trade = Trade(
        bot_id=pos.bot_id,
        position_id=pos.id,
        entry_order_id=entry_order_id,
        exit_order_id=exit_order.id,
        mode=pos.mode,
        symbol=pos.symbol,
        strategy_code=strategy_code,
        entry_price=quantize_db(pnl.avg_entry),
        exit_price=quantize_db(pnl.avg_exit),
        quantity=quantize_db(pnl.quantity),
        entry_time=pos.opened_at,
        exit_time=exit_time,
        fees_quote=quantize_db(pnl.fees),
        gross_pnl=quantize_db(pnl.gross),
        net_pnl=quantize_db(pnl.net),
        return_pct=quantize_db(pnl.return_pct),
        outcome=pnl.outcome,
        exit_reason=decode_exit_reason(exit_order.purpose),
    )
    db.add(trade)
    await db.flush()
    TRADES_CLOSED.labels(trade.mode.value, trade.outcome.value, trade.exit_reason.value).inc()
    TRADES_CLOSED.labels(
        trade.mode.value, trade.outcome.value, trade.exit_reason.value
    ).inc()
    return trade


async def _upsert_daily_performance(db: AsyncSession, *, trade: Trade) -> None:
    day: date = trade.exit_time.astimezone(UTC).date()
    perf = await db.get(TradePerformance, (trade.bot_id, day, trade.mode))
    if perf is None:
        perf = TradePerformance(
            bot_id=trade.bot_id,
            day=day,
            mode=trade.mode,
            trades=0,
            wins=0,
            losses=0,
            gross_pnl=Decimal(0),
            net_pnl=Decimal(0),
            fees=Decimal(0),
        )
        db.add(perf)
    perf.trades += 1
    if trade.outcome is TradeOutcome.WIN:
        perf.wins += 1
    elif trade.outcome is TradeOutcome.LOSS:
        perf.losses += 1
    perf.gross_pnl = quantize_db(perf.gross_pnl + trade.gross_pnl)
    perf.net_pnl = quantize_db(perf.net_pnl + trade.net_pnl)
    perf.fees = quantize_db(perf.fees + trade.fees_quote)
    perf.updated_at = datetime.now(UTC)
    await db.flush()


async def reconcile_position_on_order_close(db: AsyncSession, order: Order) -> None:
    """If an exit order terminates without fully closing its position and no other exit
    order is still open, return the position from ``CLOSING`` to ``OPEN``."""
    if order.side is not Side.SELL or order.position_id is None:
        return
    pos = await db.get(Position, order.position_id)
    if pos is None or pos.status is not PositionStatus.CLOSING or pos.quantity <= 0:
        return
    other_open_exits = (
        await db.execute(
            select(func.count(Order.id)).where(
                Order.position_id == pos.id,
                Order.side == Side.SELL,
                Order.id != order.id,
                Order.state.in_(list(OPEN_STATES)),
            )
        )
    ).scalar_one()
    if other_open_exits == 0:
        pos.status = PositionStatus.OPEN
        await db.flush()


async def ledger_account_stats(
    db: AsyncSession,
    *,
    bot_id: uuid.UUID,
    mode: TradingMode,
    now: datetime,
    mark_price: Decimal | None = None,
) -> LedgerStats:
    """Aggregate open exposure, daily P&L, loss streaks, and unresolved orders from DB."""
    open_pos = list(
        (
            await db.execute(
                select(Position).where(
                    Position.bot_id == bot_id,
                    Position.mode == mode,
                    Position.status != PositionStatus.CLOSED,
                )
            )
        ).scalars()
    )
    exposure = Decimal(0)
    for p in open_pos:
        ref = mark_price if mark_price is not None else (p.avg_entry_price or Decimal(0))
        exposure += p.quantity * ref

    day_start = datetime(now.year, now.month, now.day, tzinfo=UTC)
    today_rows = list(
        (
            await db.execute(
                select(Trade).where(
                    Trade.bot_id == bot_id,
                    Trade.mode == mode,
                    Trade.exit_time >= day_start,
                )
            )
        ).scalars()
    )
    realized_today = sum((t.net_pnl for t in today_rows), Decimal(0))
    trades_today = len(today_rows)

    recent_trades = list(
        (
            await db.execute(
                select(Trade)
                .where(Trade.bot_id == bot_id, Trade.mode == mode)
                .order_by(Trade.exit_time.desc())
                .limit(50)
            )
        ).scalars()
    )
    streak = 0
    last_loss_at: datetime | None = None
    for t in recent_trades:
        if t.outcome is TradeOutcome.LOSS:
            if streak == 0:
                last_loss_at = t.exit_time
            streak += 1
        else:
            break

    unresolved = int(
        (
            await db.execute(
                select(func.count(Order.id)).where(
                    Order.bot_id == bot_id,
                    Order.state.in_(list(UNRESOLVED_STATES)),
                )
            )
        ).scalar_one()
    )
    return LedgerStats(
        open_positions=len(open_pos),
        exposure_quote=quantize_db(exposure),
        realized_pnl_today=quantize_db(realized_today),
        trades_today=trades_today,
        consecutive_losses=streak,
        last_loss_at=last_loss_at,
        unresolved_orders=unresolved,
    )
