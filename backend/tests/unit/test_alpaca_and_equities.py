"""Unit tests for Phase 2 U.S. Equities: Alpaca Markets adapter & ``equity_session_momentum``."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from scalper.accounting.fees import FeeModel
from scalper.domain.enums import (
    AssetClass,
    ExchangeEnvironment,
    ExitReason,
    InstrumentTradingStatus,
    InstrumentType,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
    VenueCategory,
)
from scalper.exchanges.alpaca.adapter import (
    AlpacaAccountAdapter,
    AlpacaProductCatalog,
    from_alpaca_symbol,
    to_alpaca_symbol,
)
from scalper.exchanges.alpaca.client import (
    AlpacaRestClient,
    load_alpaca_credentials,
    normalize_alpaca_credentials,
)
from scalper.exchanges.alpaca.execution import (
    AlpacaExecutionAdapter,
    build_alpaca_order_payload,
)
from scalper.exchanges.alpaca.market_data import (
    AlpacaMarketData,
    parse_alpaca_bar,
    parse_alpaca_ws_frame,
)
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeOrderRequest,
    ExchangeRejected,
    ExchangeUnavailable,
    assess_permissions,
)
from scalper.exchanges.coinbase.ws import FeedError
from scalper.exchanges.registry import get_spec, supported_exchange_ids
from scalper.instruments.registry import get_instrument_registry, reset_instrument_registry
from scalper.marketdata.models import BookEvent, FeedHealthy, TickerEvent, TradeEvent
from scalper.marketdata.orderbook import BookTop
from scalper.risk.asset_profiles import size_by_instrument
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.strategies.base import MarketContext, NoTradeReason, PositionView
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.equity_session_momentum import (
    EquitySessionMomentumParams,
    EquitySessionMomentumStrategy,
)
from scalper.strategies.registry import get_strategy, list_strategies

TEST_PAPER_KEY = "PKTESTALPACAKEY12345"
TEST_SECRET = "TestAlpacaSecretKeyValue_1234567890"
NY_TZ = ZoneInfo("America/New_York")


def test_alpaca_credentials_and_symbol_normalization() -> None:
    key, secret = normalize_alpaca_credentials(f"  {TEST_PAPER_KEY.lower()} ", f" {TEST_SECRET} ")
    assert key == TEST_PAPER_KEY
    assert secret == TEST_SECRET

    with pytest.raises(ValueError, match="Invalid Alpaca API Key ID"):
        normalize_alpaca_credentials("bad!", TEST_SECRET)
    with pytest.raises(ValueError, match="Invalid Alpaca API Secret Key"):
        normalize_alpaca_credentials(TEST_PAPER_KEY, "too_short")

    assert to_alpaca_symbol("spy/usd") == "SPY"
    assert to_alpaca_symbol("NVDA") == "NVDA"
    assert from_alpaca_symbol("aapl") == "AAPL/USD"
    with pytest.raises(ValueError, match="USD quote currency"):
        to_alpaca_symbol("SPY/EUR")


@pytest.mark.asyncio
async def test_alpaca_rest_client_decimal_parsing_get_retry_and_no_post_retry() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert request.headers["APCA-API-KEY-ID"] == TEST_PAPER_KEY
        assert request.headers["APCA-API-SECRET-KEY"] == TEST_SECRET
        if request.method == "GET" and len(calls) == 1:
            return httpx.Response(503, json={"message": "temporary upstream outage"})
        if request.method == "GET":
            return httpx.Response(200, text='{"cash": 25000.15, "equity": "25000.15"}')
        if request.method == "POST":
            return httpx.Response(503, json={"message": "gateway timeout on order submit"})
        return httpx.Response(401, json={"code": 40110000, "message": "unauthorized"})

    creds = load_alpaca_credentials(TEST_PAPER_KEY, TEST_SECRET)
    client = AlpacaRestClient(
        ExchangeEnvironment.SANDBOX,
        creds,
        transport=httpx.MockTransport(handler),
        backoff_base=0.001,
    )
    try:
        assert client.base_url == "https://paper-api.alpaca.markets"
        res = await client.get("/v2/account")
        assert isinstance(res["cash"], Decimal)
        assert res["cash"] == Decimal("25000.15")
        assert calls == [("GET", "/v2/account"), ("GET", "/v2/account")]

        # POST must NEVER auto-retry on 5xx so OrderManager never double-submits orders.
        with pytest.raises(ExchangeUnavailable) as exc_info:
            await client.post("/v2/orders", {"symbol": "SPY"})
        assert TEST_SECRET not in str(exc_info.value)
        assert calls.count(("POST", "/v2/orders")) == 1

        with pytest.raises(ExchangeAuthError):
            await client.delete("/v2/orders/ord-1")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_alpaca_account_adapter_permissions_balances_fees_and_clock() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/account":
            return httpx.Response(
                200,
                json={
                    "id": "acct-uuid-1",
                    "account_number": "PA987654321",
                    "status": "ACTIVE",
                    "trading_blocked": False,
                    "account_blocked": False,
                    "transfers_blocked": False,
                    "pattern_day_trader": False,
                    "daytrade_count": 1,
                    "shorting_enabled": True,
                    "multiplier": "2",
                    "cash": "15000.50",
                    "non_marginable_buying_power": "14200.25",
                },
            )
        if request.url.path == "/v2/positions":
            return httpx.Response(
                200,
                json=[
                    {"symbol": "SPY", "side": "long", "qty": "10", "qty_available": "8"},
                    {"symbol": "NVDA", "side": "long", "qty": "4.5", "qty_available": "4.5"},
                ],
            )
        if request.url.path == "/v2/clock":
            return httpx.Response(
                200,
                json={
                    "timestamp": "2026-12-08T15:00:00Z",
                    "is_open": True,
                    "next_open": "2026-12-09T14:30:00Z",
                    "next_close": "2026-12-08T21:00:00Z",
                },
            )
        return httpx.Response(404)

    creds = load_alpaca_credentials(TEST_PAPER_KEY, TEST_SECRET)
    adapter = AlpacaAccountAdapter(
        ExchangeEnvironment.SANDBOX,
        creds,
        transport=httpx.MockTransport(handler),
    )
    try:
        perms = await adapter.fetch_key_permissions()
        assessment = assess_permissions(perms)
        assert assessment.ok, assessment.errors
        assert perms.portfolio_id == "PA987654321"
        assert perms.can_transfer is False

        balances = {b.asset: b for b in await adapter.fetch_balances()}
        assert balances["USD"].available == Decimal("14200.25")
        assert balances["USD"].hold == Decimal("800.25")
        assert balances["SPY"].available == Decimal("8")
        assert balances["SPY"].hold == Decimal("2")
        assert balances["NVDA"].available == Decimal("4.5")

        fees = await adapter.fetch_fee_tier()
        assert fees.maker_rate == Decimal("0.0000")
        assert fees.taker_rate == Decimal("0.0000")

        clock = await adapter.fetch_market_clock()
        assert clock.is_open is True
        assert clock.next_close == datetime(2026, 12, 8, 21, 0, tzinfo=UTC)
    finally:
        await adapter.close()


@pytest.mark.asyncio
async def test_alpaca_product_catalog_fallback_and_authenticated_asset_lookup() -> None:
    reset_instrument_registry()
    unauth = AlpacaProductCatalog(ExchangeEnvironment.SANDBOX)
    try:
        fallback_rules = await unauth.fetch_product_rules("SPY/USD")
        assert fallback_rules.symbol == "SPY/USD"
        assert fallback_rules.exchange_symbol == "SPY"
        assert fallback_rules.price_increment == Decimal("0.01")
        assert fallback_rules.trading_enabled is True
    finally:
        await unauth.close()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/assets/AAPL"
        return httpx.Response(
            200,
            json={
                "symbol": "AAPL",
                "status": "active",
                "tradable": True,
                "fractionable": False,
                "price_increment": "0.01",
            },
        )

    creds = load_alpaca_credentials(TEST_PAPER_KEY, TEST_SECRET)
    auth_cat = AlpacaProductCatalog(
        ExchangeEnvironment.SANDBOX,
        creds,
        transport=httpx.MockTransport(handler),
    )
    try:
        rules = await auth_cat.fetch_product_rules("AAPL/USD")
        assert rules.base_increment == Decimal("1")
        assert rules.base_min_size == Decimal("1")
        assert rules.price_increment == Decimal("0.01")
    finally:
        await auth_cat.close()


@pytest.mark.asyncio
async def test_alpaca_market_data_paginated_bars_and_ws_frame_parsing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/stocks/SPY/bars"
        assert request.url.params["timeframe"] == "1Min"
        assert request.url.params["feed"] == "iex"
        if "page_token" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "bars": [
                        {
                            "t": "2026-12-08T14:35:00Z",
                            "o": 595.10,
                            "h": 595.45,
                            "l": 595.00,
                            "c": 595.30,
                            "v": 12450,
                            "n": 182,
                            "vw": 595.22,
                        }
                    ],
                    "next_page_token": "tok-page-2",
                },
            )
        return httpx.Response(
            200,
            json={
                "bars": [
                    {
                        "t": "2026-12-08T14:36:00Z",
                        "o": 595.30,
                        "h": 595.80,
                        "l": 595.25,
                        "c": 595.75,
                        "v": 18900,
                        "n": 240,
                        "vw": 595.55,
                    }
                ],
                "next_page_token": None,
            },
        )

    creds = load_alpaca_credentials(TEST_PAPER_KEY, TEST_SECRET)
    md = AlpacaMarketData(
        credentials=creds,
        transport=httpx.MockTransport(handler),
    )
    try:
        candles = await md.fetch_candles(
            "SPY/USD",
            "1m",
            datetime(2026, 12, 8, 14, 35, tzinfo=UTC),
            datetime(2026, 12, 8, 14, 37, tzinfo=UTC),
        )
        assert len(candles) == 2
        assert candles[0].symbol == "SPY/USD"
        assert candles[0].close == Decimal("595.30")
        assert candles[0].trade_count == 182
        assert candles[0].quote_volume == Decimal("12450") * Decimal("595.22")
        assert candles[1].close == Decimal("595.75")
    finally:
        await md.close()

    ws_items = parse_alpaca_ws_frame(
        [
            {"T": "subscription", "trades": ["SPY"], "quotes": ["SPY"]},
            {
                "T": "q",
                "S": "SPY",
                "bp": Decimal("595.70"),
                "bs": Decimal("400"),
                "ap": Decimal("595.72"),
                "as": Decimal("300"),
                "t": "2026-12-08T14:37:01.123456789Z",
            },
            {
                "T": "t",
                "S": "SPY",
                "i": 9981,
                "p": Decimal("595.71"),
                "s": Decimal("50"),
                "t": "2026-12-08T14:37:01.500000Z",
            },
        ],
        frozenset({"SPY"}),
    )
    assert any(isinstance(i, FeedHealthy) for i in ws_items)
    assert any(isinstance(i, BookEvent) and i.symbol == "SPY/USD" for i in ws_items)
    assert any(isinstance(i, TickerEvent) and i.best_bid == Decimal("595.70") for i in ws_items)
    trades = [i for i in ws_items if isinstance(i, TradeEvent)]
    assert len(trades) == 1 and trades[0].price == Decimal("595.71")

    with pytest.raises(FeedError, match="alpaca_ws_error_402"):
        parse_alpaca_ws_frame([{"T": "error", "code": 402, "msg": "auth failed"}], frozenset())

    # Bad OHLC bar rejected cleanly
    with pytest.raises(ExchangeError, match="OHLC sanity check"):
        parse_alpaca_bar(
            "SPY/USD",
            "1m",
            {"t": "2026-12-08T14:35:00Z", "o": 500, "h": 490, "l": 495, "c": 498, "v": 100},
        )


@pytest.mark.asyncio
async def test_alpaca_execution_adapter_safety_gates_fractional_rules_and_reconciliation() -> None:
    reset_instrument_registry()
    spy_rules = get_instrument_registry().require("SPY/USD", exchange="alpaca").to_product_rules()
    creds = load_alpaca_credentials(TEST_PAPER_KEY, TEST_SECRET)

    # 1. Production order submission MUST refuse when live_trading_enabled=False
    prod_blocked = AlpacaExecutionAdapter(
        ExchangeEnvironment.PRODUCTION,
        creds,
        spy_rules,
        live_trading_enabled=False,
        transport=httpx.MockTransport(lambda _: httpx.Response(200)),
    )
    try:
        with pytest.raises(ExchangeRejected, match="SCALPER_LIVE_TRADING_ENABLED=false"):
            await prod_blocked.submit_order(
                ExchangeOrderRequest(
                    client_order_id="cid-prod-blocked",
                    symbol="SPY/USD",
                    side=Side.BUY,
                    order_type=OrderType.MARKET,
                    quantity=Decimal("1"),
                )
            )
    finally:
        await prod_blocked.close()

    # 2. Fractional shares map GTC -> 'day', reject IOC/FOK, and reject post_only
    frac_payload = build_alpaca_order_payload(
        ExchangeOrderRequest(
            client_order_id="cid-frac-1",
            symbol="SPY/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("1.25"),
            price=Decimal("595.128"),
            time_in_force=TimeInForce.GTC,
        ),
        spy_rules,
    )
    assert frac_payload["symbol"] == "SPY"
    assert frac_payload["qty"] == "1.25"
    assert frac_payload["limit_price"] == "595.12"
    assert frac_payload["time_in_force"] == "day"

    with pytest.raises(ExchangeRejected, match="cannot use IOC/FOK"):
        build_alpaca_order_payload(
            ExchangeOrderRequest(
                client_order_id="cid-frac-ioc",
                symbol="SPY/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=Decimal("0.50"),
                time_in_force=TimeInForce.IOC,
            ),
            spy_rules,
        )

    with pytest.raises(ExchangeRejected, match="post_only"):
        build_alpaca_order_payload(
            ExchangeOrderRequest(
                client_order_id="cid-post-only",
                symbol="SPY/USD",
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                quantity=Decimal("1"),
                price=Decimal("595.00"),
                post_only=True,
            ),
            spy_rules,
        )

    # 3. Sandbox/Paper submit -> ACCEPTED with empty fills, get_order fill synthesis, cancel race
    submitted_bodies: list[dict[str, Any]] = []
    state = {"status": "accepted", "filled_qty": "0", "filled_avg_price": None}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/account":
            return httpx.Response(
                200,
                json={
                    "status": "ACTIVE",
                    "trading_blocked": False,
                    "cash": "5000.00",
                    "non_marginable_buying_power": "5000.00",
                },
            )
        if request.method == "POST" and request.url.path == "/v2/orders":
            body = json.loads(request.content.decode())
            submitted_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "id": "alp-ord-100",
                    "client_order_id": body["client_order_id"],
                    "status": "accepted",
                    "filled_qty": "0",
                    "type": body["type"],
                    "submitted_at": "2026-12-08T15:10:00Z",
                },
            )
        if request.method == "GET" and request.url.path in {
            "/v2/orders/alp-ord-100",
            "/v2/orders:by_client_order_id",
        }:
            return httpx.Response(
                200,
                json={
                    "id": "alp-ord-100",
                    "client_order_id": "cid-spy-buy-1",
                    "status": state["status"],
                    "filled_qty": state["filled_qty"],
                    "filled_avg_price": state["filled_avg_price"],
                    "type": "limit",
                    "filled_at": "2026-12-08T15:10:02Z",
                },
            )
        if request.method == "DELETE" and request.url.path == "/v2/orders/alp-ord-100":
            # Simulate a fill racing the cancel (422 on DELETE)
            state["status"] = "filled"
            state["filled_qty"] = "2"
            state["filled_avg_price"] = "595.10"
            return httpx.Response(422, json={"message": "order is already filled"})
        return httpx.Response(404, json={"message": "not found"})

    exec_adapter = AlpacaExecutionAdapter(
        ExchangeEnvironment.SANDBOX,
        creds,
        spy_rules,
        live_trading_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        req = ExchangeOrderRequest(
            client_order_id="cid-spy-buy-1",
            symbol="SPY/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("2"),
            price=Decimal("595.10"),
            time_in_force=TimeInForce.GTC,
        )
        preview = await exec_adapter.preview_order(req)
        assert preview.commission_total == Decimal(0)
        assert preview.quote_size == Decimal("1190.20")

        ack = await exec_adapter.submit_order(req)
        assert ack.state is OrderState.ACCEPTED
        assert ack.exchange_order_id == "alp-ord-100"
        assert ack.fills == ()

        # Cancel races a fill -> returns authoritative FILLED state with synthesized ExchangeFill
        final = await exec_adapter.cancel_order(
            client_order_id="cid-spy-buy-1", exchange_order_id="alp-ord-100"
        )
        assert final.state is OrderState.FILLED
        assert len(final.fills) == 1
        assert final.fills[0].quantity == Decimal("2")
        assert final.fills[0].price == Decimal("595.10")
        assert final.fills[0].fee == Decimal("0")
    finally:
        await exec_adapter.close()


def test_alpaca_exchange_spec_phase2_instruments_and_strategy_compatibility() -> None:
    reset_instrument_registry()
    assert {"coinbase", "alpaca"}.issubset(supported_exchange_ids())

    alpaca_spec = get_spec("alpaca")
    assert alpaca_spec.capabilities.venue_category is VenueCategory.SECURITIES_BROKER
    assert alpaca_spec.capabilities.supported_asset_classes == frozenset({AssetClass.EQUITY})
    assert alpaca_spec.capabilities.supported_instrument_types == frozenset(
        {InstrumentType.EQUITY_SPOT}
    )

    reg = get_instrument_registry()
    equities = reg.list_instruments(asset_class=AssetClass.EQUITY)
    assert {i.symbol for i in equities} == {"SPY/USD", "QQQ/USD", "NVDA/USD", "AAPL/USD"}

    # Bare ticker resolution on Alpaca
    spy = reg.require("SPY", exchange="alpaca")
    assert spy.instrument_id == "alpaca:SPY/USD"
    assert spy.live_trading_approved is False
    assert spy.allow_overnight_exposure is False
    assert spy.rollout_phase == 2

    eq_strat = get_strategy("equity_session_momentum")
    crypto_strat = get_strategy("crypto_momentum")
    btc = reg.require("BTC/USD", exchange="coinbase")

    ok_eq, _ = eq_strat.is_compatible(spy)
    assert ok_eq is True
    ok_eq_on_btc, reason_btc = eq_strat.is_compatible(btc)
    assert ok_eq_on_btc is False and reason_btc is not None

    ok_crypto_on_spy, reason_spy = crypto_strat.is_compatible(spy)
    assert ok_crypto_on_spy is False and reason_spy is not None

    eq_only_list = list_strategies(asset_class=AssetClass.EQUITY)
    assert [s.code for s in eq_only_list] == ["equity_session_momentum"]


def _make_equity_ctx(ts_ny: datetime) -> MarketContext:
    ts_utc = ts_ny.astimezone(UTC)
    return MarketContext(
        symbol="SPY/USD",
        ts=ts_utc,
        bars=60,
        close=Decimal("596.20"),
        ema_fast=595.80,
        ema_slow=594.90,
        rsi=61.5,
        atr=1.15,
        vwap=595.40,
        momentum=0.0018,
        volume_ratio=1.35,
        best_bid=Decimal("596.19"),
        best_ask=Decimal("596.21"),
        spread_bps=Decimal("0.34"),
        imbalance=Decimal("0.12"),
        book_age_seconds=0.8,
        feed_live=True,
        candle_complete=True,
    )


def test_equity_session_momentum_hours_buffers_and_eod_flatten() -> None:
    reset_instrument_registry()
    spy = get_instrument_registry().require("SPY/USD", exchange="alpaca")
    settings = TradeSettings(
        fees=FeeModel(Decimal("0.0000"), Decimal("0.0000")),
        stop_loss_pct=Decimal("0.35"),
        take_profit_pct=Decimal("0.70"),
        max_spread_bps=Decimal("5"),
        expected_slippage_bps=Decimal("1"),
        max_hold=timedelta(minutes=90),
        trading_hours=spy.trading_hours,
    )
    strat = EquitySessionMomentumStrategy(EquitySessionMomentumParams(), settings)

    # 1. Opening auction buffer (09:32 ET Tuesday) -> blocked with MARKET_CLOSED
    open_buf_decision = strat.evaluate_entry(
        _make_equity_ctx(datetime(2026, 12, 8, 9, 32, tzinfo=NY_TZ))
    )
    assert open_buf_decision.signal is None
    assert NoTradeReason.MARKET_CLOSED in open_buf_decision.no_trade

    # 2. Weekend / after-hours -> blocked with MARKET_CLOSED
    weekend_decision = strat.evaluate_entry(
        _make_equity_ctx(datetime(2026, 12, 5, 11, 0, tzinfo=NY_TZ))
    )
    assert weekend_decision.signal is None
    assert NoTradeReason.MARKET_CLOSED in weekend_decision.no_trade

    # 3. Prime regular session (10:30 ET Tuesday) -> approved EntrySignal
    prime_ctx = _make_equity_ctx(datetime(2026, 12, 8, 10, 30, tzinfo=NY_TZ))
    prime_decision = strat.evaluate_entry(prime_ctx)
    assert prime_decision.signal is not None
    assert prime_decision.signal.symbol == "SPY/USD"
    assert prime_decision.signal.price_ref == Decimal("596.21")

    # 4. EOD flatten window (15:52 ET Tuesday — 8m before 16:00 ET close):
    #    blocks new entries AND triggers automatic EOD flatten exit on open positions!
    eod_ts_ny = datetime(2026, 12, 8, 15, 52, tzinfo=NY_TZ)
    eod_entry = strat.evaluate_entry(_make_equity_ctx(eod_ts_ny))
    assert eod_entry.signal is None
    assert NoTradeReason.MARKET_CLOSED in eod_entry.no_trade

    open_pos = PositionView(
        symbol="SPY/USD",
        quantity=Decimal("5"),
        entry_price=Decimal("595.00"),
        stop_price=Decimal("592.90"),
        take_profit_price=Decimal("599.20"),
        opened_at=datetime(2026, 12, 8, 15, 10, tzinfo=NY_TZ).astimezone(UTC),
    )
    # At 15:40 ET (20m before close) -> still holding
    assert (
        strat.evaluate_exit(
            prime_ctx,
            open_pos,
            Decimal("596.19"),
            datetime(2026, 12, 8, 15, 40, tzinfo=NY_TZ).astimezone(UTC),
        )
        is None
    )
    # At 15:52 ET (8m before close, inside 10m flatten window) -> automatic EOD flatten!
    eod_exit = strat.evaluate_exit(
        _make_equity_ctx(eod_ts_ny),
        open_pos,
        Decimal("596.19"),
        eod_ts_ny.astimezone(UTC),
    )
    assert eod_exit is not None
    assert eod_exit.reason is ExitReason.TIMEOUT
    assert "eod_session_flatten" in eod_exit.detail


def test_risk_engine_and_whole_share_sizing_for_alpaca_equities() -> None:
    reset_instrument_registry()
    spy = get_instrument_registry().require("SPY/USD", exchange="alpaca")
    fees = FeeModel(Decimal("0"), Decimal("0"))
    limits = RiskLimits(
        capital_per_trade_pct=Decimal("20"),
        max_position_quote=Decimal("5000"),
        max_open_positions=2,
        max_daily_loss_quote=Decimal("250"),
        max_drawdown_pct=Decimal("10"),
        max_trades_per_day=15,
        max_spread_bps=Decimal("5"),
        max_slippage_bps=Decimal("5"),
        min_ai_confidence=Decimal("0.60"),
        use_ai_filter=False,
        loss_streak_cooldown_n=3,
        cooldown=timedelta(minutes=5),
    )
    acct = AccountState(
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
    )

    # Whole-share sizing: 20% of $10,000 = $2,000 budget @ $596.21 -> 3 whole shares ($1,788.63)
    sized = size_by_instrument(
        instrument=spy,
        limits=limits,
        account=acct,
        price=Decimal("596.21"),
        fees=fees,
    )
    assert sized.ok
    assert sized.quantity == Decimal("3")
    assert sized.formula == "equity_whole_share"

    ts_open = datetime(2026, 12, 8, 10, 30, tzinfo=NY_TZ).astimezone(UTC)
    top = BookTop(
        best_bid=Decimal("596.19"),
        best_ask=Decimal("596.21"),
        best_bid_qty=Decimal("500"),
        best_ask_qty=Decimal("500"),
        mid=Decimal("596.20"),
        spread=Decimal("0.02"),
        spread_bps=Decimal("0.34"),
        bid_depth_quote=Decimal("298095"),
        ask_depth_quote=Decimal("298105"),
        imbalance=Decimal("0"),
        depth_levels=1,
        ts=ts_open,
    )
    intent = OrderIntent(
        purpose=IntentPurpose.ENTRY,
        side=Side.BUY,
        order_type=OrderType.MARKET,
        quantity=sized.quantity,
        price_ref=Decimal("596.21"),
        signal_present=True,
    )
    engine = RiskEngine()
    ok_dec = engine.evaluate(
        intent,
        limits,
        acct,
        MarketState(
            rules=spy.to_product_rules(),
            book=top,
            bids=[(Decimal("596.19"), Decimal("500"))],
            asks=[(Decimal("596.21"), Decimal("500"))],
            feed_live=True,
            now=ts_open,
            instrument=spy,
        ),
        fees,
        KillSwitchState(active=False),
    )
    assert ok_dec.approved, ok_dec.reasons

    # Closing buffer (15:57 ET) -> rejected by equity_open_close_buffer & equity_overnight_exposure
    ts_close_buf = datetime(2026, 12, 8, 15, 57, tzinfo=NY_TZ).astimezone(UTC)
    top_buf = BookTop(
        best_bid=Decimal("596.19"),
        best_ask=Decimal("596.21"),
        best_bid_qty=Decimal("500"),
        best_ask_qty=Decimal("500"),
        mid=Decimal("596.20"),
        spread=Decimal("0.02"),
        spread_bps=Decimal("0.34"),
        bid_depth_quote=Decimal("298095"),
        ask_depth_quote=Decimal("298105"),
        imbalance=Decimal("0"),
        depth_levels=1,
        ts=ts_close_buf,
    )
    buf_dec = engine.evaluate(
        intent,
        limits,
        acct,
        MarketState(
            rules=spy.to_product_rules(),
            book=top_buf,
            bids=[(Decimal("596.19"), Decimal("500"))],
            asks=[(Decimal("596.21"), Decimal("500"))],
            feed_live=True,
            now=ts_close_buf,
            instrument=spy,
        ),
        fees,
        KillSwitchState(active=False),
    )
    assert not buf_dec.approved
    failed_names = {c.name for c in buf_dec.failures}
    assert "equity_open_close_buffer" in failed_names
    assert "equity_overnight_exposure" in failed_names

    # Regulatory trading halt -> rejected by equity_trading_halt
    from dataclasses import replace

    halted_spy = replace(spy, trading_status=InstrumentTradingStatus.HALTED)
    halt_dec = engine.evaluate(
        intent,
        limits,
        acct,
        MarketState(
            rules=spy.to_product_rules(),
            book=top,
            bids=[(Decimal("596.19"), Decimal("500"))],
            asks=[(Decimal("596.21"), Decimal("500"))],
            feed_live=True,
            now=ts_open,
            instrument=halted_spy,
        ),
        fees,
        KillSwitchState(active=False),
    )
    assert not halt_dec.approved
    assert "equity_trading_halt" in {c.name for c in halt_dec.failures}
