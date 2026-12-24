"""Centralized ``InstrumentRegistry`` with exchange metadata hydration and config extensibility.

Design principles:
* Exchange / broker catalog rules override static fallback precision/sizing whenever reachable.
* Strategy and risk engines query ``Instrument`` metadata rather than hardcoding exchange rules.
* Adding new instruments requires only configuration (``SCALPER_EXTRA_INSTRUMENTS``) or adapter
  registration—no core trading engine changes.
* Live trading for any instrument requires explicit independent validation approval
  (``live_trading_approved=True`` or inclusion in ``Settings.live_approved_symbols``).
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from scalper.core.logging import get_logger
from scalper.domain.enums import (
    AssetClass,
    InstrumentTradingStatus,
    InstrumentType,
    OrderType,
)
from scalper.exchanges.base import ProductCatalog, ProductRules
from scalper.instruments.models import (
    Instrument,
    MarginSpec,
    TradingHoursSpec,
    precision_from_step,
)

log = get_logger("instruments.registry")

SPOT_ORDER_TYPES = frozenset({OrderType.MARKET, OrderType.LIMIT})


def make_instrument_id(exchange: str, symbol: str) -> str:
    return f"{exchange.lower()}:{symbol.upper()}"


def _builtin_phase1_instruments() -> tuple[Instrument, ...]:
    """Initial MVP + Phase 1 crypto spot instruments on Coinbase Advanced Trade.

    Note: Only ``BTC/USD`` ships ``live_trading_approved=True`` by default (still triple-gated by
    ``SCALPER_LIVE_TRADING_ENABLED``, 8-check preflight, and explicit user confirmation).
    ``BTC/USDT``, ``ETH/USD``, and ``SOL/USD`` are enabled for Paper trading, Backtesting, and
    Sandbox Order-Preview out of the box, and unlock Live mode only once validated and added to
    ``SCALPER_LIVE_APPROVED_SYMBOLS``.
    """
    return (
        Instrument(
            instrument_id="coinbase:BTC/USD",
            symbol="BTC/USD",
            exchange_symbol="BTC-USD",
            display_name="Bitcoin / US Dollar",
            asset_class=AssetClass.CRYPTO,
            instrument_type=InstrumentType.CRYPTO_SPOT,
            exchange="coinbase",
            base_currency="BTC",
            quote_currency="USD",
            contract_multiplier=Decimal("1"),
            min_order_size=Decimal("0.00000001"),
            max_order_size=Decimal("3400"),
            min_notional=Decimal("1"),
            max_notional=Decimal("150000000"),
            quantity_precision=8,
            price_precision=2,
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.00000001"),
            trading_hours=TradingHoursSpec.crypto_24_7(),
            supported_order_types=SPOT_ORDER_TYPES,
            trading_status=InstrumentTradingStatus.ONLINE,
            live_trading_approved=True,
            rollout_phase=1,
        ),
        Instrument(
            instrument_id="coinbase:BTC/USDT",
            symbol="BTC/USDT",
            exchange_symbol="BTC-USDT",
            display_name="Bitcoin / Tether USD",
            asset_class=AssetClass.CRYPTO,
            instrument_type=InstrumentType.CRYPTO_SPOT,
            exchange="coinbase",
            base_currency="BTC",
            quote_currency="USDT",
            contract_multiplier=Decimal("1"),
            min_order_size=Decimal("0.00000001"),
            max_order_size=Decimal("3400"),
            min_notional=Decimal("1"),
            max_notional=Decimal("50000000"),
            quantity_precision=8,
            price_precision=2,
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.00000001"),
            trading_hours=TradingHoursSpec.crypto_24_7(),
            supported_order_types=SPOT_ORDER_TYPES,
            trading_status=InstrumentTradingStatus.ONLINE,
            live_trading_approved=False,
            rollout_phase=1,
        ),
        Instrument(
            instrument_id="coinbase:ETH/USD",
            symbol="ETH/USD",
            exchange_symbol="ETH-USD",
            display_name="Ethereum / US Dollar",
            asset_class=AssetClass.CRYPTO,
            instrument_type=InstrumentType.CRYPTO_SPOT,
            exchange="coinbase",
            base_currency="ETH",
            quote_currency="USD",
            contract_multiplier=Decimal("1"),
            min_order_size=Decimal("0.00000001"),
            max_order_size=Decimal("42000"),
            min_notional=Decimal("1"),
            max_notional=Decimal("150000000"),
            quantity_precision=8,
            price_precision=2,
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.00000001"),
            trading_hours=TradingHoursSpec.crypto_24_7(),
            supported_order_types=SPOT_ORDER_TYPES,
            trading_status=InstrumentTradingStatus.ONLINE,
            live_trading_approved=False,
            rollout_phase=1,
        ),
        Instrument(
            instrument_id="coinbase:SOL/USD",
            symbol="SOL/USD",
            exchange_symbol="SOL-USD",
            display_name="Solana / US Dollar",
            asset_class=AssetClass.CRYPTO,
            instrument_type=InstrumentType.CRYPTO_SPOT,
            exchange="coinbase",
            base_currency="SOL",
            quote_currency="USD",
            contract_multiplier=Decimal("1"),
            min_order_size=Decimal("0.001"),
            max_order_size=Decimal("500000"),
            min_notional=Decimal("1"),
            max_notional=Decimal("50000000"),
            quantity_precision=3,
            price_precision=2,
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.001"),
            trading_hours=TradingHoursSpec.crypto_24_7(),
            supported_order_types=SPOT_ORDER_TYPES,
            trading_status=InstrumentTradingStatus.ONLINE,
            live_trading_approved=False,
            rollout_phase=1,
        ),
    )


def _builtin_phase2_equity_instruments() -> tuple[Instrument, ...]:
    """Phase 2 U.S. Equities on Alpaca Markets (Paper/Sandbox & Backtesting enabled;
    Live trading gated behind ``live_trading_approved=False`` until explicitly approved).
    """
    us_regular = TradingHoursSpec.us_equities_regular(open_buffer_minutes=5, close_buffer_minutes=5)
    cash_equity_margin = MarginSpec(
        initial_margin_rate=Decimal("1.0"),
        maintenance_margin_rate=Decimal("0.25"),
        max_leverage=Decimal("1.0"),
    )
    specs = (
        ("SPY", "SPDR S&P 500 ETF Trust"),
        ("QQQ", "Invesco QQQ Trust (Nasdaq-100 ETF)"),
        ("NVDA", "NVIDIA Corporation Common Stock"),
        ("AAPL", "Apple Inc. Common Stock"),
    )
    return tuple(
        Instrument(
            instrument_id=f"alpaca:{ticker}/USD",
            symbol=f"{ticker}/USD",
            exchange_symbol=ticker,
            display_name=display_name,
            asset_class=AssetClass.EQUITY,
            instrument_type=InstrumentType.EQUITY_SPOT,
            exchange="alpaca",
            base_currency=ticker,
            quote_currency="USD",
            contract_multiplier=Decimal("1"),
            min_order_size=Decimal("0.01"),
            max_order_size=Decimal("100000"),
            min_notional=Decimal("1"),
            max_notional=Decimal("25000000"),
            quantity_precision=2,
            price_precision=2,
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.01"),
            trading_hours=us_regular,
            supported_order_types=SPOT_ORDER_TYPES,
            trading_status=InstrumentTradingStatus.ONLINE,
            margin_requirement=cash_equity_margin,
            allow_overnight_exposure=False,
            live_trading_approved=False,
            rollout_phase=2,
        )
        for ticker, display_name in specs
    )


def _builtin_phase3_gold_instruments() -> tuple[Instrument, ...]:
    """Phase 3 Spot Gold (``XAU/USD``) on MT5 Bridge (24/5 FX/metals schedule)."""
    gold_margin = MarginSpec(
        initial_margin_rate=Decimal("0.05"),
        maintenance_margin_rate=Decimal("0.025"),
        max_leverage=Decimal("20.0"),
    )
    return (
        Instrument(
            instrument_id="mt5:XAU/USD",
            symbol="XAU/USD",
            exchange_symbol="XAUUSD",
            display_name="Spot Gold / US Dollar (Troy Ounce)",
            asset_class=AssetClass.COMMODITY,
            instrument_type=InstrumentType.COMMODITY_SPOT,
            exchange="mt5",
            base_currency="XAU",
            quote_currency="USD",
            contract_multiplier=Decimal("100"),
            min_order_size=Decimal("0.01"),
            max_order_size=Decimal("1000"),
            min_notional=Decimal("10"),
            max_notional=Decimal("50000000"),
            quantity_precision=2,
            price_precision=3,
            tick_size=Decimal("0.001"),
            lot_size=Decimal("0.01"),
            trading_hours=TradingHoursSpec.forex_24_5(),
            supported_order_types=SPOT_ORDER_TYPES,
            trading_status=InstrumentTradingStatus.ONLINE,
            margin_requirement=gold_margin,
            allow_overnight_exposure=False,
            live_trading_approved=False,
            rollout_phase=3,
        ),
    )


class InstrumentRegistry:
    """Centralized registry of tradable instruments across exchanges and brokers."""

    def __init__(self, initial: Iterable[Instrument] = ()) -> None:
        self._lock = threading.RLock()
        self._by_id: dict[str, Instrument] = {}
        for inst in initial:
            self.register(inst)

    def register(self, instrument: Instrument) -> Instrument:
        canonical_id = make_instrument_id(instrument.exchange, instrument.symbol)
        if instrument.instrument_id != canonical_id:
            instrument = replace(instrument, instrument_id=canonical_id)
        with self._lock:
            self._by_id[canonical_id] = instrument
        return instrument

    def register_from_dict(self, raw: Mapping[str, Any]) -> Instrument:
        """Register an instrument from declarative configuration (e.g. Phase 2+ expansion)."""
        exchange = str(raw["exchange"]).lower().strip()
        symbol = str(raw["symbol"]).upper().strip()
        base_default, quote_default = symbol.split("/", 1) if "/" in symbol else (symbol, "USD")
        base_ccy = str(raw.get("base_currency", base_default)).upper()
        quote_ccy = str(raw.get("quote_currency", quote_default)).upper()
        asset_class = AssetClass(str(raw.get("asset_class", AssetClass.CRYPTO.value)))
        inst_type = InstrumentType(
            str(raw.get("instrument_type", InstrumentType.CRYPTO_SPOT.value))
        )
        tick_size = Decimal(str(raw.get("tick_size", "0.01")))
        lot_size = Decimal(str(raw.get("lot_size", "0.00000001")))

        schedule_kind = str(raw.get("schedule", "24_7"))
        if schedule_kind == "us_equities":
            hours = TradingHoursSpec.us_equities_regular()
        elif schedule_kind == "forex_24_5":
            hours = TradingHoursSpec.forex_24_5()
        else:
            hours = TradingHoursSpec.crypto_24_7()

        margin_raw = raw.get("margin_requirement")
        margin = (
            MarginSpec(
                initial_margin_rate=Decimal(str(margin_raw["initial_margin_rate"])),
                maintenance_margin_rate=Decimal(str(margin_raw["maintenance_margin_rate"])),
                max_leverage=Decimal(str(margin_raw["max_leverage"])),
            )
            if isinstance(margin_raw, Mapping)
            else None
        )
        order_types_raw = raw.get("supported_order_types", ["market", "limit"])
        supported_orders = frozenset(OrderType(str(ot).lower()) for ot in order_types_raw)

        inst = Instrument(
            instrument_id=make_instrument_id(exchange, symbol),
            symbol=symbol,
            exchange_symbol=str(raw.get("exchange_symbol", symbol.replace("/", "-"))),
            display_name=str(raw.get("display_name", f"{base_ccy} / {quote_ccy}")),
            asset_class=asset_class,
            instrument_type=inst_type,
            exchange=exchange,
            base_currency=base_ccy,
            quote_currency=quote_ccy,
            contract_multiplier=Decimal(str(raw.get("contract_multiplier", "1"))),
            min_order_size=Decimal(str(raw.get("min_order_size", str(lot_size)))),
            max_order_size=Decimal(str(raw.get("max_order_size", "1000000"))),
            min_notional=Decimal(str(raw.get("min_notional", "1"))),
            max_notional=Decimal(str(raw.get("max_notional", "50000000"))),
            quantity_precision=int(raw.get("quantity_precision", precision_from_step(lot_size))),
            price_precision=int(raw.get("price_precision", precision_from_step(tick_size))),
            tick_size=tick_size,
            lot_size=lot_size,
            trading_hours=hours,
            supported_order_types=supported_orders,
            trading_status=InstrumentTradingStatus(
                str(raw.get("trading_status", InstrumentTradingStatus.ONLINE.value))
            ),
            margin_requirement=margin,
            live_trading_approved=bool(raw.get("live_trading_approved", False)),
            rollout_phase=int(raw.get("rollout_phase", 2)),
            metadata_source="config",
        )
        return self.register(inst)

    def apply_live_approval_list(self, approved_symbols: Iterable[str]) -> None:
        approved = {s.upper().strip() for s in approved_symbols}
        with self._lock:
            for inst_id, inst in list(self._by_id.items()):
                is_ok = inst.symbol in approved or inst.instrument_id.upper() in approved
                if inst.live_trading_approved != is_ok:
                    self._by_id[inst_id] = replace(inst, live_trading_approved=is_ok)

    def get(self, instrument_id: str) -> Instrument | None:
        parts = instrument_id.split(":", 1)
        key = make_instrument_id(parts[0], parts[1]) if len(parts) == 2 else instrument_id
        with self._lock:
            return self._by_id.get(key)

    def get_by_symbol(self, symbol: str, *, exchange: str = "coinbase") -> Instrument | None:
        sym = symbol.upper().strip()
        ex_norm = exchange.lower().strip()
        with self._lock:
            direct = self._by_id.get(make_instrument_id(ex_norm, sym))
            if direct is not None:
                return direct
            for inst in self._by_id.values():
                if inst.exchange == ex_norm and (
                    inst.symbol == sym or inst.exchange_symbol.upper() == sym
                ):
                    return inst
            for inst in self._by_id.values():
                if inst.symbol == sym or inst.exchange_symbol.upper() == sym:
                    return inst
        return None

    def require(self, symbol: str, *, exchange: str = "coinbase") -> Instrument:
        inst = self.get_by_symbol(symbol, exchange=exchange)
        if inst is None:
            raise LookupError(f"Unsupported instrument {symbol!r} on {exchange!r}")
        return inst

    def list_instruments(
        self,
        *,
        asset_class: AssetClass | None = None,
        instrument_type: InstrumentType | None = None,
        exchange: str | None = None,
    ) -> list[Instrument]:
        ex_norm = exchange.lower().strip() if exchange else None
        with self._lock:
            items = list(self._by_id.values())
        out = [
            i
            for i in items
            if (asset_class is None or i.asset_class is asset_class)
            and (instrument_type is None or i.instrument_type is instrument_type)
            and (ex_norm is None or i.exchange == ex_norm)
        ]
        out.sort(key=lambda i: (i.rollout_phase, i.asset_class.value, i.symbol))
        return out

    def update_from_product_rules(self, exchange: str, rules: ProductRules) -> Instrument:
        ex_norm = exchange.lower().strip()
        inst = self.get_by_symbol(rules.symbol, exchange=ex_norm)
        if inst is None:
            is_equity = ex_norm == "alpaca"
            inst = Instrument(
                instrument_id=make_instrument_id(ex_norm, rules.symbol),
                symbol=rules.symbol.upper(),
                exchange_symbol=rules.exchange_symbol,
                display_name=f"{rules.base_asset} / {rules.quote_asset}",
                asset_class=AssetClass.EQUITY if is_equity else AssetClass.CRYPTO,
                instrument_type=(
                    InstrumentType.EQUITY_SPOT if is_equity else InstrumentType.CRYPTO_SPOT
                ),
                exchange=ex_norm,
                base_currency=rules.base_asset,
                quote_currency=rules.quote_asset,
                contract_multiplier=Decimal("1"),
                min_order_size=rules.base_min_size,
                max_order_size=rules.base_max_size,
                min_notional=rules.quote_min_size,
                max_notional=rules.quote_max_size,
                quantity_precision=precision_from_step(rules.base_increment),
                price_precision=precision_from_step(rules.price_increment),
                tick_size=rules.price_increment,
                lot_size=rules.base_increment,
                trading_hours=(
                    TradingHoursSpec.us_equities_regular()
                    if is_equity
                    else TradingHoursSpec.crypto_24_7()
                ),
                supported_order_types=SPOT_ORDER_TYPES,
                allow_overnight_exposure=not is_equity,
                live_trading_approved=False,
                rollout_phase=2,
            )
        updated = inst.with_exchange_rules(rules)
        return self.register(updated)

    async def hydrate_from_catalog(
        self,
        exchange: str,
        catalog: ProductCatalog,
        *,
        symbols: Sequence[str] | None = None,
    ) -> list[Instrument]:
        targets = (
            list(symbols)
            if symbols is not None
            else [i.symbol for i in self.list_instruments(exchange=exchange)]
        )
        hydrated: list[Instrument] = []
        for sym in targets:
            try:
                rules = await catalog.fetch_product_rules(sym)
                hydrated.append(self.update_from_product_rules(exchange, rules))
            except Exception as exc:
                log.warning(
                    "instrument_catalog_hydrate_failed",
                    exchange=exchange,
                    symbol=sym,
                    error=repr(exc),
                )
        return hydrated


_DEFAULT_REGISTRY: InstrumentRegistry | None = None
_REG_INIT_LOCK = threading.Lock()


def get_instrument_registry() -> InstrumentRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        with _REG_INIT_LOCK:
            if _DEFAULT_REGISTRY is None:
                reg = InstrumentRegistry(
                    (
                        *_builtin_phase1_instruments(),
                        *_builtin_phase2_equity_instruments(),
                        *_builtin_phase3_gold_instruments(),
                    )
                )
                from scalper.core.config import get_settings

                s = get_settings()
                for extra in s.extra_instruments:
                    reg.register_from_dict(extra)
                reg.apply_live_approval_list(s.live_approved_symbols)
                _DEFAULT_REGISTRY = reg
    return _DEFAULT_REGISTRY


def reset_instrument_registry() -> InstrumentRegistry:
    global _DEFAULT_REGISTRY
    with _REG_INIT_LOCK:
        _DEFAULT_REGISTRY = None
    return get_instrument_registry()
