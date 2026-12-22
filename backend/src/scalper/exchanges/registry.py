"""Registry of supported exchanges. Add new adapters here; nothing else changes."""

from __future__ import annotations

from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.alpaca.spec import ALPACA
from scalper.exchanges.base import AccountAdapter, ExchangeSpec
from scalper.exchanges.coinbase.spec import COINBASE
from scalper.exchanges.mt5.spec import MT5

_REGISTRY: dict[str, ExchangeSpec] = {
    COINBASE.id: COINBASE,
    ALPACA.id: ALPACA,
    MT5.id: MT5,
}


class UnsupportedExchange(LookupError):
    pass


def get_spec(exchange: str) -> ExchangeSpec:
    try:
        return _REGISTRY[exchange]
    except KeyError:
        raise UnsupportedExchange(exchange) from None


def list_specs() -> list[ExchangeSpec]:
    return list(_REGISTRY.values())


def supported_exchange_ids() -> frozenset[str]:
    return frozenset(_REGISTRY)


def build_account_adapter(
    exchange: str, environment: ExchangeEnvironment, api_key: str, api_secret: str
) -> AccountAdapter:
    """Default ``AccountAdapterFactory``."""
    return get_spec(exchange).account_adapter(environment, api_key, api_secret)
