"""Brokerage adapter contract for the Options domain.

The options strategy, risk and order layers depend ONLY on this module. Adding a broker
(e.g. Interactive Brokers, Tradier) = implement ``BrokerAdapter`` and register a
``BrokerSpec`` in ``scalper.options.brokers.registry``.

All monetary values are ``Decimal``; adapters must never return floats.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from scalper.options.domain.enums import OptionRight, OptionsAccountType, OptionsEnvironment

# --------------------------------------------------------------------------- errors


class BrokerError(Exception):
    """Base brokerage failure. Messages must never contain secrets or tokens."""


class BrokerAuthError(BrokerError):
    """Credentials / refresh token rejected or session could not be renewed."""


class BrokerUnavailable(BrokerError):
    """Network failure, timeout, maintenance or 5xx. Safe to retry idempotent reads only."""


class BrokerRateLimited(BrokerUnavailable):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class BrokerRejected(BrokerError):
    """The broker understood the request and refused it (4xx business error)."""


class BrokerNotSupported(BrokerError):
    pass


# ---------------------------------------------------------------------- value types


@dataclass(frozen=True, slots=True)
class BrokerCredentials:
    client_id: str
    client_secret: str
    refresh_token: str

    def hint(self) -> str:
        return self.client_id[-4:]


@dataclass(frozen=True, slots=True)
class BrokerAccount:
    account_number: str
    account_type: OptionsAccountType | None
    nickname: str | None
    is_closed: bool
    options_level: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BrokerBalances:
    account_number: str
    cash_balance: Decimal
    net_liquidating_value: Decimal
    derivative_buying_power: Decimal
    equity_buying_power: Decimal
    cash_available_to_withdraw: Decimal
    pending_cash: Decimal
    fetched_at: datetime
    environment: OptionsEnvironment = OptionsEnvironment.PRODUCTION
    raw: dict[str, str] = field(default_factory=dict)

    @property
    def settled_cash_estimate(self) -> Decimal:
        """Conservative settled-cash estimate.

        In production, ``cash_available_to_withdraw`` excludes unsettled proceeds at tastytrade.
        In tastytrade's certification sandbox, synthetic demo accounts report ``0.0`` for
        ``cash-available-to-withdraw`` because ACH withdrawals do not exist; there we use
        ``cash_balance`` less any pending debit.
        """
        if (
            self.environment is OptionsEnvironment.SANDBOX
            and self.cash_available_to_withdraw <= 0
            and self.cash_balance > 0
        ):
            return max(Decimal(0), self.cash_balance + min(Decimal(0), self.pending_cash))
        return max(Decimal(0), min(self.cash_balance, self.cash_available_to_withdraw))

    @property
    def effective_derivative_buying_power(self) -> Decimal:
        if (
            self.environment is OptionsEnvironment.SANDBOX
            and self.derivative_buying_power <= 0
            and self.cash_balance > 0
        ):
            return self.settled_cash_estimate
        return max(Decimal(0), self.derivative_buying_power)


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    symbol: str
    instrument_type: str
    underlying_symbol: str | None
    quantity: Decimal
    direction: str  # "long" | "short" | "zero"
    average_open_price: Decimal | None
    close_price: Decimal | None
    multiplier: Decimal
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class BrokerTransaction:
    transaction_id: str
    transaction_type: str
    transaction_sub_type: str | None
    symbol: str | None
    underlying_symbol: str | None
    action: str | None
    quantity: Decimal | None
    price: Decimal | None
    net_value: Decimal  # signed: credit positive, debit negative
    commission: Decimal
    clearing_fees: Decimal
    regulatory_fees: Decimal
    executed_at: datetime | None

    @property
    def total_fees(self) -> Decimal:
        return self.commission + self.clearing_fees + self.regulatory_fees


@dataclass(frozen=True, slots=True)
class ChainStrike:
    strike: Decimal
    call_symbol: str | None
    put_symbol: str | None
    call_streamer_symbol: str | None = None
    put_streamer_symbol: str | None = None


@dataclass(frozen=True, slots=True)
class ChainExpiration:
    expiration: date
    days_to_expiration: int
    expiration_type: str | None
    settlement_type: str | None
    strikes: tuple[ChainStrike, ...]


@dataclass(frozen=True, slots=True)
class OptionChain:
    underlying_symbol: str
    root_symbol: str | None
    shares_per_contract: int
    expirations: tuple[ChainExpiration, ...]


@dataclass(frozen=True, slots=True)
class OptionContractInfo:
    symbol: str
    underlying_symbol: str
    root_symbol: str
    expiration: date
    right: OptionRight
    strike: Decimal
    shares_per_contract: int
    exercise_style: str | None
    active: bool
    streamer_symbol: str | None
    days_to_expiration: int | None


@dataclass(frozen=True, slots=True)
class QuoteStreamToken:
    token: str
    websocket_url: str
    level: str | None
    expires_at: datetime | None = None


# ----------------------------------------------------------------------- protocols


class BrokerAdapter(Protocol):
    """Read-side brokerage contract (orders are added by the options OMS milestone)."""

    async def list_accounts(self) -> list[BrokerAccount]: ...
    async def get_balances(self, account_number: str) -> BrokerBalances: ...
    async def get_positions(self, account_number: str) -> list[BrokerPosition]: ...
    async def get_option_chain(self, underlying: str) -> OptionChain: ...
    async def get_option_contract(self, symbol: str) -> OptionContractInfo: ...
    async def get_transactions(
        self, account_number: str, *, start: date, end: date, limit: int = 250
    ) -> list[BrokerTransaction]: ...
    async def get_quote_stream_token(self) -> QuoteStreamToken: ...
    def rotated_refresh_token(self) -> str | None: ...
    async def close(self) -> None: ...


class BrokerAdapterFactory(Protocol):
    def __call__(
        self, broker: str, environment: OptionsEnvironment, credentials: BrokerCredentials
    ) -> BrokerAdapter: ...


# ---------------------------------------------------------------------- spec


@dataclass(frozen=True, slots=True)
class BrokerCredentialField:
    name: str  # "client_id" | "client_secret" | "refresh_token"
    label: str
    help: str
    secret: bool = True
    multiline: bool = False
    required: bool = True


@dataclass(frozen=True, slots=True)
class BrokerCapabilities:
    supports_option_chains: bool = True
    supports_streaming_quotes: bool = False
    supports_streaming_greeks: bool = False
    supports_order_dry_run: bool = False
    supports_order_replace: bool = False
    supports_account_streamer: bool = False
    supports_historical_option_quotes: bool = False
    allowed_option_strategies: tuple[str, ...] = ("long_call", "long_put")

    def to_json(self) -> dict[str, Any]:
        return {
            "supports_option_chains": self.supports_option_chains,
            "supports_streaming_quotes": self.supports_streaming_quotes,
            "supports_streaming_greeks": self.supports_streaming_greeks,
            "supports_order_dry_run": self.supports_order_dry_run,
            "supports_order_replace": self.supports_order_replace,
            "supports_account_streamer": self.supports_account_streamer,
            "supports_historical_option_quotes": self.supports_historical_option_quotes,
            "allowed_option_strategies": list(self.allowed_option_strategies),
        }


@dataclass(frozen=True, slots=True)
class BrokerSpec:
    id: str
    display_name: str
    environments: frozenset[OptionsEnvironment]
    credential_fields: tuple[BrokerCredentialField, ...]
    setup_instructions: tuple[str, ...]
    # Validate + normalise raw user input; raise ValueError with a SAFE message.
    normalize_credentials: Callable[[str, str, str], BrokerCredentials]
    build_adapter: Callable[[OptionsEnvironment, BrokerCredentials], BrokerAdapter]
    capabilities: BrokerCapabilities = field(default_factory=BrokerCapabilities)
