"""Exchange account connection, credential encryption and exposure tests (Coinbase)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text

from scalper.db.models import ApiCredential, AuditLog, Bot, ExchangeAccount, ExchangeBalanceSnapshot
from scalper.domain.enums import BotStatus, ExchangeAccountStatus, TradingMode
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeUnavailable,
    KeyPermissions,
)
from tests.fakes import coinbase_test_credentials
from tests.integration.conftest import STRATEGY_ID, ApiHarness

pytestmark = pytest.mark.integration

API_KEY, API_SECRET = coinbase_test_credentials()
SECRET_BODY = API_SECRET.splitlines()[1]  # a distinctive line of the PEM body


def connect_body(**kw: str) -> dict[str, str]:
    body = {"exchange": "coinbase", "environment": "production", "label": "main",
            "api_key": API_KEY, "api_secret": API_SECRET}  # fmt: skip
    body.update(kw)
    return body


async def connect(api: ApiHarness, **kw: str) -> dict:  # type: ignore[type-arg]
    r = await api.client.post("/api/exchanges/connect", json=connect_body(**kw))
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


async def test_supported_exchanges_lists_coinbase_with_instructions(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.get("/api/exchanges/supported")
    assert r.status_code == 200
    by_id = {x["id"]: x for x in r.json()}
    assert {"coinbase", "alpaca"}.issubset(by_id)
    cb = by_id["coinbase"]
    assert cb["id"] == "coinbase" and cb["default_symbol"] == "BTC/USD"
    assert cb["environments"] == ["production"]
    assert any("Do NOT enable TRANSFER" in s for s in cb["setup_instructions"])
    alp = by_id["alpaca"]
    assert alp["default_symbol"] == "SPY/USD"
    assert set(alp["environments"]) == {"sandbox", "production"}
    assert alp["capabilities"]["venue_category"] == "securities_broker"


async def test_connect_requires_verified_email(api: ApiHarness) -> None:
    await api.register()
    await api.login()
    r = await api.client.post("/api/exchanges/connect", json=connect_body())
    assert r.status_code == 403 and r.json()["error"]["code"] == "email_not_verified"


async def test_connect_encrypts_and_never_exposes_secret(api: ApiHarness) -> None:
    await api.signup_verified()
    body = await connect(api)
    raw = str(body)
    assert SECRET_BODY not in raw and API_KEY not in raw
    acct = body["account"]
    assert acct["key_hint"] == API_KEY[-4:]
    assert acct["transfer_enabled"] is False and acct["can_trade"] is True
    assert acct["portfolio_id"] == "pf-123"
    assert acct["fee_tier"] == {
        "maker_rate": "0.004",
        "taker_rate": "0.006",
        "tier_name": "Advanced 1",
    }
    assert "Transfer/withdraw permission must be DISABLED" in body["security_notice"]

    # The adapter received the normalised plaintext credentials; adapters were closed.
    assert api.exchange.calls[-1][2] == API_KEY
    assert api.exchange.calls[-1][3].strip() == API_SECRET.strip()
    assert all(a.closed for a in api.exchange.adapters)

    cred = (await api.session.execute(select(ApiCredential))).scalar_one()
    for blob in (cred.key_ciphertext, cred.secret_ciphertext, cred.data_key_wrapped):
        assert SECRET_BODY.encode() not in blob and API_KEY.encode() not in blob

    dump = (
        await api.session.execute(
            text(
                "SELECT string_agg(t, ' ') FROM ("
                " SELECT row_to_json(a)::text AS t FROM api_credentials a"
                " UNION ALL SELECT row_to_json(e)::text FROM exchange_accounts e"
                " UNION ALL SELECT row_to_json(l)::text FROM audit_logs l) s"
            )
        )
    ).scalar_one()
    assert SECRET_BODY not in dump and API_KEY not in dump

    plain = api.keyring.open_record(
        acct["id"], cred.data_key_wrapped, cred.master_key_version,
        {"api_key": cred.key_ciphertext, "api_secret": cred.secret_ciphertext},
    )  # fmt: skip
    assert plain["api_key"] == API_KEY and plain["api_secret"].strip() == API_SECRET.strip()


async def test_malformed_private_key_rejected_before_contacting_exchange(api: ApiHarness) -> None:
    await api.signup_verified()
    bad = "-----BEGIN EC PRIVATE KEY-----\nNOTAKEYATALL1234567890\n-----END EC PRIVATE KEY-----"
    r = await api.client.post("/api/exchanges/connect", json=connect_body(api_secret=bad))
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_credentials_format"
    assert "NOTAKEYATALL" not in r.text
    assert api.exchange.calls == []


async def test_malformed_key_name_rejected(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.post("/api/exchanges/connect", json=connect_body(api_key="not-a-cdp-key"))
    assert r.status_code == 422


async def test_unsupported_exchange_and_environment(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.post("/api/exchanges/connect", json=connect_body(exchange="binance"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_exchange"
    r = await api.client.post("/api/exchanges/connect", json=connect_body(environment="sandbox"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_environment"


@pytest.mark.parametrize(
    ("perms", "fragment"),
    [
        (KeyPermissions(True, True, True), "TRANSFER"),
        (KeyPermissions(True, True, None), "verify"),
        (KeyPermissions(True, False, False), "TRADE"),
        (KeyPermissions(False, True, False), "VIEW"),
    ],
)
async def test_unsafe_or_insufficient_keys_rejected(
    api: ApiHarness, perms: KeyPermissions, fragment: str
) -> None:
    await api.signup_verified()
    api.exchange.perms = perms
    r = await api.client.post("/api/exchanges/connect", json=connect_body())
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "insufficient_or_unsafe_permissions"
    assert fragment in r.json()["error"]["message"]
    assert (await api.session.execute(select(ApiCredential))).first() is None


async def test_fee_tier_failure_is_a_warning(api: ApiHarness) -> None:
    await api.signup_verified()
    api.exchange.raise_on_fee = ExchangeUnavailable("x")
    body = await connect(api)
    assert body["account"]["fee_tier"] is None
    assert any("fee tier" in w for w in body["warnings"])


async def test_rejected_credentials(api: ApiHarness) -> None:
    await api.signup_verified()
    api.exchange.raise_on_permissions = ExchangeAuthError("bad")
    r = await api.client.post("/api/exchanges/connect", json=connect_body())
    assert r.status_code == 400 and r.json()["error"]["code"] == "credentials_rejected"


async def test_exchange_downtime(api: ApiHarness) -> None:
    await api.signup_verified()
    api.exchange.raise_on_permissions = ExchangeUnavailable("timeout")
    r = await api.client.post("/api/exchanges/connect", json=connect_body())
    assert r.status_code == 503


async def test_duplicate_label_conflict(api: ApiHarness) -> None:
    await api.signup_verified()
    await connect(api)
    r = await api.client.post("/api/exchanges/connect", json=connect_body())
    assert r.status_code == 409


async def test_balances_come_from_exchange_and_are_snapshotted(api: ApiHarness) -> None:
    await api.signup_verified()
    acct = (await connect(api))["account"]
    r = await api.client.get(f"/api/exchanges/{acct['id']}/balances")
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "exchange"
    bals = {b["asset"]: b for b in body["balances"]}
    assert bals["BTC"]["available"] == "0.00123456"
    assert bals["USD"]["total"] == "10012.5"  # fixed-point, trailing zeros dropped
    snaps = (await api.session.execute(select(ExchangeBalanceSnapshot))).scalars().all()
    assert {s.asset for s in snaps} == {"BTC", "USD"}
    assert len({s.fetched_at for s in snaps}) == 1


async def test_balances_with_revoked_exchange_key_marks_invalid(api: ApiHarness) -> None:
    await api.signup_verified()
    acct = (await connect(api))["account"]
    api.exchange.raise_on_balances = ExchangeAuthError("revoked on exchange")
    r = await api.client.get(f"/api/exchanges/{acct['id']}/balances")
    assert r.status_code == 400
    api.session.expire_all()
    row = await api.session.get(ExchangeAccount, uuid.UUID(acct["id"]))
    assert row is not None and row.status is ExchangeAccountStatus.INVALID


async def test_other_users_cannot_access_account(api: ApiHarness) -> None:
    await api.signup_verified("alice@example.com")
    acct = (await connect(api))["account"]
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("bob@example.com")
    assert (await api.client.get("/api/exchanges")).json() == []
    assert (await api.client.get(f"/api/exchanges/{acct['id']}/balances")).status_code == 404
    assert (await api.client.delete(f"/api/exchanges/{acct['id']}")).status_code == 404
    assert (await api.client.post(f"/api/exchanges/{acct['id']}/validate")).status_code == 404


async def test_disconnect_crypto_shreds_credentials(api: ApiHarness) -> None:
    await api.signup_verified()
    acct = (await connect(api))["account"]
    r = await api.client.delete(f"/api/exchanges/{acct['id']}")
    assert r.status_code == 200
    assert "delete this API key on the exchange" in r.json()["next_step"]
    api.session.expire_all()
    cred = (await api.session.execute(select(ApiCredential))).scalar_one()
    assert cred.key_ciphertext == b"" and cred.secret_ciphertext == b""
    assert cred.data_key_wrapped == b"" and cred.revoked_at is not None
    assert (await api.client.get("/api/exchanges")).json() == []
    assert (await api.client.get(f"/api/exchanges/{acct['id']}/balances")).status_code == 404
    actions = (await api.session.execute(select(AuditLog.action))).scalars().all()
    assert "exchange_disconnected" in actions
    await connect(api)  # same label reusable after revocation


async def test_disconnect_blocked_while_bot_running(api: ApiHarness) -> None:
    await api.signup_verified()
    acct = (await connect(api))["account"]
    user_id = (await api.client.get("/api/users/me")).json()["id"]
    api.session.add(
        Bot(
            user_id=uuid.UUID(user_id), strategy_id=uuid.UUID(STRATEGY_ID),
            exchange_account_id=uuid.UUID(acct["id"]), name="sandbox bot",
            mode=TradingMode.SANDBOX, status=BotStatus.RUNNING,
        )
    )  # fmt: skip
    await api.session.flush()
    r = await api.client.delete(f"/api/exchanges/{acct['id']}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "account_in_use"


async def test_revalidate_detects_newly_enabled_transfer(api: ApiHarness) -> None:
    await api.signup_verified()
    acct = (await connect(api))["account"]
    api.exchange.perms = KeyPermissions(True, True, True, "pf-123")
    r = await api.client.post(f"/api/exchanges/{acct['id']}/validate")
    assert r.status_code == 400
    listing = (await api.client.get("/api/exchanges")).json()
    assert listing[0]["status"] == "invalid" and listing[0]["transfer_enabled"] is True
    assert (await api.client.get(f"/api/exchanges/{acct['id']}/balances")).status_code == 409
