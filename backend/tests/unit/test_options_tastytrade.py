"""Unit tests: OCC parsing, tastytrade OAuth/session handling, REST client safety, parsing."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from scalper.options.brokers.base import (
    BrokerAuthError,
    BrokerCredentials,
    BrokerError,
    BrokerUnavailable,
)
from scalper.options.brokers.registry import get_broker_spec, list_broker_specs
from scalper.options.brokers.tastytrade.adapter import TastytradeAdapter, validate_account_number
from scalper.options.brokers.tastytrade.client import USER_AGENT, TastytradeClient
from scalper.options.brokers.tastytrade.spec import normalize_tastytrade_credentials
from scalper.options.domain.enums import OptionRight, OptionsAccountType, OptionsEnvironment
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from tests.options_fixtures import (
    ACCOUNT,
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_REFRESH_TOKEN,
    TastyMock,
)

CREDS = BrokerCredentials(TEST_CLIENT_ID, TEST_CLIENT_SECRET, TEST_REFRESH_TOKEN)


def _adapter(
    mock: TastyMock, env: OptionsEnvironment = OptionsEnvironment.SANDBOX
) -> TastytradeAdapter:
    return TastytradeAdapter(env, CREDS, transport=mock.transport(), backoff_base=0.001)


# ------------------------------------------------------------------- OCC


def test_occ_parse_padded_and_compact_roundtrip() -> None:
    s = OccSymbol.parse("SPY   260619C00550000")
    assert s.root == "SPY"
    assert s.expiration == date(2026, 6, 19)
    assert s.right is OptionRight.CALL
    assert s.strike == Decimal("550")
    assert s.padded() == "SPY   260619C00550000"
    assert s.compact() == "SPY260619C00550000"

    p = OccSymbol.parse("f260116p00012500")
    assert p.root == "F" and p.right is OptionRight.PUT and p.strike == Decimal("12.5")
    assert p.padded() == "F     260116P00012500"
    assert p.days_to_expiration(date(2026, 1, 1)) == 15


@pytest.mark.parametrize(
    "bad", ["", "SPY", "SPY   261340C00550000", "SPY   260619X00550000", "SPY   260619C00000000"]
)
def test_occ_rejects_invalid(bad: str) -> None:
    with pytest.raises(InvalidOccSymbol):
        OccSymbol.parse(bad)


# ------------------------------------------------------------- credentials


def test_credential_normalization_and_registry() -> None:
    c = normalize_tastytrade_credentials(
        f"  {TEST_CLIENT_ID} ", f" {TEST_CLIENT_SECRET}\n", TEST_REFRESH_TOKEN
    )
    assert c.client_id == TEST_CLIENT_ID and c.client_secret == TEST_CLIENT_SECRET
    with pytest.raises(ValueError, match="client ID"):
        normalize_tastytrade_credentials("bad id!", TEST_CLIENT_SECRET, TEST_REFRESH_TOKEN)
    with pytest.raises(ValueError, match="client secret"):
        normalize_tastytrade_credentials(TEST_CLIENT_ID, "short", TEST_REFRESH_TOKEN)
    with pytest.raises(ValueError, match="refresh token"):
        normalize_tastytrade_credentials(TEST_CLIENT_ID, TEST_CLIENT_SECRET, "has space " * 3)

    spec = get_broker_spec("tastytrade")
    assert "tastytrade" in [s.id for s in list_broker_specs()]
    assert spec.environments == {OptionsEnvironment.SANDBOX, OptionsEnvironment.PRODUCTION}
    assert spec.capabilities.supports_order_dry_run is True
    assert spec.capabilities.supports_historical_option_quotes is False
    assert spec.capabilities.allowed_option_strategies == ("long_call", "long_put")
    assert {f.name for f in spec.credential_fields} == {
        "client_id",
        "client_secret",
        "refresh_token",
    }


def test_environment_base_urls() -> None:
    assert (
        TastytradeClient(OptionsEnvironment.SANDBOX, CREDS).base_url
        == "https://api.cert.tastyworks.com"
    )
    assert (
        TastytradeClient(OptionsEnvironment.PRODUCTION, CREDS).base_url
        == "https://api.tastyworks.com"
    )


# ------------------------------------------------------- OAuth / session


async def test_oauth_refresh_token_grant_caching_user_agent_and_bearer() -> None:
    mock = TastyMock()
    adapter = _adapter(mock)
    try:
        await adapter.list_accounts()
        await adapter.get_balances(ACCOUNT)
        assert mock.token_calls == 1, "access token must be cached between calls"
        assert mock.token_bodies[0] == {
            "grant_type": "refresh_token",
            "refresh_token": TEST_REFRESH_TOKEN,
            "client_id": TEST_CLIENT_ID,
            "client_secret": TEST_CLIENT_SECRET,
        }
        for req in mock.requests:
            assert req.headers["User-Agent"] == USER_AGENT
            assert "/" in USER_AGENT
            if req.url.path != "/oauth/token":
                assert req.headers["Authorization"].startswith("Bearer test-access-token")
                assert TEST_REFRESH_TOKEN not in str(req.headers)
                assert TEST_CLIENT_SECRET not in str(req.headers)
    finally:
        await adapter.close()


async def test_access_token_renewed_before_expiry() -> None:
    mock = TastyMock(expires_in=30)  # within REFRESH_SKEW -> always considered near expiry
    adapter = _adapter(mock)
    try:
        await adapter.list_accounts()
        await adapter.list_accounts()
        assert mock.token_calls == 2
    finally:
        await adapter.close()


async def test_expired_session_401_renews_once_and_replays() -> None:
    mock = TastyMock(force_401_once_on={"/customers/me/accounts"})
    adapter = _adapter(mock)
    try:
        accounts = await adapter.list_accounts()
        assert accounts[0].account_number == ACCOUNT
        assert mock.token_calls == 2
    finally:
        await adapter.close()


async def test_rejected_refresh_token_raises_safe_auth_error() -> None:
    mock = TastyMock(fail_token=True)
    adapter = _adapter(mock)
    try:
        with pytest.raises(BrokerAuthError) as exc_info:
            await adapter.list_accounts()
        msg = str(exc_info.value)
        assert TEST_REFRESH_TOKEN not in msg and TEST_CLIENT_SECRET not in msg
    finally:
        await adapter.close()


async def test_rotated_refresh_token_is_captured() -> None:
    mock = TastyMock(rotate_refresh="rotated-refresh-token-0123456789abcdef")
    adapter = _adapter(mock)
    try:
        await adapter.list_accounts()
        assert adapter.rotated_refresh_token() == "rotated-refresh-token-0123456789abcdef"
    finally:
        await adapter.close()


# ------------------------------------------------------ retry semantics


async def test_get_retries_transient_5xx_then_succeeds() -> None:
    mock = TastyMock(fail_5xx_times={f"/accounts/{ACCOUNT}/positions": 2})
    adapter = _adapter(mock)
    try:
        positions = await adapter.get_positions(ACCOUNT)
        assert len(positions) == 1
        hits = [r for r in mock.requests if r.url.path.endswith("/positions")]
        assert len(hits) == 3
    finally:
        await adapter.close()


async def test_get_gives_up_after_max_attempts() -> None:
    mock = TastyMock(fail_5xx_times={f"/accounts/{ACCOUNT}/positions": 10})
    adapter = _adapter(mock)
    try:
        with pytest.raises(BrokerUnavailable):
            await adapter.get_positions(ACCOUNT)
    finally:
        await adapter.close()


async def test_post_is_never_retried_on_5xx() -> None:
    mock = TastyMock(post_5xx=True)
    client = TastytradeClient(
        OptionsEnvironment.SANDBOX, CREDS, transport=mock.transport(), backoff_base=0.001
    )
    try:
        with pytest.raises(BrokerUnavailable):
            await client.post(f"/accounts/{ACCOUNT}/orders/dry-run", {"order-type": "Limit"})
        posts = [r for r in mock.requests if r.method == "POST" and r.url.path != "/oauth/token"]
        assert len(posts) == 1
    finally:
        await client.close()


async def test_network_timeout_maps_to_unavailable() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 900})
        raise httpx.ReadTimeout("slow", request=request)

    adapter = TastytradeAdapter(
        OptionsEnvironment.SANDBOX, CREDS, transport=httpx.MockTransport(boom), backoff_base=0.001
    )
    try:
        with pytest.raises(BrokerUnavailable, match="timeout"):
            await adapter.list_accounts()
    finally:
        await adapter.close()


# ------------------------------------------------------------- parsing


async def test_parses_accounts_balances_positions_chain_contract_transactions_token() -> None:
    mock = TastyMock()
    adapter = _adapter(mock)
    try:
        accts = await adapter.list_accounts()
        assert [a.account_number for a in accts] == [ACCOUNT, "5WT00099"]
        assert accts[0].account_type is OptionsAccountType.CASH and not accts[0].is_closed
        assert accts[1].is_closed

        bal = await adapter.get_balances(ACCOUNT)
        assert bal.cash_balance == Decimal("100.25")
        assert bal.pending_cash == Decimal("-5.25")
        assert bal.settled_cash_estimate == Decimal("95.00")
        assert isinstance(bal.derivative_buying_power, Decimal)

        pos = (await adapter.get_positions(ACCOUNT))[0]
        assert pos.direction == "long" and pos.multiplier == Decimal("100")
        assert pos.average_open_price == Decimal("0.12")

        chain = await adapter.get_option_chain("spy")
        assert chain.underlying_symbol == "SPY" and chain.shares_per_contract == 100
        assert [e.expiration for e in chain.expirations] == sorted(
            e.expiration for e in chain.expirations
        )
        dec31 = next(e for e in chain.expirations if e.days_to_expiration == 17)
        assert [s.strike for s in dec31.strikes] == [Decimal("595.0"), Decimal("605.0")]

        contract = await adapter.get_option_contract("SPY   261231C00600000")
        assert contract.right is OptionRight.CALL and contract.strike == Decimal("600.0")
        assert contract.shares_per_contract == 100 and contract.active
        contract_req = next(
            r for r in mock.requests if r.url.path.startswith("/instruments/equity-options/")
        )
        assert "%20" in str(contract_req.url), "OCC symbol must be URL-encoded"

        txns = await adapter.get_transactions(
            ACCOUNT, start=date(2026, 12, 1), end=date(2026, 12, 14)
        )
        t = txns[0]
        assert t.net_value == Decimal("-13.14")
        assert t.total_fees == Decimal("1.14")

        tok = await adapter.get_quote_stream_token()
        assert tok.websocket_url.startswith("wss://")
    finally:
        await adapter.close()


@pytest.mark.parametrize("bad", ["../../etc", "5WT 0001", "", "a" * 40])
def test_account_number_path_injection_rejected(bad: str) -> None:
    with pytest.raises(BrokerError):
        validate_account_number(bad)


async def test_rejects_invalid_underlying_without_network() -> None:
    mock = TastyMock()
    adapter = _adapter(mock)
    try:
        with pytest.raises(BrokerError):
            await adapter.get_option_chain("../x")
        assert mock.requests == []
    finally:
        await adapter.close()


async def test_token_503_sandbox_disabled_surfaces_actionable_app_error() -> None:
    """When ``api.cert.tastyworks.com/oauth/token`` returns ``HTTP 503 Sandbox disabled``,
    ``TastytradeTokenManager`` and ``map_broker_error`` must surface the upstream reason
    without leaking credentials."""
    import httpx

    from scalper.options.brokers.base import BrokerCredentials, BrokerUnavailable
    from scalper.options.domain.enums import OptionsEnvironment
    from scalper.options.services.brokerage import map_broker_error

    def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Sandbox disabled")

    adapter = TastytradeAdapter(
        OptionsEnvironment.SANDBOX,
        BrokerCredentials("cid-test", "csec-test", "rtok-test"),
        transport=httpx.MockTransport(_handler),
    )
    try:
        with pytest.raises(BrokerUnavailable) as exc_info:
            await adapter.get_quote_stream_token()
        assert "HTTP 503 (Sandbox disabled)" in str(exc_info.value)
        mapped = map_broker_error(exc_info.value)
        assert mapped.status_code == 503
        assert "Sandbox disabled" in mapped.message
        assert "rtok-test" not in mapped.message
    finally:
        await adapter.close()
