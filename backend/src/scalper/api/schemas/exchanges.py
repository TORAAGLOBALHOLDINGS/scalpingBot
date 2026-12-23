"""Exchange account request/response models. Secrets are input-only."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, SecretStr, StringConstraints, field_validator

from scalper.api.schemas.common import DecimalStr
from scalper.domain.enums import ExchangeAccountStatus, ExchangeEnvironment

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40,
                           pattern=r"^[A-Za-z0-9 _.\-]+$")
]  # fmt: skip
ExchangeId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{2,32}$")]
ApiKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=256)]

SECURITY_NOTICE = (
    "Use an API key with VIEW and TRADE permissions only. Transfer/withdraw permission must be "
    "DISABLED (Scalper verifies this with the exchange and refuses unsafe keys). Restrict the "
    "key to the server IP. Scalper never moves funds off the exchange."
)


class ConnectExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exchange: ExchangeId = "coinbase"
    environment: ExchangeEnvironment = ExchangeEnvironment.PRODUCTION
    label: Label = "default"
    api_key: ApiKey
    api_secret: SecretStr  # never echoed, never logged; exchange-specific format check later

    @field_validator("api_secret")
    @classmethod
    def _secret_bounds(cls, v: SecretStr) -> SecretStr:
        if not (16 <= len(v.get_secret_value().strip()) <= 4096):
            raise ValueError("api_secret has an invalid length")
        return v


class FeeTierOut(BaseModel):
    maker_rate: DecimalStr | None = None
    taker_rate: DecimalStr | None = None
    tier_name: str | None = None


class ExchangeAccountOut(BaseModel):
    id: uuid.UUID
    exchange: str
    environment: ExchangeEnvironment
    label: str
    status: ExchangeAccountStatus
    key_hint: str | None  # last 4 characters of the key name only
    can_view: bool | None
    can_trade: bool | None
    transfer_enabled: bool | None
    portfolio_id: str | None
    fee_tier: FeeTierOut | None
    last_validated_at: datetime | None
    last_error: str | None
    created_at: datetime


class ConnectExchangeResponse(BaseModel):
    account: ExchangeAccountOut
    warnings: list[str]
    security_notice: str = SECURITY_NOTICE


class BalanceOut(BaseModel):
    asset: str
    available: DecimalStr
    hold: DecimalStr
    total: DecimalStr


class BalancesResponse(BaseModel):
    account_id: uuid.UUID
    exchange: str
    environment: ExchangeEnvironment
    fetched_at: datetime
    source: str = "exchange"  # balances always come from the exchange (source of truth)
    balances: list[BalanceOut]


class DisconnectResponse(BaseModel):
    message: str
    next_step: str = (
        "Credentials were destroyed in Scalper. Also delete this API key on the exchange "
        "to fully revoke it."
    )


class CredentialFieldOut(BaseModel):
    name: str
    label: str
    help: str
    multiline: bool


class SupportedExchangeOut(BaseModel):
    id: str
    display_name: str
    environments: list[ExchangeEnvironment]
    default_symbol: str
    credential_fields: list[CredentialFieldOut]
    setup_instructions: list[str]
    capabilities: dict[str, Any] | None = None
    security_notice: str = SECURITY_NOTICE


class Mt5BridgeStatusResponse(BaseModel):
    """Telemetry from the managed ``mt5-bridge`` container (zero secrets exposed)."""

    configured: bool
    reachable: bool = False
    bridge_url: str | None = None
    novnc_url: str | None = None
    terminal_running: bool = False
    ipc_connected: bool = False
    novnc_ready: bool = False
    logged_in: bool = False
    account_login: str | None = None
    broker_server: str | None = None
    currency: str | None = None
    balance: DecimalStr | None = None
    free_margin: DecimalStr | None = None
    leverage: int | None = None
    trade_allowed: bool = False
    trade_expert: bool = False
    investor_mode: bool = False
    is_demo: bool | None = None
    recommended_environment: ExchangeEnvironment | None = None
    error: str | None = None


class LinkMt5BridgeRequest(BaseModel):
    """1-click link request binding the active container MT5 login into the encrypted vault."""

    model_config = ConfigDict(extra="forbid")

    label: Label = "mt5-gold-primary"
    environment: ExchangeEnvironment | None = None
    expected_account_login: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=4, max_length=32),
    ] = None
