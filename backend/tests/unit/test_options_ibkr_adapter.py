"""Unit tests for the Interactive Brokers (IBKR) Client Portal Web API options adapter."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest

from scalper.options.brokers.base import (
    BrokerAuthError,
    BrokerError,
    BrokerRejected,
    BrokerUnavailable,
)
from scalper.options.brokers.ibkr.adapter import (
    IbkrAdapter,
    build_ibkr_option_order_ticket,
    parse_occ_from_ibkr_fields,
)
from scalper.options.brokers.ibkr.client import normalize_ibkr_gateway_url
from scalper.options.brokers.ibkr.spec import normalize_ibkr_credentials
from scalper.options.brokers.registry import (
    build_broker_adapter,
    get_broker_spec,
    list_broker_specs,
)
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsTimeInForce,
)
from scalper.options.domain.occ import OccSymbol
from scalper.options.marketdata.quotes import OptionsQuoteCache


class IbkrMockServer:
    def __init__(self) -> None:
        self.expected_token = "ibkr-test-bearer-token-7777"
        self.authed = True
        self.allow_ssodh_reinit = True
        self.get_failures_left = 0
        self.fail_post_503 = False
        self.post_order_calls = 0
        self.snapshot_calls = 0
        self.require_preflight_snapshot = False
        self.require_order_reply = False
        self.unsafe_order_reply = False
        self.order_status = "Submitted"
        self.order_price = "0.12"
        self.order_qty = 1
        self.last_order_payload: dict[str, Any] = {}

    def transport(self) -> httpx.MockTransport:
        def _handler(req: httpx.Request) -> httpx.Response:
            path = req.url.path
            if path.startswith("/v1/api"):
                path = path[len("/v1/api") :]

            if req.method == "POST" and path == "/oauth2/api/v1/token":
                body_txt = req.content.decode()
                if "refresh_token=valid-ibkr-refresh-tok" in body_txt:
                    self.expected_token = "ibkr-rotated-access-token-8888"
                    return httpx.Response(
                        200,
                        json={
                            "access_token": self.expected_token,
                            "refresh_token": "ibkr-rotated-refresh-tok-9999",
                        },
                    )
                return httpx.Response(401, json={"error": "invalid_grant"})

            auth = req.headers.get("Authorization", "")
            if auth != f"Bearer {self.expected_token}":
                return httpx.Response(401, json={"error": "not authenticated"})

            if req.method == "GET" and self.get_failures_left > 0:
                self.get_failures_left -= 1
                return httpx.Response(503, json={"error": "Service Unavailable"})

            if req.method == "GET" and path == "/iserver/auth/status":
                return httpx.Response(
                    200,
                    json={"authenticated": self.authed, "connected": True, "competing": False},
                )

            if req.method == "POST" and path == "/iserver/auth/ssodh/init":
                if self.allow_ssodh_reinit:
                    self.authed = True
                return httpx.Response(200, json={"authenticated": self.authed, "connected": True})

            if req.method == "POST" and path == "/tickle":
                return httpx.Response(200, json={"session": "ibkr-ws-session-1234"})

            if req.method == "GET" and path == "/iserver/accounts":
                return httpx.Response(
                    200,
                    json={"accounts": ["DU1234567", "U9999999"], "selectedAccount": "DU1234567"},
                )

            if req.method == "GET" and path == "/portfolio/accounts":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "DU1234567",
                            "accountId": "DU1234567",
                            "accountAlias": "IBKR Paper Cash",
                            "accountStatus": "OPEN",
                            "currency": "USD",
                            "type": "INDIVIDUAL",
                            "tradingType": "STKCASH",
                            "brokerageAccess": True,
                        },
                        {
                            "id": "U9999999",
                            "accountId": "U9999999",
                            "accountAlias": "IBKR Live Margin",
                            "accountStatus": "OPEN",
                            "currency": "USD",
                            "type": "INDIVIDUAL",
                            "tradingType": "STKMGN",
                            "brokerageAccess": True,
                        },
                    ],
                )

            if req.method == "GET" and path == "/portfolio/DU1234567/summary":
                return httpx.Response(
                    200,
                    json={
                        "accounttype": {"value": "CASH"},
                        "totalcashvalue": {"amount": 105.50, "currency": "USD"},
                        "settledcash": {"amount": 94.25, "currency": "USD"},
                        "netliquidation": {"amount": 116.50, "currency": "USD"},
                        "availablefunds": {"amount": 94.25, "currency": "USD"},
                        "buyingpower": {"amount": 94.25, "currency": "USD"},
                    },
                )

            if req.method == "GET" and path == "/portfolio/DU1234567/positions/0":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "acctId": "DU1234567",
                            "conid": 700011001,
                            "contractDesc": "F 31DEC26 11.0 C",
                            "assetClass": "OPT",
                            "position": 1,
                            "mktPrice": 0.14,
                            "avgCost": 11.65,
                            "multiplier": 100,
                            "undSym": "F",
                            "expiry": "20261231",
                            "putOrCall": "C",
                            "strike": "11.0",
                        }
                    ],
                )

            if req.method == "GET" and path == "/iserver/account/trades":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "execution_id": "0001.ibkr.exec",
                            "symbol": "F",
                            "sec_type": "OPT",
                            "conid": 700011001,
                            "contract_description_1": "F 31DEC26 11.0 C",
                            "side": "B",
                            "size": 1,
                            "price": "0.11",
                            "commission": "0.65",
                            "net_amount": 11.65,
                            "account": "DU1234567",
                            "trade_time": "20261215-15:00:00",
                        }
                    ],
                )

            if req.method == "GET" and path == "/iserver/secdef/search":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "conid": "9599",
                            "companyHeader": "FORD MOTOR CO - NYSE",
                            "symbol": "F",
                            "secType": "STK",
                            "sections": [
                                {"secType": "STK"},
                                {"secType": "OPT", "months": "DEC26", "exchange": "SMART"},
                            ],
                        }
                    ],
                )

            if req.method == "GET" and path == "/iserver/secdef/strikes":
                return httpx.Response(
                    200,
                    json={"call": [10.5, 11.0, 11.5], "put": [10.5, 11.0, 11.5]},
                )

            if req.method == "GET" and path == "/iserver/secdef/info":
                req_strike = req.url.params.get("strike")
                req_right = req.url.params.get("right")
                all_contracts = [
                    {
                        "conid": 700010501,
                        "symbol": "F",
                        "secType": "OPT",
                        "maturityDate": "20261231",
                        "strike": "10.5",
                        "right": "C",
                        "multiplier": 100,
                    },
                    {
                        "conid": 700010502,
                        "symbol": "F",
                        "secType": "OPT",
                        "maturityDate": "20261231",
                        "strike": "10.5",
                        "right": "P",
                        "multiplier": 100,
                    },
                    {
                        "conid": 700011001,
                        "symbol": "F",
                        "secType": "OPT",
                        "maturityDate": "20261231",
                        "strike": "11",
                        "right": "C",
                        "multiplier": 100,
                    },
                    {
                        "conid": 700011002,
                        "symbol": "F",
                        "secType": "OPT",
                        "maturityDate": "20261231",
                        "strike": "11",
                        "right": "P",
                        "multiplier": 100,
                    },
                    {
                        "conid": 700011501,
                        "symbol": "F",
                        "secType": "OPT",
                        "maturityDate": "20261231",
                        "strike": "11.5",
                        "right": "C",
                        "multiplier": 100,
                    },
                    {
                        "conid": 700011502,
                        "symbol": "F",
                        "secType": "OPT",
                        "maturityDate": "20261231",
                        "strike": "11.5",
                        "right": "P",
                        "multiplier": 100,
                    },
                ]
                filtered = [
                    c
                    for c in all_contracts
                    if (not req_strike or Decimal(str(c["strike"])) == Decimal(req_strike))
                    and (not req_right or c["right"] == req_right)
                ]
                return httpx.Response(200, json=filtered)

            if req.method == "GET" and path == "/iserver/marketdata/snapshot":
                self.snapshot_calls += 1
                conids_raw = req.url.params.get("conids", "")
                rows: list[dict[str, Any]] = []
                for tok in conids_raw.split(","):
                    if not tok.strip().isdigit():
                        continue
                    cid = int(tok.strip())
                    if self.require_preflight_snapshot and self.snapshot_calls == 1:
                        rows.append({"conid": cid, "_updated": 1797346800000})
                        continue
                    if cid == 9599:
                        rows.append(
                            {
                                "conid": 9599,
                                "31": "C11.05",
                                "84": "11.04",
                                "86": "11.05",
                                "87": "15.4M",
                                "7741": "10.90",
                                "_updated": 1797346800000,
                            }
                        )
                    elif cid == 700011001:
                        rows.append(
                            {
                                "conid": 700011001,
                                "31": "0.11",
                                "84": "0.11",
                                "86": "0.12",
                                "88": "45",
                                "85": "60",
                                "87": "1240",
                                "7638": "8900",
                                "7633": "33.0%",
                                "7308": "0.51",
                                "7309": "0.19",
                                "7310": "-0.008",
                                "7311": "0.015",
                                "_updated": 1797346800000,
                            }
                        )
                    else:
                        rows.append(
                            {
                                "conid": cid,
                                "31": "0.09",
                                "84": "0.09",
                                "86": "0.10",
                                "87": "600",
                                "7638": "3400",
                                "7633": "34.0%",
                                "7308": "-0.49" if cid % 2 == 0 else "0.48",
                                "_updated": 1797346800000,
                            }
                        )
                return httpx.Response(200, json=rows)

            if req.method == "GET" and path == "/iserver/marketdata/history":
                return httpx.Response(
                    200,
                    json={
                        "symbol": "F",
                        "data": [
                            {
                                "t": 1797346500000,
                                "o": 10.98,
                                "h": 11.03,
                                "l": 10.97,
                                "c": 11.01,
                                "v": 420000,
                            },
                            {
                                "t": 1797346800000,
                                "o": 11.01,
                                "h": 11.06,
                                "l": 11.00,
                                "c": 11.05,
                                "v": 510000,
                            },
                        ],
                    },
                )

            if req.method == "POST" and path == "/iserver/account/DU1234567/orders/whatif":
                return httpx.Response(
                    200,
                    json={
                        "amount": {
                            "amount": "12.00 USD",
                            "commission": "0.65 USD",
                            "total": "12.65 USD",
                        },
                        "equity": {"current": "116.50", "after": "115.85"},
                        "error": None,
                    },
                )

            if req.method == "POST" and path == "/iserver/account/DU1234567/orders":
                self.post_order_calls += 1
                if self.fail_post_503:
                    return httpx.Response(503, json={"error": "Gateway Timeout"})
                self.last_order_payload = json.loads(req.content.decode())
                orders = self.last_order_payload.get("orders") or []
                if orders:
                    self.order_price = str(orders[0].get("price"))
                    self.order_qty = int(orders[0].get("quantity", 1))
                if self.require_order_reply:
                    msg = (
                        "Insufficient margin deficit / short option"
                        if self.unsafe_order_reply
                        else "Order price exceeds precautionary percentage cap. Confirm?"
                    )
                    return httpx.Response(
                        200,
                        json=[{"id": "reply-uuid-1", "message": [msg]}],
                    )
                return httpx.Response(
                    200,
                    json=[{"order_id": "987654", "order_status": self.order_status}],
                )

            if req.method == "POST" and path == "/iserver/reply/reply-uuid-1":
                return httpx.Response(
                    200,
                    json=[{"order_id": "987654", "order_status": self.order_status}],
                )

            if req.method == "POST" and path == "/iserver/account/DU1234567/order/987654":
                mod = json.loads(req.content.decode())
                self.order_price = str(mod.get("price", self.order_price))
                self.order_qty = int(mod.get("quantity", self.order_qty))
                return httpx.Response(
                    200,
                    json=[{"order_id": "987654", "order_status": "Submitted"}],
                )

            if req.method == "DELETE" and path == "/iserver/account/DU1234567/order/987654":
                self.order_status = "Cancelled"
                return httpx.Response(
                    200,
                    json={"order_id": "987654", "msg": "Request was submitted"},
                )

            if req.method == "GET" and path == "/iserver/account/order/status/987654":
                coid = (self.last_order_payload.get("orders") or [{}])[0].get(
                    "cOID"
                ) or "cid-ibkr-1"
                return httpx.Response(
                    200,
                    json={
                        "order_id": 987654,
                        "conid": 700011001,
                        "sec_type": "OPT",
                        "secType": "OPT",
                        "ticker": "F",
                        "contract_description_1": "F 31DEC26 11.0 C",
                        "side": "B",
                        "total_size": self.order_qty,
                        "size": self.order_qty,
                        "cum_fill": 1 if self.order_status == "Filled" else 0,
                        "order_status": self.order_status,
                        "limit_price": self.order_price,
                        "order_ref": coid,
                    },
                )

            if req.method == "GET" and path == "/iserver/account/orders":
                coid = (self.last_order_payload.get("orders") or [{}])[0].get(
                    "cOID"
                ) or "cid-ibkr-1"
                return httpx.Response(
                    200,
                    json={
                        "orders": [
                            {
                                "acct": "DU1234567",
                                "conid": 700011001,
                                "orderId": 987654,
                                "secType": "OPT",
                                "ticker": "F",
                                "orderDesc": "F 31DEC26 11.0 C",
                                "side": "BUY",
                                "totalSize": self.order_qty,
                                "filledQuantity": 1 if self.order_status == "Filled" else 0,
                                "remainingQuantity": 0 if self.order_status == "Filled" else 1,
                                "status": self.order_status,
                                "price": self.order_price,
                                "order_ref": coid,
                            }
                        ]
                    },
                )

            return httpx.Response(404, json={"error": f"unhandled {req.method} {path}"})

        return httpx.MockTransport(_handler)


def _make_adapter(
    mock: IbkrMockServer,
    *,
    env: OptionsEnvironment = OptionsEnvironment.SANDBOX,
    refresh_token: str = "",
) -> IbkrAdapter:
    creds = normalize_ibkr_credentials("DU1234567", mock.expected_token, refresh_token)
    return IbkrAdapter(env, creds, transport=mock.transport(), backoff_base=0.001)


def test_ibkr_registered_and_credential_normalization() -> None:
    ids = [s.id for s in list_broker_specs()]
    assert "tastytrade" in ids
    assert "tradier" in ids
    assert "ibkr" in ids
    spec = get_broker_spec("ibkr")
    assert spec.display_name == "Interactive Brokers"

    creds = spec.normalize_credentials(" DU1234567 ", " ibkr-bearer-token-12345 ", "")
    assert creds.client_id == "DU1234567"
    assert creds.refresh_token == "-"
    assert creds.hint() == "4567"

    gw_creds = spec.normalize_credentials(
        "DU1234567",
        "ibkr-session-token-12345",
        "https://host.containers.internal:5000",
    )
    assert gw_creds.refresh_token == "https://host.containers.internal:5000/v1/api"

    with pytest.raises(ValueError, match="HTTPS"):
        normalize_ibkr_gateway_url(
            "http://remote-gateway.example.com:5000", allow_http_loopback=True
        )
    with pytest.raises(ValueError, match="credentials"):
        normalize_ibkr_gateway_url("https://user:pass@localhost:5000")

    adapter = build_broker_adapter("ibkr", OptionsEnvironment.SANDBOX, creds)
    assert isinstance(adapter, IbkrAdapter)


async def test_ibkr_accounts_balances_positions_and_transactions() -> None:
    mock = IbkrMockServer()
    mock.authed = False  # Verify ssodh/init auto-recovers unauthenticated bridge
    adapter = _make_adapter(mock)
    try:
        accts = await adapter.list_accounts()
        # SANDBOX must filter out live U9999999 and only expose Paper DU1234567!
        assert len(accts) == 1
        assert accts[0].account_number == "DU1234567"
        assert accts[0].account_type is OptionsAccountType.CASH
        assert accts[0].is_closed is False

        # Production exposes live U9999999 as well
        prod_adapter = _make_adapter(mock, env=OptionsEnvironment.PRODUCTION)
        try:
            prod_accts = await prod_adapter.list_accounts()
            assert [a.account_number for a in prod_accts] == ["DU1234567", "U9999999"]
            assert prod_accts[1].account_type is OptionsAccountType.MARGIN
        finally:
            await prod_adapter.close()

        bal = await adapter.get_balances("DU1234567")
        assert bal.cash_balance == Decimal("105.5")
        assert bal.net_liquidating_value == Decimal("116.5")
        assert bal.cash_available_to_withdraw == Decimal("94.25")
        assert bal.settled_cash_estimate == Decimal("94.25")
        assert bal.derivative_buying_power == Decimal("94.25")

        positions = await adapter.get_positions("DU1234567")
        assert len(positions) == 1
        assert positions[0].symbol == "F     261231C00011000"
        assert positions[0].direction == "long"
        assert positions[0].quantity == Decimal("1")
        assert positions[0].average_open_price == Decimal("0.1165")
        assert positions[0].multiplier == Decimal("100")

        txs = await adapter.get_transactions(
            "DU1234567", start=date(2026, 12, 1), end=date(2026, 12, 31)
        )
        assert len(txs) == 1
        assert txs[0].symbol == "F     261231C00011000"
        assert txs[0].commission == Decimal("0.65")
        assert txs[0].net_value == Decimal("-11.65")
    finally:
        await adapter.close()


async def test_ibkr_chains_preflight_snapshots_and_stream_token() -> None:
    mock = IbkrMockServer()
    mock.require_preflight_snapshot = True
    adapter = _make_adapter(mock)
    try:
        chain = await adapter.get_option_chain("F")
        assert chain.underlying_symbol == "F"
        assert len(chain.expirations) == 1
        exp = chain.expirations[0]
        assert exp.expiration == date(2026, 12, 31)
        assert [s.strike for s in exp.strikes] == [
            Decimal("10.5"),
            Decimal("11"),
            Decimal("11.5"),
        ]
        s11 = exp.strikes[1]
        assert s11.call_symbol == "F     261231C00011000"
        assert s11.call_streamer_symbol == "700011001"

        cinfo = await adapter.get_option_contract("F261231C00011000")
        assert cinfo.symbol == "F     261231C00011000"
        assert cinfo.right is OptionRight.CALL
        assert cinfo.active is True
        assert cinfo.streamer_symbol == "700011001"

        cache = OptionsQuoteCache()
        applied = await adapter.refresh_market_snapshot(
            cache,
            underlying_symbols=["F"],
            include_bars=True,
            chain_underlying="F",
            chain_expiration=date(2026, 12, 31),
        )
        assert applied >= 5
        # Verify 2-pass preflight ran because 1st snapshot omitted 84/86
        assert mock.snapshot_calls >= 2

        uq = cache.get_underlying_quote("F")
        assert uq is not None
        assert uq.bid == Decimal("11.04")
        assert uq.ask == Decimal("11.05")
        assert uq.last == Decimal("11.05")  # Stripped 'C' prefix from 'C11.05'
        assert len(cache.get_bars("F", "5m")) == 2

        oq = cache.get_option_quote("F     261231C00011000")
        assert oq is not None
        assert oq.bid == Decimal("0.11")
        assert oq.ask == Decimal("0.12")
        assert oq.delta == Decimal("0.51")
        assert oq.implied_volatility == Decimal("0.3300")  # Normalized '33.0%' -> 0.3300
        assert oq.source == "ibkr"

        tok = await adapter.get_quote_stream_token()
        assert tok.token == "ibkr-ws-session-1234"
        assert tok.websocket_url == "wss://api.ibkr.com/v1/api/ws"
    finally:
        await adapter.close()


async def test_ibkr_order_lifecycle_precautionary_reply_and_no_post_retry() -> None:
    mock = IbkrMockServer()
    mock.require_order_reply = True
    adapter = _make_adapter(mock)
    try:
        # 1. What-If preview primes snapshot and parses commission + total cost
        preview = await adapter.dry_run_order(
            "DU1234567",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.12"),
        )
        assert preview.approved is True
        assert preview.estimated_fees == Decimal("0.65")
        assert preview.buying_power_effect == Decimal("12.65")

        # 2. Submit order with standard precautionary price-cap reply confirmation
        sub = await adapter.submit_order(
            "DU1234567",
            client_order_id="cid-ibkr-77",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.12"),
        )
        assert sub.broker_order_id == "987654"
        assert sub.client_order_id == "cid-ibkr-77"
        assert sub.status is OptionsOrderStatus.ACCEPTED

        # 3.Unsafe margin/short reply prompt MUST be rejected!
        mock.unsafe_order_reply = True
        with pytest.raises(BrokerRejected, match="safety guard"):
            await adapter.submit_order(
                "DU1234567",
                client_order_id="cid-ibkr-unsafe",
                occ_symbol="F     261231C00011000",
                action=OptionsOrderAction.BUY_TO_OPEN,
                quantity=1,
                limit_price=Decimal("0.12"),
            )
        mock.unsafe_order_reply = False
        mock.require_order_reply = False

        # 4. Replace order
        rep = await adapter.replace_order(
            "DU1234567",
            "987654",
            quantity=1,
            limit_price=Decimal("0.13"),
        )
        assert rep.limit_price == Decimal("0.13")

        # 5. List orders & Cancel order
        listed = await adapter.list_orders("DU1234567")
        assert len(listed) == 1
        assert listed[0].client_order_id == "cid-ibkr-unsafe"  # last payload cOID in mock

        canceled = await adapter.cancel_order("DU1234567", "987654")
        assert canceled.status is OptionsOrderStatus.CANCELED

        # 6. GET retries on transient 503, whereas POST /orders NEVER retries!
        mock.get_failures_left = 2
        bal = await adapter.get_balances("DU1234567")
        assert bal.settled_cash_estimate == Decimal("94.25")

        before_posts = mock.post_order_calls
        mock.fail_post_503 = True
        with pytest.raises(BrokerUnavailable):
            await adapter.submit_order(
                "DU1234567",
                client_order_id="cid-ibkr-no-retry",
                occ_symbol="F     261231C00011000",
                action=OptionsOrderAction.BUY_TO_OPEN,
                quantity=1,
                limit_price=Decimal("0.11"),
            )
        assert mock.post_order_calls - before_posts == 1
    finally:
        await adapter.close()


async def test_ibkr_oauth_refresh_rotation_and_prohibited_actions() -> None:
    mock = IbkrMockServer()
    # Start with a stale access token + valid OAuth refresh token
    creds = normalize_ibkr_credentials(
        "DU1234567", "expired-ibkr-access-token", "valid-ibkr-refresh-tok"
    )
    adapter = IbkrAdapter(
        OptionsEnvironment.SANDBOX, creds, transport=mock.transport(), backoff_base=0.001
    )
    try:
        accts = await adapter.list_accounts()
        assert accts[0].account_number == "DU1234567"
        assert adapter.rotated_refresh_token() == "ibkr-rotated-refresh-tok-9999"
    finally:
        await adapter.close()

    # Unauthenticated session that cannot re-init raises BrokerAuthError
    mock2 = IbkrMockServer()
    mock2.authed = False
    mock2.allow_ssodh_reinit = False
    adapter2 = _make_adapter(mock2)
    try:
        with pytest.raises(BrokerAuthError):
            await adapter2.list_accounts()
    finally:
        await adapter2.close()

    occ = OccSymbol("F", date(2026, 12, 31), OptionRight.CALL, Decimal("11"))
    with pytest.raises(BrokerError, match="positive"):
        build_ibkr_option_order_ticket(
            conid=700011001,
            occ=occ,
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=0,
            limit_price=Decimal("0.11"),
        )
    with pytest.raises(BrokerRejected):
        build_ibkr_option_order_ticket(
            conid=700011001,
            occ=occ,
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.11"),
            time_in_force=OptionsTimeInForce.IOC,
        )

    parsed_desc = parse_occ_from_ibkr_fields({"contractDesc": "SPY 18DEC26 585 PUT"})
    assert parsed_desc is not None
    assert parsed_desc.padded() == "SPY   261218P00585000"
