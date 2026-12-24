"""Unit tests for Spot Gold (``XAU/USD``) programmatic indicators, Smart Money Concepts
market structure, multi-timeframe candle rollups, ``gold_intraday`` strategy, and the
SSRF-hardened MetaTrader 5 (``mt5``) Bridge exchange adapter.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from scalper.accounting.fees import FeeModel
from scalper.agents.context_builder import aggregate_candles, build_economic_context
from scalper.domain.enums import (
    AssetClass,
    ExchangeEnvironment,
    InstrumentType,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
)
from scalper.exchanges.base import (
    ExchangeOrderRequest,
    ExchangeRejected,
    ExchangeUnavailable,
)
from scalper.exchanges.mt5 import (
    Mt5AccountAdapter,
    Mt5ExecutionAdapter,
    Mt5MarketData,
    Mt5ProductCatalog,
    from_mt5_symbol,
    load_mt5_credentials,
    normalize_mt5_credentials,
    to_mt5_symbol,
    validate_mt5_bridge_url,
)
from scalper.exchanges.mt5.market_data import parse_mt5_ws_frame
from scalper.exchanges.registry import get_spec, supported_exchange_ids
from scalper.indicators.batch import adx, bollinger_bands, macd, stochastic
from scalper.indicators.market_structure import (
    GOLD_HOURS,
    analyze_market_structure,
    classify_gold_session,
    compute_full_indicator_snapshot,
)
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata.models import Candle, CandleSource
from scalper.strategies.base import MarketContext as StrategyMarketContext
from scalper.strategies.base import NoTradeReason
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.gold_intraday import GoldIntradayParams, GoldIntradayStrategy
from scalper.strategies.registry import STRATEGIES, get_strategy


def test_gold_instrument_and_mt5_exchange_registered() -> None:
    assert "mt5" in supported_exchange_ids()
    spec = get_spec("mt5")
    assert spec.default_symbol == "XAU/USD"
    assert spec.capabilities.supports_post_only is False
    assert spec.capabilities.supports_margin is True

    reg = get_instrument_registry()
    gold = reg.get_by_symbol("XAU/USD", exchange="mt5")
    assert gold is not None
    assert gold.instrument_id == "mt5:XAU/USD"
    assert gold.exchange_symbol == "XAUUSD"
    assert gold.contract_multiplier == Decimal("100")
    assert gold.tick_size == Decimal("0.001")
    assert gold.price_precision == 3
    assert gold.asset_class is AssetClass.COMMODITY
    assert gold.instrument_type is InstrumentType.COMMODITY_SPOT
    assert gold.live_trading_approved is False
    assert "gold_intraday" in STRATEGIES

    for alias in ("XAUUSD", "XAUUSDm", "XAUUSD.m", "XAUUSD.raw", "XAUUSD_i", "XAUUSD+", "GOLD"):
        assert from_mt5_symbol(alias) == "XAU/USD"


def test_gold_indicators_sessions_and_market_structure() -> None:
    closes = [2630.0 + i * 0.45 + ((i % 4) - 1.5) * 0.8 for i in range(60)]
    opens = [c - 0.25 for c in closes]
    highs = [c + 1.10 for c in closes]
    lows = [c - 0.95 for c in closes]
    vols = [100.0 + (i % 7) * 15.0 for i in range(60)]

    bb_u, bb_m, bb_l, bb_bw, bb_pb = bollinger_bands(closes, 20, 2.0)
    assert bb_u[-1] is not None and bb_m[-1] is not None and bb_l[-1] is not None
    assert bb_u[-1] > bb_m[-1] > bb_l[-1]
    assert bb_bw[-1] is not None and bb_pb[-1] is not None

    m_line, m_sig, m_hist = macd(closes, 12, 26, 9)
    assert m_line[-1] is not None and m_sig[-1] is not None and m_hist[-1] is not None

    adx_s, pdi_s, mdi_s = adx(highs, lows, closes, 14)
    assert adx_s[-1] is not None and pdi_s[-1] is not None and mdi_s[-1] is not None

    st_k, st_d = stochastic(highs, lows, closes, 14, 3)
    assert st_k[-1] is not None and st_d[-1] is not None
    assert 0.0 <= st_k[-1] <= 100.0

    ind = compute_full_indicator_snapshot(opens, highs, lows, closes, vols)
    assert ind["ema_9"] is not None and ind["ema_21"] is not None
    assert ind["vwap"] is not None and ind["atr_14"] is not None

    london_ts = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)  # Wednesday 10:00 UTC
    overlap_ts = datetime(2026, 12, 16, 14, 30, tzinfo=UTC)  # Wednesday 14:30 UTC
    sat_ts = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)  # Saturday
    assert classify_gold_session(london_ts) == "london"
    assert classify_gold_session(overlap_ts) == "london_ny_overlap"
    assert classify_gold_session(sat_ts) == "weekend_closed"

    snap = analyze_market_structure(opens, highs, lows, closes, vols, ts=overlap_ts, spread_bps=8.0)
    assert snap.trend_direction == "bullish"
    assert snap.session == "london_ny_overlap"
    assert snap.nearest_support is not None and snap.nearest_resistance is not None

    closed_snap = analyze_market_structure(
        opens, highs, lows, closes, vols, ts=sat_ts, spread_bps=8.0
    )
    assert closed_snap.market_regime == "no_trade_condition"


def test_multi_timeframe_candle_aggregation_and_honest_economic_context() -> None:
    base_t = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    bars_1m = [
        Candle(
            symbol="XAU/USD",
            interval="1m",
            open_time=base_t + timedelta(minutes=i),
            open=Decimal("2650.00") + Decimal(i),
            high=Decimal("2651.50") + Decimal(i),
            low=Decimal("2649.50") + Decimal(i),
            close=Decimal("2650.75") + Decimal(i),
            volume=Decimal("10"),
            source=CandleSource.REST,
        )
        for i in range(15)
    ]
    bars_3m = aggregate_candles(bars_1m, "3m")
    assert len(bars_3m) == 5
    assert bars_3m[0].open == Decimal("2650.00")
    assert bars_3m[0].close == Decimal("2652.75")
    assert bars_3m[0].volume == Decimal("30")

    econ_default = build_economic_context(base_t, symbol="XAU/USD")
    assert econ_default["calendar_feed_status"] == "unconfigured_no_fabricated_events"
    assert econ_default["high_impact_blackout_active"] is False

    econ_fomc = build_economic_context(
        base_t,
        symbol="XAU/USD",
        scheduled_events=[
            {
                "title": "FOMC Rate Decision",
                "category": "fomc",
                "impact": "high",
                "timestamp": (base_t + timedelta(minutes=10)).isoformat(),
            }
        ],
    )
    assert econ_fomc["calendar_feed_status"] == "configured"
    assert econ_fomc["high_impact_blackout_active"] is True


def test_gold_intraday_strategy_entry_and_exit() -> None:
    settings = TradeSettings(
        fees=FeeModel(maker_rate=Decimal("0.00005"), taker_rate=Decimal("0.00005")),
        expected_slippage_bps=Decimal("1.0"),
        max_spread_bps=Decimal("20.0"),
        take_profit_pct=Decimal("0.45"),
        stop_loss_pct=Decimal("0.20"),
        max_hold=timedelta(minutes=60),
        trading_hours=GOLD_HOURS,
    )
    strat = get_strategy("gold_intraday").create(
        {"setup_style": "london_session_breakout", "require_macro_uptrend": False},
        settings,
        symbol="XAU/USD",
    )
    assert isinstance(strat, GoldIntradayStrategy)

    london_ts = datetime(2026, 12, 16, 10, 15, tzinfo=UTC)
    ctx = StrategyMarketContext(
        symbol="XAU/USD",
        ts=london_ts,
        bars=80,
        close=Decimal("2655.00"),
        candle_complete=True,
        feed_live=True,
        ema_fast=2653.5,
        ema_slow=2649.0,
        rsi=61.0,
        atr=2.4,
        vwap=2651.0,
        momentum=0.0018,
        volume_ratio=1.35,
        best_bid=Decimal("2654.90"),
        best_ask=Decimal("2655.10"),
        spread_bps=Decimal("0.75"),
        imbalance=Decimal("0.1"),
        book_age_seconds=1.2,
    )
    dec = strat.evaluate_entry(ctx)
    assert dec.signal is not None
    assert dec.signal.side is Side.BUY
    assert "gold_london_session_breakout" in dec.signal.reasons

    # Asian session must block london_session_breakout
    asian_ctx = replace(ctx, ts=datetime(2026, 12, 16, 3, 0, tzinfo=UTC))
    blocked = strat.evaluate_entry(asian_ctx)
    assert blocked.signal is None
    assert NoTradeReason.MARKET_CLOSED in blocked.no_trade

    # Parameter validation guard
    with pytest.raises(ValueError):
        GoldIntradayParams(ema_fast=30, ema_slow=21)


def test_mt5_ssrf_and_credential_validation() -> None:
    assert to_mt5_symbol("XAU/USD") == "XAUUSD"
    assert from_mt5_symbol("XAUUSD.pro") == "XAU/USD"

    url = validate_mt5_bridge_url("https://mt5-bridge.DeskHost.io/")
    assert url == "https://mt5-bridge.DeskHost.io"

    for bad in (
        "http://mt5-bridge.example.com",
        "https://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/computeMetadata/v1",
        "https://0.0.0.0:8443",
        "https://admin:secret@mt5-bridge.example.com",
        "file:///etc/passwd",
        "https://10.0.0.15:8443",
    ):
        with pytest.raises(ValueError):
            validate_mt5_bridge_url(bad, require_https=True, allow_loopback=False)

    norm_k, norm_s = normalize_mt5_credentials(
        "https://mt5.desk.example.com|50991234",
        "BridgeBearerSecretToken_9988776655",
    )
    assert norm_k == "https://mt5.desk.example.com|50991234"
    creds = load_mt5_credentials(norm_k, norm_s)
    assert "***" in repr(creds)
    assert norm_s not in repr(creds)


@pytest.mark.asyncio
async def test_mt5_adapters_account_execution_no_retry_and_market_data() -> None:
    creds = load_mt5_credentials(
        "https://mt5.desk.example.com|50991234",
        "BridgeBearerSecretToken_9988776655",
    )
    post_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        assert req.headers.get("X-MT5-Account") == "50991234"
        assert req.headers.get("Authorization") == "Bearer BridgeBearerSecretToken_9988776655"

        if req.url.path == "/v1/account":
            return httpx.Response(
                200,
                json={
                    "login": "50991234",
                    "connected": True,
                    "trade_allowed": True,
                    "trade_expert": True,
                    "investor_mode": False,
                    "can_withdraw": False,
                    "currency": "USD",
                    "balance": "5000.00",
                    "free_margin": "4800.00",
                    "commission_bps": "0.5",
                },
            )
        if req.url.path == "/v1/positions":
            return httpx.Response(
                200,
                json=[{"symbol": "XAUUSD", "side": "buy", "volume": "0.10"}],
            )
        if req.url.path == "/v1/symbols/XAUUSD":
            return httpx.Response(
                200,
                json={
                    "symbol": "XAUUSD",
                    "tradable": True,
                    "volume_step": "0.01",
                    "volume_min": "0.01",
                    "volume_max": "100",
                    "tick_size": "0.01",
                },
            )
        if req.url.path == "/v1/orders" and req.method == "POST":
            post_calls += 1
            body = json.loads(req.content.decode())
            if body["client_order_id"] == "timeout-cid":
                raise httpx.ReadTimeout("simulated bridge timeout")
            return httpx.Response(200, json={"ticket": "990011", "status": "placed"})
        if req.url.path == "/v1/orders/990011" and req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "ticket": "990011",
                    "client_order_id": "ok-cid-1",
                    "type": "limit",
                    "status": "filled",
                    "filled_volume": "0.05",
                    "avg_fill_price": "2650.20",
                    "commission": "0.15",
                    "filled_at": "2026-12-22T15:00:05Z",
                },
            )
        if req.url.path == "/v1/symbols/XAUUSD/candles":
            return httpx.Response(
                200,
                json={
                    "candles": [
                        {
                            "t": "2026-12-22T14:55:00Z",
                            "o": "2649.50",
                            "h": "2651.00",
                            "l": "2649.10",
                            "c": "2650.40",
                            "v": "142",
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    transport = httpx.MockTransport(handler)
    acct_adapter = Mt5AccountAdapter(ExchangeEnvironment.SANDBOX, creds, transport=transport)
    catalog = Mt5ProductCatalog(ExchangeEnvironment.SANDBOX, creds, transport=transport)

    perms = await acct_adapter.fetch_key_permissions()
    assert perms.can_view is True and perms.can_trade is True and perms.can_transfer is False

    bals = {b.asset: b for b in await acct_adapter.fetch_balances()}
    assert bals["USD"].available == Decimal("4800.00")
    assert bals["USD"].hold == Decimal("200.00")
    assert bals["XAU"].available == Decimal("0.10")

    rules = await catalog.fetch_product_rules("XAU/USD")
    assert rules.exchange_symbol == "XAUUSD"
    assert rules.base_increment == Decimal("0.01")

    # Production live gate must refuse orders when live_trading_enabled=False
    prod_exec = Mt5ExecutionAdapter(
        ExchangeEnvironment.PRODUCTION,
        creds,
        rules,
        live_trading_enabled=False,
        transport=transport,
    )
    order_req = ExchangeOrderRequest(
        client_order_id="ok-cid-1",
        symbol="XAU/USD",
        side=Side.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.05"),
        price=Decimal("2650.20"),
        time_in_force=TimeInForce.GTC,
    )
    with pytest.raises(ExchangeRejected, match="SCALPER_LIVE_TRADING_ENABLED=false"):
        await prod_exec.submit_order(order_req)

    # Sandbox submit returns ACCEPTED with fills=() (never assumes fill before get_order)
    sbx_exec = Mt5ExecutionAdapter(
        ExchangeEnvironment.SANDBOX,
        creds,
        rules,
        live_trading_enabled=False,
        transport=transport,
    )
    prev = await sbx_exec.preview_order(order_req)
    assert prev.base_size == Decimal("0.05")

    sub = await sbx_exec.submit_order(order_req)
    assert sub.state is OrderState.ACCEPTED
    assert sub.fills == ()

    rec = await sbx_exec.get_order(client_order_id="ok-cid-1", exchange_order_id="990011")
    assert rec is not None and rec.state is OrderState.FILLED
    assert len(rec.fills) == 1 and rec.fills[0].price == Decimal("2650.20")

    # POST timeout MUST NOT retry (exactly 1 extra POST call)
    before_posts = post_calls
    with pytest.raises(ExchangeUnavailable):
        await sbx_exec.submit_order(
            ExchangeOrderRequest(
                client_order_id="timeout-cid",
                symbol="XAU/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=Decimal("0.05"),
            )
        )
    assert post_calls == before_posts + 1

    # Market data candles & WS tick frame parsing
    md = Mt5MarketData(
        environment=ExchangeEnvironment.SANDBOX,
        credentials=creds,
        transport=transport,
    )
    candles = await md.fetch_candles(
        "XAU/USD",
        "5m",
        datetime(2026, 12, 22, 14, 50, tzinfo=UTC),
        datetime(2026, 12, 22, 15, 5, tzinfo=UTC),
    )
    assert len(candles) == 1 and candles[0].close == Decimal("2650.40")

    ws_items = parse_mt5_ws_frame(
        {
            "type": "tick",
            "symbol": "XAUUSD",
            "ts": "2026-12-22T15:00:01Z",
            "bid": "2650.10",
            "ask": "2650.30",
            "volume": "2",
        },
        frozenset({"XAUUSD"}),
    )
    assert len(ws_items) == 4

    await acct_adapter.close()
    await catalog.close()
    await prod_exec.close()
    await sbx_exec.close()
    await md.close()


@pytest.mark.asyncio
async def test_mt5_100oz_lot_contract_multiplier_paper_wallet_pnl_and_margin_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid

    from scalper.accounting.pnl import Fill, long_round_trip, unrealized_long
    from scalper.exchanges.mt5.client import resolve_managed_mt5_credentials
    from scalper.marketdata.health import FeedHealth
    from scalper.marketdata.models import BookLevel, BookSide
    from scalper.marketdata.orderbook import OrderBook
    from scalper.paper.exchange import PaperExchange, PaperSlippageConfig
    from scalper.paper.runner import PaperBotRunner
    from scalper.paper.session import PaperWallet

    # 1. Managed env credentials fallback (SCALPER_MT5_BRIDGE_URL + SCALPER_MT5_BRIDGE_TOKEN)
    monkeypatch.delenv("SCALPER_MT5_API_KEY", raising=False)
    monkeypatch.delenv("SCALPER_MT5_API_SECRET", raising=False)
    monkeypatch.setenv("SCALPER_MT5_BRIDGE_URL", "https://mt5-bridge:8443")
    monkeypatch.setenv("SCALPER_MT5_BRIDGE_TOKEN", "ManagedMt5BridgeBearerToken_123456")
    managed = resolve_managed_mt5_credentials()
    assert managed is not None
    assert managed.account_login == ""
    assert managed.bridge_url == "https://mt5-bridge:8443"
    assert "X-MT5-Account" not in managed.auth_headers()

    # 2. Exness-style $500 demo account (1:2000 leverage, 3-digit XAUUSD @ 3619.437, 100 oz/lot)
    def exness_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/account":
            return httpx.Response(
                200,
                json={
                    "login": "492088805",
                    "connected": True,
                    "trade_allowed": True,
                    "trade_expert": True,
                    "investor_mode": False,
                    "currency": "USD",
                    "balance": "500.00",
                    "free_margin": "500.00",
                    "leverage": 2000,
                    "commission_bps": "0.5",
                },
            )
        if req.url.path == "/v1/symbols/XAUUSD":
            return httpx.Response(
                200,
                json={
                    "symbol": "XAUUSD",
                    "tradable": True,
                    "volume_step": "0.01",
                    "volume_min": "0.01",
                    "volume_max": "200",
                    "tick_size": "0.001",
                    "digits": 3,
                    "contract_size": "100",
                },
            )
        return httpx.Response(404)

    tr = httpx.MockTransport(exness_handler)
    creds = load_mt5_credentials(
        "https://mt5-bridge:8443|492088805", "ManagedMt5BridgeBearerToken_123456"
    )
    cat = Mt5ProductCatalog(ExchangeEnvironment.SANDBOX, creds, transport=tr)
    rules = await cat.fetch_product_rules("XAU/USD")
    await cat.close()
    assert rules.contract_multiplier == Decimal("100")
    assert rules.price_increment == Decimal("0.001")

    # 0.01 lot = 1 oz = $3,619.44 notional -> $1.81 required margin at 1:2000 <= $500 free margin
    ex_exec = Mt5ExecutionAdapter(
        ExchangeEnvironment.SANDBOX, creds, rules, live_trading_enabled=False, transport=tr
    )
    prev_ok = await ex_exec.preview_order(
        ExchangeOrderRequest(
            client_order_id="exness_001",
            symbol="XAU/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("0.01"),
            price=Decimal("3619.437"),
            time_in_force=TimeInForce.GTC,
            post_only=False,
        )
    )
    assert prev_ok.quote_size == Decimal("3619.437")
    await ex_exec.close()

    # 3. PaperBotRunner on exchange="mt5" disables post_only and binds mt5:XAU/USD instrument
    book = OrderBook("XAU/USD")
    ts = datetime(2026, 12, 23, 15, 0, tzinfo=UTC)
    book.apply_snapshot(
        (
            BookLevel(BookSide.BID, Decimal("3619.300"), Decimal("50")),
            BookLevel(BookSide.ASK, Decimal("3619.400"), Decimal("50")),
        ),
        ts,
    )
    runner = PaperBotRunner(
        bot_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        symbol="XAU/USD",
        rules=rules,
        book=book,
        health=FeedHealth("XAU/USD"),
        exchange="mt5",
    )
    assert runner.venue_id == "mt5"
    assert runner.supports_post_only is False
    assert runner.instrument is not None
    assert runner.instrument.instrument_id == "mt5:XAU/USD"

    # 4. PaperWallet & PaperExchange 100x multiplier round-trip (0.01 lot = 1 oz: +$6/oz -> +$6)
    wallet = PaperWallet(
        quote_asset="USD",
        base_asset="XAU",
        available={"USD": Decimal("10000"), "XAU": Decimal("0")},
    )
    pex = PaperExchange(
        rules=rules,
        fees=FeeModel(Decimal("0"), Decimal("0")),
        wallet=wallet,
        book_provider=lambda: book,
        slippage=PaperSlippageConfig(extra_slippage_bps=Decimal("0")),
    )
    buy_upd = await pex.submit_order(
        ExchangeOrderRequest(
            client_order_id="p_gold_buy",
            symbol="XAU/USD",
            side=Side.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
        )
    )
    assert buy_upd.state is OrderState.FILLED
    assert buy_upd.fills[0].quote_quantity == Decimal("3619.400")
    # Mark-to-market equity right at entry price is $10,000.00 (no fake 36% drawdown!)
    assert wallet.equity(Decimal("3619.400"), contract_multiplier=Decimal("100")) == Decimal(
        "10000"
    )

    # Price rallies +$6.00/oz -> unrealized and realized P&L on 0.01 lot (1 oz) == +$6.00
    assert unrealized_long(
        Decimal("0.01"),
        Decimal("3619.400"),
        Decimal("3625.400"),
        Decimal("0"),
        contract_multiplier=Decimal("100"),
    ) == Decimal("6.00000")

    book.apply_snapshot(
        (
            BookLevel(BookSide.BID, Decimal("3625.400"), Decimal("50")),
            BookLevel(BookSide.ASK, Decimal("3625.500"), Decimal("50")),
        ),
        ts + timedelta(minutes=5),
    )
    sell_upd = await pex.submit_order(
        ExchangeOrderRequest(
            client_order_id="p_gold_sell",
            symbol="XAU/USD",
            side=Side.SELL,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
        )
    )
    assert sell_upd.state is OrderState.FILLED
    pnl = long_round_trip(
        [
            Fill(
                price=buy_upd.fills[0].price,
                quantity=buy_upd.fills[0].quantity,
                fee_quote=Decimal("0"),
                quote_qty=buy_upd.fills[0].quote_quantity,
            )
        ],
        [
            Fill(
                price=sell_upd.fills[0].price,
                quantity=sell_upd.fills[0].quantity,
                fee_quote=Decimal("0"),
                quote_qty=sell_upd.fills[0].quote_quantity,
            )
        ],
    )
    assert pnl.avg_entry == Decimal("3619.400")
    assert pnl.avg_exit == Decimal("3625.400")
    assert pnl.gross == Decimal("6.000")
    assert wallet.avail("USD") == Decimal("10006")
