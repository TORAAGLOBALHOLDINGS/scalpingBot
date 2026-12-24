"""MetaTrader 5 (Spot Gold ``XAU/USD``) ``ExchangeSpec`` registered in ``exchanges.registry``."""

from __future__ import annotations

from scalper.domain.enums import (
    AssetClass,
    ExchangeEnvironment,
    InstrumentType,
    OrderType,
    TimeInForce,
    VenueCategory,
)
from scalper.exchanges.base import (
    AccountAdapter,
    AdapterCapabilities,
    CredentialField,
    ExchangeSpec,
    MarketDataAdapter,
    ProductCatalog,
)
from scalper.exchanges.mt5.adapter import Mt5AccountAdapter, Mt5ProductCatalog
from scalper.exchanges.mt5.client import load_mt5_credentials, normalize_mt5_credentials
from scalper.exchanges.mt5.market_data import Mt5MarketData


def _account_adapter(env: ExchangeEnvironment, api_key: str, api_secret: str) -> AccountAdapter:
    creds = load_mt5_credentials(api_key, api_secret)
    return Mt5AccountAdapter(env, creds)


def _catalog(env: ExchangeEnvironment) -> ProductCatalog:
    return Mt5ProductCatalog(env)


def _market_data() -> MarketDataAdapter:
    return Mt5MarketData()


def _key_hint(api_key: str) -> str:
    login = api_key.rpartition("|")[2] if "|" in api_key else api_key
    return login.strip()[-4:]


MT5 = ExchangeSpec(
    id="mt5",
    display_name="MetaTrader 5 Bridge (Spot Gold XAU/USD)",
    user_connectable_environments=frozenset(
        {ExchangeEnvironment.SANDBOX, ExchangeEnvironment.PRODUCTION}
    ),
    default_symbol="XAU/USD",
    credential_fields=(
        CredentialField(
            "api_key",
            "Bridge URL & MT5 Login (https://bridge-host|login)",
            "Enter your HTTPS MT5 Bridge endpoint and terminal login separated by '|' "
            "(e.g. https://mt5-bridge.yourdomain.com|50192834), or login alone when "
            "SCALPER_MT5_BRIDGE_URL is configured.",
        ),
        CredentialField(
            "api_secret",
            "MT5 Bridge Bearer API Token",
            "High-entropy Bearer token authenticating your MT5 Bridge service. Sealed at rest "
            "with AES-256-GCM via KeyRing and never returned in API responses.",
            multiline=False,
        ),
    ),
    setup_instructions=(
        "Managed Container Flow (--profile mt5): click 'Open MT5 Terminal UI (noVNC)' above, "
        "log into your broker server inside MetaTrader 5, enable 'Algo Trading', and click "
        "'Link Active MT5 Session'.",
        "External Windows Host Flow: run your own TLS MT5 Bridge host and enter "
        "'https://your-mt5-bridge-host|<mt5_account_login>' plus your Bridge Bearer token.",
        "Select 'Sandbox' for MT5 Demo accounts or 'Production' for live broker accounts.",
        "Scalper validates SSRF safety, confirms investor-only / withdrawal flags, and seals "
        "credentials via KeyRing (AES-256-GCM) before saving.",
    ),
    normalize_credentials=normalize_mt5_credentials,
    account_adapter=_account_adapter,
    product_catalog=_catalog,
    market_data=_market_data,
    key_hint=_key_hint,
    capabilities=AdapterCapabilities(
        venue_category=VenueCategory.FOREX_BROKER,
        supported_asset_classes=frozenset({AssetClass.COMMODITY, AssetClass.FOREX}),
        supported_instrument_types=frozenset(
            {InstrumentType.COMMODITY_SPOT, InstrumentType.FOREX_SPOT}
        ),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
        supported_time_in_force=frozenset({TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}),
        supports_order_preview=True,
        supports_ws_market_data=True,
        supports_ws_order_updates=False,
        supports_orderbook_l2=False,
        supports_short_selling=False,
        supports_margin=True,
        supports_post_only=False,
    ),
)
