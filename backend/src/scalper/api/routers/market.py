"""Market data read API (dashboard). Data comes from the engine via Redis / PostgreSQL."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from scalper.api.deps import CurrentUser, DbSession, SettingsDep
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.core.redis import get_redis
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata import store
from scalper.marketdata.models import INTERVALS
from scalper.marketdata.publisher import product_key

router = APIRouter(prefix="/api/market", tags=["market"])

RedisDep = Annotated[Redis, Depends(get_redis)]


class MarketStatus(BaseModel):
    symbol: str
    engine_running: bool
    health: dict[str, Any] | None
    ticker: dict[str, Any] | None
    book: dict[str, Any] | None


class CandleOut(BaseModel):
    open_time: datetime
    open: DecimalStr
    high: DecimalStr
    low: DecimalStr
    close: DecimalStr
    volume: DecimalStr
    trade_count: int | None
    source: str
    complete: bool


def _symbol(settings: SettingsDep, symbol: str | None) -> str:
    sym = (symbol or settings.md_symbols[0]).upper().strip()
    reg = get_instrument_registry()
    known_inst = reg.get_by_symbol(sym, exchange=settings.md_exchange)
    if sym not in settings.md_symbols and known_inst is None:
        raise ApiError(404, "unknown_symbol", "Symbol is not registered or tracked by the engine")
    return sym


@router.get("/status", response_model=MarketStatus)
async def status(
    _user: CurrentUser, settings: SettingsDep, redis: RedisDep, symbol: str | None = None
) -> MarketStatus:
    sym = _symbol(settings, symbol)
    pk = product_key(sym)
    try:
        health, ticker, book = await redis.mget(
            f"md:health:{pk}", f"md:latest:ticker:{pk}", f"md:latest:book:{pk}"
        )
    except (RedisError, OSError):
        raise ApiError(503, "market_data_unavailable", "Market data cache unavailable") from None

    def load(raw: Any) -> dict[str, Any] | None:
        return json.loads(raw) if raw else None

    return MarketStatus(
        symbol=sym,
        engine_running=health is not None,
        health=load(health),
        ticker=load(ticker),
        book=load(book),
    )


@router.get("/candles", response_model=list[CandleOut])
async def candles(
    _user: CurrentUser,
    settings: SettingsDep,
    db: DbSession,
    symbol: str | None = None,
    interval: Annotated[str, Query(pattern="^(1m|3m|5m|15m|30m|1h|4h|1d)$")] = "1m",
    limit: Annotated[int, Query(ge=1, le=1500)] = 300,
    before: datetime | None = None,
) -> list[CandleOut]:
    sym = _symbol(settings, symbol)
    assert interval in INTERVALS
    rows = await store.latest_candles(db, settings.md_exchange, sym, interval, limit, before)
    return [
        CandleOut(
            open_time=c.open_time,
            open=c.open,
            high=c.high,
            low=c.low,
            close=c.close,
            volume=c.volume,
            trade_count=c.trade_count,
            source=c.source.value,
            complete=c.complete,
        )
        for c in rows
    ]
