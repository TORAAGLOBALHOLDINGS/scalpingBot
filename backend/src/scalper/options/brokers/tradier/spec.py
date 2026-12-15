"""Tradier ``BrokerSpec`` (registered in ``scalper.options.brokers.registry``)."""

from __future__ import annotations

import re

from scalper.options.brokers.base import (
    BrokerAdapter,
    BrokerCapabilities,
    BrokerCredentialField,
    BrokerCredentials,
    BrokerSpec,
)
from scalper.options.brokers.tradier.adapter import TradierAdapter
from scalper.options.brokers.tradier.client import NO_REFRESH_SENTINEL
from scalper.options.domain.enums import OptionsEnvironment

_ID_HINT_RE = re.compile(r"^[A-Za-z0-9._\-]{4,128}$")
_ACCESS_TOKEN_RE = re.compile(r"^\S{12,512}$")
_OPT_REFRESH_RE = re.compile(r"^\S{8,4096}$")


def normalize_tradier_credentials(
    client_id: str, client_secret: str, refresh_token: str
) -> BrokerCredentials:
    cid = client_id.strip()
    token = client_secret.strip()
    ref = refresh_token.strip()
    if not _ID_HINT_RE.match(cid):
        raise ValueError(
            "Invalid Tradier Account ID / OAuth Client ID format "
            "(4-128 letters, digits, '.', '_', '-')."
        )
    if not _ACCESS_TOKEN_RE.match(token):
        raise ValueError(
            "Invalid Tradier API Access Token format (12-512 non-whitespace characters)."
        )
    if ref and ref != NO_REFRESH_SENTINEL and not _OPT_REFRESH_RE.match(ref):
        raise ValueError("Invalid optional OAuth refresh token format (8+ non-whitespace chars).")
    stored_ref = ref if ref else NO_REFRESH_SENTINEL
    return BrokerCredentials(client_id=cid, client_secret=token, refresh_token=stored_ref)


def _build(env: OptionsEnvironment, creds: BrokerCredentials) -> BrokerAdapter:
    return TradierAdapter(env, creds)


TRADIER = BrokerSpec(
    id="tradier",
    display_name="Tradier",
    environments=frozenset({OptionsEnvironment.SANDBOX, OptionsEnvironment.PRODUCTION}),
    credential_fields=(
        BrokerCredentialField(
            "client_id",
            "Tradier Account ID (or OAuth Client ID)",
            "Your Tradier account number (e.g. VA00000001 Sandbox or 6YA00000 Production).",
            secret=False,
        ),
        BrokerCredentialField(
            "client_secret",
            "API Access Token",
            "Bearer API Access Token from web.tradier.com -> Settings -> API Access.",
            secret=True,
        ),
        BrokerCredentialField(
            "refresh_token",
            "OAuth Refresh Token (Optional)",
            "Leave blank for a personal Tradier API Access Token; only used for 3-legged OAuth.",
            secret=True,
            multiline=False,
            required=False,
        ),
    ),
    setup_instructions=(
        "Choose Sandbox for Tradier's paper/sandbox API (api.sandbox.tradier.com/v1) or "
        "Production for your funded Tradier Brokerage account (api.tradier.com/v1).",
        "In web.tradier.com -> Settings -> API Access, copy your Sandbox or Production "
        "Account Number and Bearer API Access Token.",
        "Paste your Account Number and API Access Token below (leave OAuth Refresh Token "
        "blank for standard personal API Access Tokens).",
        "Scalper loads ORATS option Greeks via Tradier's /markets/options/chains and "
        "/markets/quotes endpoints and enforces single-leg long calls/puts with limit orders.",
        "Connecting does NOT enable live trading. Live execution remains triple-gated behind "
        "TOTP MFA, SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true, and the authorization phrase.",
    ),
    normalize_credentials=normalize_tradier_credentials,
    build_adapter=_build,
    capabilities=BrokerCapabilities(
        supports_option_chains=True,
        supports_streaming_quotes=True,
        supports_streaming_greeks=False,
        supports_order_dry_run=True,
        supports_order_replace=True,
        supports_account_streamer=False,
        supports_historical_option_quotes=False,
    ),
)
