"""Coinbase Advanced Trade account adapter + product catalog."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx

from scalper.core.money import to_decimal
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import (
    Balance,
    ExchangeError,
    ExchangeNotSupported,
    FeeTier,
    KeyPermissions,
    ProductRules,
)
from scalper.exchanges.coinbase.auth import CoinbaseSigner
from scalper.exchanges.coinbase.client import CoinbaseRestClient

MAX_ACCOUNT_PAGES = 20


def to_exchange_symbol(symbol: str) -> str:
    """'BTC/USD' -> 'BTC-USD'."""
    base, sep, quote = symbol.partition("/")
    if not sep or not base or not quote:
        raise ValueError(f"invalid symbol {symbol!r}")
    return f"{base.upper()}-{quote.upper()}"


def from_exchange_symbol(product_id: str) -> str:
    base, _, quote = product_id.partition("-")
    return f"{base}/{quote}"


def _dec(value: Any, field: str) -> Decimal:
    if value is None or value == "":
        raise ExchangeError(f"missing field {field} in Coinbase response")
    if isinstance(value, Decimal):
        return value
    return to_decimal(str(value))


def _money(obj: Any, field: str) -> Decimal:
    """Coinbase money objects: {"value": "1.23", "currency": "BTC"}."""
    if not isinstance(obj, dict):
        raise ExchangeError(f"missing field {field} in Coinbase response")
    return _dec(obj.get("value"), field)


class CoinbaseAccountAdapter:
    def __init__(
        self,
        environment: ExchangeEnvironment,
        signer: CoinbaseSigner | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self._client = CoinbaseRestClient(environment, signer, transport=transport, **client_kwargs)

    async def close(self) -> None:
        await self._client.close()

    async def fetch_key_permissions(self) -> KeyPermissions:
        if self.environment is ExchangeEnvironment.SANDBOX:
            raise ExchangeNotSupported("key_permissions is not available in the static sandbox")
        data = await self._client.get("/key_permissions")
        return KeyPermissions(
            can_view=bool(data.get("can_view")),
            can_trade=bool(data.get("can_trade")),
            # Missing field => unknown => treated as unsafe by the policy.
            can_transfer=data["can_transfer"]
            if isinstance(data.get("can_transfer"), bool)
            else None,
            portfolio_id=data.get("portfolio_uuid") or None,
            ip_restricted=None,  # not exposed by the API; documented in setup instructions
            details={"portfolio_type": data.get("portfolio_type")},
        )

    async def fetch_balances(self) -> list[Balance]:
        """All non-zero balances visible to the key's portfolio (paginated)."""
        totals: dict[str, Balance] = {}
        cursor: str | None = None
        for _ in range(MAX_ACCOUNT_PAGES):
            params: dict[str, Any] = {"limit": 250}
            if cursor:
                params["cursor"] = cursor
            data = await self._client.get("/accounts", params)
            for acct in data.get("accounts", []):
                if acct.get("deleted_at") or acct.get("active") is False:
                    continue
                asset = str(acct["currency"]).upper()
                available = _money(acct.get("available_balance"), "available_balance")
                hold = _money(acct.get("hold"), "hold") if acct.get("hold") else Decimal(0)
                prev = totals.get(asset)
                if prev is not None:  # same currency in multiple wallets: aggregate
                    available += prev.available
                    hold += prev.hold
                totals[asset] = Balance(asset, available, hold)
            cursor = data.get("cursor") or None
            if not data.get("has_next") or not cursor:
                break
        else:
            raise ExchangeError("too many account pages; refusing to return partial balances")
        return sorted((b for b in totals.values() if b.total != 0), key=lambda b: b.asset)

    async def fetch_fee_tier(self) -> FeeTier:
        if self.environment is ExchangeEnvironment.SANDBOX:
            raise ExchangeNotSupported("transaction_summary is not available in the static sandbox")
        data = await self._client.get("/transaction_summary", {"product_type": "SPOT"})
        tier = data.get("fee_tier") or {}
        return FeeTier(
            maker_rate=_dec(tier.get("maker_fee_rate"), "maker_fee_rate"),
            taker_rate=_dec(tier.get("taker_fee_rate"), "taker_fee_rate"),
            tier_name=tier.get("pricing_tier") or None,
        )

    async def fetch_product_rules(self, symbol: str) -> ProductRules:
        return await fetch_product_rules(self._client, symbol)


async def fetch_product_rules(client: CoinbaseRestClient, symbol: str) -> ProductRules:
    product_id = to_exchange_symbol(symbol)
    # Public market endpoint: no authentication needed.
    p = await client.get(f"/market/products/{product_id}", auth=False)
    if p.get("product_type") not in (None, "SPOT"):
        raise ExchangeError(f"{product_id} is not a spot product")
    disabled = bool(p.get("trading_disabled")) or bool(p.get("is_disabled"))
    status = str(p.get("status") or "unknown")
    return ProductRules(
        symbol=from_exchange_symbol(product_id),
        exchange_symbol=product_id,
        base_asset=str(p.get("base_currency_id") or product_id.split("-")[0]),
        quote_asset=str(p.get("quote_currency_id") or product_id.split("-")[1]),
        base_increment=_dec(p.get("base_increment"), "base_increment"),
        price_increment=_dec(
            p.get("price_increment") or p.get("quote_increment"), "price_increment"
        ),
        base_min_size=_dec(p.get("base_min_size"), "base_min_size"),
        base_max_size=_dec(p.get("base_max_size"), "base_max_size"),
        quote_min_size=_dec(p.get("quote_min_size"), "quote_min_size"),
        quote_max_size=_dec(p.get("quote_max_size"), "quote_max_size"),
        trading_enabled=not disabled and status.lower() == "online",
        limit_only=bool(p.get("limit_only")),
        post_only=bool(p.get("post_only")),
        cancel_only=bool(p.get("cancel_only")),
        status=status,
    )


class CoinbaseProductCatalog:
    def __init__(
        self, environment: ExchangeEnvironment, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._client = CoinbaseRestClient(environment, None, transport=transport)

    async def fetch_product_rules(self, symbol: str) -> ProductRules:
        return await fetch_product_rules(self._client, symbol)

    async def close(self) -> None:
        await self._client.close()
