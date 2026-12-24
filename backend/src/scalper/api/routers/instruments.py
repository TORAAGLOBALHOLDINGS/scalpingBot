"""Instrument registry & strategy compatibility endpoints: ``/api/instruments``."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from scalper.api.deps import CurrentUser, RedisDep, SettingsDep
from scalper.api.errors import ApiError
from scalper.core.money import plain
from scalper.domain.enums import AssetClass, InstrumentType
from scalper.exchanges.mt5.client import resolve_managed_mt5_credentials
from scalper.instruments.models import Instrument
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata.publisher import product_key
from scalper.strategies.registry import list_strategies

router = APIRouter(prefix="/api/instruments", tags=["instruments"])


class InstrumentOut(BaseModel):
    instrument_id: str
    symbol: str
    exchange_symbol: str
    display_name: str
    asset_class: str
    instrument_type: str
    exchange: str
    base_currency: str
    quote_currency: str
    contract_multiplier: str
    min_order_size: str
    max_order_size: str
    min_notional: str
    max_notional: str
    quantity_precision: int
    price_precision: int
    tick_size: str
    lot_size: str
    tick_value: str
    trading_hours: dict[str, Any]
    margin_requirement: dict[str, str] | None
    supported_order_types: list[str]
    trading_status: str
    live_trading_approved: bool
    rollout_phase: int
    metadata_source: str
    engine_tracked: bool
    compatible_strategies: list[str]
    last_price: str | None = None
    spread_bps: str | None = None


class CompatibleStrategyOut(BaseModel):
    code: str
    version: int
    name: str
    description: str
    supported_asset_classes: list[str]
    supported_instrument_types: list[str]
    default_params_by_symbol: dict[str, dict[str, Any]]
    params_schema: dict[str, Any]


async def _fetch_live_quote(redis: Any, symbol: str) -> tuple[str | None, str | None]:
    pk = product_key(symbol)
    try:
        raw_t, raw_b = await redis.mget(f"md:latest:ticker:{pk}", f"md:latest:book:{pk}")
        ticker = json.loads(raw_t) if raw_t else None
        book = json.loads(raw_b) if raw_b else None
        price = str(ticker["price"]) if isinstance(ticker, dict) and ticker.get("price") else None
        spread = (
            str(book["spread_bps"]) if isinstance(book, dict) and book.get("spread_bps") else None
        )
        return price, spread
    except Exception:
        return None, None


async def _to_instrument_out(
    inst: Instrument, *, md_symbols: list[str], live_approved: set[str], redis: Any
) -> InstrumentOut:
    price, spread = await _fetch_live_quote(redis, inst.symbol)
    compat = [s.code for s in list_strategies() if s.is_compatible(inst)[0]]
    is_live_ok = (
        inst.live_trading_approved
        or inst.symbol.upper() in live_approved
        or inst.instrument_id.upper() in live_approved
    )
    is_mt5_tracked = (
        inst.exchange == "mt5"
        and inst.symbol == "XAU/USD"
        and resolve_managed_mt5_credentials() is not None
    )
    return InstrumentOut(
        instrument_id=inst.instrument_id,
        symbol=inst.symbol,
        exchange_symbol=inst.exchange_symbol,
        display_name=inst.display_name,
        asset_class=inst.asset_class.value,
        instrument_type=inst.instrument_type.value,
        exchange=inst.exchange,
        base_currency=inst.base_currency,
        quote_currency=inst.quote_currency,
        contract_multiplier=plain(inst.contract_multiplier),
        min_order_size=plain(inst.min_order_size),
        max_order_size=plain(inst.max_order_size),
        min_notional=plain(inst.min_notional),
        max_notional=plain(inst.max_notional),
        quantity_precision=inst.quantity_precision,
        price_precision=inst.price_precision,
        tick_size=plain(inst.tick_size),
        lot_size=plain(inst.lot_size),
        tick_value=plain(inst.tick_value),
        trading_hours=inst.trading_hours.to_json(),
        margin_requirement=inst.margin_requirement.to_json() if inst.margin_requirement else None,
        supported_order_types=sorted(o.value for o in inst.supported_order_types),
        trading_status=inst.trading_status.value,
        live_trading_approved=is_live_ok,
        rollout_phase=inst.rollout_phase,
        metadata_source=inst.metadata_source,
        engine_tracked=(inst.symbol in md_symbols) or is_mt5_tracked,
        compatible_strategies=compat,
        last_price=price,
        spread_bps=spread,
    )


@router.get("", response_model=list[InstrumentOut])
async def list_registered_instruments(
    _user: CurrentUser,
    settings: SettingsDep,
    redis: RedisDep,
    asset_class: AssetClass | None = None,
    instrument_type: InstrumentType | None = None,
    exchange: str | None = None,
    live_approved_only: bool = False,
) -> list[InstrumentOut]:
    reg = get_instrument_registry()
    items = reg.list_instruments(
        asset_class=asset_class,
        instrument_type=instrument_type,
        exchange=exchange,
    )
    live_approved = {s.upper().strip() for s in settings.live_approved_symbols}
    out = [
        await _to_instrument_out(
            inst,
            md_symbols=settings.md_symbols,
            live_approved=live_approved,
            redis=redis,
        )
        for inst in items
    ]
    if live_approved_only:
        out = [i for i in out if i.live_trading_approved]
    return out


@router.get("/strategies", response_model=list[CompatibleStrategyOut])
async def list_compatible_strategies(
    _user: CurrentUser,
    symbol: str | None = None,
    exchange: str = "coinbase",
    asset_class: AssetClass | None = None,
    instrument_type: InstrumentType | None = None,
) -> list[CompatibleStrategyOut]:
    reg = get_instrument_registry()
    target_inst = reg.get_by_symbol(symbol, exchange=exchange) if symbol else None
    if symbol and target_inst is None:
        raise ApiError(404, "instrument_not_found", f"Instrument '{symbol}' not registered")

    specs = list_strategies(asset_class=asset_class, instrument_type=instrument_type)
    if target_inst is not None:
        specs = [s for s in specs if s.is_compatible(target_inst)[0]]

    return [
        CompatibleStrategyOut(
            code=s.code,
            version=s.version,
            name=s.name,
            description=s.description,
            supported_asset_classes=sorted(a.value for a in s.supported_asset_classes),
            supported_instrument_types=sorted(t.value for t in s.supported_instrument_types),
            default_params_by_symbol={k: dict(v) for k, v in s.default_params_by_symbol.items()},
            params_schema=s.params_schema(),
        )
        for s in specs
    ]


@router.get("/{symbol:path}", response_model=InstrumentOut)
async def get_instrument_detail(
    symbol: str,
    _user: CurrentUser,
    settings: SettingsDep,
    redis: RedisDep,
    exchange: str = "coinbase",
) -> InstrumentOut:
    reg = get_instrument_registry()
    inst = reg.get(symbol) if ":" in symbol else reg.get_by_symbol(symbol, exchange=exchange)
    if inst is None:
        raise ApiError(404, "instrument_not_found", f"Instrument '{symbol}' not registered")
    live_approved = {s.upper().strip() for s in settings.live_approved_symbols}
    return await _to_instrument_out(
        inst,
        md_symbols=settings.md_symbols,
        live_approved=live_approved,
        redis=redis,
    )
