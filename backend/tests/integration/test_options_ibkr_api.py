"""End-to-end integration tests for the Interactive Brokers (IBKR) Options Brokerage Adapter
across `/api/options/brokers/*`, `/api/options/scanner`, `/api/options/chains/*`, and OMS."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from scalper.options.api.router import get_options_broker_factory
from scalper.options.brokers.ibkr.adapter import IbkrAdapter
from scalper.options.persistence.models import OptionsMarketQuote
from tests.integration.conftest import ApiHarness
from tests.unit.test_options_ibkr_adapter import IbkrMockServer

pytestmark = pytest.mark.integration


async def test_ibkr_onboarding_balances_scanner_chains_and_paper_order_e2e(
    api: ApiHarness,
) -> None:
    ibkr_mock = IbkrMockServer()
    api.app.dependency_overrides[get_options_broker_factory] = lambda: (  # type: ignore[attr-defined]
        lambda _b, env, creds: IbkrAdapter(
            env, creds, transport=ibkr_mock.transport(), backoff_base=0.001
        )
    )
    try:
        await api.signup_verified("ibkr-trader@example.com")

        # 1. `/api/options/brokers/supported` lists tastytrade, Tradier, and Interactive Brokers
        sup_r = await api.client.get("/api/options/brokers/supported")
        assert sup_r.status_code == 200
        brokers = {b["id"]: b for b in sup_r.json()}
        assert {"tastytrade", "tradier", "ibkr"} <= set(brokers.keys())
        assert brokers["ibkr"]["display_name"] == "Interactive Brokers"
        ref_field = next(
            f for f in brokers["ibkr"]["credential_fields"] if f["name"] == "refresh_token"
        )
        assert ref_field["required"] is False

        # 2. Connect IBKR Paper/Sandbox account (live U-account filtered out automatically)
        secret_tok = ibkr_mock.expected_token
        conn_r = await api.client.post(
            "/api/options/brokers/connect",
            json={
                "broker": "ibkr",
                "environment": "sandbox",
                "label": "ibkr-paper",
                "client_id": "DU1234567",
                "client_secret": secret_tok,
            },
        )
        assert conn_r.status_code == 201, conn_r.text
        assert secret_tok not in conn_r.text
        acct = conn_r.json()["account"]
        assert acct["broker"] == "ibkr"
        assert acct["broker_account_number"] == "DU1234567"
        assert acct["account_type"] == "cash"
        assert acct["trading_mode"] == "paper"
        assert acct["live_enabled"] is False

        # 3. Fetch IBKR balances & verify settled-cash clamping
        bal_r = await api.client.get(f"/api/options/brokers/{acct['id']}/balances")
        assert bal_r.status_code == 200, bal_r.text
        assert bal_r.json()["settled_cash_estimate"] == "94.25"

        # 4. Run Market Scanner using IBKR marketdata snapshots + 5m history bars
        await api.client.put("/api/options/watchlist", json={"symbols": ["F"]})
        scan_r = await api.client.get("/api/options/scanner?refresh_live=true")
        assert scan_r.status_code == 200, scan_r.text
        assert scan_r.json()["data_status"].startswith("ibkr_rest_events_")
        f_row = scan_r.json()["items"][0]
        assert f_row["symbol"] == "F"
        assert Decimal(f_row["underlying_price"]) == Decimal("11.045")

        # 5. Explore Options Chain + IBKR Greeks for F
        chain_r = await api.client.get("/api/options/chains/F?refresh_live=true")
        assert chain_r.status_code == 200, chain_r.text
        chain = chain_r.json()
        assert chain["selected_expiration"] == "2026-12-31"
        row_11 = next(r for r in chain["rows"] if Decimal(r["strike"]) == Decimal("11"))
        assert row_11["call"]["occ_symbol"] == "F     261231C00011000"
        assert row_11["call"]["bid"] == "0.11"
        assert row_11["call"]["ask"] == "0.12"
        assert row_11["call"]["delta"] == "0.51"

        # Verify persisted quote row records source="ibkr"
        q_row = (
            (
                await api.session.execute(
                    select(OptionsMarketQuote).where(
                        OptionsMarketQuote.occ_symbol == "F     261231C00011000"
                    )
                )
            )
            .scalars()
            .first()
        )
        assert q_row is not None
        assert q_row.source == "ibkr"

        # 6. Widen trading hours window to 00:00-23:59 so time-of-day test run approves Check #13
        prof_cur = (await api.client.get("/api/options/risk-profile")).json()
        await api.client.put(
            "/api/options/risk-profile",
            json={
                **{
                    k: prof_cur[k]
                    for k in (
                        "name",
                        "account_type",
                        "starting_capital",
                        "max_premium_per_trade",
                        "preferred_premium_min",
                        "preferred_premium_max",
                        "max_contracts",
                        "max_loss_per_trade",
                        "max_daily_loss",
                        "max_trades_per_day",
                        "max_open_positions",
                        "max_consecutive_losses",
                        "allow_overnight",
                        "allow_0dte",
                        "settled_cash_only",
                        "allowed_rights",
                        "min_dte",
                        "max_dte",
                        "allowed_underlyings",
                        "timezone",
                        "commission_per_contract_open",
                        "commission_per_contract_close",
                        "fees_per_contract",
                        "max_spread_pct",
                        "max_quote_age_seconds",
                    )
                },
                "max_loss_per_trade": "15",
                "trading_start": "00:00",
                "trading_end": "23:59",
                "force_exit_time": "23:59",
            },
        )

        # Preview order against IBKR-sourced fresh two-sided quote!
        prev_r = await api.client.post(
            "/api/options/orders/preview",
            json={
                "occ_symbol": "F     261231C00011000",
                "action": "buy_to_open",
                "quantity": 1,
                "limit_price": "0.12",
            },
        )
        assert prev_r.status_code == 200, prev_r.text
        assert prev_r.json()["risk_validation"]["estimated_debit"] == "12"
    finally:
        api.app.dependency_overrides.pop(get_options_broker_factory, None)  # type: ignore[attr-defined]
