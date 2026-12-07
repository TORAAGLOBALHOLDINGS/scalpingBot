"""Unit tests for Phase 10 Prometheus instrumentation and /metrics bearer-token protection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from scalper.accounting.fees import FeeModel
from scalper.api.main import create_app
from scalper.core.config import AppEnv, Settings, get_settings
from scalper.domain.enums import OrderType, Side
from scalper.exchanges.rules import default_product_rules
from scalper.marketdata.orderbook import BookTop
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits


@pytest.mark.asyncio
async def test_metrics_endpoint_open_when_no_bearer_token_configured() -> None:
    settings = Settings(app_env=AppEnv.TEST, metrics_bearer_token=None)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    engine = RiskEngine()
    engine.evaluate(
        OrderIntent(
            purpose=IntentPurpose.ENTRY,
            side=Side.BUY,
            quantity=Decimal("0.001"),
            price_ref=Decimal("100000"),
            order_type=OrderType.LIMIT,
            meta={"take_profit_pct": Decimal("0.6"), "stop_loss_pct": Decimal("0.35")},
        ),
        RiskLimits(
            capital_per_trade_pct=Decimal("5"),
            max_position_quote=Decimal("1000"),
            max_open_positions=1,
            max_daily_loss_quote=Decimal("100"),
            max_drawdown_pct=Decimal("5"),
            max_spread_bps=Decimal("10"),
            max_slippage_bps=Decimal("10"),
            min_ai_confidence=Decimal("0.60"),
            use_ai_filter=False,
            max_trades_per_day=20,
            loss_streak_cooldown_n=3,
            cooldown=timedelta(minutes=30),
        ),
        AccountState(
            available_quote=Decimal("10000"),
            available_base=Decimal("0"),
            equity_quote=Decimal("10000"),
            peak_equity_quote=Decimal("10000"),
            open_positions=0,
            exposure_quote=Decimal("0"),
            realized_pnl_today=Decimal("0"),
            unrealized_pnl=Decimal("0"),
            trades_today=0,
            consecutive_losses=0,
            last_loss_at=None,
            unresolved_orders=0,
        ),
        MarketState(
            feed_live=True,
            book=BookTop(
                best_bid=Decimal("99999"),
                best_ask=Decimal("100000"),
                best_bid_qty=Decimal("0.5"),
                best_ask_qty=Decimal("0.5"),
                mid=Decimal("99999.5"),
                spread=Decimal("1"),
                spread_bps=Decimal("0.1"),
                bid_depth_quote=Decimal("50000"),
                ask_depth_quote=Decimal("50000"),
                imbalance=Decimal("0"),
                depth_levels=10,
                ts=now,
            ),
            asks=[(Decimal("100000"), Decimal("1.0"))],
            bids=[(Decimal("99999"), Decimal("1.0"))],
            rules=default_product_rules("BTC/USD"),
            now=now,
        ),
        FeeModel(maker_rate=Decimal("0.0005"), taker_rate=Decimal("0.0005")),
        KillSwitchState(active=False),
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/metrics")
        assert resp.status_code == 200
        body = resp.text
        assert "scalper_risk_checks_total" in body
        assert "scalper_risk_decisions_total" in body
        assert "scalper_http_requests_total" in body


@pytest.mark.asyncio
async def test_metrics_endpoint_enforces_bearer_token_when_configured() -> None:
    token = "prom-scrape-secret-token-0123456789"
    settings = Settings(app_env=AppEnv.TEST, metrics_bearer_token=SecretStr(token))
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        unauth = await client.get("/metrics")
        assert unauth.status_code == 401

        wrong = await client.get("/metrics", headers={"Authorization": "Bearer wrong-token"})
        assert wrong.status_code == 401

        ok = await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        assert "scalper_http_requests_total" in ok.text
