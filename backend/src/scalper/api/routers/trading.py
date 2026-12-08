"""Trading ledger & performance endpoints: ``/api/trades``, ``/api/orders``,
``/api/positions``, ``/api/performance``."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel
from sqlalchemy import select

from scalper.api.deps import CurrentUser, DbSession
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.core.money import plain, quantize_db
from scalper.db.models import (
    Bot,
    ExchangeAccount,
    ExchangeBalanceSnapshot,
    Order,
    OrderFill,
    PaperSession,
    Position,
    Trade,
    TradePerformance,
)
from scalper.domain.enums import (
    ExitReason,
    OrderState,
    OrderType,
    PositionStatus,
    RunStatus,
    Side,
    TimeInForce,
    TradeOutcome,
    TradingMode,
)
from scalper.execution.state_machine import OPEN_STATES
from scalper.instruments.registry import get_instrument_registry
from scalper.paper.session import PaperWallet

router = APIRouter(prefix="/api", tags=["trading"])

HYPOTHETICAL_PERF_DISCLAIMER = (
    "HYPOTHETICAL PERFORMANCE: Simulated paper/sandbox trading results do not reflect real "
    "exchange fills and do not guarantee future profits."
)


class TradeOut(BaseModel):
    id: uuid.UUID
    bot_id: uuid.UUID
    position_id: uuid.UUID
    entry_order_id: uuid.UUID | None
    exit_order_id: uuid.UUID | None
    mode: TradingMode
    hypothetical: bool
    symbol: str
    strategy_code: str
    entry_price: DecimalStr
    exit_price: DecimalStr
    quantity: DecimalStr
    entry_time: datetime
    exit_time: datetime
    fees_quote: DecimalStr
    gross_pnl: DecimalStr
    net_pnl: DecimalStr
    return_pct: DecimalStr
    outcome: TradeOutcome
    exit_reason: ExitReason


class OrderFillOut(BaseModel):
    id: uuid.UUID
    exchange_trade_id: str
    price: DecimalStr
    quantity: DecimalStr
    quote_quantity: DecimalStr
    fee: DecimalStr
    fee_asset: str
    fee_quote_equiv: DecimalStr
    is_maker: bool
    ts: datetime


class OrderOut(BaseModel):
    id: uuid.UUID
    client_order_id: str
    exchange_order_id: str | None
    bot_id: uuid.UUID
    position_id: uuid.UUID | None
    signal_id: uuid.UUID | None
    mode: TradingMode
    hypothetical: bool
    symbol: str
    side: Side
    type: OrderType
    time_in_force: TimeInForce | None
    purpose: str
    price: DecimalStr | None
    quantity: DecimalStr
    filled_qty: DecimalStr
    filled_quote: DecimalStr
    avg_fill_price: DecimalStr | None
    fee_total: DecimalStr
    fee_asset: str | None
    expected_price: DecimalStr | None
    state: OrderState
    state_reason: str | None
    submitted_at: datetime | None
    accepted_at: datetime | None
    closed_at: datetime | None
    created_at: datetime
    fills: list[OrderFillOut]


class PositionOut(BaseModel):
    id: uuid.UUID
    bot_id: uuid.UUID
    mode: TradingMode
    hypothetical: bool
    symbol: str
    status: PositionStatus
    quantity: DecimalStr
    avg_entry_price: DecimalStr | None
    cost_basis_quote: DecimalStr
    entry_fees_quote: DecimalStr
    stop_price: DecimalStr | None
    take_profit_price: DecimalStr | None
    opened_at: datetime
    closed_at: datetime | None


class DailyPerformanceOut(BaseModel):
    bot_id: uuid.UUID
    day: date
    mode: TradingMode
    trades: int
    wins: int
    losses: int
    gross_pnl: DecimalStr
    net_pnl: DecimalStr
    fees: DecimalStr


class PerformanceSummaryOut(BaseModel):
    mode: TradingMode
    hypothetical: bool
    disclaimer: str | None
    bot_id: uuid.UUID | None
    symbol: str | None = None
    trade_count: int
    wins: int
    losses: int
    breakevens: int
    win_rate: DecimalStr
    profit_factor: DecimalStr | None
    gross_pnl: DecimalStr
    total_fees: DecimalStr
    net_pnl: DecimalStr
    daily_pnl: DecimalStr
    max_drawdown_pct: DecimalStr
    paper_balances: dict[str, str] | None
    daily_series: list[DailyPerformanceOut]


class InstrumentPerformanceOut(BaseModel):
    symbol: str
    exchange: str
    asset_class: str
    instrument_type: str
    mode: TradingMode
    hypothetical: bool
    trade_count: int
    wins: int
    losses: int
    breakevens: int
    win_rate: DecimalStr
    profit_factor: DecimalStr | None
    gross_pnl: DecimalStr
    total_fees: DecimalStr
    net_pnl: DecimalStr
    open_positions: int


async def _verify_bot_owned(db: DbSession, bot_id: uuid.UUID, user_id: uuid.UUID) -> None:
    owned = (
        await db.execute(select(Bot.id).where(Bot.id == bot_id, Bot.user_id == user_id))
    ).first()
    if owned is None:
        raise ApiError(404, "not_found", "Bot not found")


@router.get("/trades", response_model=list[TradeOut])
async def list_trades(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    symbol: str | None = None,
    mode: TradingMode | None = None,
    outcome: TradeOutcome | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[TradeOut]:
    if bot_id is not None:
        await _verify_bot_owned(db, bot_id, user.id)
    stmt = (
        select(Trade)
        .join(Bot, Bot.id == Trade.bot_id)
        .where(Bot.user_id == user.id)
        .order_by(Trade.exit_time.desc())
        .limit(limit)
        .offset(offset)
    )
    if bot_id is not None:
        stmt = stmt.where(Trade.bot_id == bot_id)
    if symbol is not None:
        stmt = stmt.where(Trade.symbol == symbol.upper().strip())
    if mode is not None:
        stmt = stmt.where(Trade.mode == mode)
    if outcome is not None:
        stmt = stmt.where(Trade.outcome == outcome)

    rows = list((await db.execute(stmt)).scalars())
    return [
        TradeOut(
            id=t.id,
            bot_id=t.bot_id,
            position_id=t.position_id,
            entry_order_id=t.entry_order_id,
            exit_order_id=t.exit_order_id,
            mode=t.mode,
            hypothetical=t.mode is not TradingMode.LIVE,
            symbol=t.symbol,
            strategy_code=t.strategy_code,
            entry_price=t.entry_price,
            exit_price=t.exit_price,
            quantity=t.quantity,
            entry_time=t.entry_time,
            exit_time=t.exit_time,
            fees_quote=t.fees_quote,
            gross_pnl=t.gross_pnl,
            net_pnl=t.net_pnl,
            return_pct=t.return_pct,
            outcome=t.outcome,
            exit_reason=t.exit_reason,
        )
        for t in rows
    ]


def _csv_safe_text(val: str) -> str:
    if val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{val}"
    return val


@router.get("/trades/export.csv")
async def export_trades_csv(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    symbol: str | None = None,
    mode: TradingMode | None = None,
    outcome: TradeOutcome | None = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 2000,
) -> Response:
    if bot_id is not None:
        await _verify_bot_owned(db, bot_id, user.id)
    stmt = (
        select(Trade)
        .join(Bot, Bot.id == Trade.bot_id)
        .where(Bot.user_id == user.id)
        .order_by(Trade.exit_time.desc())
        .limit(limit)
    )
    if bot_id is not None:
        stmt = stmt.where(Trade.bot_id == bot_id)
    if symbol is not None:
        stmt = stmt.where(Trade.symbol == symbol.upper().strip())
    if mode is not None:
        stmt = stmt.where(Trade.mode == mode)
    if outcome is not None:
        stmt = stmt.where(Trade.outcome == outcome)

    rows = list((await db.execute(stmt)).scalars())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "trade_id",
            "bot_id",
            "position_id",
            "mode",
            "hypothetical",
            "symbol",
            "strategy_code",
            "entry_time",
            "exit_time",
            "entry_price",
            "exit_price",
            "quantity",
            "gross_pnl",
            "fees_quote",
            "net_pnl",
            "return_pct",
            "outcome",
            "exit_reason",
        ]
    )
    for t in rows:
        writer.writerow(
            [
                str(t.id),
                str(t.bot_id),
                str(t.position_id),
                t.mode.value,
                "true" if t.mode is not TradingMode.LIVE else "false",
                _csv_safe_text(t.symbol),
                _csv_safe_text(t.strategy_code),
                t.entry_time.isoformat(),
                t.exit_time.isoformat(),
                plain(t.entry_price),
                plain(t.exit_price),
                plain(t.quantity),
                plain(t.gross_pnl),
                plain(t.fees_quote),
                plain(t.net_pnl),
                plain(t.return_pct),
                t.outcome.value,
                t.exit_reason.value,
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="scalper_trades.csv"'},
    )


@router.get("/orders", response_model=list[OrderOut])
async def list_orders(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    symbol: str | None = None,
    state: OrderState | None = None,
    open_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[OrderOut]:
    if bot_id is not None:
        await _verify_bot_owned(db, bot_id, user.id)
    stmt = (
        select(Order)
        .join(Bot, Bot.id == Order.bot_id)
        .where(Bot.user_id == user.id)
        .order_by(Order.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if bot_id is not None:
        stmt = stmt.where(Order.bot_id == bot_id)
    if symbol is not None:
        stmt = stmt.where(Order.symbol == symbol.upper().strip())
    if state is not None:
        stmt = stmt.where(Order.state == state)
    elif open_only:
        stmt = stmt.where(Order.state.in_(list(OPEN_STATES)))

    orders = list((await db.execute(stmt)).scalars())
    fills_by_order: dict[uuid.UUID, list[OrderFillOut]] = {o.id: [] for o in orders}
    if orders:
        fill_rows = list(
            (
                await db.execute(
                    select(OrderFill)
                    .where(OrderFill.order_id.in_(list(fills_by_order)))
                    .order_by(OrderFill.ts, OrderFill.created_at)
                )
            ).scalars()
        )
        for f in fill_rows:
            fills_by_order[f.order_id].append(
                OrderFillOut(
                    id=f.id,
                    exchange_trade_id=f.exchange_trade_id,
                    price=f.price,
                    quantity=f.quantity,
                    quote_quantity=f.quote_quantity,
                    fee=f.fee,
                    fee_asset=f.fee_asset,
                    fee_quote_equiv=f.fee_quote_equiv,
                    is_maker=f.is_maker,
                    ts=f.ts,
                )
            )

    return [
        OrderOut(
            id=o.id,
            client_order_id=o.client_order_id,
            exchange_order_id=o.exchange_order_id,
            bot_id=o.bot_id,
            position_id=o.position_id,
            signal_id=o.signal_id,
            mode=o.mode,
            hypothetical=o.mode is not TradingMode.LIVE,
            symbol=o.symbol,
            side=o.side,
            type=o.type,
            time_in_force=o.time_in_force,
            purpose=o.purpose,
            price=o.price,
            quantity=o.quantity,
            filled_qty=o.filled_qty,
            filled_quote=o.filled_quote,
            avg_fill_price=o.avg_fill_price,
            fee_total=o.fee_total,
            fee_asset=o.fee_asset,
            expected_price=o.expected_price,
            state=o.state,
            state_reason=o.state_reason,
            submitted_at=o.submitted_at,
            accepted_at=o.accepted_at,
            closed_at=o.closed_at,
            created_at=o.created_at,
            fills=fills_by_order[o.id],
        )
        for o in orders
    ]


@router.get("/positions", response_model=list[PositionOut])
async def list_positions(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    symbol: str | None = None,
    status: PositionStatus | None = None,
    open_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[PositionOut]:
    if bot_id is not None:
        await _verify_bot_owned(db, bot_id, user.id)
    stmt = (
        select(Position)
        .join(Bot, Bot.id == Position.bot_id)
        .where(Bot.user_id == user.id)
        .order_by(Position.opened_at.desc())
        .limit(limit)
    )
    if bot_id is not None:
        stmt = stmt.where(Position.bot_id == bot_id)
    if symbol is not None:
        stmt = stmt.where(Position.symbol == symbol.upper().strip())
    if status is not None:
        stmt = stmt.where(Position.status == status)
    elif open_only:
        stmt = stmt.where(Position.status != PositionStatus.CLOSED)

    rows = list((await db.execute(stmt)).scalars())
    return [
        PositionOut(
            id=p.id,
            bot_id=p.bot_id,
            mode=p.mode,
            hypothetical=p.mode is not TradingMode.LIVE,
            symbol=p.symbol,
            status=p.status,
            quantity=p.quantity,
            avg_entry_price=p.avg_entry_price,
            cost_basis_quote=p.cost_basis_quote,
            entry_fees_quote=p.entry_fees_quote,
            stop_price=p.stop_price,
            take_profit_price=p.take_profit_price,
            opened_at=p.opened_at,
            closed_at=p.closed_at,
        )
        for p in rows
    ]


@router.get("/performance", response_model=PerformanceSummaryOut)
async def get_performance(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    symbol: str | None = None,
    mode: TradingMode = TradingMode.PAPER,
) -> PerformanceSummaryOut:
    if bot_id is not None:
        await _verify_bot_owned(db, bot_id, user.id)
    sym_norm = symbol.upper().strip() if symbol else None

    t_stmt = (
        select(Trade)
        .join(Bot, Bot.id == Trade.bot_id)
        .where(Bot.user_id == user.id, Trade.mode == mode)
        .order_by(Trade.exit_time.asc())
    )
    p_stmt = (
        select(TradePerformance)
        .join(Bot, Bot.id == TradePerformance.bot_id)
        .where(Bot.user_id == user.id, TradePerformance.mode == mode)
        .order_by(TradePerformance.day.asc())
    )
    if bot_id is not None:
        t_stmt = t_stmt.where(Trade.bot_id == bot_id)
        p_stmt = p_stmt.where(TradePerformance.bot_id == bot_id)
    if sym_norm is not None:
        t_stmt = t_stmt.where(Trade.symbol == sym_norm)
        p_stmt = p_stmt.where(Bot.symbol == sym_norm)

    trades = list((await db.execute(t_stmt)).scalars())
    daily_rows = list((await db.execute(p_stmt)).scalars())

    n = len(trades)
    wins = [t for t in trades if t.outcome is TradeOutcome.WIN]
    losses = [t for t in trades if t.outcome is TradeOutcome.LOSS]
    breakevens = [t for t in trades if t.outcome is TradeOutcome.BREAKEVEN]

    gross = quantize_db(sum((t.gross_pnl for t in trades), Decimal(0)))
    fees = quantize_db(sum((t.fees_quote for t in trades), Decimal(0)))
    net = quantize_db(sum((t.net_pnl for t in trades), Decimal(0)))

    today = datetime.now(UTC).date()
    daily_pnl = quantize_db(
        sum((t.net_pnl for t in trades if t.exit_time.astimezone(UTC).date() == today), Decimal(0))
    )

    win_rate = quantize_db(Decimal(len(wins)) / Decimal(n)) if n > 0 else Decimal(0)
    win_sum = sum((t.net_pnl for t in wins), Decimal(0))
    loss_sum = abs(sum((t.net_pnl for t in losses), Decimal(0)))
    pf = quantize_db(win_sum / loss_sum) if loss_sum > 0 else None

    paper_balances: dict[str, str] | None = None
    base_equity = Decimal(0)
    if mode in {TradingMode.PAPER, TradingMode.SANDBOX}:
        ps_stmt = (
            select(PaperSession)
            .join(Bot, Bot.id == PaperSession.bot_id)
            .where(
                Bot.user_id == user.id,
                Bot.mode == mode,
                PaperSession.status == RunStatus.RUNNING,
            )
        )
        if bot_id is not None:
            ps_stmt = ps_stmt.where(PaperSession.bot_id == bot_id)
        if sym_norm is not None:
            ps_stmt = ps_stmt.where(Bot.symbol == sym_norm)
        sessions = list((await db.execute(ps_stmt)).scalars())
        if sessions:
            avail_by_asset: dict[str, Decimal] = {}
            total_by_asset: dict[str, Decimal] = {}
            start_usd = Decimal(0)
            for s in sessions:
                w = PaperWallet.from_json(s.balances)
                assets = set(w.available) | set(w.hold) | {"USD", "BTC"}
                for asset in assets:
                    avail_by_asset[asset] = avail_by_asset.get(asset, Decimal(0)) + w.avail(asset)
                    total_by_asset[asset] = total_by_asset.get(asset, Decimal(0)) + w.total(asset)
                for q_key in ("USD", "USDT"):
                    if q_key in s.starting_balances:
                        start_usd += Decimal(str(s.starting_balances[q_key]))
                        break
                else:
                    start_usd += Decimal("10000")
            if start_usd > 0:
                base_equity = start_usd
            paper_balances = {
                "USD": plain(total_by_asset.get("USD", Decimal(0))),
                "BTC": plain(total_by_asset.get("BTC", Decimal(0))),
                "USD_available": plain(avail_by_asset.get("USD", Decimal(0))),
                "USD_total": plain(total_by_asset.get("USD", Decimal(0))),
                "BTC_available": plain(avail_by_asset.get("BTC", Decimal(0))),
                "BTC_total": plain(total_by_asset.get("BTC", Decimal(0))),
            }
            for asset, tot in sorted(total_by_asset.items()):
                avail_val = avail_by_asset.get(asset, Decimal(0))
                if asset not in {"USD", "BTC"} and (tot > 0 or avail_val > 0):
                    paper_balances[asset] = plain(tot)
                    paper_balances[f"{asset}_available"] = plain(avail_val)
                    paper_balances[f"{asset}_total"] = plain(tot)
        else:
            base_equity = Decimal("10000")
    else:
        # Anchor LIVE drawdown to persisted Bot.peak_equity_quote or earliest USD snapshot
        live_bot_stmt = select(Bot).where(Bot.user_id == user.id, Bot.mode == TradingMode.LIVE)
        if bot_id is not None:
            live_bot_stmt = live_bot_stmt.where(Bot.id == bot_id)
        live_bots = list((await db.execute(live_bot_stmt)).scalars())
        recorded_peaks = [
            b.peak_equity_quote
            for b in live_bots
            if b.peak_equity_quote and b.peak_equity_quote > 0
        ]
        if recorded_peaks:
            base_equity = sum(recorded_peaks, Decimal(0))
        else:
            acct_stmt = select(ExchangeAccount.id).where(ExchangeAccount.user_id == user.id)
            acct_ids = list((await db.execute(acct_stmt)).scalars())
            if acct_ids:
                first_usd_snap = (
                    await db.execute(
                        select(ExchangeBalanceSnapshot)
                        .where(
                            ExchangeBalanceSnapshot.exchange_account_id.in_(acct_ids),
                            ExchangeBalanceSnapshot.asset == "USD",
                        )
                        .order_by(ExchangeBalanceSnapshot.fetched_at.asc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if first_usd_snap is not None:
                    snap_total = first_usd_snap.available + first_usd_snap.hold
                    if snap_total > 0:
                        base_equity = snap_total

    # Realized equity drawdown across closed trades anchored to starting equity.
    eq = base_equity
    peak = base_equity
    max_dd_pct = Decimal(0)
    for t in trades:
        eq = quantize_db(eq + t.net_pnl)
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = quantize_db((peak - eq) / peak * Decimal(100))
            if dd > max_dd_pct:
                max_dd_pct = dd

    hyp = mode is not TradingMode.LIVE
    return PerformanceSummaryOut(
        mode=mode,
        hypothetical=hyp,
        disclaimer=HYPOTHETICAL_PERF_DISCLAIMER if hyp else None,
        bot_id=bot_id,
        symbol=sym_norm,
        trade_count=n,
        wins=len(wins),
        losses=len(losses),
        breakevens=len(breakevens),
        win_rate=win_rate,
        profit_factor=pf,
        gross_pnl=gross,
        total_fees=fees,
        net_pnl=net,
        daily_pnl=daily_pnl,
        max_drawdown_pct=max_dd_pct,
        paper_balances=paper_balances,
        daily_series=[
            DailyPerformanceOut(
                bot_id=d.bot_id,
                day=d.day,
                mode=d.mode,
                trades=d.trades,
                wins=d.wins,
                losses=d.losses,
                gross_pnl=d.gross_pnl,
                net_pnl=d.net_pnl,
                fees=d.fees,
            )
            for d in daily_rows
        ],
    )


@router.get("/performance/by-instrument", response_model=list[InstrumentPerformanceOut])
async def get_performance_by_instrument(
    user: CurrentUser,
    db: DbSession,
    mode: TradingMode = TradingMode.PAPER,
) -> list[InstrumentPerformanceOut]:
    """Compare net-after-cost performance and open exposure across all instruments."""
    reg = get_instrument_registry()
    user_bots = list((await db.execute(select(Bot).where(Bot.user_id == user.id))).scalars())
    trades_rows = list(
        (
            await db.execute(
                select(Trade)
                .join(Bot, Bot.id == Trade.bot_id)
                .where(Bot.user_id == user.id, Trade.mode == mode)
            )
        ).scalars()
    )
    open_pos_rows = list(
        (
            await db.execute(
                select(Position)
                .join(Bot, Bot.id == Position.bot_id)
                .where(
                    Bot.user_id == user.id,
                    Position.mode == mode,
                    Position.status != PositionStatus.CLOSED,
                )
            )
        ).scalars()
    )

    symbols_seen: dict[str, str] = {}
    for b in user_bots:
        symbols_seen.setdefault(b.symbol, b.exchange)
    for t in trades_rows:
        symbols_seen.setdefault(t.symbol, "coinbase")
    for p in open_pos_rows:
        symbols_seen.setdefault(p.symbol, "coinbase")

    hyp = mode is not TradingMode.LIVE
    out: list[InstrumentPerformanceOut] = []
    for sym in sorted(symbols_seen):
        ex = symbols_seen[sym]
        inst = reg.get_by_symbol(sym, exchange=ex)
        sym_trades = [t for t in trades_rows if t.symbol == sym]
        sym_open = sum(1 for p in open_pos_rows if p.symbol == sym)
        n = len(sym_trades)
        wins = [t for t in sym_trades if t.outcome is TradeOutcome.WIN]
        losses = [t for t in sym_trades if t.outcome is TradeOutcome.LOSS]
        breakevens = [t for t in sym_trades if t.outcome is TradeOutcome.BREAKEVEN]
        gross = quantize_db(sum((t.gross_pnl for t in sym_trades), Decimal(0)))
        fees = quantize_db(sum((t.fees_quote for t in sym_trades), Decimal(0)))
        net = quantize_db(sum((t.net_pnl for t in sym_trades), Decimal(0)))
        win_rate = quantize_db(Decimal(len(wins)) / Decimal(n)) if n > 0 else Decimal(0)
        win_sum = sum((t.net_pnl for t in wins), Decimal(0))
        loss_sum = abs(sum((t.net_pnl for t in losses), Decimal(0)))
        pf = quantize_db(win_sum / loss_sum) if loss_sum > 0 else None

        out.append(
            InstrumentPerformanceOut(
                symbol=sym,
                exchange=inst.exchange if inst is not None else ex,
                asset_class=inst.asset_class.value if inst is not None else "crypto",
                instrument_type=inst.instrument_type.value if inst is not None else "crypto_spot",
                mode=mode,
                hypothetical=hyp,
                trade_count=n,
                wins=len(wins),
                losses=len(losses),
                breakevens=len(breakevens),
                win_rate=win_rate,
                profit_factor=pf,
                gross_pnl=gross,
                total_fees=fees,
                net_pnl=net,
                open_positions=sym_open,
            )
        )
    return out
