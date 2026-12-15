"""Recorded-shape tastytrade Open API responses + a MockTransport handler for options tests.

These payloads mirror the documented tastytrade response envelopes (dasherized keys, ``data`` /
``data.items``). They are CONTRACT fixtures, not proof of live integration - the sandbox smoke
test with real OAuth credentials is still required.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

TEST_CLIENT_ID = "scalper-test-client-0001"
TEST_CLIENT_SECRET = "test-client-secret-value-0123456789abcdef"
TEST_REFRESH_TOKEN = "test-refresh-token-value-0123456789abcdefghijklmnop"
TEST_ACCESS_TOKEN = "test-access-token-AAAA"
ACCOUNT = "5WT00001"

ACCOUNTS = {
    "data": {
        "items": [
            {
                "account": {
                    "account-number": ACCOUNT,
                    "margin-or-cash": "Cash",
                    "nickname": "Options Cash",
                    "is-closed": False,
                    "suitable-options-level": "Covered And Long",
                    "account-type-name": "Individual",
                },
                "authority-level": "owner",
            },
            {
                "account": {
                    "account-number": "5WT00099",
                    "margin-or-cash": "Margin",
                    "nickname": "Old",
                    "is-closed": True,
                },
                "authority-level": "owner",
            },
        ]
    },
    "context": "/customers/me/accounts",
}

BALANCES = {
    "data": {
        "account-number": ACCOUNT,
        "cash-balance": "100.25",
        "net-liquidating-value": "100.25",
        "derivative-buying-power": "100.25",
        "equity-buying-power": "100.25",
        "cash-available-to-withdraw": "95.00",
        "pending-cash": "5.25",
        "pending-cash-effect": "Debit",
        "maintenance-requirement": "0.0",
    }
}

POSITIONS = {
    "data": {
        "items": [
            {
                "symbol": "F     260116C00012000",
                "instrument-type": "Equity Option",
                "underlying-symbol": "F",
                "quantity": 1,
                "quantity-direction": "Long",
                "average-open-price": "0.12",
                "close-price": "0.14",
                "multiplier": 100,
                "expires-at": "2026-01-16T21:00:00.000+00:00",
            }
        ]
    }
}

CHAIN = {
    "data": {
        "items": [
            {
                "underlying-symbol": "SPY",
                "root-symbol": "SPY",
                "option-chain-type": "Standard",
                "shares-per-contract": 100,
                "expirations": [
                    {
                        "expiration-type": "Weekly",
                        "expiration-date": "2026-12-18",
                        "days-to-expiration": 4,
                        "settlement-type": "PM",
                        "strikes": [
                            {
                                "strike-price": "600.0",
                                "call": "SPY   261218C00600000",
                                "put": "SPY   261218P00600000",
                                "call-streamer-symbol": ".SPY261218C600",
                                "put-streamer-symbol": ".SPY261218P600",
                            }
                        ],
                    },
                    {
                        "expiration-type": "Regular",
                        "expiration-date": "2027-01-15",
                        "days-to-expiration": 32,
                        "settlement-type": "PM",
                        "strikes": [],
                    },
                    {
                        "expiration-type": "Weekly",
                        "expiration-date": "2026-12-31",
                        "days-to-expiration": 17,
                        "settlement-type": "PM",
                        "strikes": [
                            {
                                "strike-price": "605.0",
                                "call": "SPY   261231C00605000",
                                "put": "SPY   261231P00605000",
                            },
                            {
                                "strike-price": "595.0",
                                "call": "SPY   261231C00595000",
                                "put": "SPY   261231P00595000",
                            },
                        ],
                    },
                ],
            }
        ]
    }
}

OPTION_CONTRACT = {
    "data": {
        "symbol": "SPY   261231C00600000",
        "instrument-type": "Equity Option",
        "active": True,
        "strike-price": "600.0",
        "root-symbol": "SPY",
        "underlying-symbol": "SPY",
        "expiration-date": "2026-12-31",
        "exercise-style": "American",
        "shares-per-contract": 100,
        "option-type": "C",
        "streamer-symbol": ".SPY261231C600",
        "days-to-expiration": 17,
    }
}

TRANSACTIONS = {
    "data": {
        "items": [
            {
                "id": 9001,
                "transaction-type": "Trade",
                "transaction-sub-type": "Buy to Open",
                "symbol": "F     260116C00012000",
                "underlying-symbol": "F",
                "action": "Buy to Open",
                "quantity": "1.0",
                "price": "0.12",
                "net-value": "13.14",
                "net-value-effect": "Debit",
                "commission": "1.0",
                "clearing-fees": "0.1",
                "regulatory-fees": "0.04",
                "executed-at": "2026-12-14T15:01:02.123+00:00",
            }
        ]
    },
    "pagination": {"total-pages": 1},
}

QUOTE_TOKEN = {
    "data": {
        "token": "dxlink-quote-token",
        "dxlink-url": "wss://tasty-openapi-ws.dxfeed.com/realtime",
        "level": "api",
    }
}


@dataclass
class TastyMock:
    """Stateful MockTransport handler recording every request (method, path, headers)."""

    fail_token: bool = False
    rotate_refresh: str | None = None
    expires_in: int = 900
    force_401_once_on: set[str] = field(default_factory=set)
    fail_5xx_times: dict[str, int] = field(default_factory=dict)
    post_5xx: bool = False
    requests: list[httpx.Request] = field(default_factory=list)
    token_calls: int = 0
    token_bodies: list[dict[str, Any]] = field(default_factory=list)
    _issued: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/oauth/token":
            self.token_calls += 1
            self.token_bodies.append(json.loads(request.content.decode()))
            if self.fail_token:
                return httpx.Response(401, json={"error": "invalid_grant"})
            self._issued += 1
            body: dict[str, Any] = {
                "access_token": f"{TEST_ACCESS_TOKEN}-{self._issued}",
                "token_type": "Bearer",
                "expires_in": self.expires_in,
            }
            if self.rotate_refresh:
                body["refresh_token"] = self.rotate_refresh
            return httpx.Response(200, json=body)

        if not request.headers.get("Authorization", "").startswith("Bearer "):
            return httpx.Response(401, json={"error": {"code": "unauthorized"}})
        if path in self.force_401_once_on:
            self.force_401_once_on.discard(path)
            return httpx.Response(401, json={"error": {"code": "token_expired"}})
        if self.fail_5xx_times.get(path, 0) > 0:
            self.fail_5xx_times[path] -= 1
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        if request.method == "POST" and self.post_5xx:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})

        routes: dict[str, Any] = {
            "/customers/me/accounts": ACCOUNTS,
            f"/accounts/{ACCOUNT}/balances": BALANCES,
            f"/accounts/{ACCOUNT}/positions": POSITIONS,
            "/option-chains/SPY/nested": CHAIN,
            f"/accounts/{ACCOUNT}/transactions": TRANSACTIONS,
            "/api-quote-tokens": QUOTE_TOKEN,
        }
        if path.startswith("/instruments/equity-options/"):
            return httpx.Response(200, json=OPTION_CONTRACT)
        if path in routes:
            return httpx.Response(200, json=routes[path])
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no route"}})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)
