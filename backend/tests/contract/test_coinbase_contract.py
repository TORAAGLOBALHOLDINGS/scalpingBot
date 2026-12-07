"""Contract tests against real Coinbase endpoints (opt-in: network required).

* Static sandbox (no auth): verifies our parser accepts Coinbase's documented response shapes.
* Public market endpoint (no auth): verifies BTC-USD product rules parse.
* Authenticated production read-only checks run only if credentials are provided.

Run:  COINBASE_CONTRACT_TESTS=1 uv run pytest -m exchange
      (+ COINBASE_API_KEY / COINBASE_API_SECRET for the authenticated read-only checks)
"""

from __future__ import annotations

import os

import pytest

from scalper.domain.enums import ExchangeEnvironment as Env
from scalper.exchanges.base import assess_permissions
from scalper.exchanges.coinbase.adapter import CoinbaseAccountAdapter, CoinbaseProductCatalog
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.coinbase.execution import CoinbaseExecutionAdapter
from scalper.exchanges.rules import default_product_rules

ENABLED = os.environ.get("COINBASE_CONTRACT_TESTS") == "1"
KEY = os.environ.get("COINBASE_API_KEY")
SECRET = os.environ.get("COINBASE_API_SECRET")

pytestmark = [
    pytest.mark.exchange,
    pytest.mark.skipif(not ENABLED, reason="COINBASE_CONTRACT_TESTS=1 not set"),
]


async def test_static_sandbox_accounts_parse() -> None:
    adapter = CoinbaseAccountAdapter(Env.SANDBOX, None)
    try:
        balances = await adapter.fetch_balances()
    finally:
        await adapter.close()
    assert all(b.total >= 0 for b in balances)


async def test_public_btc_usd_product_rules() -> None:
    catalog = CoinbaseProductCatalog(Env.PRODUCTION)
    try:
        rules = await catalog.fetch_product_rules("BTC/USD")
    finally:
        await catalog.close()
    assert rules.exchange_symbol == "BTC-USD"
    assert rules.base_increment > 0 and rules.price_increment > 0


async def test_static_sandbox_historical_orders_lookup() -> None:
    exec_adapter = CoinbaseExecutionAdapter(
        Env.SANDBOX, None, default_product_rules("BTC/USD"), live_trading_enabled=False
    )
    try:
        # Unknown client_order_id cleanly returns None against Coinbase static sandbox
        found = await exec_adapter.get_order(client_order_id="sc_nonexistent_test_order")
        assert found is None
    finally:
        await exec_adapter.close()


@pytest.mark.skipif(not (KEY and SECRET), reason="COINBASE_API_KEY/SECRET not set")
async def test_production_key_is_view_trade_without_transfer() -> None:
    assert KEY and SECRET
    adapter = CoinbaseAccountAdapter(Env.PRODUCTION, load_signer(KEY, SECRET))
    try:
        perms = await adapter.fetch_key_permissions()
        assert assess_permissions(perms).ok, assess_permissions(perms).errors
        await adapter.fetch_balances()
        fee = await adapter.fetch_fee_tier()
        assert fee.taker_rate >= fee.maker_rate >= 0
    finally:
        await adapter.close()
