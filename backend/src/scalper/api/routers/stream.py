"""Real-time dashboard endpoints: ``GET /api/signals`` and ``GET /api/stream`` (SSE).

``GET /api/stream`` fans out cookie-authenticated Server-Sent Events containing:
* latest market health, ticker, order-book top, and latest 1m candle (from Redis when the
  engine is streaming, falling back gracefully to PostgreSQL when Redis is offline)
* user's bots, active kill-switch state, open positions, open orders, and latest strategy
  signal + AI probability score.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select

from scalper.api.deps import CurrentUser, DbSession, SettingsDep
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.core.config import Settings
from scalper.core.db import get_sessionmaker
from scalper.core.money import plain
from scalper.core.redis import get_redis
from scalper.db.models import (
    AIPrediction,
    Bot,
    Order,
    OrderbookSnapshot,
    Position,
    StrategySignal,
)
from scalper.domain.enums import (
    KillSwitchScope,
    PositionStatus,
    Side,
    SignalOutcome,
    SignalType,
    TradingMode,
)
from scalper.execution.state_machine import OPEN_STATES
from scalper.marketdata import store
from scalper.marketdata.publisher import product_key
from scalper.risk import kill_switch as ks

router = APIRouter(prefix="/api", tags=["stream"])
RedisDep = Annotated[Redis, Depends(get_redis)]


class SignalOut(BaseModel):
    id: uuid.UUID
    bot_id: uuid.UUID
    mode: TradingMode
    hypothetical: bool
    ts: datetime
    symbol: str
    signal_type: SignalType
    side: Side | None
    reason_codes: list[str]
    price_ref: DecimalStr | None
    outcome: SignalOutcome
    ai_probability: DecimalStr | None
    ai_passed: bool | None


@router.get("/signals", response_model=list[SignalOut])
async def list_signals(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    signal_type: SignalType | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[SignalOut]:
    if bot_id is not None:
        owned = (
            await db.execute(select(Bot.id).where(Bot.id == bot_id, Bot.user_id == user.id))
        ).first()
        if owned is None:
            raise ApiError(404, "not_found", "Bot not found")

    stmt = (
        select(StrategySignal, AIPrediction)
        .join(Bot, Bot.id == StrategySignal.bot_id)
        .outerjoin(AIPrediction, AIPrediction.signal_id == StrategySignal.id)
        .where(Bot.user_id == user.id)
        .order_by(StrategySignal.ts.desc())
        .limit(limit)
    )
    if bot_id is not None:
        stmt = stmt.where(StrategySignal.bot_id == bot_id)
    if signal_type is not None:
        stmt = stmt.where(StrategySignal.signal_type == signal_type)

    rows = (await db.execute(stmt)).all()
    return [
        SignalOut(
            id=sig.id,
            bot_id=sig.bot_id,
            mode=sig.mode,
            hypothetical=sig.mode is not TradingMode.LIVE,
            ts=sig.ts,
            symbol=sig.symbol,
            signal_type=sig.signal_type,
            side=sig.side,
            reason_codes=list(sig.reason_codes or []),
            price_ref=sig.price_ref,
            outcome=sig.outcome,
            ai_probability=pred.probability if pred is not None else None,
            ai_passed=pred.passed if pred is not None else None,
        )
        for sig, pred in rows
    ]


@router.get("/stream")
async def live_stream(
    request: Request,
    user: CurrentUser,
    settings: SettingsDep,
    redis: RedisDep,
    symbol: str | None = None,
    bot_id: uuid.UUID | None = None,
    interval_ms: Annotated[int, Query(ge=250, le=10000)] = 1000,
    max_events: Annotated[int | None, Query(ge=1, le=1000)] = None,
) -> StreamingResponse:
    sym = symbol or settings.md_symbols[0]
    if sym not in settings.md_symbols:
        raise ApiError(404, "unknown_symbol", "Symbol is not tracked by the market-data engine")

    user_id = user.id

    async def event_generator() -> AsyncIterator[str]:
        sent = 0
        while True:
            if await request.is_disconnected():
                break
            payload = await build_live_snapshot(
                user_id=user_id,
                symbol=sym,
                bot_id=bot_id,
                settings=settings,
                redis=redis,
            )
            data = json.dumps(payload, separators=(",", ":"))
            yield f"event: snapshot\ndata: {data}\n\n"
            sent += 1
            if max_events is not None and sent >= max_events:
                break
            await asyncio.sleep(interval_ms / 1000.0)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def build_live_snapshot(
    *,
    user_id: uuid.UUID,
    symbol: str,
    bot_id: uuid.UUID | None,
    settings: Settings,
    redis: Redis,
) -> dict[str, Any]:
    pk = product_key(symbol)
    health_data: dict[str, Any] | None = None
    ticker_data: dict[str, Any] | None = None
    book_data: dict[str, Any] | None = None
    candle_data: dict[str, Any] | None = None

    try:
        raw_h, raw_t, raw_b, raw_c = await redis.mget(
            f"md:health:{pk}",
            f"md:latest:ticker:{pk}",
            f"md:latest:book:{pk}",
            f"md:latest:candle.1m:{pk}",
        )
        health_data = json.loads(raw_h) if raw_h else None
        ticker_data = json.loads(raw_t) if raw_t else None
        book_data = json.loads(raw_b) if raw_b else None
        candle_data = json.loads(raw_c) if raw_c else None
    except (RedisError, OSError, ValueError):
        pass

    sessions = get_sessionmaker()
    async with sessions() as db:
        # Fallback to latest persisted candle / book snapshot when Redis is offline.
        if candle_data is None:
            latest_c = await store.latest_candles(db, settings.md_exchange, symbol, "1m", 1)
            if latest_c:
                c = latest_c[-1]
                candle_data = {
                    "open_time": c.open_time.isoformat(),
                    "open": plain(c.open),
                    "high": plain(c.high),
                    "low": plain(c.low),
                    "close": plain(c.close),
                    "volume": plain(c.volume),
                    "source": c.source.value,
                    "complete": c.complete,
                }
                if ticker_data is None:
                    ticker_data = {
                        "price": plain(c.close),
                        "volume_24h": None,
                        "ts": c.close_time.isoformat(),
                    }

        if book_data is None:
            snap = (
                await db.execute(
                    select(OrderbookSnapshot)
                    .where(
                        OrderbookSnapshot.exchange == settings.md_exchange,
                        OrderbookSnapshot.symbol == symbol,
                    )
                    .order_by(OrderbookSnapshot.ts.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if snap is not None:
                book_data = {
                    "best_bid": plain(snap.best_bid),
                    "best_ask": plain(snap.best_ask),
                    "spread_bps": plain(snap.spread_bps),
                    "imbalance": plain(snap.imbalance),
                    "ts": snap.ts.isoformat(),
                }

        bots_stmt = select(Bot).where(Bot.user_id == user_id)
        if bot_id is not None:
            bots_stmt = bots_stmt.where(Bot.id == bot_id)
        bots = list((await db.execute(bots_stmt.order_by(Bot.created_at.desc()))).scalars())
        bot_ids = [b.id for b in bots]

        switches = await ks.active_switches(db, user_id=user_id)
        trading_blocked = any(
            s.scope in (KillSwitchScope.GLOBAL, KillSwitchScope.USER) for s in switches
        )

        positions: list[dict[str, Any]] = []
        open_orders: list[dict[str, Any]] = []
        latest_signal: dict[str, Any] | None = None

        if bot_ids:
            pos_rows = list(
                (
                    await db.execute(
                        select(Position).where(
                            Position.bot_id.in_(bot_ids),
                            Position.status != PositionStatus.CLOSED,
                        )
                    )
                ).scalars()
            )
            positions = [
                {
                    "id": str(p.id),
                    "bot_id": str(p.bot_id),
                    "mode": p.mode.value,
                    "hypothetical": p.mode is not TradingMode.LIVE,
                    "symbol": p.symbol,
                    "status": p.status.value,
                    "quantity": plain(p.quantity),
                    "avg_entry_price": plain(p.avg_entry_price) if p.avg_entry_price else None,
                    "stop_price": plain(p.stop_price) if p.stop_price else None,
                    "take_profit_price": (
                        plain(p.take_profit_price) if p.take_profit_price else None
                    ),
                    "opened_at": p.opened_at.isoformat(),
                }
                for p in pos_rows
            ]

            ord_rows = list(
                (
                    await db.execute(
                        select(Order)
                        .where(
                            Order.bot_id.in_(bot_ids),
                            Order.state.in_(list(OPEN_STATES)),
                        )
                        .order_by(Order.created_at.desc())
                        .limit(20)
                    )
                ).scalars()
            )
            open_orders = [
                {
                    "id": str(o.id),
                    "bot_id": str(o.bot_id),
                    "client_order_id": o.client_order_id,
                    "mode": o.mode.value,
                    "hypothetical": o.mode is not TradingMode.LIVE,
                    "symbol": o.symbol,
                    "side": o.side.value,
                    "type": o.type.value,
                    "purpose": o.purpose,
                    "price": plain(o.price) if o.price else None,
                    "quantity": plain(o.quantity),
                    "filled_qty": plain(o.filled_qty),
                    "state": o.state.value,
                    "created_at": o.created_at.isoformat(),
                }
                for o in ord_rows
            ]

            sig_row = (
                await db.execute(
                    select(StrategySignal, AIPrediction)
                    .outerjoin(AIPrediction, AIPrediction.signal_id == StrategySignal.id)
                    .where(StrategySignal.bot_id.in_(bot_ids))
                    .order_by(StrategySignal.ts.desc())
                    .limit(1)
                )
            ).one_or_none()
            if sig_row is not None:
                sig, pred = sig_row
                latest_signal = {
                    "id": str(sig.id),
                    "bot_id": str(sig.bot_id),
                    "mode": sig.mode.value,
                    "hypothetical": sig.mode is not TradingMode.LIVE,
                    "ts": sig.ts.isoformat(),
                    "symbol": sig.symbol,
                    "signal_type": sig.signal_type.value,
                    "side": sig.side.value if sig.side else None,
                    "reason_codes": list(sig.reason_codes or []),
                    "price_ref": plain(sig.price_ref) if sig.price_ref else None,
                    "outcome": sig.outcome.value,
                    "ai_probability": plain(pred.probability) if pred is not None else None,
                    "ai_passed": pred.passed if pred is not None else None,
                }

    return {
        "symbol": symbol,
        "ts": datetime.now(UTC).isoformat(),
        "engine_running": health_data is not None,
        "health": health_data,
        "ticker": ticker_data,
        "book": book_data,
        "latest_candle": candle_data,
        "trading_blocked": trading_blocked,
        "bots": [
            {
                "id": str(b.id),
                "name": b.name,
                "mode": b.mode.value,
                "status": b.status.value,
                "status_reason": b.status_reason,
                "hypothetical": b.mode is not TradingMode.LIVE,
            }
            for b in bots
        ],
        "positions": positions,
        "open_orders": open_orders,
        "latest_signal": latest_signal,
    }
