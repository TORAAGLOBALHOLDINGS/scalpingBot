"""Coinbase Advanced Trade ``ExchangeSpec`` (registered in ``scalper.exchanges.registry``)."""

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
from scalper.exchanges.coinbase.adapter import CoinbaseAccountAdapter, CoinbaseProductCatalog
from scalper.exchanges.coinbase.auth import load_signer, normalize_key_name, normalize_private_key
from scalper.exchanges.coinbase.market_data import CoinbaseMarketData


def _normalize(api_key: str, api_secret: str) -> tuple[str, str]:
    # load_signer validates both fields (and that the key parses) with safe messages.
    load_signer(api_key, api_secret)
    return normalize_key_name(api_key), normalize_private_key(api_secret)


def _account_adapter(env: ExchangeEnvironment, api_key: str, api_secret: str) -> AccountAdapter:
    signer = None if env is ExchangeEnvironment.SANDBOX else load_signer(api_key, api_secret)
    return CoinbaseAccountAdapter(env, signer)


def _catalog(env: ExchangeEnvironment) -> ProductCatalog:
    return CoinbaseProductCatalog(env)


def _market_data() -> MarketDataAdapter:
    return CoinbaseMarketData()


def _key_hint(api_key: str) -> str:
    return api_key.strip()[-4:]


COINBASE = ExchangeSpec(
    id="coinbase",
    display_name="Coinbase Advanced Trade",
    # The static sandbox has no real accounts, so users connect production keys only.
    # Real order placement is separately gated (live_trading_enabled + confirmation + preflight).
    user_connectable_environments=frozenset({ExchangeEnvironment.PRODUCTION}),
    default_symbol="BTC/USD",
    credential_fields=(
        CredentialField(
            "api_key",
            "API key name",
            "From the Coinbase Developer Platform, e.g. organizations/…/apiKeys/… "
            "(ECDSA) or the key id (Ed25519).",
        ),
        CredentialField(
            "api_secret",
            "Private key",
            "The private key shown once when the key was created (PEM block or base64 "
            "Ed25519 secret). It is encrypted immediately and never shown again.",
            multiline=True,
        ),
    ),
    setup_instructions=(
        "Sign in at portal.cdp.coinbase.com → API keys → Create API key (Secret API key).",
        "Select the portfolio the bot should trade in. The key can only access that portfolio.",
        "Permissions: enable VIEW and TRADE. Do NOT enable TRANSFER.",
        "Add your server's IP address to the key's IP allowlist.",
        "Paste the key name and private key here. Scalper verifies the permissions with "
        "Coinbase and refuses keys that can transfer funds.",
    ),
    normalize_credentials=_normalize,
    account_adapter=_account_adapter,
    product_catalog=_catalog,
    market_data=_market_data,
    key_hint=_key_hint,
    capabilities=AdapterCapabilities(
        venue_category=VenueCategory.CRYPTO_EXCHANGE,
        supported_asset_classes=frozenset({AssetClass.CRYPTO}),
        supported_instrument_types=frozenset({InstrumentType.CRYPTO_SPOT}),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
        supported_time_in_force=frozenset({TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}),
        supports_order_preview=True,
        supports_ws_market_data=True,
        supports_ws_order_updates=True,
        supports_orderbook_l2=True,
        supports_short_selling=False,
        supports_margin=False,
    ),
)
