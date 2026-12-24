"""Historical backtesting endpoints: ``/api/backtests`` (HYPOTHETICAL results only)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select

from scalper.accounting.fees import DEFAULT_MAKER_RATE, DEFAULT_TAKER_RATE
from scalper.api.deps import (
    CurrentUser,
    DbSession,
    Limiter,
    ReqCtx,
    SettingsDep,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.backtest.engine import BacktestConfig
from scalper.backtest.metrics import HYPOTHETICAL_DISCLAIMER
from scalper.backtest.service import enqueue_backtest_run, process_backtest_run
from scalper.core.audit import record_audit
from scalper.core.ratelimit import BACKTEST_USER
from scalper.db.models import BacktestRun, BacktestTrade
from scalper.domain.enums import ExitReason, RunStatus, TradeOutcome
from scalper.instruments.registry import get_instrument_registry
from scalper.strategies.registry import get_strategy

router = APIRouter(prefix="/api/backtests", tags=["backtests"])


class BacktestCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exchange: Annotated[
        str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=2, max_length=32)
    ] = "coinbase"
    symbol: Annotated[
        str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=3, max_length=32)
    ] = "BTC/USD"
    candle_interval: Literal["1m", "5m"] = "1m"
    strategy_code: str = Field(default="ema_scalper", min_length=1, max_length=64)
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    data_start: datetime
    data_end: datetime

    initial_equity: Decimal = Field(default=Decimal("10000"), gt=0)
    maker_fee_rate: Decimal = Field(default=DEFAULT_MAKER_RATE, ge=0, lt=Decimal("0.1"))
    taker_fee_rate: Decimal = Field(default=DEFAULT_TAKER_RATE, ge=0, lt=Decimal("0.1"))
    assumed_spread_bps: Decimal = Field(default=Decimal("1"), ge=0, le=500)
    slippage_bps: Decimal = Field(default=Decimal("2"), ge=0, le=500)

    capital_per_trade_pct: Decimal = Field(default=Decimal("10"), gt=0, le=100)
    max_position_quote: Decimal = Field(default=Decimal("2000"), gt=0)
    max_open_positions: int = Field(default=1, ge=1, le=20)
    take_profit_pct: Decimal = Field(default=Decimal("0.6"), gt=0, lt=100)
    stop_loss_pct: Decimal = Field(default=Decimal("0.35"), gt=0, lt=100)
    max_daily_loss_quote: Decimal = Field(default=Decimal("200"), gt=0)
    max_drawdown_pct: Decimal = Field(default=Decimal("10"), gt=0, le=100)
    max_spread_bps: Decimal = Field(default=Decimal("10"), ge=0, le=1000)
    max_slippage_bps: Decimal = Field(default=Decimal("10"), ge=0, le=1000)
    min_ai_confidence: Decimal = Field(default=Decimal("0.55"), ge=0, le=1)
    use_ai_filter: bool = False
    allow_in_sample: bool = False
    max_trades_per_day: int = Field(default=30, ge=1, le=1000)
    loss_streak_cooldown_n: int = Field(default=3, ge=1, le=50)
    cooldown_minutes: int = Field(default=30, ge=0, le=10080)
    max_hold_minutes: int | None = Field(default=45, ge=1, le=10080)


class BacktestTradeOut(BaseModel):
    id: uuid.UUID
    entry_price: DecimalStr
    exit_price: DecimalStr
    quantity: DecimalStr
    entry_time: datetime
    exit_time: datetime
    fees_quote: DecimalStr
    slippage_quote: DecimalStr
    gross_pnl: DecimalStr
    net_pnl: DecimalStr
    outcome: TradeOutcome
    exit_reason: ExitReason
    ai_probability: DecimalStr | None


class BacktestSummaryOut(BaseModel):
    id: uuid.UUID
    strategy_code: str
    symbol: str
    candle_interval: str
    data_start: datetime
    data_end: datetime
    status: RunStatus
    hypothetical: bool
    disclaimer: str
    metrics: dict[str, Any]
    cost_assumptions: dict[str, Any]
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class BacktestDetailOut(BacktestSummaryOut):
    config: dict[str, Any]
    equity_curve: list[Any]
    trades: list[BacktestTradeOut]


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=BacktestDetailOut)
async def create_backtest(
    body: BacktestCreateRequest,
    user: VerifiedUser,
    db: DbSession,
    limiter: Limiter,
    settings: SettingsDep,
    ctx: ReqCtx,
    wait: bool = False,
) -> BacktestDetailOut:
    await enforce_limit(limiter, BACKTEST_USER, str(user.id))
    active_runs = (
        await db.execute(
            select(func.count())
            .select_from(BacktestRun)
            .where(
                BacktestRun.user_id == user.id,
                BacktestRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING]),
            )
        )
    ).scalar_one()
    if int(active_runs) >= settings.max_concurrent_backtests_per_user:
        raise ApiError(
            429,
            "backtest_quota_exceeded",
            f"Maximum concurrent backtest jobs ({settings.max_concurrent_backtests_per_user}) "
            "already queued or running for your account.",
        )

    inst = get_instrument_registry().get_by_symbol(body.symbol, exchange=body.exchange)
    if inst is None:
        raise ApiError(
            404,
            "instrument_not_found",
            f"Instrument '{body.symbol}' is not registered on '{body.exchange}'.",
        )
    try:
        spec = get_strategy(body.strategy_code)
    except LookupError as exc:
        raise ApiError(404, "strategy_not_found", str(exc)) from exc
    compat, incompat_msg = spec.is_compatible(inst)
    if not compat:
        raise ApiError(
            422,
            "strategy_instrument_incompatible",
            incompat_msg or "Strategy is incompatible with the selected instrument.",
        )
    cfg = BacktestConfig(
        symbol=body.symbol,
        candle_interval=body.candle_interval,
        strategy_code=body.strategy_code,
        strategy_params=body.strategy_params,
        initial_equity=body.initial_equity,
        maker_fee_rate=body.maker_fee_rate,
        taker_fee_rate=body.taker_fee_rate,
        assumed_spread_bps=body.assumed_spread_bps,
        slippage_bps=body.slippage_bps,
        capital_per_trade_pct=body.capital_per_trade_pct,
        max_position_quote=body.max_position_quote,
        max_open_positions=body.max_open_positions,
        take_profit_pct=body.take_profit_pct,
        stop_loss_pct=body.stop_loss_pct,
        max_daily_loss_quote=body.max_daily_loss_quote,
        max_drawdown_pct=body.max_drawdown_pct,
        max_spread_bps=body.max_spread_bps,
        max_slippage_bps=body.max_slippage_bps,
        min_ai_confidence=body.min_ai_confidence,
        use_ai_filter=body.use_ai_filter,
        max_trades_per_day=body.max_trades_per_day,
        loss_streak_cooldown_n=body.loss_streak_cooldown_n,
        cooldown_minutes=body.cooldown_minutes,
        max_hold_minutes=body.max_hold_minutes,
    )
    try:
        run = await enqueue_backtest_run(
            db,
            user_id=user.id,
            cfg=cfg,
            data_start=body.data_start,
            data_end=body.data_end,
            exchange=body.exchange,
            allow_in_sample=body.allow_in_sample,
        )
        trade_rows: list[BacktestTrade] = []
        if wait:
            processed = await process_backtest_run(db, run.id)
            if processed is not None:
                run, trade_rows, _ = processed
    except (KeyError, LookupError) as exc:
        raise ApiError(404, "strategy_not_found", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(422, "invalid_backtest_config", str(exc)) from exc

    record_audit(
        db,
        action="backtest_queued" if not wait else "backtest_executed",
        user_id=user.id,
        entity_type="backtest_run",
        entity_id=run.id,
        ip_address=ctx.ip,
        details={
            "symbol": run.symbol,
            "interval": run.candle_interval,
            "status": run.status.value,
            "hypothetical": True,
        },
    )
    await db.commit()
    return _detail_out(run, trade_rows)


@router.get("", response_model=list[BacktestSummaryOut])
async def list_backtests(
    user: CurrentUser,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[BacktestSummaryOut]:
    rows = list(
        (
            await db.execute(
                select(BacktestRun)
                .where(BacktestRun.user_id == user.id)
                .order_by(BacktestRun.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    return [_summary_out(r) for r in rows]


@router.get("/{run_id}", response_model=BacktestDetailOut)
async def get_backtest(run_id: uuid.UUID, user: CurrentUser, db: DbSession) -> BacktestDetailOut:
    run = (
        await db.execute(
            select(BacktestRun).where(BacktestRun.id == run_id, BacktestRun.user_id == user.id)
        )
    ).scalar_one_or_none()
    if run is None:
        raise ApiError(404, "not_found", "Backtest run not found")
    trade_rows = list(
        (
            await db.execute(
                select(BacktestTrade)
                .where(BacktestTrade.backtest_run_id == run.id)
                .order_by(BacktestTrade.entry_time.asc())
            )
        ).scalars()
    )
    return _detail_out(run, trade_rows)


def _summary_out(r: BacktestRun) -> BacktestSummaryOut:
    return BacktestSummaryOut(
        id=r.id,
        strategy_code=r.strategy_code,
        symbol=r.symbol,
        candle_interval=r.candle_interval,
        data_start=r.data_start,
        data_end=r.data_end,
        status=r.status,
        hypothetical=True,
        disclaimer=HYPOTHETICAL_DISCLAIMER,
        metrics=r.metrics,
        cost_assumptions=r.cost_assumptions,
        error=r.error,
        started_at=r.started_at,
        finished_at=r.finished_at,
        created_at=r.created_at,
    )


def _detail_out(r: BacktestRun, trades: list[BacktestTrade]) -> BacktestDetailOut:
    return BacktestDetailOut(
        id=r.id,
        strategy_code=r.strategy_code,
        symbol=r.symbol,
        candle_interval=r.candle_interval,
        data_start=r.data_start,
        data_end=r.data_end,
        status=r.status,
        hypothetical=True,
        disclaimer=HYPOTHETICAL_DISCLAIMER,
        metrics=r.metrics,
        cost_assumptions=r.cost_assumptions,
        config=r.config,
        equity_curve=r.equity_curve,
        error=r.error,
        started_at=r.started_at,
        finished_at=r.finished_at,
        created_at=r.created_at,
        trades=[
            BacktestTradeOut(
                id=t.id,
                entry_price=t.entry_price,
                exit_price=t.exit_price,
                quantity=t.quantity,
                entry_time=t.entry_time,
                exit_time=t.exit_time,
                fees_quote=t.fees_quote,
                slippage_quote=t.slippage_quote,
                gross_pnl=t.gross_pnl,
                net_pnl=t.net_pnl,
                outcome=t.outcome,
                exit_reason=t.exit_reason,
                ai_probability=t.ai_probability,
            )
            for t in trades
        ],
    )
