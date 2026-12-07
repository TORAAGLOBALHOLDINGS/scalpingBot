"""Test doubles shared by unit and integration tests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import (
    AccountAdapter,
    Balance,
    FeeTier,
    KeyPermissions,
    ProductCatalog,
    ProductRules,
)
from scalper.exchanges.rules import default_product_rules


def coinbase_test_credentials() -> tuple[str, str]:
    """A syntactically valid Coinbase CDP key name + freshly generated ECDSA P-256 PEM."""
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()
    return f"organizations/{uuid.uuid4()}/apiKeys/{uuid.uuid4()}", pem


SAFE_PERMS = KeyPermissions(
    can_view=True, can_trade=True, can_transfer=False, portfolio_id="pf-123"
)


@dataclass
class FakeAccountAdapter:
    perms: KeyPermissions
    balances: list[Balance]
    fee: FeeTier | None
    raise_on_permissions: Exception | None = None
    raise_on_balances: Exception | None = None
    raise_on_fee: Exception | None = None
    closed: bool = False

    async def fetch_key_permissions(self) -> KeyPermissions:
        if self.raise_on_permissions:
            raise self.raise_on_permissions
        return self.perms

    async def fetch_balances(self) -> list[Balance]:
        if self.raise_on_balances:
            raise self.raise_on_balances
        return self.balances

    async def fetch_fee_tier(self) -> FeeTier:
        if self.raise_on_fee:
            raise self.raise_on_fee
        assert self.fee is not None
        return self.fee

    async def close(self) -> None:
        self.closed = True


@dataclass
class FakeAdapterFactory:
    """Configurable ``AccountAdapterFactory`` that records the credentials it receives."""

    perms: KeyPermissions = SAFE_PERMS
    balances: list[Balance] = field(
        default_factory=lambda: [
            Balance("BTC", Decimal("0.00123456"), Decimal("0")),
            Balance("USD", Decimal("10000.00"), Decimal("12.50")),
        ]
    )
    fee: FeeTier | None = field(
        default_factory=lambda: FeeTier(Decimal("0.004"), Decimal("0.006"), "Advanced 1")
    )
    raise_on_permissions: Exception | None = None
    raise_on_balances: Exception | None = None
    raise_on_fee: Exception | None = None
    calls: list[tuple[str, ExchangeEnvironment, str, str]] = field(default_factory=list)
    adapters: list[FakeAccountAdapter] = field(default_factory=list)

    def __call__(
        self, exchange: str, environment: ExchangeEnvironment, api_key: str, api_secret: str
    ) -> AccountAdapter:
        self.calls.append((exchange, environment, api_key, api_secret))
        adapter = FakeAccountAdapter(
            self.perms, self.balances, self.fee, self.raise_on_permissions,
            self.raise_on_balances, self.raise_on_fee,
        )  # fmt: skip
        self.adapters.append(adapter)
        return adapter


@dataclass
class FakeProductCatalog:
    rules: ProductRules = field(default_factory=lambda: default_product_rules("BTC/USD"))
    raise_error: Exception | None = None
    closed: bool = False

    async def fetch_product_rules(self, symbol: str) -> ProductRules:
        if self.raise_error is not None:
            raise self.raise_error
        return self.rules

    async def close(self) -> None:
        self.closed = True


@dataclass
class FakeCatalogFactory:
    rules: ProductRules = field(default_factory=lambda: default_product_rules("BTC/USD"))
    raise_error: Exception | None = None

    def __call__(self, exchange: str, env: ExchangeEnvironment) -> ProductCatalog:
        return FakeProductCatalog(rules=self.rules, raise_error=self.raise_error)
