"""Unit tests for the Tradier Brokerage API v1 options adapter."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from scalper.options.brokers.base import BrokerError, BrokerUnavailable
from scalper.options.brokers.registry import (
    build_broker_adapter,
    get_broker_spec,
    list_broker_specs,
)
from scalper.options.brokers.tradier.adapter import (
    TradierAdapter,
    build_tradier_option_order_form,
)
from scalper.options.brokers.tradier.spec import normalize_tradier_credentials
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsTimeInForce,
)
from scalper.options.marketdata.quotes import OptionsQuoteCache


class TradierMockServer:
    def __init__(self) -> None:
        self.get_failures_left = 0
        self.fail_post_503 = False
        self.post_order_calls = 0
        self.last_order_form: dict[str, list[str]] = {}
        self.order_status = "open"
        self.order_price = "0.11"

    def transport(self) -> httpx.MockTransport:
        def _handler(req: httpx.Request) -> httpx.Response:
            auth = req.headers.get("Authorization", "")
            if auth != "Bearer tradier-test-bearer-token-9999":
                return httpx.Response(401, json={"fault": {"faultstring": "Invalid Access Token"}})

            path = req.url.path
            # Strip `/v1` base prefix
            if path.startswith("/v1"):
                path = path[3:]

            if req.method == "GET" and self.get_failures_left > 0:
                self.get_failures_left -= 1
                return httpx.Response(503, text="Service Unavailable")

            if req.method == "GET" and path == "/user/profile":
                # Single-dict `account` shape (classic Tradier 1-account quirk!)
                return httpx.Response(
                    200,
                    json={
                        "profile": {
                            "id": "id-trad-1",
                            "name": "Jane Quant",
                            "account": {
                                "account_number": "VA000001",
                                "classification": "individual",
                                "day_trader": False,
                                "option_level": 2,
                                "status": "active",
                                "type": "cash",
                            },
                        }
                    },
                )

            if req.method == "GET" and path == "/accounts/VA000001/balances":
                return httpx.Response(
                    200,
                    json={
                        "balances": {
                            "account_number": "VA000001",
                            "account_type": "cash",
                            "total_cash": 105.50,
                            "total_equity": 116.50,
                            "pending_cash": 0.0,
                            "cash": {
                                "cash_available": 94.25,
                                "sweep": 0,
                                "unsettled_funds": 11.25,
                            },
                        }
                    },
                )

            if req.method == "GET" and path == "/accounts/VA000001/positions":
                return httpx.Response(
                    200,
                    json={
                        "positions": {
                            "position": {
                                "id": 101,
                                "symbol": "F261231C00011000",
                                "quantity": 1.0,
                                "cost_basis": 11.00,
                                "date_acquired": "2026-12-15T15:00:00.000Z",
                            }
                        }
                    },
                )

            if req.method == "GET" and path == "/accounts/VA000001/history":
                return httpx.Response(
                    200,
                    json={
                        "history": {
                            "event": {
                                "amount": -11.35,
                                "date": "2026-12-15T15:00:00Z",
                                "type": "trade",
                                "trade": {
                                    "commission": 0.35,
                                    "description": "BUY 1 F 12/31/26 11 CALL",
                                    "price": 0.11,
                                    "quantity": 1.0,
                                    "symbol": "F261231C00011000",
                                    "trade_type": "option",
                                },
                            }
                        }
                    },
                )

            if req.method == "GET" and path == "/markets/options/expirations":
                return httpx.Response(
                    200,
                    json={
                        "expirations": {
                            "expiration": [
                                {
                                    "date": "2026-12-31",
                                    "contract_size": 100,
                                    "expiration_type": "standard",
                                    "strikes": {"strike": [10.5, 11.0, 11.5]},
                                }
                            ]
                        }
                    },
                )

            if req.method == "GET" and path == "/markets/options/chains":
                return httpx.Response(
                    200,
                    json={
                        "options": {
                            "option": [
                                {
                                    "symbol": "F261231C00011000",
                                    "root_symbol": "F",
                                    "underlying": "F",
                                    "strike": 11.0,
                                    "option_type": "call",
                                    "expiration_date": "2026-12-31",
                                    "bid": 0.11,
                                    "ask": 0.12,
                                    "last": 0.11,
                                    "bidsize": 45,
                                    "asksize": 60,
                                    "volume": 1240,
                                    "open_interest": 8900,
                                    "greeks": {
                                        "delta": 0.51,
                                        "gamma": 0.19,
                                        "theta": -0.008,
                                        "vega": 0.015,
                                        "mid_iv": 0.33,
                                        "updated_at": "2026-12-15 15:00:00",
                                    },
                                },
                                {
                                    "symbol": "F261231P00011000",
                                    "root_symbol": "F",
                                    "underlying": "F",
                                    "strike": 11.0,
                                    "option_type": "put",
                                    "expiration_date": "2026-12-31",
                                    "bid": 0.09,
                                    "ask": 0.10,
                                    "last": 0.09,
                                    "bidsize": 35,
                                    "asksize": 50,
                                    "volume": 910,
                                    "open_interest": 6400,
                                    "greeks": {
                                        "delta": -0.49,
                                        "gamma": 0.19,
                                        "theta": -0.008,
                                        "vega": 0.015,
                                        "mid_iv": 0.34,
                                        "updated_at": "2026-12-15 15:00:00",
                                    },
                                },
                            ]
                        }
                    },
                )

            if req.method == "GET" and path == "/markets/quotes":
                syms = req.url.params.get("symbols", "")
                items: list[dict[str, Any]] = []
                for s in syms.split(","):
                    if s == "F":
                        items.append(
                            {
                                "symbol": "F",
                                "type": "stock",
                                "bid": 11.04,
                                "ask": 11.05,
                                "last": 11.05,
                                "prevclose": 10.90,
                                "volume": 15400000,
                            }
                        )
                    elif s.startswith("F261231"):
                        items.append(
                            {
                                "symbol": s,
                                "type": "option",
                                "bid": 0.11,
                                "ask": 0.12,
                                "last": 0.11,
                                "volume": 1240,
                                "open_interest": 8900,
                                "greeks": {"delta": 0.51, "mid_iv": 0.33},
                            }
                        )
                payload_q: Any = items[0] if len(items) == 1 else items
                return httpx.Response(200, json={"quotes": {"quote": payload_q}})

            if req.method == "GET" and path == "/markets/timesales":
                return httpx.Response(
                    200,
                    json={
                        "series": {
                            "data": [
                                {
                                    "time": "2026-12-15T14:55:00",
                                    "open": 11.00,
                                    "high": 11.06,
                                    "low": 10.99,
                                    "close": 11.05,
                                    "volume": 320000,
                                    "vwap": 11.03,
                                }
                            ]
                        }
                    },
                )

            if req.method == "POST" and path == "/accounts/VA000001/orders":
                self.post_order_calls += 1
                if self.fail_post_503:
                    return httpx.Response(503, text="Upstream Timeout")
                form = parse_qs(req.content.decode())
                self.last_order_form = form
                if form.get("preview") == ["true"]:
                    return httpx.Response(
                        200,
                        json={
                            "order": {
                                "status": "ok",
                                "commission": 0.35,
                                "fees": 0.14,
                                "order_cost": 12.49,
                                "strategy": "option",
                            }
                        },
                    )
                self.order_price = form.get("price", ["0.11"])[0]
                return httpx.Response(200, json={"order": {"id": 882211, "status": "ok"}})

            if req.method == "PUT" and path == "/accounts/VA000001/orders/882211":
                form = parse_qs(req.content.decode())
                self.order_price = form.get("price", [self.order_price])[0]
                return httpx.Response(200, json={"order": {"id": 882211, "status": "ok"}})

            if req.method == "DELETE" and path == "/accounts/VA000001/orders/882211":
                self.order_status = "canceled"
                return httpx.Response(200, json={"order": {"id": 882211, "status": "ok"}})

            if req.method == "GET" and path in {
                "/accounts/VA000001/orders/882211",
                "/accounts/VA000001/orders",
            }:
                ord_obj = {
                    "id": 882211,
                    "type": "limit",
                    "symbol": "F",
                    "option_symbol": "F261231C00011000",
                    "side": "buy_to_open",
                    "quantity": 1.0,
                    "status": self.order_status,
                    "duration": "day",
                    "price": float(self.order_price),
                    "exec_quantity": 0.0,
                    "remaining_quantity": 1.0,
                    "class": "option",
                    "tag": "client-tradier-001",
                    "create_date": "2026-12-15T15:01:00.000Z",
                    "transaction_date": "2026-12-15T15:01:02.000Z",
                }
                if path.endswith("/orders"):
                    return httpx.Response(200, json={"orders": {"order": ord_obj}})
                return httpx.Response(200, json={"order": ord_obj})

            return httpx.Response(404, text=f"Unhandled {req.method} {path}")

        return httpx.MockTransport(_handler)


def test_registry_includes_tastytrade_and_tradier_specs() -> None:
    ids = [s.id for s in list_broker_specs()]
    assert "tastytrade" in ids
    assert "tradier" in ids
    spec = get_broker_spec("tradier")
    assert spec.display_name == "Tradier"
    creds = normalize_tradier_credentials("VA000001", "tradier-test-bearer-token-9999", "")
    assert creds.refresh_token == "-"
    adapter = build_broker_adapter("tradier", OptionsEnvironment.SANDBOX, creds)
    assert isinstance(adapter, TradierAdapter)


async def test_tradier_adapter_accounts_balances_positions_chains_quotes_and_orders() -> None:
    mock = TradierMockServer()
    # Verify GET retries transparently on transient 503
    mock.get_failures_left = 1
    creds = normalize_tradier_credentials("VA000001", "tradier-test-bearer-token-9999", "")
    adapter = TradierAdapter(
        OptionsEnvironment.SANDBOX,
        creds,
        transport=mock.transport(),
        backoff_base=0.001,
    )
    try:
        accts = await adapter.list_accounts()
        assert len(accts) == 1
        assert accts[0].account_number == "VA000001"
        assert accts[0].account_type is OptionsAccountType.CASH
        assert accts[0].options_level == "2"

        bal = await adapter.get_balances("VA000001")
        assert bal.cash_balance == Decimal("105.50")
        assert bal.net_liquidating_value == Decimal("116.50")
        assert bal.settled_cash_estimate == Decimal("94.25")

        pos = await adapter.get_positions("VA000001")
        assert len(pos) == 1
        assert pos[0].symbol == "F     261231C00011000"
        assert pos[0].average_open_price == Decimal("0.1100")

        txs = await adapter.get_transactions(
            "VA000001", start=date(2026, 12, 1), end=date(2026, 12, 16)
        )
        assert len(txs) == 1
        assert txs[0].commission == Decimal("0.35")

        chain = await adapter.get_option_chain("F")
        assert chain.underlying_symbol == "F"
        assert len(chain.expirations) == 1
        st_11 = next(s for s in chain.expirations[0].strikes if s.strike == Decimal("11"))
        assert st_11.call_symbol == "F     261231C00011000"
        assert st_11.call_streamer_symbol == "F261231C00011000"

        ct = await adapter.get_option_contract("F     261231C00011000")
        assert ct.active is True
        assert ct.right is OptionRight.CALL

        # Populate OptionsQuoteCache with underlying quote, chain ORATS Greeks, and 5m bars
        cache = OptionsQuoteCache()
        ev = await adapter.refresh_market_snapshot(
            cache,
            underlying_symbols=["F"],
            include_bars=True,
            chain_underlying="F",
            chain_expiration=date(2026, 12, 31),
        )
        assert ev >= 4
        oq = cache.get_option_quote("F     261231C00011000")
        assert oq is not None
        assert oq.bid == Decimal("0.11")
        assert oq.ask == Decimal("0.12")
        assert oq.delta == Decimal("0.51")
        assert oq.implied_volatility == Decimal("0.33")
        assert len(cache.get_bars("F", "5m")) == 1

        # Dry-run preview (`preview=true`)
        dry = await adapter.dry_run_order(
            "VA000001",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.12"),
        )
        assert dry.approved is True
        assert dry.estimated_fees == Decimal("0.49")
        assert mock.last_order_form["preview"] == ["true"]

        # Live order submit -> replace -> list -> cancel
        sub = await adapter.submit_order(
            "VA000001",
            client_order_id="client-tradier-001",
            occ_symbol="F     261231C00011000",
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.11"),
        )
        assert sub.broker_order_id == "882211"
        assert sub.status is OptionsOrderStatus.ACCEPTED
        assert sub.occ_symbol == "F     261231C00011000"

        rep = await adapter.replace_order(
            "VA000001",
            "882211",
            quantity=1,
            limit_price=Decimal("0.12"),
            time_in_force=OptionsTimeInForce.DAY,
        )
        assert rep.limit_price == Decimal("0.12")

        listed = await adapter.list_orders("VA000001")
        assert len(listed) == 1

        canceled = await adapter.cancel_order("VA000001", "882211")
        assert canceled.status is OptionsOrderStatus.CANCELED

        # Safety invariant: POST order submission MUST NEVER retry on 503/timeout!
        before_posts = mock.post_order_calls
        mock.fail_post_503 = True
        with pytest.raises(BrokerUnavailable):
            await adapter.submit_order(
                "VA000001",
                client_order_id="client-tradier-002",
                occ_symbol="F     261231C00011000",
                action=OptionsOrderAction.BUY_TO_OPEN,
                quantity=1,
                limit_price=Decimal("0.11"),
            )
        assert mock.post_order_calls == before_posts + 1
    finally:
        await adapter.close()


def test_tradier_order_form_rejects_prohibited_short_opening() -> None:
    with pytest.raises(BrokerError):
        build_tradier_option_order_form(
            occ_symbol="F     261231C00011000",
            action="sell_to_open",  # type: ignore[arg-type]
            quantity=1,
            limit_price=Decimal("0.11"),
        )
    form = build_tradier_option_order_form(
        occ_symbol="F     261231C00011000",
        action=OptionsOrderAction.SELL_TO_CLOSE,
        quantity=1,
        limit_price=Decimal("0.14"),
        client_order_id="exit-01",
    )
    assert json.loads(json.dumps(form))["option_symbol"] == "F261231C00011000"
    assert form["side"] == "sell_to_close"
