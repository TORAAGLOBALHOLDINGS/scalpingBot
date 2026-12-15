"""Registry of supported options brokerages. Add new adapters here only."""

from __future__ import annotations

from scalper.options.brokers.base import (
    BrokerAdapter,
    BrokerCredentials,
    BrokerSpec,
)
from scalper.options.brokers.ibkr.spec import IBKR
from scalper.options.brokers.tastytrade.spec import TASTYTRADE
from scalper.options.brokers.tradier.spec import TRADIER
from scalper.options.domain.enums import OptionsEnvironment

_REGISTRY: dict[str, BrokerSpec] = {
    TASTYTRADE.id: TASTYTRADE,
    TRADIER.id: TRADIER,
    IBKR.id: IBKR,
}


class UnsupportedBroker(LookupError):
    pass


def get_broker_spec(broker: str) -> BrokerSpec:
    try:
        return _REGISTRY[broker]
    except KeyError:
        raise UnsupportedBroker(broker) from None


def list_broker_specs() -> list[BrokerSpec]:
    return list(_REGISTRY.values())


def build_broker_adapter(
    broker: str, environment: OptionsEnvironment, credentials: BrokerCredentials
) -> BrokerAdapter:
    """Default ``BrokerAdapterFactory``."""
    return get_broker_spec(broker).build_adapter(environment, credentials)
