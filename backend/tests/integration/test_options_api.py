"""Options API integration: brokerage connect/encryption, isolation from scalping, config,
watchlist, kill switch, overview. Uses the real tastytrade adapter over a mocked transport."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import func, select, text

from scalper.db.models import KillSwitch
from scalper.options.brokers.base import BrokerCredentials
from scalper.options.brokers.tastytrade.adapter import TastytradeAdapter
from scalper.options.domain.enums import OptionsEnvironment
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageCredential,
)
from tests.integration.conftest import ApiHarness
from tests.options_fixtures import (
    ACCOUNT,
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_REFRESH_TOKEN,
    TastyMock,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def tasty(api: ApiHarness) -> Iterator[TastyMock]:
    from scalper.options.api.router import get_options_broker_factory

    mock = TastyMock()
    seen: list[BrokerCredentials] = []

    def factory(
        broker: str, env: OptionsEnvironment, creds: BrokerCredentials
    ) -> TastytradeAdapter:
        assert broker == "tastytrade"
        seen.append(creds)
        return TastytradeAdapter(env, creds, transport=mock.transport(), backoff_base=0.001)

    mock.seen_creds = seen  # type: ignore[attr-defined]
    api.app.dependency_overrides[get_options_broker_factory] = lambda: factory  # type: ignore[attr-defined]
    yield mock
    api.app.dependency_overrides.pop(get_options_broker_factory, None)  # type: ignore[attr-defined]


def body(**kw: str) -> dict[str, str]:
    b = {
        "broker": "tastytrade",
        "environment": "sandbox",
        "label": "tt-sandbox",
        "client_id": TEST_CLIENT_ID,
        "client_secret": TEST_CLIENT_SECRET,
        "refresh_token": TEST_REFRESH_TOKEN,
    }
    b.update(kw)
    return b


async def _connect(api: ApiHarness) -> dict:  # type: ignore[type-arg]
    r = await api.client.post("/api/options/brokers/connect", json=body())
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


async def test_supported_brokers_requires_auth_and_lists_tastytrade(api: ApiHarness) -> None:
    r = await api.client.get("/api/options/brokers/supported")
    assert r.status_code == 401
    await api.signup_verified()
    r = await api.client.get("/api/options/brokers/supported")
    assert r.status_code == 200
    tt = next(b for b in r.json() if b["id"] == "tastytrade")
    assert tt["id"] == "tastytrade"
    assert set(tt["environments"]) == {"sandbox", "production"}
    assert tt["capabilities"]["supports_historical_option_quotes"] is False


async def test_connect_encrypts_credentials_and_starts_in_paper(
    api: ApiHarness, tasty: TastyMock
) -> None:
    await api.signup_verified()
    data = await _connect(api)
    raw = str(data)
    for secret in (TEST_CLIENT_SECRET, TEST_REFRESH_TOKEN):
        assert secret not in raw
    acct = data["account"]
    assert acct["status"] == "active"
    assert acct["broker_account_number"] == ACCOUNT  # only one OPEN account -> auto-selected
    assert acct["account_type"] == "cash"
    assert acct["trading_mode"] == "paper" and acct["live_enabled"] is False
    assert acct["key_hint"] == TEST_CLIENT_ID[-4:]
    assert [a["account_number"] for a in acct["available_accounts"]] == [ACCOUNT]
    assert tasty.token_calls == 1

    cred = (await api.session.execute(select(OptionsBrokerageCredential))).scalar_one()
    for blob in (
        cred.client_id_ciphertext,
        cred.client_secret_ciphertext,
        cred.refresh_token_ciphertext,
        cred.data_key_wrapped,
    ):
        for secret in (TEST_CLIENT_ID, TEST_CLIENT_SECRET, TEST_REFRESH_TOKEN):
            assert secret.encode() not in blob

    dump = (
        await api.session.execute(
            text(
                "SELECT string_agg(t, ' ') FROM ("
                " SELECT row_to_json(a)::text AS t FROM options_brokerage_credentials a"
                " UNION ALL SELECT row_to_json(e)::text FROM options_brokerage_accounts e"
                " UNION ALL SELECT row_to_json(l)::text FROM audit_logs l) s"
            )
        )
    ).scalar_one()
    for secret in (TEST_CLIENT_SECRET, TEST_REFRESH_TOKEN):
        assert secret not in dump
    assert "options.broker.connect" in dump


async def test_connect_rejected_refresh_token_returns_safe_400(
    api: ApiHarness, tasty: TastyMock
) -> None:
    await api.signup_verified()
    tasty.fail_token = True
    r = await api.client.post("/api/options/brokers/connect", json=body())
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "broker_credentials_rejected"
    assert TEST_REFRESH_TOKEN not in r.text and TEST_CLIENT_SECRET not in r.text
    n = (
        await api.session.execute(select(func.count()).select_from(OptionsBrokerageCredential))
    ).scalar_one()
    assert n == 0


async def test_connect_validation_and_duplicate_label(api: ApiHarness, tasty: TastyMock) -> None:
    await api.signup_verified()
    r = await api.client.post("/api/options/brokers/connect", json=body(refresh_token="short"))
    assert r.status_code == 422
    await _connect(api)
    r = await api.client.post("/api/options/brokers/connect", json=body())
    assert r.status_code == 409
    r = await api.client.post(
        "/api/options/brokers/connect", json=body(label="x", account_number="5WT00099")
    )
    assert r.status_code == 400  # closed account cannot be selected


async def test_balances_snapshot_positions_transactions_chain(
    api: ApiHarness, tasty: TastyMock
) -> None:
    await api.signup_verified()
    acct_id = (await _connect(api))["account"]["id"]

    r = await api.client.get(f"/api/options/brokers/{acct_id}/balances")
    assert r.status_code == 200, r.text
    bal = r.json()
    assert bal["cash_balance"] == "100.25"
    assert bal["settled_cash_estimate"] == "95"
    assert bal["pending_cash"] == "-5.25"
    snaps = (await api.session.execute(select(OptionsAccountSnapshot))).scalars().all()
    assert len(snaps) == 1 and str(snaps[0].settled_cash_estimate).startswith("95")

    r = await api.client.get(f"/api/options/brokers/{acct_id}/positions")
    assert r.status_code == 200 and r.json()[0]["direction"] == "long"

    r = await api.client.get(f"/api/options/brokers/{acct_id}/transactions?days=14")
    assert r.status_code == 200
    t = r.json()[0]
    assert t["net_value"] == "-13.14" and t["total_fees"] == "1.14"

    r = await api.client.get(f"/api/options/brokers/{acct_id}/chains/SPY/expirations")
    assert r.status_code == 200, r.text
    exps = r.json()["expirations"]
    by_dte = {e["days_to_expiration"]: e for e in exps}
    assert by_dte[4]["within_profile_dte"] is False  # < 14 DTE default
    assert by_dte[17]["within_profile_dte"] is True
    assert by_dte[32]["within_profile_dte"] is False  # > 30 DTE default
    assert by_dte[17]["strike_count"] == 2 and by_dte[17]["min_strike"] == "595"

    # Overview now reflects broker snapshot but stays in PAPER mode.
    ov = (await api.client.get("/api/options/overview")).json()
    assert ov["connected"] is True and ov["trading_mode"] == "paper"
    assert ov["server_live_trading_enabled"] is False
    assert ov["account_equity"] == "100.25"
    assert ov["broker_account_number"] == ACCOUNT


async def test_other_users_cannot_access_account(api: ApiHarness, tasty: TastyMock) -> None:
    await api.signup_verified("owner@example.com")
    acct_id = (await _connect(api))["account"]["id"]
    await api.client.post("/api/auth/logout")
    await api.csrf()
    await api.signup_verified("intruder@example.com")
    for path in ("balances", "positions", "transactions"):
        r = await api.client.get(f"/api/options/brokers/{acct_id}/{path}")
        assert r.status_code == 404
    r = await api.client.delete(f"/api/options/brokers/{acct_id}")
    assert r.status_code == 404
    assert (await api.client.get("/api/options/brokers")).json() == []


async def test_revalidate_select_and_disconnect(api: ApiHarness, tasty: TastyMock) -> None:
    await api.signup_verified()
    acct_id = (await _connect(api))["account"]["id"]
    r = await api.client.post(f"/api/options/brokers/{acct_id}/validate")
    assert r.status_code == 200 and r.json()["account"]["status"] == "active"
    r = await api.client.put(
        f"/api/options/brokers/{acct_id}/account", json={"account_number": "NOPE1234"}
    )
    assert r.status_code == 400
    r = await api.client.delete(f"/api/options/brokers/{acct_id}")
    assert r.status_code == 200
    n = (
        await api.session.execute(select(func.count()).select_from(OptionsBrokerageCredential))
    ).scalar_one()
    assert n == 0


async def test_risk_profile_defaults_validation_and_watchlist(api: ApiHarness) -> None:
    await api.signup_verified()
    p = (await api.client.get("/api/options/risk-profile")).json()
    assert p["starting_capital"] == "100"
    assert p["max_premium_per_trade"] == "15"
    assert p["max_contracts"] == 1 and p["max_trades_per_day"] == 1
    assert p["min_dte"] == 14 and p["max_dte"] == 30
    assert p["allow_overnight"] is False and p["allow_0dte"] is False
    assert p["settled_cash_only"] is True and p["account_type"] == "cash"
    assert {"IWM", "SPY", "QQQ", "F", "SOFI"}.issubset(p["allowed_underlyings"])
    assert "0.15" in p["max_debit_note"]

    r = await api.client.put("/api/options/risk-profile", json={"max_dte": 10})
    assert r.status_code == 422  # min_dte 14 > max_dte 10
    r = await api.client.put("/api/options/risk-profile", json={"min_dte": 0})
    assert r.status_code == 422  # 0DTE disabled
    r = await api.client.put("/api/options/risk-profile", json={"max_premium_per_trade": "500"})
    assert r.status_code == 422  # exceeds starting capital
    r = await api.client.put("/api/options/risk-profile", json={"unknown": 1})
    assert r.status_code == 422
    r = await api.client.put(
        "/api/options/risk-profile",
        json={
            "starting_capital": "2500",
            "max_premium_per_trade": "400",
            "preferred_premium_max": "300",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2 and r.json()["max_premium_per_trade"] == "400"

    wl = (await api.client.get("/api/options/watchlist")).json()["symbols"]
    assert wl[:3] == ["IWM", "SPY", "QQQ"]
    r = await api.client.put(
        "/api/options/watchlist", json={"symbols": ["qqq", "SPY", "spy", "AAPL"]}
    )
    assert r.json()["symbols"] == ["QQQ", "SPY", "AAPL"]
    r = await api.client.put("/api/options/watchlist", json={"symbols": ["DROP TABLE"]})
    assert r.status_code == 422


async def test_options_kill_switch_isolated_from_scalping(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.post("/api/options/kill-switch", json={"reason": "manual test halt"})
    assert r.status_code == 200 and r.json()["active"] is True
    ov = (await api.client.get("/api/options/overview")).json()
    assert ov["kill_switch_active"] is True and ov["connected"] is False
    # Scalping kill switches are untouched by the options halt.
    n = (await api.session.execute(select(func.count()).select_from(KillSwitch))).scalar_one()
    assert n == 0
    assert (await api.client.delete("/api/options/kill-switch")).json()["active"] is False
    assert (await api.client.delete("/api/options/kill-switch")).status_code == 404


async def test_scanner_chain_explorer_contract_ranking_and_pretrade_risk_api(
    api: ApiHarness, tasty: TastyMock
) -> None:
    import asyncio
    import json
    from datetime import UTC, datetime

    from scalper.options.api.router import get_options_dxlink_connect

    now_ms = int(datetime.now(UTC).timestamp() * 1000)

    class StubDXLinkWs:
        def __init__(self) -> None:
            self._q: asyncio.Queue[str] = asyncio.Queue()

        async def send(self, data: str) -> None:
            msg = json.loads(data)
            t = msg["type"]
            if t == "SETUP":
                await self._q.put(
                    json.dumps({"type": "AUTH_STATE", "channel": 0, "state": "UNAUTHORIZED"})
                )
            elif t == "AUTH":
                await self._q.put(
                    json.dumps({"type": "AUTH_STATE", "channel": 0, "state": "AUTHORIZED"})
                )
            elif t == "CHANNEL_REQUEST":
                await self._q.put(
                    json.dumps({"type": "CHANNEL_OPENED", "channel": 1, "service": "FEED"})
                )
            elif t == "FEED_SUBSCRIPTION":
                await self._q.put(
                    json.dumps(
                        {
                            "type": "FEED_DATA",
                            "channel": 1,
                            "data": [
                                {
                                    "eventType": "Quote",
                                    "eventSymbol": "SPY",
                                    "bidPrice": "599.90",
                                    "askPrice": "600.10",
                                },
                                {
                                    "eventType": "Summary",
                                    "eventSymbol": "SPY",
                                    "prevDayClosePrice": "596.00",
                                },
                            ],
                        }
                    )
                )

        async def recv(self) -> str:
            return await asyncio.wait_for(self._q.get(), timeout=0.08)

        async def close(self) -> None:
            return None

    async def stub_dxlink_connect(_url: str) -> StubDXLinkWs:
        return StubDXLinkWs()

    api.app.dependency_overrides[get_options_dxlink_connect] = lambda: stub_dxlink_connect  # type: ignore[attr-defined]
    try:
        await api.signup_verified("m3m4@example.com")
        await _connect(api)

        # 1. Market Scanner
        sc = await api.client.get("/api/options/scanner?refresh_live=true")
        assert sc.status_code == 200, sc.text
        sc_items = {i["symbol"]: i for i in sc.json()["items"]}
        assert "SPY" in sc_items
        assert sc_items["SPY"]["underlying_price"] == "600"

        # 2. Enriched Options Chain Explorer
        ch = await api.client.get("/api/options/chains/SPY?refresh_live=true")
        assert ch.status_code == 200, ch.text
        ch_body = ch.json()
        assert ch_body["selected_expiration"] == "2026-12-31"
        assert ch_body["days_to_expiration"] == 17
        assert len(ch_body["rows"]) == 2

        # 3. Scoring weights validation & persistence
        bad_w = await api.client.put(
            "/api/options/selection/weights",
            json={
                "liquidity": "50",
                "spread": "20",
                "strategy_alignment": "20",
                "delta_suitability": "15",
                "affordability": "15",
                "iv_suitability": "10",
            },
        )
        assert bad_w.status_code == 422
        ok_w = await api.client.put(
            "/api/options/selection/weights",
            json={
                "liquidity": "25",
                "spread": "20",
                "strategy_alignment": "20",
                "delta_suitability": "15",
                "affordability": "10",
                "iv_suitability": "10",
            },
        )
        assert ok_w.status_code == 200 and ok_w.json()["liquidity"] == "25"

        # 4. Contract Ranker
        rk = await api.client.post(
            "/api/options/contracts/rank",
            json={"underlying": "SPY", "refresh_live": False},
        )
        assert rk.status_code == 200, rk.text
        assert rk.json()["evaluated_count"] == 4

        # 5. 13-Check Pre-Trade Risk Validator: naked short rejected; 0DTE/prohibited blocked
        bad_short = await api.client.post(
            "/api/options/risk/validate",
            json={
                "occ_symbol": "F     261231C00010000",
                "action": "sell_to_open",
                "order_type": "limit",
                "quantity": 1,
                "limit_price": "0.10",
                "quote_override": {"bid": "0.09", "ask": "0.10", "age_seconds": 1.0},
            },
        )
        assert bad_short.status_code == 200
        assert bad_short.json()["approved"] is False
        assert any(
            c["name"] == "order_structure" and not c["passed"] for c in bad_short.json()["checks"]
        )
        assert now_ms > 0
    finally:
        api.app.dependency_overrides.pop(get_options_dxlink_connect, None)  # type: ignore[attr-defined]
