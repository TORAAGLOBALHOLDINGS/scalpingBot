"""tastytrade ``BrokerSpec`` (registered in ``scalper.options.brokers.registry``)."""

from __future__ import annotations

import re

from scalper.options.brokers.base import (
    BrokerAdapter,
    BrokerCapabilities,
    BrokerCredentialField,
    BrokerCredentials,
    BrokerSpec,
)
from scalper.options.brokers.tastytrade.adapter import TastytradeAdapter
from scalper.options.domain.enums import OptionsEnvironment

_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{8,128}$")
_SECRET_RE = re.compile(r"^\S{16,512}$")
_REFRESH_RE = re.compile(r"^\S{16,4096}$")


def normalize_tastytrade_credentials(
    client_id: str, client_secret: str, refresh_token: str
) -> BrokerCredentials:
    cid, sec, ref = client_id.strip(), client_secret.strip(), refresh_token.strip()
    if not _CLIENT_ID_RE.match(cid):
        raise ValueError("Invalid OAuth client ID format (8-128 letters, digits, '.', '_', '-').")
    if not _SECRET_RE.match(sec):
        raise ValueError("Invalid OAuth client secret format (16-512 non-whitespace characters).")
    if not _REFRESH_RE.match(ref):
        raise ValueError("Invalid refresh token format (16+ non-whitespace characters).")
    return BrokerCredentials(client_id=cid, client_secret=sec, refresh_token=ref)


def _build(env: OptionsEnvironment, creds: BrokerCredentials) -> BrokerAdapter:
    return TastytradeAdapter(env, creds)


TASTYTRADE = BrokerSpec(
    id="tastytrade",
    display_name="tastytrade",
    environments=frozenset({OptionsEnvironment.SANDBOX, OptionsEnvironment.PRODUCTION}),
    credential_fields=(
        BrokerCredentialField(
            "client_id",
            "OAuth Client ID",
            "From my.tastytrade.com → Manage → My Profile → API → OAuth Applications.",
            secret=False,
        ),
        BrokerCredentialField(
            "client_secret",
            "OAuth Client Secret",
            "Shown once when the OAuth application is created. Encrypted immediately.",
        ),
        BrokerCredentialField(
            "refresh_token",
            "Refresh Token",
            "Long-lived refresh token generated for your OAuth application (personal grant). "
            "Encrypted at rest and never displayed again.",
            multiline=True,
        ),
    ),
    setup_instructions=(
        "Choose Sandbox for the tastytrade certification environment (api.cert.tastyworks.com, "
        "separate sandbox login) or Production for your real account (api.tastyworks.com).",
        "In the matching tastytrade portal open Manage → My Profile → API → OAuth Applications "
        "and create an application with the 'read' and 'trade' scopes.",
        "Generate a refresh token for that application and paste the Client ID, Client Secret "
        "and Refresh Token here.",
        "Options trading approval for long calls/puts is required on the account. Scalper only "
        "permits long single-leg options (buy to open / sell to close) and never moves funds.",
        "Connecting does NOT enable live trading. Live order submission requires a separate, "
        "explicit authorization step and the server flag SCALPER_OPTIONS_LIVE_TRADING_ENABLED.",
    ),
    normalize_credentials=normalize_tastytrade_credentials,
    build_adapter=_build,
    capabilities=BrokerCapabilities(
        supports_option_chains=True,
        supports_streaming_quotes=True,
        supports_streaming_greeks=True,
        supports_order_dry_run=True,
        supports_order_replace=True,
        supports_account_streamer=True,
        supports_historical_option_quotes=False,
    ),
)
