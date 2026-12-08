"""PostgreSQL integration tests for Multi-Instrument Trading Architecture (Phase 1):
1. ``GET /api/instruments`` & ``GET /api/instruments/strategies`` browsing and filtering.
2. Creating, starting, and backtesting ``ETH/USD`` (``crypto_momentum``) and ``SOL/USD``
   (``ema_scalper``) paper bots with dynamic base-asset ``PaperSession`` wallets.
3. Cross-instrument performance comparison (``GET /api/performance/by-instrument``) & symbol
   trade ledger / CSV export.
4. Strategy compatibility rejection (``422 strategy_instrument_incompatible``) and per-instrument
   live validation gate (``403 instrument_live_not_approved``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from scalper.api.deps import get_redis_dep
from scalper.core.config import get_settings
from scalper.db.models import Candle as CandleRow
from scalper.db.models import Position, Trade
from scalper.domain.enums import (
    ExitReason,
    PositionStatus,
    TradeOutcome,
    TradingMode,
)
from scalper.execution.preflight import LIVE_CONFIRMATION_PHRASE
from scalper.instruments.registry import get_instrument_registry, reset_instrument_registry
from scalper.marketdata.models import CandleSource
from tests.fakes import coinbase_test_credentials
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


class _StubRedis:
    async def mget(self, *keys: str) -> list[None]:
        return [None for _ in keys]


async def test_multi_instrument_registry_bots_backtest_and_cross_instrument_performance(
    api: ApiHarness,
) -> None:
    reset_instrument_registry()
    assert api.app is not None
    api.app.dependency_overrides[get_redis_dep] = lambda: _StubRedis()  # type: ignore[attr-defined]

    await api.signup_verified("multi-asset@example.com")

    # 1. Browse registered Phase 1 instruments & filter by asset class
    inst_res = await api.client.get("/api/instruments?asset_class=crypto")
    assert inst_res.status_code == 200
    items = inst_res.json()
    by_sym = {i["symbol"]: i for i in items}
    assert {"BTC/USD", "BTC/USDT", "ETH/USD", "SOL/USD"}.issubset(by_sym)
    assert by_sym["BTC/USD"]["live_trading_approved"] is True
    assert by_sym["ETH/USD"]["live_trading_approved"] is False
    assert by_sym["SOL/USD"]["lot_size"] == "0.001"
    assert "crypto_momentum" in by_sym["ETH/USD"]["compatible_strategies"]

    eq_res = await api.client.get("/api/instruments?asset_class=equity")
    assert eq_res.status_code == 200
    eq_by_sym = {i["symbol"]: i for i in eq_res.json()}
    assert {"SPY/USD", "QQQ/USD", "NVDA/USD", "AAPL/USD"}.issubset(eq_by_sym)
    assert eq_by_sym["SPY/USD"]["exchange"] == "alpaca"
    assert eq_by_sym["SPY/USD"]["live_trading_approved"] is False
    assert "equity_session_momentum" in eq_by_sym["SPY/USD"]["compatible_strategies"]

    fx_empty = await api.client.get("/api/instruments?asset_class=forex")
    assert fx_empty.status_code == 200
    assert fx_empty.json() == []

    sol_detail = await api.client.get("/api/instruments/SOL/USD")
    assert sol_detail.status_code == 200
    assert sol_detail.json()["base_currency"] == "SOL"

    strats_res = await api.client.get("/api/instruments/strategies?symbol=ETH/USD")
    assert strats_res.status_code == 200
    strat_codes = {s["code"] for s in strats_res.json()}
    assert {"ema_scalper", "crypto_momentum"}.issubset(strat_codes)

    # 2. Create & start ETH/USD (crypto_momentum) and SOL/USD (ema_scalper) paper bots
    eth_bot_res = await api.client.post(
        "/api/bots",
        json={
            "name": "ETH Momentum Paper",
            "exchange": "coinbase",
            "symbol": "ETH/USD",
            "strategy_code": "crypto_momentum",
            "mode": "paper",
        },
    )
    assert eth_bot_res.status_code == 201, eth_bot_res.text
    eth_bot_id = uuid.UUID(eth_bot_res.json()["id"])

    eth_started = await api.client.post(
        f"/api/bots/{eth_bot_id}/start",
        json={"initial_quote_balance": "5000"},
    )
    assert eth_started.status_code == 200
    eth_ps = eth_started.json()["paper_session"]
    assert eth_ps is not None
    assert "ETH" in eth_ps["balances"]
    assert eth_ps["starting_balances"]["USD"] == "5000"

    sol_bot_res = await api.client.post(
        "/api/bots",
        json={
            "name": "SOL Scalper Paper",
            "exchange": "coinbase",
            "symbol": "SOL/USD",
            "strategy_code": "ema_scalper",
            "mode": "paper",
        },
    )
    assert sol_bot_res.status_code == 201, sol_bot_res.text
    sol_bot_id = uuid.UUID(sol_bot_res.json()["id"])

    # 3. Seed historical ETH/USD 1m candles and execute an ETH/USD crypto_momentum backtest
    base_ts = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    for i in range(90):
        px = Decimal("3400") + Decimal(i) * Decimal("1.5")
        open_t = base_ts + timedelta(minutes=i)
        api.session.add(
            CandleRow(
                exchange="coinbase",
                symbol="ETH/USD",
                interval="1m",
                open_time=open_t,
                close_time=open_t + timedelta(minutes=1),
                open=px,
                high=px + Decimal("3"),
                low=px - Decimal("2"),
                close=px + Decimal("1.2"),
                volume=Decimal("25") + Decimal(i % 10),
                quote_volume=(px * Decimal("25")),
                trade_count=120,
                taker_buy_volume=Decimal("14"),
                source=CandleSource.REST.value,
                is_closed=True,
            )
        )
    await api.session.flush()

    bt_res = await api.client.post(
        "/api/backtests?wait=true",
        json={
            "exchange": "coinbase",
            "symbol": "ETH/USD",
            "candle_interval": "1m",
            "strategy_code": "crypto_momentum",
            "data_start": base_ts.isoformat(),
            "data_end": (base_ts + timedelta(minutes=89)).isoformat(),
        },
    )
    assert bt_res.status_code == 202, bt_res.text
    assert bt_res.json()["symbol"] == "ETH/USD"
    assert bt_res.json()["status"] == "completed"

    # 4. Record closed trades on ETH/USD and SOL/USD and verify cross-instrument comparison
    now = datetime.now(UTC)
    for b_id, sym, strat, px, net in (
        (eth_bot_id, "ETH/USD", "crypto_momentum", Decimal("3500"), Decimal("22.50")),
        (sol_bot_id, "SOL/USD", "ema_scalper", Decimal("190"), Decimal("-6.25")),
    ):
        pos = Position(
            bot_id=b_id,
            mode=TradingMode.PAPER,
            symbol=sym,
            status=PositionStatus.CLOSED,
            quantity=Decimal(0),
            avg_entry_price=px,
            cost_basis_quote=Decimal(0),
            entry_fees_quote=Decimal("1.00"),
            opened_at=now - timedelta(minutes=8),
            closed_at=now - timedelta(minutes=2),
        )
        api.session.add(pos)
        await api.session.flush()
        api.session.add(
            Trade(
                bot_id=b_id,
                position_id=pos.id,
                mode=TradingMode.PAPER,
                symbol=sym,
                strategy_code=strat,
                entry_price=px,
                exit_price=px + (Decimal("25") if net > 0 else Decimal("-3")),
                quantity=Decimal("1"),
                entry_time=now - timedelta(minutes=8),
                exit_time=now - timedelta(minutes=2),
                fees_quote=Decimal("2.50"),
                gross_pnl=net + Decimal("2.50"),
                net_pnl=net,
                return_pct=Decimal("0.64") if net > 0 else Decimal("-3.28"),
                outcome=TradeOutcome.WIN if net > 0 else TradeOutcome.LOSS,
                exit_reason=ExitReason.TAKE_PROFIT if net > 0 else ExitReason.STOP_LOSS,
            )
        )
    await api.session.flush()

    eth_trades = await api.client.get("/api/trades?symbol=ETH/USD")
    assert eth_trades.status_code == 200
    assert len(eth_trades.json()) == 1
    assert eth_trades.json()[0]["symbol"] == "ETH/USD"

    comp_res = await api.client.get("/api/performance/by-instrument?mode=paper")
    assert comp_res.status_code == 200
    comp_by_sym = {r["symbol"]: r for r in comp_res.json()}
    assert Decimal(comp_by_sym["ETH/USD"]["net_pnl"]) == Decimal("22.50")
    assert Decimal(comp_by_sym["SOL/USD"]["net_pnl"]) == Decimal("-6.25")


async def test_strategy_incompatibility_rejected_and_unvalidated_instrument_blocked_from_live(
    api: ApiHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = reset_instrument_registry()
    # Register a Phase 3 U.S. equity instrument in the registry
    reg.register_from_dict(
        {
            "exchange": "coinbase",
            "symbol": "AAPL/USD",
            "display_name": "Apple Inc.",
            "asset_class": "equity",
            "instrument_type": "equity_spot",
            "schedule": "us_equities",
            "lot_size": "1",
            "tick_size": "0.01",
        }
    )
    try:
        await api.signup_verified("incompat-gate@example.com")

        # 1. Crypto-spot strategy ema_scalper MUST be rejected on EQUITY_SPOT instrument AAPL/USD
        bad_bot = await api.client.post(
            "/api/bots",
            json={
                "name": "Invalid Equity Scalper",
                "exchange": "coinbase",
                "symbol": "AAPL/USD",
                "strategy_code": "ema_scalper",
                "mode": "paper",
            },
        )
        assert bad_bot.status_code == 422
        assert bad_bot.json()["error"]["code"] == "strategy_instrument_incompatible"

        now = datetime.now(UTC)
        bad_bt = await api.client.post(
            "/api/backtests",
            json={
                "exchange": "coinbase",
                "symbol": "AAPL/USD",
                "strategy_code": "ema_scalper",
                "data_start": (now - timedelta(days=2)).isoformat(),
                "data_end": (now - timedelta(days=1)).isoformat(),
            },
        )
        assert bad_bt.status_code == 422
        assert bad_bt.json()["error"]["code"] == "strategy_instrument_incompatible"

        # 2. ETH/USD is valid for Sandbox Preview, but blocked from Live promotion when
        # live_approved_symbols=["BTC/USD"] (even if global live_trading_enabled=True).
        cb_key, cb_secret = coinbase_test_credentials()
        acct_res = await api.client.post(
            "/api/exchanges/connect",
            json={
                "exchange": "coinbase",
                "environment": "production",
                "label": "cb-eth-gate",
                "api_key": cb_key,
                "api_secret": cb_secret,
            },
        )
        assert acct_res.status_code == 201
        acct_id = acct_res.json()["account"]["id"]

        eth_sb = await api.client.post(
            "/api/bots",
            json={
                "name": "ETH Sandbox Gate Test",
                "exchange": "coinbase",
                "symbol": "ETH/USD",
                "strategy_code": "crypto_momentum",
                "mode": "sandbox",
                "exchange_account_id": acct_id,
                "take_profit_pct": "2.0",
            },
        )
        assert eth_sb.status_code == 201, eth_sb.text
        eth_bot_id = eth_sb.json()["id"]

        settings = get_settings()
        monkeypatch.setattr(settings, "live_trading_enabled", True)
        monkeypatch.setattr(settings, "live_approved_symbols", ["BTC/USD"])
        reg.apply_live_approval_list(["BTC/USD"])

        pf = await api.client.post(
            f"/api/bots/{eth_bot_id}/preflight",
            json={"target_mode": "live"},
        )
        assert pf.status_code == 200
        pf_checks = {c["name"]: c for c in pf.json()["checks"]}
        assert pf_checks["instrument_live_approved"]["passed"] is False

        confirm_eth = await api.client.post(
            f"/api/bots/{eth_bot_id}/confirm-live",
            json={
                "confirmation_phrase": LIVE_CONFIRMATION_PHRASE,
                "acknowledge_loss_risk": True,
            },
        )
        assert confirm_eth.status_code == 403
        assert confirm_eth.json()["error"]["code"] == "instrument_live_not_approved"
    finally:
        reset_instrument_registry()
        assert get_instrument_registry().get_by_symbol("AAPL/USD") is None
