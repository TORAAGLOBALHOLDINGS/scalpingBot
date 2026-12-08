"""Alpaca Markets (U.S. Equities) ``ExchangeSpec`` registered in ``scalper.exchanges.registry``."""

from __future__ import annotations

from scalper.domain.enums import (
    AssetClass,
    ExchangeEnvironment,
    InstrumentType,
    OrderType,
    TimeInForce,
    VenueCategory,
)
from scalper.exchanges.alpaca.adapter import AlpacaAccountAdapter, AlpacaProductCatalog
from scalper.exchanges.alpaca.client import load_alpaca_credentials, normalize_alpaca_credentials
from scalper.exchanges.alpaca.market_data import AlpacaMarketData
from scalper.exchanges.base import (
    AccountAdapter,
    AdapterCapabilities,
    CredentialField,
    ExchangeSpec,
    MarketDataAdapter,
    ProductCatalog,
)


def _account_adapter(env: ExchangeEnvironment, api_key: str, api_secret: str) -> AccountAdapter:
    creds = load_alpaca_credentials(api_key, api_secret)
    return AlpacaAccountAdapter(env, creds)


def _catalog(env: ExchangeEnvironment) -> ProductCatalog:
    return AlpacaProductCatalog(env)


def _market_data() -> MarketDataAdapter:
    return AlpacaMarketData()


def _key_hint(api_key: str) -> str:
    return api_key.strip().upper()[-4:]


ALPACA = ExchangeSpec(
    id="alpaca",
    display_name="Alpaca Markets (U.S. Equities)",
    user_connectable_environments=frozenset(
        {ExchangeEnvironment.SANDBOX, ExchangeEnvironment.PRODUCTION}
    ),
    default_symbol="SPY/USD",
    credential_fields=(
        CredentialField(
            "api_key",
            "API Key ID (APCA-API-KEY-ID)",
            "Alpaca Trading API Key ID — starts with PK... for Paper Trading (Sandbox) "
            "or AK... for Live Brokerage.",
        ),
        CredentialField(
            "api_secret",
            "API Secret Key (APCA-API-SECRET-KEY)",
            "The Alpaca Secret Key shown once when generating your key. Encrypted immediately "
            "at rest and never displayed again.",
            multiline=False,
        ),
    ),
    setup_instructions=(
        "Sign in at app.alpaca.markets → switch between Paper Trading (Sandbox) or Live account.",
        "Open API Keys → Generate New Key to obtain your API Key ID and Secret Key.",
        "Select 'Sandbox' environment in Scalper for Paper keys (paper-api.alpaca.markets) "
        "or 'Production' for Live keys (api.alpaca.markets).",
        "Alpaca Trading API keys have zero ACH/withdrawal endpoints by design; Scalper verifies "
        "account trading eligibility and PDT status before saving.",
    ),
    normalize_credentials=normalize_alpaca_credentials,
    account_adapter=_account_adapter,
    product_catalog=_catalog,
    market_data=_market_data,
    key_hint=_key_hint,
    capabilities=AdapterCapabilities(
        venue_category=VenueCategory.SECURITIES_BROKER,
        supported_asset_classes=frozenset({AssetClass.EQUITY}),
        supported_instrument_types=frozenset({InstrumentType.EQUITY_SPOT}),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
        supported_time_in_force=frozenset({TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}),
        supports_order_preview=True,
        supports_ws_market_data=True,
        supports_ws_order_updates=False,
        supports_orderbook_l2=False,
        supports_short_selling=False,
        supports_margin=False,
    ),
)
