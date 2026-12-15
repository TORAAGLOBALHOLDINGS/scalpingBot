"""Unit tests for Options M9 tastytrade live order adapter (dry-run, submit, replace, cancel,
list_orders, single-attempt POST safety) and triple-gated live authorization."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from scalper.options.brokers.base import BrokerCredentials, BrokerUnavailable
from scalper.options.brokers.tastytrade.adapter import (
    TastytradeAdapter,
    build_tastytrade_option_order_payload,
)
from scalper.options.domain.enums import (
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsTimeInForce,
)


def test_build_tastytrade_single_leg_option_payload() -> None:
    p = build_tastytrade_option_order_payload(
        occ_symbol="F261231C00011000",
        action=OptionsOrderAction.BUY_TO_OPEN,
        quantity=1,
        limit_price=Decimal("0.09"),
        time_in_force=OptionsTimeInForce.DAY,
        client_order_id="opt-123456",
    )
    assert p["order-type"] == "Limit"
    assert p["price-effect"] == "Debit"
    assert p["price"] == "0.09"
    assert p["source"] == "opt-123456"
    assert len(p["legs"]) == 1
    assert p["legs"][0] == {
        "instrument-type": "Equity Option",
        "symbol": "F     261231C00011000",
        "quantity": 1,
        "action": "Buy to Open",
    }

    stc = build_tastytrade_option_order_payload(
        occ_symbol="F     261231C00011000",
        action=OptionsOrderAction.SELL_TO_CLOSE,
        quantity=1,
        limit_price=Decimal("0.14"),
    )
    assert stc["price-effect"] == "Credit"
    assert stc["legs"][0]["action"] == "Sell to Close"


async def test_tastytrade_dry_run_submit_replace_cancel_list_and_no_post_retry_on_timeout() -> None:
    post_orders_attempts = 0
    timeout_mode = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_orders_attempts
        path = request.url.path
        if path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "tok-live-test", "expires_in": 900})
        if path == "/accounts/5WP82027/orders/dry-run" and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "order": {"status": "Received"},
                        "fee-calculation": {"total-fees": "1.14"},
                        "buying-power-effect": {"change-in-buying-power": "-10.14"},
                        "warnings": [{"code": "info", "message": "cash settled T+1"}],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders" and request.method == "POST":
            post_orders_attempts += 1
            if timeout_mode:
                raise httpx.ReadTimeout("simulated broker POST timeout")
            body = json.loads(request.content.decode())
            return httpx.Response(
                201,
                json={
                    "data": {
                        "order": {
                            "id": "8801",
                            "status": "Live",
                            "price": body["price"],
                            "source": body.get("source"),
                            "legs": [
                                {
                                    "instrument-type": "Equity Option",
                                    "symbol": "F     261231C00011000",
                                    "quantity": 1,
                                    "action": "Buy to Open",
                                    "fills": [],
                                }
                            ],
                        }
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/8801" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "8801",
                        "status": "Live",
                        "price": "0.09",
                        "source": "opt-c1",
                        "legs": [
                            {
                                "instrument-type": "Equity Option",
                                "symbol": "F     261231C00011000",
                                "quantity": 1,
                                "action": "Buy to Open",
                                "fills": [],
                            }
                        ],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/8801" and request.method == "PUT":
            body = json.loads(request.content.decode())
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "8802",
                        "status": "Live",
                        "price": body["price"],
                        "source": "opt-c1",
                        "legs": [
                            {
                                "instrument-type": "Equity Option",
                                "symbol": "F     261231C00011000",
                                "quantity": 1,
                                "action": "Buy to Open",
                                "fills": [],
                            }
                        ],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/8802" and request.method == "DELETE":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "8802",
                        "status": "Cancelled",
                        "price": "0.10",
                        "source": "opt-c1",
                        "legs": [
                            {
                                "instrument-type": "Equity Option",
                                "symbol": "F     261231C00011000",
                                "quantity": 1,
                                "action": "Buy to Open",
                                "fills": [],
                            }
                        ],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "items": [
                            {
                                "id": "8802",
                                "status": "Filled",
                                "price": "0.10",
                                "source": "opt-c1",
                                "legs": [
                                    {
                                        "instrument-type": "Equity Option",
                                        "symbol": "F     261231C00011000",
                                        "quantity": 1,
                                        "action": "Buy to Open",
                                        "fills": [{"quantity": "1", "fill-price": "0.10"}],
                                    }
                                ],
                            }
                        ]
                    }
                },
            )
        return httpx.Response(404)

    creds = BrokerCredentials("cid", "csec", "rtok")
    adapter = TastytradeAdapter(
        OptionsEnvironment.SANDBOX,
        creds,
        transport=httpx.MockTransport(handler),
        backoff_base=0.001,
    )
    try:
        dry = await adapter.dry_run_order(
            "5WP82027",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.09"),
        )
        assert dry.approved is True
        assert dry.estimated_fees == Decimal("1.14")

        sub = await adapter.submit_order(
            "5WP82027",
            client_order_id="opt-c1",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.09"),
        )
        assert sub.broker_order_id == "8801"
        assert sub.status is OptionsOrderStatus.ACCEPTED
        assert sub.client_order_id == "opt-c1"

        rep = await adapter.replace_order(
            "5WP82027", "8801", quantity=1, limit_price=Decimal("0.10")
        )
        assert rep.broker_order_id == "8802"
        assert rep.limit_price == Decimal("0.10")

        canc = await adapter.cancel_order("5WP82027", "8802")
        assert canc.status is OptionsOrderStatus.CANCELED

        listed = await adapter.list_orders("5WP82027")
        assert len(listed) == 1
        assert listed[0].status is OptionsOrderStatus.FILLED
        assert listed[0].avg_fill_price == Decimal("0.10")

        # Verify POST /orders is NEVER retried on network timeout!
        post_orders_attempts = 0
        timeout_mode = True
        with pytest.raises(BrokerUnavailable):
            await adapter.submit_order(
                "5WP82027",
                client_order_id="opt-timeout",
                occ_symbol="F     261231C00011000",
                action=OptionsOrderAction.BUY_TO_OPEN,
                quantity=1,
                limit_price=Decimal("0.09"),
            )
        assert post_orders_attempts == 1
    finally:
        await adapter.close()


async def test_tastytrade_dry_run_and_cancel_recover_from_transient_5xx() -> None:
    dry_hits = 0
    put_hits = 0
    del_hits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal dry_hits, put_hits, del_hits
        path = request.url.path
        if path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "tok-5xx-test", "expires_in": 900})
        if path == "/accounts/5WP82027/orders/dry-run" and request.method == "POST":
            dry_hits += 1
            if dry_hits == 1:
                return httpx.Response(500, json={"error": {"code": "server_error"}})
            return httpx.Response(
                201,
                json={
                    "data": {
                        "order": {"status": "Received"},
                        "fee-calculation": {"total-fees": "1.14"},
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/9901" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "9901",
                        "status": "Live",
                        "price": "0.01",
                        "source": "opt-r1",
                        "legs": [
                            {
                                "instrument-type": "Equity Option",
                                "symbol": "F     261231C00011000",
                                "quantity": 1,
                                "action": "Buy to Open",
                                "fills": [],
                            }
                        ],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/9901" and request.method == "PUT":
            put_hits += 1
            if put_hits == 1:
                return httpx.Response(500, json={"error": {"code": "server_error"}})
            body = json.loads(request.content.decode())
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "9902",
                        "status": "Live",
                        "price": body["price"],
                        "source": "opt-r1",
                        "legs": body["legs"],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/9902" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "9902",
                        "status": "Live" if del_hits < 2 else "Cancelled",
                        "price": "0.02",
                        "legs": [
                            {
                                "instrument-type": "Equity Option",
                                "symbol": "F     261231C00011000",
                                "quantity": 1,
                                "action": "Buy to Open",
                                "fills": [],
                            }
                        ],
                    }
                },
            )
        if path == "/accounts/5WP82027/orders/9902" and request.method == "DELETE":
            del_hits += 1
            if del_hits == 1:
                return httpx.Response(500, json={"error": {"code": "server_error"}})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "9902",
                        "status": "Cancelled",
                        "price": "0.02",
                        "legs": [
                            {
                                "instrument-type": "Equity Option",
                                "symbol": "F     261231C00011000",
                                "quantity": 1,
                                "action": "Buy to Open",
                                "fills": [],
                            }
                        ],
                    }
                },
            )
        return httpx.Response(404)

    adapter = TastytradeAdapter(
        OptionsEnvironment.SANDBOX,
        BrokerCredentials("cid", "csec", "rtok"),
        transport=httpx.MockTransport(handler),
        backoff_base=0.001,
    )
    try:
        dry = await adapter.dry_run_order(
            "5WP82027",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.01"),
        )
        assert dry.approved is True
        assert dry_hits == 2

        rep = await adapter.replace_order(
            "5WP82027", "9901", quantity=1, limit_price=Decimal("0.02")
        )
        assert rep.broker_order_id == "9902"
        assert rep.limit_price == Decimal("0.02")
        assert put_hits == 2

        canc = await adapter.cancel_order("5WP82027", "9902")
        assert canc.status is OptionsOrderStatus.CANCELED
        assert del_hits == 2
    finally:
        await adapter.close()
