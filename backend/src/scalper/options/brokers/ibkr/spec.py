"""Interactive Brokers (IBKR) ``BrokerSpec`` for ``scalper.options.brokers.registry``."""

from __future__ import annotations

import re

from scalper.options.brokers.base import (
    BrokerAdapter,
    BrokerCapabilities,
    BrokerCredentialField,
    BrokerCredentials,
    BrokerSpec,
)
from scalper.options.brokers.ibkr.adapter import IbkrAdapter
from scalper.options.brokers.ibkr.client import (
    NO_REFRESH_SENTINEL,
    is_gateway_url,
    normalize_ibkr_gateway_url,
)
from scalper.options.domain.enums import OptionsEnvironment

_ID_HINT_RE = re.compile(r"^[A-Za-z0-9._\-]{4,128}$")
_ACCESS_TOKEN_RE = re.compile(r"^\S{8,2048}$")
_OPT_REFRESH_RE = re.compile(r"^\S{8,4096}$")


def normalize_ibkr_credentials(
    client_id: str, client_secret: str, refresh_token: str
) -> BrokerCredentials:
    cid = client_id.strip()
    token = client_secret.strip()
    ref = refresh_token.strip()
    if not _ID_HINT_RE.match(cid):
        raise ValueError(
            "Invalid IBKR Account ID / OAuth Client ID format "
            "(4-128 letters, digits, '.', '_', '-')."
        )
    if not _ACCESS_TOKEN_RE.match(token):
        raise ValueError(
            "Invalid IBKR Web API Bearer / Session Token format (8-2048 non-whitespace characters)."
        )
    if ref and ref != NO_REFRESH_SENTINEL:
        if is_gateway_url(ref):
            ref = normalize_ibkr_gateway_url(ref, allow_http_loopback=True)
        elif not _OPT_REFRESH_RE.match(ref):
            raise ValueError(
                "Invalid optional Gateway URL or OAuth Refresh Token format "
                "(provide an https:// Client Portal Gateway URL or 8+ char OAuth refresh token)."
            )
    stored_ref = ref if ref else NO_REFRESH_SENTINEL
    return BrokerCredentials(client_id=cid, client_secret=token, refresh_token=stored_ref)


def _build(env: OptionsEnvironment, creds: BrokerCredentials) -> BrokerAdapter:
    return IbkrAdapter(env, creds)


IBKR = BrokerSpec(
    id="ibkr",
    display_name="Interactive Brokers",
    environments=frozenset({OptionsEnvironment.SANDBOX, OptionsEnvironment.PRODUCTION}),
    credential_fields=(
        BrokerCredentialField(
            "client_id",
            "IBKR Account ID (or OAuth Client ID)",
            "Your IBKR Paper (e.g. DU1234567) or Live (e.g. U1234567) Account ID.",
            secret=False,
        ),
        BrokerCredentialField(
            "client_secret",
            "Web API Bearer / Gateway Session Token",
            "OAuth 2.0 Bearer Access Token for api.ibkr.com/v1/api or Client Portal Gateway token.",
            secret=True,
        ),
        BrokerCredentialField(
            "refresh_token",
            "Gateway Base URL or OAuth Refresh Token (Optional)",
            (
                "Leave blank for api.ibkr.com/v1/api, enter an https:// Gateway URL, "
                "or paste OAuth refresh token."
            ),
            secret=True,
            multiline=False,
            required=False,
        ),
    ),
    setup_instructions=(
        "Choose Sandbox for an IBKR Paper Trading account (DUxxxxxxx) or Production for a "
        "funded IBKR account (Uxxxxxxx).",
        "Authenticate via IBKR Web API OAuth 2.0 (https://api.ibkr.com/v1/api) or an "
        "authenticated IBKR Client Portal Gateway instance.",
        "Enter your IBKR Account ID and Bearer / Session Token below; optionally specify a "
        "Client Portal Gateway URL (e.g. https://host.containers.internal:5000/v1/api) or "
        "OAuth 2.0 Refresh Token in the third field.",
        "Scalper resolves OCC option chains via /iserver/secdef, enforces two-sided bid/ask + "
        "Greeks snapshots (/iserver/marketdata/snapshot fields 84/86/7308-7311/7633), and "
        "restricts execution to single-leg long calls/puts with limit orders.",
        "Connecting does NOT enable live trading. Live execution remains gated behind TOTP MFA, "
        "SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true, the 8-Gate Readiness Scorecard, and the "
        "authorization phrase.",
    ),
    normalize_credentials=normalize_ibkr_credentials,
    build_adapter=_build,
    capabilities=BrokerCapabilities(
        supports_option_chains=True,
        supports_streaming_quotes=True,
        supports_streaming_greeks=True,
        supports_order_dry_run=True,
        supports_order_replace=True,
        supports_account_streamer=False,
        supports_historical_option_quotes=False,
    ),
)
