"""Coinbase adapter against a mocked HTTP transport (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import jwt
import pytest

from scalper.domain.enums import ExchangeEnvironment as Env
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeNotSupported,
    ExchangeRateLimited,
    ExchangeRejected,
    ExchangeUnavailable,
    KeyPermissions,
    assess_permissions,
)
from scalper.exchanges.coinbase.adapter import (
    CoinbaseAccountAdapter,
    CoinbaseProductCatalog,
    to_exchange_symbol,
)
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.registry import UnsupportedExchange, get_spec
from tests.fakes import coinbase_test_credentials

Handler = Callable[[httpx.Request], httpx.Response]


def adapter(handler: Handler, env: Env = Env.PRODUCTION) -> CoinbaseAccountAdapter:
    signer = load_signer(*coinbase_test_credentials())
    return CoinbaseAccountAdapter(
        env, signer, transport=httpx.MockTransport(handler), rate_per_sec=1000, backoff_base=0
    )


def ok(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, content=json.dumps(payload).encode())


# ------------------------------------------------------------------ permissions
async def test_key_permissions_and_auth_header() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return ok({"can_view": True, "can_trade": True, "can_transfer": False,
                   "portfolio_uuid": "pf-1", "portfolio_type": "DEFAULT"})  # fmt: skip

    a = adapter(handler)
    perms = await a.fetch_key_permissions()
    await a.close()
    assert perms == KeyPermissions(True, True, False, "pf-1", None, {"portfolio_type": "DEFAULT"})
    auth = seen[0].headers["authorization"]
    assert auth.startswith("Bearer ")
    claims = jwt.decode(auth.removeprefix("Bearer "), options={"verify_signature": False})
    assert claims["uri"] == "GET api.coinbase.com/api/v3/brokerage/key_permissions"


async def test_missing_can_transfer_is_unknown_and_unsafe() -> None:
    a = adapter(lambda r: ok({"can_view": True, "can_trade": True}))
    perms = await a.fetch_key_permissions()
    await a.close()
    assert perms.can_transfer is None
    assert not assess_permissions(perms).ok


async def test_sandbox_has_no_key_permissions_and_sends_no_auth() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return ok({"accounts": [], "has_next": False})

    a = adapter(handler, Env.SANDBOX)
    with pytest.raises(ExchangeNotSupported):
        await a.fetch_key_permissions()
    await a.fetch_balances()
    await a.close()
    assert "authorization" not in seen[0].headers
    assert seen[0].url.host == "api-sandbox.coinbase.com"


# --------------------------------------------------------------------- balances
def _acct(cur: str, avail: str, hold: str = "0", **kw: Any) -> dict[str, Any]:
    return {"uuid": cur, "currency": cur, "available_balance": {"value": avail, "currency": cur},
            "hold": {"value": hold, "currency": cur}, "active": True, **kw}  # fmt: skip


async def test_balances_paginate_aggregate_and_skip_zero_or_inactive() -> None:
    pages = {
        None: {"accounts": [_acct("BTC", "0.00100000"), _acct("USD", "100.10", "5.00"),
                            _acct("ETH", "0")], "has_next": True, "cursor": "c2"},
        "c2": {"accounts": [_acct("BTC", "0.00023456"), _acct("SOL", "9", active=False),
                            _acct("DOGE", "5", deleted_at="2024-01-01T00:00:00Z")],
               "has_next": False, "cursor": ""},
    }  # fmt: skip

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["limit"] == "250"
        return ok(pages[req.url.params.get("cursor")])

    a = adapter(handler)
    bals = await a.fetch_balances()
    await a.close()
    assert [b.asset for b in bals] == ["BTC", "USD"]
    assert bals[0].available == Decimal("0.00123456")
    assert bals[1].total == Decimal("105.10")
    assert all(isinstance(b.available, Decimal) for b in bals)


async def test_balances_refuse_partial_results_on_runaway_pagination() -> None:
    a = adapter(lambda r: ok({"accounts": [], "has_next": True, "cursor": "again"}))
    with pytest.raises(ExchangeError, match="partial"):
        await a.fetch_balances()
    await a.close()


async def test_malformed_balance_rejected() -> None:
    a = adapter(
        lambda r: ok({"accounts": [{"currency": "BTC", "active": True}], "has_next": False})
    )
    with pytest.raises(ExchangeError):
        await a.fetch_balances()
    await a.close()


# --------------------------------------------------------------------- fee tier
async def test_fee_tier_decimal_even_with_json_floats() -> None:
    body = (
        b'{"total_fees": 25.5, "total_volume": 5000.0, "fee_tier": {"pricing_tier": '
        b'"Advanced 1", "maker_fee_rate": "0.004", "taker_fee_rate": "0.006"}}'
    )

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["product_type"] == "SPOT"
        return httpx.Response(200, content=body)

    a = adapter(handler)
    fee = await a.fetch_fee_tier()
    await a.close()
    assert fee.maker_rate == Decimal("0.004") and fee.taker_rate == Decimal("0.006")
    assert fee.tier_name == "Advanced 1"


# ---------------------------------------------------------------- product rules
PRODUCT = {
    "product_id": "BTC-USD", "base_increment": "0.00000001", "quote_increment": "0.01",
    "price_increment": "0.01", "base_min_size": "0.00000001", "base_max_size": "3400",
    "quote_min_size": "1", "quote_max_size": "150000000", "status": "online",
    "trading_disabled": False, "is_disabled": False, "cancel_only": False, "limit_only": False,
    "post_only": False, "product_type": "SPOT", "base_currency_id": "BTC",
    "quote_currency_id": "USD",
}  # fmt: skip


async def test_product_rules_public_endpoint_without_auth() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return ok(PRODUCT)

    cat = CoinbaseProductCatalog(Env.PRODUCTION, transport=httpx.MockTransport(handler))
    rules = await cat.fetch_product_rules("BTC/USD")
    await cat.close()
    assert seen[0].url.path == "/api/v3/brokerage/market/products/BTC-USD"
    assert "authorization" not in seen[0].headers
    assert rules.base_increment == Decimal("0.00000001")
    assert rules.price_increment == Decimal("0.01")
    assert rules.quote_min_size == Decimal("1")
    assert rules.trading_enabled


@pytest.mark.parametrize("override", [{"trading_disabled": True}, {"status": "delisted"}])
async def test_product_rules_flag_disabled_trading(override: dict[str, Any]) -> None:
    cat = CoinbaseProductCatalog(
        Env.PRODUCTION, transport=httpx.MockTransport(lambda r: ok({**PRODUCT, **override}))
    )
    assert not (await cat.fetch_product_rules("BTC/USD")).trading_enabled
    await cat.close()


def test_symbol_mapping() -> None:
    assert to_exchange_symbol("btc/usd") == "BTC-USD"
    with pytest.raises(ValueError):
        to_exchange_symbol("BTCUSD")


# ----------------------------------------------------------------------- errors
@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, ExchangeAuthError), (403, ExchangeAuthError), (400, ExchangeRejected),
     (404, ExchangeRejected)],
)  # fmt: skip
async def test_http_error_mapping(status: int, expected: type[Exception]) -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": "X", "message": "nope"})

    a = adapter(handler)
    with pytest.raises(expected):
        await a.fetch_key_permissions()
    await a.close()
    assert calls == 1  # client errors are not retried


async def test_transient_errors_retried_then_succeed() -> None:
    responses = iter(
        [
            httpx.Response(503),
            httpx.Response(429, headers={"retry-after": "0"}),
            ok({"can_view": True, "can_trade": True, "can_transfer": False}),
        ]
    )
    a = adapter(lambda r: next(responses))
    assert (await a.fetch_key_permissions()).can_trade
    await a.close()


async def test_persistent_outage_raises_unavailable() -> None:
    a = adapter(lambda r: httpx.Response(502))
    with pytest.raises(ExchangeUnavailable):
        await a.fetch_balances()
    await a.close()


async def test_rate_limit_exhaustion() -> None:
    a = adapter(lambda r: httpx.Response(429))
    with pytest.raises(ExchangeRateLimited):
        await a.fetch_balances()
    await a.close()


async def test_timeout_mapped_without_leaking_request() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=req)

    a = adapter(handler)
    with pytest.raises(ExchangeUnavailable) as info:
        await a.fetch_balances()
    await a.close()
    assert "Bearer" not in str(info.value)
    assert info.value.__cause__ is None


# ------------------------------------------------------------- registry / policy
def test_registry() -> None:
    spec = get_spec("coinbase")
    assert spec.default_symbol == "BTC/USD"
    with pytest.raises(UnsupportedExchange):
        get_spec("binance")


def test_spec_normalizes_and_validates_credentials() -> None:
    name, pem = coinbase_test_credentials()
    spec = get_spec("coinbase")
    n_name, n_pem = spec.normalize_credentials(f"  {name} ", pem.replace("\n", "\\n"))
    assert n_name == name and n_pem.startswith("-----BEGIN") and "\\n" not in n_pem
    with pytest.raises(ValueError):
        spec.normalize_credentials("bad", pem)
    assert spec.key_hint(name) == name[-4:]


@pytest.mark.parametrize(
    ("perms", "ok_"),
    [
        (KeyPermissions(True, True, False), True),
        (KeyPermissions(True, True, True), False),  # transfer enabled
        (KeyPermissions(True, True, None), False),  # cannot verify
        (KeyPermissions(True, False, False), False),  # no trade
        (KeyPermissions(False, True, False), False),  # no view
    ],
)
def test_permission_policy(perms: KeyPermissions, ok_: bool) -> None:
    assert assess_permissions(perms).ok is ok_


def test_unrestricted_ip_is_warning_only() -> None:
    a = assess_permissions(KeyPermissions(True, True, False, ip_restricted=False))
    assert a.ok and a.warnings
