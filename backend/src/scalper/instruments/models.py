"""Domain models for multi-asset instruments, trading schedules, margin, and contract specs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from scalper.domain.enums import (
    AssetClass,
    InstrumentTradingStatus,
    InstrumentType,
    OrderType,
)
from scalper.exchanges.base import ProductRules


def precision_from_step(step: Decimal) -> int:
    """Derive decimal places from a positive increment like ``Decimal('0.0001')`` -> ``4``."""
    norm = step.normalize()
    exp = norm.as_tuple().exponent
    return max(0, -int(exp))


def _hhmm_to_minutes(hhmm: str) -> int:
    h_str, m_str = hhmm.split(":", 1)
    return int(h_str) * 60 + int(m_str)


@dataclass(frozen=True, slots=True)
class SessionWindow:
    """Intraday session window in the instrument's local ``TradingHoursSpec.timezone``.

    ``days_of_week`` uses ISO/Python weekday numbering: ``0 = Monday ... 6 = Sunday``.
    If ``close_hhmm <= open_hhmm``, the window wraps across midnight into the next day.
    """

    days_of_week: tuple[int, ...]
    open_hhmm: str
    close_hhmm: str


@dataclass(frozen=True, slots=True)
class TradingHoursSpec:
    """Trading schedule for an instrument (24/7 crypto, regular equity hours, 24/5 FX, etc.)."""

    is_24_7: bool = True
    timezone: str = "UTC"
    sessions: tuple[SessionWindow, ...] = ()
    open_buffer_minutes: int = 0
    close_buffer_minutes: int = 0

    @classmethod
    def crypto_24_7(cls) -> TradingHoursSpec:
        return cls(is_24_7=True, timezone="UTC")

    @classmethod
    def us_equities_regular(
        cls, *, open_buffer_minutes: int = 5, close_buffer_minutes: int = 5
    ) -> TradingHoursSpec:
        return cls(
            is_24_7=False,
            timezone="America/New_York",
            sessions=(SessionWindow((0, 1, 2, 3, 4), "09:30", "16:00"),),
            open_buffer_minutes=open_buffer_minutes,
            close_buffer_minutes=close_buffer_minutes,
        )

    @classmethod
    def forex_24_5(cls) -> TradingHoursSpec:
        # Sunday 17:00 NY through Friday 17:00 NY represented as daily sessions + Sunday evening
        return cls(
            is_24_7=False,
            timezone="America/New_York",
            sessions=(
                SessionWindow((6,), "17:00", "24:00"),
                SessionWindow((0, 1, 2, 3), "00:00", "24:00"),
                SessionWindow((4,), "00:00", "17:00"),
            ),
        )

    def is_open(self, ts: datetime, *, apply_buffers: bool = False) -> bool:
        if self.is_24_7:
            return True
        if not self.sessions:
            return False
        tz = ZoneInfo(self.timezone)
        local_dt = ts.astimezone(tz)
        minute_of_day = local_dt.hour * 60 + local_dt.minute
        weekday = local_dt.weekday()
        open_buf = self.open_buffer_minutes if apply_buffers else 0
        close_buf = self.close_buffer_minutes if apply_buffers else 0

        for win in self.sessions:
            start_m = _hhmm_to_minutes(win.open_hhmm) + open_buf
            raw_end = 24 * 60 if win.close_hhmm == "24:00" else _hhmm_to_minutes(win.close_hhmm)
            end_m = raw_end - close_buf
            if end_m > start_m:
                if weekday in win.days_of_week and start_m <= minute_of_day < end_m:
                    return True
            elif raw_end <= _hhmm_to_minutes(win.open_hhmm):
                # Wraps past midnight
                prev_day = (local_dt - timedelta(days=1)).weekday()
                if weekday in win.days_of_week and minute_of_day >= start_m:
                    return True
                if prev_day in win.days_of_week and minute_of_day < max(0, end_m):
                    return True
        return False

    def is_in_open_or_close_buffer(self, ts: datetime) -> bool:
        """True when the market is open, but inside the opening/closing volatility buffer."""
        if self.is_24_7:
            return False
        return self.is_open(ts, apply_buffers=False) and not self.is_open(ts, apply_buffers=True)

    def summary(self) -> str:
        if self.is_24_7:
            return "24/7 Continuous (UTC)"
        parts = [f"{w.open_hhmm}-{w.close_hhmm}" for w in self.sessions]
        return f"{', '.join(parts)} ({self.timezone})"

    def to_json(self) -> dict[str, Any]:
        return {
            "is_24_7": self.is_24_7,
            "timezone": self.timezone,
            "summary": self.summary(),
            "open_buffer_minutes": self.open_buffer_minutes,
            "close_buffer_minutes": self.close_buffer_minutes,
            "sessions": [
                {
                    "days_of_week": list(w.days_of_week),
                    "open_hhmm": w.open_hhmm,
                    "close_hhmm": w.close_hhmm,
                }
                for w in self.sessions
            ],
        }


@dataclass(frozen=True, slots=True)
class MarginSpec:
    """Margin & leverage parameters for leveraged FX, futures, and margin-enabled contracts."""

    initial_margin_rate: Decimal  # e.g. 0.10 = 10% initial margin
    maintenance_margin_rate: Decimal  # e.g. 0.05 = 5% maintenance margin
    max_leverage: Decimal  # e.g. 10 = 10x

    def to_json(self) -> dict[str, str]:
        return {
            "initial_margin_rate": str(self.initial_margin_rate),
            "maintenance_margin_rate": str(self.maintenance_margin_rate),
            "max_leverage": str(self.max_leverage),
        }


@dataclass(frozen=True, slots=True)
class OptionSpec:
    """Contract terms for exchange-traded equity/crypto options (Phase 5)."""

    underlying_symbol: str
    option_right: Literal["call", "put"]
    strike_price: Decimal
    expiration_at: datetime
    exercise_style: Literal["american", "european"] = "american"

    def to_json(self) -> dict[str, str]:
        return {
            "underlying_symbol": self.underlying_symbol,
            "option_right": self.option_right,
            "strike_price": str(self.strike_price),
            "expiration_at": self.expiration_at.isoformat(),
            "exercise_style": self.exercise_style,
        }


@dataclass(frozen=True, slots=True)
class Instrument:
    """Authoritative metadata for a tradable financial instrument."""

    instrument_id: str  # canonical ID: "{exchange}:{symbol}", e.g. "coinbase:BTC/USD"
    symbol: str  # normalized symbol: e.g. "BTC/USD", "ETH/USD", "AAPL/USD", "EUR/USD"
    exchange_symbol: str  # venue-native symbol: e.g. "BTC-USD", "AAPL", "EUR_USD"
    display_name: str
    asset_class: AssetClass
    instrument_type: InstrumentType
    exchange: str
    base_currency: str
    quote_currency: str
    contract_multiplier: Decimal
    min_order_size: Decimal
    max_order_size: Decimal
    min_notional: Decimal
    max_notional: Decimal
    quantity_precision: int
    price_precision: int
    tick_size: Decimal
    lot_size: Decimal
    trading_hours: TradingHoursSpec
    supported_order_types: frozenset[OrderType]
    trading_status: InstrumentTradingStatus = InstrumentTradingStatus.ONLINE
    margin_requirement: MarginSpec | None = None
    expiration_at: datetime | None = None
    rollover_cutoff_days: int = 0
    option_spec: OptionSpec | None = None
    allow_overnight_exposure: bool = True
    live_trading_approved: bool = False
    rollout_phase: int = 1
    metadata_source: str = "registry_default"

    @property
    def tick_value(self) -> Decimal:
        """Quote currency value of a 1-tick price move per unit/contract."""
        return self.tick_size * self.contract_multiplier

    @property
    def is_tradable_status(self) -> bool:
        return self.trading_status in {
            InstrumentTradingStatus.ONLINE,
            InstrumentTradingStatus.LIMIT_ONLY,
            InstrumentTradingStatus.POST_ONLY,
            InstrumentTradingStatus.PAPER_ONLY,
        }

    def to_product_rules(self) -> ProductRules:
        """Project onto ``ProductRules`` so OrderManager and ExchangeAdapters remain decoupled."""
        return ProductRules(
            symbol=self.symbol,
            exchange_symbol=self.exchange_symbol,
            base_asset=self.base_currency,
            quote_asset=self.quote_currency,
            base_increment=self.lot_size,
            price_increment=self.tick_size,
            base_min_size=self.min_order_size,
            base_max_size=self.max_order_size,
            quote_min_size=self.min_notional,
            quote_max_size=self.max_notional,
            trading_enabled=self.is_tradable_status,
            limit_only=self.trading_status is InstrumentTradingStatus.LIMIT_ONLY
            or (
                OrderType.LIMIT in self.supported_order_types
                and OrderType.MARKET not in self.supported_order_types
            ),
            post_only=self.trading_status is InstrumentTradingStatus.POST_ONLY,
            cancel_only=self.trading_status is InstrumentTradingStatus.CANCEL_ONLY,
            status=self.trading_status.value,
            contract_multiplier=self.contract_multiplier,
        )

    def with_exchange_rules(
        self, rules: ProductRules, *, live_approved_override: bool | None = None
    ) -> Instrument:
        """Return a new ``Instrument`` hydrated from authoritative exchange ``ProductRules``."""
        if not rules.trading_enabled or rules.cancel_only:
            status = (
                InstrumentTradingStatus.CANCEL_ONLY
                if rules.cancel_only
                else InstrumentTradingStatus.OFFLINE
            )
        elif rules.post_only:
            status = InstrumentTradingStatus.POST_ONLY
        elif rules.limit_only:
            status = InstrumentTradingStatus.LIMIT_ONLY
        else:
            status = InstrumentTradingStatus.ONLINE

        order_types = (
            frozenset({OrderType.LIMIT})
            if (rules.limit_only or rules.post_only)
            else self.supported_order_types
        )
        return replace(
            self,
            exchange_symbol=rules.exchange_symbol,
            base_currency=rules.base_asset,
            quote_currency=rules.quote_asset,
            contract_multiplier=(
                rules.contract_multiplier
                if rules.contract_multiplier > 0
                else self.contract_multiplier
            ),
            min_order_size=rules.base_min_size,
            max_order_size=rules.base_max_size,
            min_notional=rules.quote_min_size,
            max_notional=rules.quote_max_size,
            tick_size=rules.price_increment,
            lot_size=rules.base_increment,
            quantity_precision=precision_from_step(rules.base_increment),
            price_precision=precision_from_step(rules.price_increment),
            supported_order_types=order_types,
            trading_status=status,
            live_trading_approved=(
                live_approved_override
                if live_approved_override is not None
                else self.live_trading_approved
            ),
            metadata_source="exchange_catalog",
        )
