"""Exchange adapter contracts.

The rest of the system (strategy, risk, execution, reconciliation) depends only on
these protocols and value types. Adding an exchange = implement the protocols and
register an ``ExchangeSpec`` (see ``scalper.exchanges.registry``).

Capability split:
* ``AccountAdapter``  — key permissions, balances, fee tier          (Phase 3)
* ``ProductCatalog``  — trading rules for a symbol (public)          (Phase 3)
* ``MarketDataAdapter`` — public WebSocket streams                  (Phase 4)
* ``ExecutionAdapter``  — preview/place/cancel orders, private WS   (Phase 8)

All monetary values are ``Decimal``. Adapters must never return floats.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from scalper.domain.enums import (
    AssetClass,
    ExchangeEnvironment,
    InstrumentType,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
    VenueCategory,
)
from scalper.marketdata.models import Candle, FeedItem

# --------------------------------------------------------------------------- errors


class ExchangeError(Exception):
    """Base class for exchange failures. Messages must never contain secrets."""


class ExchangeAuthError(ExchangeError):
    """Credentials rejected or insufficient permission (HTTP 401/403)."""


class ExchangeUnavailable(ExchangeError):
    """Network failure, timeout, maintenance or 5xx. Safe to retry idempotent reads."""


class ExchangeRateLimited(ExchangeUnavailable):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ExchangeRejected(ExchangeError):
    """The exchange understood the request and refused it (4xx business error)."""


class ExchangeNotSupported(ExchangeError):
    """Operation not available for this exchange/environment."""


# --------------------------------------------------------------------- value types


@dataclass(frozen=True, slots=True)
class KeyPermissions:
    can_view: bool
    can_trade: bool
    # None = the exchange cannot tell us (treated as unsafe in production).
    can_transfer: bool | None
    portfolio_id: str | None = None
    ip_restricted: bool | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Balance:
    asset: str
    available: Decimal
    hold: Decimal

    @property
    def total(self) -> Decimal:
        return self.available + self.hold


@dataclass(frozen=True, slots=True)
class FeeTier:
    maker_rate: Decimal  # fraction, e.g. 0.004 = 0.40 %
    taker_rate: Decimal
    tier_name: str | None = None

    def as_json(self) -> dict[str, str | None]:
        return {
            "maker_rate": str(self.maker_rate),
            "taker_rate": str(self.taker_rate),
            "tier_name": self.tier_name,
        }


@dataclass(frozen=True, slots=True)
class ProductRules:
    symbol: str  # internal, e.g. "BTC/USD"
    exchange_symbol: str  # e.g. "BTC-USD"
    base_asset: str
    quote_asset: str
    base_increment: Decimal  # quantity step
    price_increment: Decimal  # tick size
    base_min_size: Decimal
    base_max_size: Decimal
    quote_min_size: Decimal
    quote_max_size: Decimal
    trading_enabled: bool
    limit_only: bool = False
    post_only: bool = False
    cancel_only: bool = False
    status: str = "online"
    contract_multiplier: Decimal = Decimal("1")


@dataclass(frozen=True, slots=True)
class ExchangeOrderRequest:
    client_order_id: str
    symbol: str
    side: Side
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    time_in_force: TimeInForce | None = None
    post_only: bool = False


@dataclass(frozen=True, slots=True)
class ExchangeFill:
    exchange_trade_id: str
    price: Decimal
    quantity: Decimal
    quote_quantity: Decimal
    fee: Decimal
    fee_asset: str
    fee_quote_equiv: Decimal
    is_maker: bool
    ts: datetime


@dataclass(frozen=True, slots=True)
class ExchangeOrderUpdate:
    client_order_id: str
    exchange_order_id: str | None
    state: OrderState
    ts: datetime
    reason: str | None = None
    fills: tuple[ExchangeFill, ...] = ()


# ----------------------------------------------------------------------- protocols


class AccountAdapter(Protocol):
    async def fetch_key_permissions(self) -> KeyPermissions: ...
    async def fetch_balances(self) -> list[Balance]: ...
    async def fetch_fee_tier(self) -> FeeTier: ...
    async def close(self) -> None: ...


class ProductCatalog(Protocol):
    async def fetch_product_rules(self, symbol: str) -> ProductRules: ...
    async def close(self) -> None: ...


class AccountAdapterFactory(Protocol):
    def __call__(
        self, exchange: str, environment: ExchangeEnvironment, api_key: str, api_secret: str
    ) -> AccountAdapter: ...


class MarketStream(Protocol):
    """Self-healing stream: reconnects with backoff and emits FeedStatus items."""

    def events(self) -> AsyncIterator[FeedItem]: ...
    def request_resync(self, reason: str) -> None: ...
    def stop(self) -> None: ...


class MarketDataAdapter(Protocol):
    """Public market data: a self-healing event stream plus historical candles."""

    def stream(self, symbols: Sequence[str]) -> MarketStream: ...
    async def fetch_candles(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[Candle]: ...
    async def close(self) -> None: ...


class ExecutionAdapter(Protocol):
    """Order execution interface shared by PaperExchange and live exchange adapters."""

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate: ...
    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate: ...
    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None: ...


class ReconciliationAdapter(Protocol):
    """Authoritative order & balance lookup contract used by ExchangeReconciler across venues."""

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None: ...
    async def fetch_balances(self) -> list[Balance]: ...


# ---------------------------------------------------------------------- spec


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    """Declarative capability matrix for an exchange or broker adapter."""

    venue_category: VenueCategory = VenueCategory.CRYPTO_EXCHANGE
    supported_asset_classes: frozenset[AssetClass] = frozenset({AssetClass.CRYPTO})
    supported_instrument_types: frozenset[InstrumentType] = frozenset({InstrumentType.CRYPTO_SPOT})
    supported_order_types: frozenset[OrderType] = frozenset({OrderType.MARKET, OrderType.LIMIT})
    supported_time_in_force: frozenset[TimeInForce] = frozenset(
        {TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}
    )
    supports_order_preview: bool = False
    supports_ws_market_data: bool = True
    supports_ws_order_updates: bool = False
    supports_orderbook_l2: bool = True
    supports_short_selling: bool = False
    supports_margin: bool = False
    supports_post_only: bool = True

    def to_json(self) -> dict[str, Any]:
        return {
            "venue_category": self.venue_category.value,
            "supported_asset_classes": sorted(a.value for a in self.supported_asset_classes),
            "supported_instrument_types": sorted(t.value for t in self.supported_instrument_types),
            "supported_order_types": sorted(o.value for o in self.supported_order_types),
            "supported_time_in_force": sorted(t.value for t in self.supported_time_in_force),
            "supports_order_preview": self.supports_order_preview,
            "supports_ws_market_data": self.supports_ws_market_data,
            "supports_ws_order_updates": self.supports_ws_order_updates,
            "supports_orderbook_l2": self.supports_orderbook_l2,
            "supports_short_selling": self.supports_short_selling,
            "supports_margin": self.supports_margin,
            "supports_post_only": self.supports_post_only,
        }


@dataclass(frozen=True, slots=True)
class CredentialField:
    name: str  # "api_key" | "api_secret"
    label: str
    help: str
    multiline: bool = False


@dataclass(frozen=True, slots=True)
class ExchangeSpec:
    id: str
    display_name: str
    user_connectable_environments: frozenset[ExchangeEnvironment]
    default_symbol: str
    credential_fields: tuple[CredentialField, CredentialField]
    setup_instructions: tuple[str, ...]
    # Validate + normalise raw user input; raise ValueError with a SAFE message.
    normalize_credentials: Callable[[str, str], tuple[str, str]]
    account_adapter: Callable[[ExchangeEnvironment, str, str], AccountAdapter]
    product_catalog: Callable[[ExchangeEnvironment], ProductCatalog]
    market_data: Callable[[], MarketDataAdapter]
    key_hint: Callable[[str], str]
    capabilities: AdapterCapabilities = field(default_factory=AdapterCapabilities)


# ------------------------------------------------------------------ permission policy


@dataclass(frozen=True, slots=True)
class PermissionAssessment:
    errors: list[str]
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors


def assess_permissions(perms: KeyPermissions) -> PermissionAssessment:
    """Policy (exchange-agnostic): view + trade required; transfer/withdraw forbidden
    and must be *verifiably* off."""
    errors: list[str] = []
    warnings: list[str] = []
    if not perms.can_view:
        errors.append("The API key must have VIEW permission (balances, orders, fills).")
    if not perms.can_trade:
        errors.append("The API key must have TRADE permission.")
    if perms.can_transfer is True:
        errors.append(
            "The API key has TRANSFER/WITHDRAW permission. Create a new key with View + Trade "
            "only. Scalper never moves funds off the exchange."
        )
    elif perms.can_transfer is None:
        errors.append("Could not verify that transfer/withdraw permission is disabled.")
    if perms.ip_restricted is False:
        warnings.append(
            "This key is not IP-restricted. Restricting it to the server's IP address is "
            "strongly recommended."
        )
    return PermissionAssessment(errors, warnings)
