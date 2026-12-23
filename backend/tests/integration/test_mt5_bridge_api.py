"""PostgreSQL integration tests for the managed MT5 Desktop UI + Bridge container API:
- ``GET /api/exchanges/mt5-bridge/status``
- ``POST /api/exchanges/mt5-bridge/link`` (1-click KeyRing-encrypted linking + live balance read)
"""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from scalper.api.routers.exchanges import (
    get_account_adapter_factory,
    get_mt5_bridge_transport,
)
from scalper.core.config import get_settings
from scalper.db.models import ApiCredential, ExchangeAccount
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import AccountAdapterFactory
from scalper.exchanges.mt5.adapter import Mt5AccountAdapter
from scalper.exchanges.mt5.bridge_server import create_mt5_bridge_app
from scalper.exchanges.mt5.client import load_mt5_credentials
from scalper.exchanges.registry import build_account_adapter
from tests.integration.conftest import ApiHarness
from tests.unit.test_mt5_bridge_server import TEST_TOKEN, FakeWineIpcBackend

pytestmark = pytest.mark.integration


async def test_managed_mt5_bridge_status_and_one_click_encrypted_link(api: ApiHarness) -> None:
    await api.signup_verified("gold-mt5-operator@example.com")

    # 1. Unconfigured by default -> configured=False, zero secrets leaked
    unconf = await api.client.get("/api/exchanges/mt5-bridge/status")
    assert unconf.status_code == 200
    assert unconf.json()["configured"] is False

    # 2. Wire in-process MT5 Bridge container app + Settings overrides
    fake_ipc = FakeWineIpcBackend()
    fake_ipc.logged_in = False
    bridge_app = create_mt5_bridge_app(bridge_token=TEST_TOKEN, backend=fake_ipc)
    bridge_transport = httpx.ASGITransport(app=bridge_app)

    base_settings = get_settings()
    configured_settings = base_settings.model_copy(
        update={
            "mt5_bridge_url": "https://mt5-bridge:8443",
            "mt5_bridge_token": SecretStr(TEST_TOKEN),
            "mt5_bridge_novnc_url": "http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale",
        }
    )

    def _mt5_aware_factory(
        exchange: str, env: ExchangeEnvironment, api_key: str, api_secret: str
    ) -> object:
        if exchange == "mt5":
            return Mt5AccountAdapter(
                env,
                load_mt5_credentials(api_key, api_secret),
                transport=bridge_transport,
            )
        return build_account_adapter(exchange, env, api_key, api_secret)

    api.app.dependency_overrides[get_settings] = lambda: configured_settings
    api.app.dependency_overrides[get_mt5_bridge_transport] = lambda: bridge_transport
    api.app.dependency_overrides[get_account_adapter_factory] = (
        lambda: _mt5_aware_factory  # type: ignore[return-value]
    )
    try:
        # 3. Reachable while terminal has no broker logged in yet -> linking is rejected (409)
        st_logged_out = await api.client.get("/api/exchanges/mt5-bridge/status")
        assert st_logged_out.status_code == 200
        body_out = st_logged_out.json()
        assert body_out["configured"] is True
        assert body_out["reachable"] is True
        assert body_out["logged_in"] is False
        assert TEST_TOKEN not in st_logged_out.text

        link_early = await api.client.post(
            "/api/exchanges/mt5-bridge/link",
            json={"label": "mt5-gold-demo"},
        )
        assert link_early.status_code == 409
        assert link_early.json()["error"]["code"] == "mt5_terminal_not_logged_in"

        # 4. Operator signs into broker account inside noVNC MT5 Desktop UI and enables Algo Trading
        fake_ipc.logged_in = True
        st_ready = await api.client.get("/api/exchanges/mt5-bridge/status")
        assert st_ready.status_code == 200
        ready_json = st_ready.json()
        assert ready_json["logged_in"] is True
        assert ready_json["account_login"] == "50192834"
        assert ready_json["broker_server"] == "MetaQuotes-Demo"
        assert ready_json["recommended_environment"] == "sandbox"
        assert ready_json["trade_allowed"] is True
        assert TEST_TOKEN not in st_ready.text

        # Stale expected_account_login guard catches account switches (409)
        mismatch = await api.client.post(
            "/api/exchanges/mt5-bridge/link",
            json={"label": "mt5-gold-demo", "expected_account_login": "11112222"},
        )
        assert mismatch.status_code == 409
        assert mismatch.json()["error"]["code"] == "mt5_account_changed"

        # 5. 1-Click Link seals composite URL|login & Bearer token via KeyRing (AES-256-GCM)
        linked = await api.client.post(
            "/api/exchanges/mt5-bridge/link",
            json={"label": "mt5-gold-demo", "expected_account_login": "50192834"},
        )
        assert linked.status_code == 201, linked.text
        assert TEST_TOKEN not in linked.text
        acct_json = linked.json()["account"]
        assert acct_json["exchange"] == "mt5"
        assert acct_json["environment"] == "sandbox"
        assert acct_json["key_hint"] == "2834"
        assert acct_json["can_view"] is True
        assert acct_json["can_trade"] is True
        assert acct_json["transfer_enabled"] is False

        # Verify raw database ciphertext never contains plaintext token or bridge URL
        db_acct = (
            await api.session.execute(
                select(ExchangeAccount).where(ExchangeAccount.exchange == "mt5")
            )
        ).scalar_one()
        cred = (
            await api.session.execute(
                select(ApiCredential).where(ApiCredential.exchange_account_id == db_acct.id)
            )
        ).scalar_one()
        assert TEST_TOKEN.encode("utf-8") not in cred.secret_ciphertext
        assert b"50192834" not in cred.key_ciphertext

        # 6. Read live USD + XAU balances from the linked container bridge session
        bal_r = await api.client.get(f"/api/exchanges/{acct_json['id']}/balances")
        assert bal_r.status_code == 200, bal_r.text
        by_asset = {b["asset"]: b for b in bal_r.json()["balances"]}
        assert by_asset["USD"]["available"] == "9850"
        assert by_asset["XAU"]["available"] == "0.15"
    finally:
        api.app.dependency_overrides.pop(get_settings, None)
        api.app.dependency_overrides.pop(get_mt5_bridge_transport, None)
        api.app.dependency_overrides.pop(get_account_adapter_factory, None)
        _: type[AccountAdapterFactory]
