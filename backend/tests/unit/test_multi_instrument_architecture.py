"""Unit tests for Multi-Instrument Trading Architecture:
1. Centralized InstrumentRegistry (Phase 1 defaults, config registration, catalog hydration).
2. TradingHoursSpec schedules (24/7 crypto, US equities regular session + buffers, 24/5 FX).
3. Strategy compatibility enforcement + CryptoMomentumStrategy signal & schedule gating.
4. Distinct position-sizing formulas across Crypto Spot, Equities, Forex, Futures, and Options.
5. Asset-class-specific pre-trade risk gates in RiskEngine.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.domain.enums import (
    AssetClass,
    InstrumentTradingStatus,
    InstrumentType,
    OrderType,
    Side,
)
from scalper.exchanges.base import ProductRules
from scalper.instruments.models import (
    Instrument,
    MarginSpec,
    OptionSpec,
    TradingHoursSpec,
)
from scalper.instruments.registry import InstrumentRegistry, _builtin_phase1_instruments
from scalper.marketdata.orderbook import BookTop
from scalper.risk.asset_profiles import size_by_instrument
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.strategies.base import MarketContext, NoTradeReason
from scalper.strategies.crypto_momentum import CryptoMomentumParams, CryptoMomentumStrategy
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.registry import get_strategy

D = Decimal


def _sample_limits() -> RiskLimits:
    return RiskLimits(
        capital_per_trade_pct=D("10"),
        max_position_quote=D("100000"),
        max_open_positions=3,
        max_daily_loss_quote=D("500"),
        max_drawdown_pct=D("10"),
        max_spread_bps=D("15"),
        max_slippage_bps=D("15"),
        min_ai_confidence=D("0.55"),
        use_ai_filter=False,
        max_trades_per_day=20,
        loss_streak_cooldown_n=3,
        cooldown=timedelta(minutes=30),
    )


_DEFAULT_EQ = D("10000")


def _sample_account(
    *, equity: Decimal = _DEFAULT_EQ, available: Decimal = _DEFAULT_EQ
) -> AccountState:
    return AccountState(
        available_quote=available,
        available_base=D("0"),
        equity_quote=equity,
        peak_equity_quote=equity,
        open_positions=0,
        exposure_quote=D("0"),
        realized_pnl_today=D("0"),
        unrealized_pnl=D("0"),
        trades_today=0,
        consecutive_losses=0,
        last_loss_at=None,
        unresolved_orders=0,
    )


def _book_top(price: Decimal, ts: datetime) -> BookTop:
    bid = price - D("0.10")
    ask = price + D("0.10")
    return BookTop(
        best_bid=bid,
        best_ask=ask,
        best_bid_qty=D("100"),
        best_ask_qty=D("100"),
        mid=price,
        spread=D("0.20"),
        spread_bps=D("2"),
        bid_depth_quote=D("500000"),
        ask_depth_quote=D("500000"),
        imbalance=D("0.2"),
        depth_levels=5,
        ts=ts,
    )


@pytest.mark.asyncio
async def test_instrument_registry_phase1_defaults_config_and_exchange_hydration() -> None:
    reg = InstrumentRegistry(_builtin_phase1_instruments())
    symbols = [i.symbol for i in reg.list_instruments()]
    assert {"BTC/USD", "BTC/USDT", "ETH/USD", "SOL/USD"}.issubset(set(symbols))

    btc = reg.require("BTC/USD")
    eth = reg.require("ETH/USD")
    sol = reg.require("SOL/USD")
    assert btc.live_trading_approved is True
    assert eth.live_trading_approved is False
    assert sol.live_trading_approved is False
    assert sol.lot_size == D("0.001")
    assert sol.quantity_precision == 3

    # Declarative config registration (Phase 2+ expansion without core engine edits)
    xrp = reg.register_from_dict(
        {
            "exchange": "coinbase",
            "symbol": "XRP/USD",
            "display_name": "XRP / US Dollar",
            "asset_class": "crypto",
            "instrument_type": "crypto_spot",
            "tick_size": "0.0001",
            "lot_size": "1",
        }
    )
    assert xrp.instrument_id == "coinbase:XRP/USD"
    assert xrp.price_precision == 4
    assert xrp.quantity_precision == 0

    # Exchange catalog hydration overrides static precision/min_order_size
    class _FakeCatalog:
        async def fetch_product_rules(self, symbol: str) -> ProductRules:
            return ProductRules(
                symbol=symbol,
                exchange_symbol="ETH-USD",
                base_asset="ETH",
                quote_asset="USD",
                base_increment=D("0.0001"),
                price_increment=D("0.05"),
                base_min_size=D("0.001"),
                base_max_size=D("10000"),
                quote_min_size=D("5"),
                quote_max_size=D("10000000"),
                trading_enabled=True,
                limit_only=True,
                status="limit_only",
            )

        async def close(self) -> None:
            return None

    await reg.hydrate_from_catalog("coinbase", _FakeCatalog(), symbols=["ETH/USD"])
    hydrated_eth = reg.require("ETH/USD")
    assert hydrated_eth.metadata_source == "exchange_catalog"
    assert hydrated_eth.tick_size == D("0.05")
    assert hydrated_eth.lot_size == D("0.0001")
    assert hydrated_eth.quantity_precision == 4
    assert hydrated_eth.trading_status is InstrumentTradingStatus.LIMIT_ONLY
    assert hydrated_eth.supported_order_types == frozenset({OrderType.LIMIT})


def test_trading_hours_schedules_for_crypto_equities_and_forex() -> None:
    crypto = TradingHoursSpec.crypto_24_7()
    sat_utc = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)  # Saturday
    assert crypto.is_open(sat_utc) is True

    eq_hours = TradingHoursSpec.us_equities_regular(open_buffer_minutes=5, close_buffer_minutes=5)
    assert eq_hours.is_open(sat_utc) is False
    # Monday 2026-12-07 14:32 UTC == 09:32 EST (inside 5m opening auction buffer!)
    mon_open_buf = datetime(2026, 12, 7, 14, 32, tzinfo=UTC)
    assert eq_hours.is_open(mon_open_buf, apply_buffers=False) is True
    assert eq_hours.is_open(mon_open_buf, apply_buffers=True) is False
    assert eq_hours.is_in_open_or_close_buffer(mon_open_buf) is True

    # Monday 2026-12-07 16:00 UTC == 11:00 EST (mid-session, outside buffers)
    mon_mid = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)
    assert eq_hours.is_open(mon_mid, apply_buffers=True) is True

    fx_hours = TradingHoursSpec.forex_24_5()
    assert fx_hours.is_open(sat_utc) is False
    # Sunday 2026-12-06 23:00 UTC == 18:00 EST (after Sunday 17:00 NY FX open)
    sun_fx_open = datetime(2026, 12, 6, 23, 0, tzinfo=UTC)
    assert fx_hours.is_open(sun_fx_open) is True


def test_strategy_compatibility_and_crypto_momentum_schedule_and_signal() -> None:
    reg = InstrumentRegistry(_builtin_phase1_instruments())
    eth = reg.require("ETH/USD")
    equity = reg.register_from_dict(
        {
            "exchange": "alpaca",
            "symbol": "AAPL/USD",
            "asset_class": "equity",
            "instrument_type": "equity_spot",
            "schedule": "us_equities",
            "lot_size": "1",
            "tick_size": "0.01",
        }
    )

    ema_spec = get_strategy("ema_scalper")
    mom_spec = get_strategy("crypto_momentum")
    assert ema_spec.is_compatible(eth) == (True, None)
    assert mom_spec.is_compatible(eth) == (True, None)

    ok_eq, reason_eq = ema_spec.is_compatible(equity)
    assert ok_eq is False and reason_eq is not None
    assert "equity" in reason_eq

    # CryptoMomentumStrategy emits entry on strong breakout and blocks when market schedule closed
    fees = FeeModel(D("0.001"), D("0.002"))
    ts = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)
    ctx = MarketContext(
        symbol="ETH/USD",
        ts=ts,
        bars=60,
        close=D("3520"),
        candle_complete=True,
        feed_live=True,
        ema_fast=3505.0,
        ema_slow=3480.0,
        rsi=62.0,
        atr=12.0,
        vwap=3495.0,
        momentum=0.0035,
        volume_ratio=1.6,
        best_bid=D("3519.80"),
        best_ask=D("3520.20"),
        spread_bps=D("1.1"),
        imbalance=D("0.25"),
        book_age_seconds=0.5,
    )
    strat = CryptoMomentumStrategy(
        CryptoMomentumParams(),
        TradeSettings(
            take_profit_pct=D("0.80"),
            stop_loss_pct=D("0.45"),
            max_spread_bps=D("10"),
            expected_slippage_bps=D("2"),
            fees=fees,
            trading_hours=TradingHoursSpec.crypto_24_7(),
        ),
    )
    dec = strat.evaluate_entry(ctx)
    assert dec.is_entry and dec.signal is not None
    assert dec.signal.symbol == "ETH/USD"

    # Same context on a closed schedule returns MARKET_CLOSED
    closed_strat = CryptoMomentumStrategy(
        CryptoMomentumParams(),
        TradeSettings(
            take_profit_pct=D("0.80"),
            stop_loss_pct=D("0.45"),
            max_spread_bps=D("10"),
            expected_slippage_bps=D("2"),
            fees=fees,
            trading_hours=TradingHoursSpec.us_equities_regular(),
        ),
    )
    sat_ctx = replace(ctx, ts=datetime(2026, 12, 5, 16, 0, tzinfo=UTC))
    closed_dec = closed_strat.evaluate_entry(sat_ctx)
    assert not closed_dec.is_entry
    assert NoTradeReason.MARKET_CLOSED in closed_dec.no_trade


def test_distinct_position_sizing_formulas_across_five_asset_classes() -> None:
    limits = _sample_limits()
    acc = _sample_account(equity=D("10000"), available=D("10000"))
    fees = FeeModel(D("0.001"), D("0.002"))
    reg = InstrumentRegistry(_builtin_phase1_instruments())

    # 1. Crypto Spot (SOL/USD): fractional 0.001 lot sizing ($1000 / $185.50 = 5.390 SOL)
    sol = reg.require("SOL/USD")
    s_crypto = size_by_instrument(
        instrument=sol,
        limits=limits,
        account=acc,
        price=D("185.50"),
        fees=fees,
        liquidity=Liquidity.MAKER,
    )
    assert s_crypto.formula == "crypto_spot_fractional"
    assert s_crypto.quantity == D("5.390")

    # 2. U.S. Equity (AAPL/USD): whole-share integer sizing ($1000 / $185.50 = 5 shares, NOT 5.39!)
    aapl = Instrument(
        instrument_id="alpaca:AAPL/USD",
        symbol="AAPL/USD",
        exchange_symbol="AAPL",
        display_name="Apple Inc.",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.EQUITY_SPOT,
        exchange="alpaca",
        base_currency="AAPL",
        quote_currency="USD",
        contract_multiplier=D("1"),
        min_order_size=D("1"),
        max_order_size=D("100000"),
        min_notional=D("1"),
        max_notional=D("10000000"),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.01"),
        lot_size=D("1"),
        trading_hours=TradingHoursSpec.us_equities_regular(),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
    )
    s_eq = size_by_instrument(
        instrument=aapl, limits=limits, account=acc, price=D("185.50"), fees=fees
    )
    assert s_eq.formula == "equity_whole_share"
    assert s_eq.quantity == D("5")
    assert s_eq.quantity != s_crypto.quantity

    # 3. Forex (EUR/USD): margin & pip-stop-risk bounded sizing (10x leverage, 1000-unit micro lot)
    eur = Instrument(
        instrument_id="oanda:EUR/USD",
        symbol="EUR/USD",
        exchange_symbol="EUR_USD",
        display_name="Euro / US Dollar",
        asset_class=AssetClass.FOREX,
        instrument_type=InstrumentType.FOREX_SPOT,
        exchange="oanda",
        base_currency="EUR",
        quote_currency="USD",
        contract_multiplier=D("1"),
        min_order_size=D("1000"),
        max_order_size=D("10000000"),
        min_notional=D("100"),
        max_notional=D("10000000"),
        quantity_precision=0,
        price_precision=5,
        tick_size=D("0.00001"),
        lot_size=D("1000"),
        trading_hours=TradingHoursSpec.forex_24_5(),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
        margin_requirement=MarginSpec(D("0.05"), D("0.025"), D("20")),
    )
    s_fx = size_by_instrument(
        instrument=eur,
        limits=limits,
        account=acc,
        price=D("1.0800"),
        fees=FeeModel(D("0"), D("0")),
        stop_price=D("1.0746"),
    )
    assert s_fx.formula == "forex_margin_pip_risk"
    assert s_fx.quantity >= D("1000")
    assert s_fx.required_margin_quote < s_fx.notional_quote

    # 4. Futures (MESZ6): multiplier=5, tick_size=0.25 -> tick_value=$1.25; integer contracts
    mes = Instrument(
        instrument_id="cme:MESZ6",
        symbol="MESZ6",
        exchange_symbol="MESZ6",
        display_name="Micro E-mini S&P 500",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.TRADITIONAL_FUTURE,
        exchange="cme",
        base_currency="MES",
        quote_currency="USD",
        contract_multiplier=D("5"),
        min_order_size=D("1"),
        max_order_size=D("1000"),
        min_notional=D("100"),
        max_notional=D("50000000"),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.25"),
        lot_size=D("1"),
        trading_hours=TradingHoursSpec.forex_24_5(),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
        margin_requirement=MarginSpec(D("0.08"), D("0.05"), D("12.5")),
        expiration_at=datetime(2026, 12, 18, 14, 30, tzinfo=UTC),
        rollover_cutoff_days=3,
    )
    assert mes.tick_value == D("1.25")
    # Price=6000 -> notional=$30,000; stop at 5990 = 40 ticks * $1.25 = $50 risk/contract -> 2 cts
    s_fut = size_by_instrument(
        instrument=mes,
        limits=limits,
        account=acc,
        price=D("6000"),
        fees=FeeModel(D("0.0001"), D("0.0001")),
        stop_price=D("5990"),
    )
    assert s_fut.formula == "futures_contract_multiplier"
    assert s_fut.quantity == D("2")
    assert s_fut.notional_quote == D("60000")

    # 5. Options (AAPL 200C): multiplier=100, premium=$2.40 -> $240/ct; budget=$250 -> 1 contract
    opt_exp = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
    opt = Instrument(
        instrument_id="cboe:AAPL261218C200",
        symbol="AAPL261218C200",
        exchange_symbol="AAPL261218C00200000",
        display_name="AAPL Dec 18 2026 200 Call",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.OPTION,
        exchange="cboe",
        base_currency="AAPL",
        quote_currency="USD",
        contract_multiplier=D("100"),
        min_order_size=D("1"),
        max_order_size=D("500"),
        min_notional=D("1"),
        max_notional=D("5000000"),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.01"),
        lot_size=D("1"),
        trading_hours=TradingHoursSpec.us_equities_regular(),
        supported_order_types=frozenset({OrderType.LIMIT}),
        expiration_at=opt_exp,
        option_spec=OptionSpec("AAPL/USD", "call", D("200"), opt_exp),
    )
    s_opt = size_by_instrument(
        instrument=opt,
        limits=limits,
        account=acc,
        price=D("2.40"),
        fees=FeeModel(D("0.001"), D("0.001")),
    )
    assert s_opt.formula == "options_premium_risk"
    assert s_opt.quantity == D("1")
    assert s_opt.notional_quote == D("240.00")


def test_asset_class_specific_pretrade_risk_gates_in_risk_engine() -> None:
    engine = RiskEngine()
    limits = _sample_limits()
    acc = _sample_account()
    fees = FeeModel(D("0.001"), D("0.001"))
    ks_off = KillSwitchState(False)

    # 1. Equity halted or inside opening buffer is rejected by RiskEngine
    ts_open_buf = datetime(2026, 12, 7, 14, 31, tzinfo=UTC)  # 09:31 EST
    halted_eq = Instrument(
        instrument_id="alpaca:NVDA/USD",
        symbol="NVDA/USD",
        exchange_symbol="NVDA",
        display_name="NVIDIA Corp.",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.EQUITY_SPOT,
        exchange="alpaca",
        base_currency="NVDA",
        quote_currency="USD",
        contract_multiplier=D("1"),
        min_order_size=D("1"),
        max_order_size=D("10000"),
        min_notional=D("1"),
        max_notional=D("10000000"),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.01"),
        lot_size=D("1"),
        trading_hours=TradingHoursSpec.us_equities_regular(),
        supported_order_types=frozenset({OrderType.LIMIT}),
        trading_status=InstrumentTradingStatus.HALTED,
    )
    book = _book_top(D("140"), ts_open_buf)
    mkt_eq = MarketState(
        feed_live=True,
        book=book,
        asks=[(D("140.10"), D("500"))],
        bids=[(D("139.90"), D("500"))],
        rules=replace(halted_eq.to_product_rules(), trading_enabled=True),
        now=ts_open_buf,
        instrument=halted_eq,
    )
    it_eq = OrderIntent(IntentPurpose.ENTRY, Side.BUY, D("5"), D("140"), OrderType.LIMIT)
    dec_eq = engine.evaluate(it_eq, limits, acc, mkt_eq, fees, ks_off)
    failed_eq = {c.name for c in dec_eq.failures}
    assert not dec_eq.approved
    assert "equity_trading_halt" in failed_eq
    assert "equity_open_close_buffer" in failed_eq

    # 2. Futures inside rollover cutoff is rejected
    now_fut = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
    exp_soon = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)  # 2d left <= 3d rollover cutoff
    fut_inst = Instrument(
        instrument_id="cme:MESZ6",
        symbol="MESZ6",
        exchange_symbol="MESZ6",
        display_name="Micro E-mini S&P",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.TRADITIONAL_FUTURE,
        exchange="cme",
        base_currency="MES",
        quote_currency="USD",
        contract_multiplier=D("5"),
        min_order_size=D("1"),
        max_order_size=D("100"),
        min_notional=D("100"),
        max_notional=D("5000000"),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.25"),
        lot_size=D("1"),
        trading_hours=TradingHoursSpec.crypto_24_7(),
        supported_order_types=frozenset({OrderType.LIMIT}),
        margin_requirement=MarginSpec(D("0.10"), D("0.05"), D("10")),
        expiration_at=exp_soon,
        rollover_cutoff_days=3,
    )
    fut_book = _book_top(D("6000"), now_fut)
    mkt_fut = MarketState(
        feed_live=True,
        book=fut_book,
        asks=[(D("6000.10"), D("50"))],
        bids=[(D("5999.90"), D("50"))],
        rules=fut_inst.to_product_rules(),
        now=now_fut,
        instrument=fut_inst,
    )
    it_fut = OrderIntent(
        IntentPurpose.ENTRY,
        Side.BUY,
        D("1"),
        D("6000"),
        OrderType.LIMIT,
        contract_multiplier=D("5"),
    )
    dec_fut = engine.evaluate(it_fut, limits, acc, mkt_fut, fees, ks_off)
    assert not dec_fut.approved
    assert "futures_rollover" in {c.name for c in dec_fut.failures}

    # 3. Option inside 4h assignment danger zone is rejected
    now_opt = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)
    exp_opt = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)  # 2h left <= 4h cutoff
    opt_inst = Instrument(
        instrument_id="cboe:AAPL261218C200",
        symbol="AAPL261218C200",
        exchange_symbol="AAPL261218C00200000",
        display_name="AAPL 200C",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.OPTION,
        exchange="cboe",
        base_currency="AAPL",
        quote_currency="USD",
        contract_multiplier=D("100"),
        min_order_size=D("1"),
        max_order_size=D("100"),
        min_notional=D("1"),
        max_notional=D("5000000"),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.01"),
        lot_size=D("1"),
        trading_hours=TradingHoursSpec.crypto_24_7(),
        supported_order_types=frozenset({OrderType.LIMIT}),
        expiration_at=exp_opt,
        option_spec=OptionSpec("AAPL/USD", "call", D("200"), exp_opt),
    )
    opt_book = _book_top(D("2.50"), now_opt)
    mkt_opt = MarketState(
        feed_live=True,
        book=opt_book,
        asks=[(D("2.51"), D("50"))],
        bids=[(D("2.49"), D("50"))],
        rules=opt_inst.to_product_rules(),
        now=now_opt,
        instrument=opt_inst,
        option_delta=D("0.97"),
    )
    it_opt = OrderIntent(
        IntentPurpose.ENTRY,
        Side.BUY,
        D("1"),
        D("2.50"),
        OrderType.LIMIT,
        contract_multiplier=D("100"),
    )
    dec_opt = engine.evaluate(it_opt, limits, acc, mkt_opt, fees, ks_off)
    failed_opt = {c.name for c in dec_opt.failures}
    assert not dec_opt.approved
    assert "options_assignment_risk" in failed_opt
    assert "options_greeks" in failed_opt
