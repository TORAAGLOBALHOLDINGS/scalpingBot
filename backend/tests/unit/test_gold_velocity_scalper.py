"""Unit tests for ``GoldVelocityScalperStrategy`` (``gold_velocity_scalper`` v1)
and connected-MT5 Demo/Sandbox execution + ``$500`` 100 oz/lot backtesting.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.backtest.engine import BacktestConfig, run_backtest
from scalper.domain.enums import (
    ExchangeEnvironment,
    ExitReason,
    OrderState,
    OrderType,
    Side,
    TradingMode,
)
from scalper.exchanges.base import ExchangeOrderRequest
from scalper.exchanges.mt5.adapter import Mt5AccountAdapter
from scalper.exchanges.mt5.bridge_server import (
    SqliteOrderIdempotencyStore,
    create_mt5_bridge_app,
)
from scalper.exchanges.mt5.client import load_mt5_credentials
from scalper.exchanges.mt5.execution import Mt5ExecutionAdapter
from scalper.execution.live_runner import LiveBotRunner
from scalper.indicators.market_structure import GOLD_HOURS
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import BookLevel, BookSide, Candle, CandleSource
from scalper.marketdata.orderbook import OrderBook
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.risk.sizing import size_entry
from scalper.strategies.base import NoTradeReason, PositionView
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.features import FeatureEngine
from scalper.strategies.gold_velocity_scalper import (
    GoldVelocityScalperParams,
    GoldVelocityScalperStrategy,
)
from scalper.strategies.registry import STRATEGIES, get_strategy
from tests.unit.test_mt5_bridge_server import TEST_TOKEN, FakeWineIpcBackend


def _gold_trade_settings() -> TradeSettings:
    return TradeSettings(
        take_profit_pct=Decimal("0.35"),
        stop_loss_pct=Decimal("0.15"),
        max_spread_bps=Decimal("25"),
        expected_slippage_bps=Decimal("2"),
        fees=FeeModel(Decimal("0.00005"), Decimal("0.00005")),
        max_hold=timedelta(minutes=90),
        trading_hours=GOLD_HOURS,
    )


def _book_at(symbol: str, mid: Decimal, ts: datetime) -> OrderBook:
    ob = OrderBook(symbol=symbol)
    ob.apply_snapshot(
        (
            BookLevel(BookSide.BID, mid - Decimal("0.060"), Decimal("50")),
            BookLevel(BookSide.ASK, mid + Decimal("0.060"), Decimal("50")),
        ),
        ts,
    )
    return ob


def _build_squeeze_ignition_series(
    *,
    end_close_ts: datetime,
    bars: int = 75,
    interval: str = "1m",
) -> list[Candle]:
    """Construct a causal uptrend -> tight BB-Keltner squeeze -> high-volume breakout bar."""
    step = timedelta(minutes=1 if interval == "1m" else 5)
    start = end_close_ts - step * bars
    candles: list[Candle] = []
    for i in range(bars):
        t = start + step * i
        if i < bars - 22:
            # Steady macro uptrend from $3,590 -> $3,612 with healthy ~$2.40 bar range
            base = Decimal("3590.00") + Decimal(i) * Decimal("0.42")
            o = base - Decimal("0.40")
            c = base + Decimal("0.45")
            h = c + Decimal("0.85")
            lo = o - Decimal("0.80")
            vol = Decimal("140")
        elif i < bars - 1:
            # Tight 21-bar volatility squeeze box around $3,613.50 (+/- $0.35)
            drift = Decimal(i - (bars - 22)) * Decimal("0.03")
            mid = Decimal("3613.20") + drift
            zig = Decimal("0.12") if i % 2 == 0 else Decimal("-0.10")
            o = mid - zig
            c = mid + zig
            h = max(o, c) + Decimal("0.22")
            lo = min(o, c) - Decimal("0.20")
            vol = Decimal("115")
        else:
            # Final bar: high-volume bullish squeeze & box ignition breakout!
            o = Decimal("3613.85")
            lo = Decimal("3613.70")
            c = Decimal("3616.40")
            h = Decimal("3616.65")
            vol = Decimal("295")

        candles.append(
            Candle(
                symbol="XAU/USD",
                interval=interval,
                open_time=t,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=vol,
                source=CandleSource.REST,
            )
        )
    return candles


def _build_vwap_pullback_series(
    *,
    end_close_ts: datetime,
    bars: int = 75,
) -> list[Candle]:
    """Construct an aligned Gold uptrend with a wick into EMA8/VWAP and bullish reclaim."""
    step = timedelta(minutes=1)
    start = end_close_ts - step * bars
    candles: list[Candle] = []
    for i in range(bars):
        t = start + step * i
        # Two-steps-up, one-step-pullback staircase so RSI14 stays realistic (~58-66)
        wave = Decimal("0.55") if (i % 3 != 2) else Decimal("-0.42")
        prev_c = candles[-1].close if candles else Decimal("3600.00")
        if i < bars - 1:
            o = prev_c
            c = prev_c + wave
            h = max(o, c) + Decimal("0.45")
            lo = min(o, c) - Decimal("0.40")
            vol = Decimal("150")
        else:
            # Final bar dips into EMA8/VWAP support pocket and closes strong above both
            o = prev_c - Decimal("0.05")
            lo = prev_c - Decimal("1.35")
            c = prev_c + Decimal("0.85")
            h = prev_c + Decimal("0.98")
            vol = Decimal("185")
        candles.append(
            Candle(
                symbol="XAU/USD",
                interval="1m",
                open_time=t,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=vol,
                source=CandleSource.REST,
            )
        )
    return candles


def test_gold_velocity_scalper_registry_compatibility_and_param_validation() -> None:
    from scalper.backtest.service import MAX_BACKTEST_DAYS

    assert MAX_BACKTEST_DAYS == 366
    assert "gold_velocity_scalper" in STRATEGIES
    spec = get_strategy("gold_velocity_scalper")
    reg = get_instrument_registry()

    gold = reg.require("XAU/USD", exchange="mt5")
    btc = reg.require("BTC/USD", exchange="coinbase")
    spy = reg.require("SPY/USD", exchange="alpaca")

    assert spec.is_compatible(gold) == (True, None)
    assert spec.is_compatible(btc)[0] is False
    assert spec.is_compatible(spy)[0] is False

    with pytest.raises(ValidationError):
        GoldVelocityScalperParams(ema_fast=25, ema_slow=20)
    with pytest.raises(ValidationError):
        GoldVelocityScalperParams(min_sl_usd=10.0, max_sl_usd=5.0)
    with pytest.raises(ValidationError):
        GoldVelocityScalperParams(sl_atr_mult=2.5, tp_atr_mult=2.0)


def test_gold_velocity_scalper_squeeze_ignition_and_killzone_filter() -> None:
    # Tuesday 2026-12-22 14:30 UTC == 09:30 ET (inside NY COMEX Open Killzone 08:00-11:30 ET)
    ny_kz_ts = datetime(2026, 12, 22, 14, 30, tzinfo=UTC)
    candles = _build_squeeze_ignition_series(end_close_ts=ny_kz_ts, bars=80)

    params = GoldVelocityScalperParams(
        scalp_mode="hybrid",
        session_filter="killzones_only",
        min_sl_usd=1.80,
        max_sl_usd=9.50,
    )
    strat = GoldVelocityScalperStrategy(params, _gold_trade_settings())
    eng = FeatureEngine("XAU/USD", params.feature_config())
    for c in candles:
        eng.update(c)

    last = candles[-1]
    ob = _book_at("XAU/USD", last.close, last.close_time)
    ctx = eng.context(ob.top(), feed_live=True, now=last.close_time)
    dec = strat.evaluate_entry(ctx)

    assert dec.is_entry and dec.signal is not None, f"Blocked by: {dec.no_trade} / {dec.features}"
    assert dec.signal.side is Side.BUY
    sl_dist = dec.signal.price_ref - dec.signal.stop_price
    tp_dist = dec.signal.take_profit_price - dec.signal.price_ref
    assert Decimal("1.80") <= sl_dist <= Decimal("9.50")
    assert tp_dist >= sl_dist * Decimal("2.10")
    assert dec.features["vel_killzone"] == "ny_comex_open_kz"

    # Same series shifted to Asian off-peak (03:00 UTC == 22:00 ET) must block when killzones_only
    asian_ts = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    asian_candles = _build_squeeze_ignition_series(end_close_ts=asian_ts, bars=80)
    eng_asia = FeatureEngine("XAU/USD", params.feature_config())
    for c in asian_candles:
        eng_asia.update(c)
    last_a = asian_candles[-1]
    ctx_asia = eng_asia.context(
        _book_at("XAU/USD", last_a.close, last_a.close_time).top(),
        feed_live=True,
        now=last_a.close_time,
    )
    dec_asia = strat.evaluate_entry(ctx_asia)
    assert not dec_asia.is_entry
    assert NoTradeReason.MARKET_CLOSED in dec_asia.no_trade


def test_gold_velocity_scalper_vwap_pullback_and_active_exit_shields() -> None:
    ny_ts = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    candles = _build_vwap_pullback_series(end_close_ts=ny_ts, bars=80)
    params = GoldVelocityScalperParams(
        scalp_mode="vwap_pullback",
        session_filter="london_ny",
    )
    strat = GoldVelocityScalperStrategy(params, _gold_trade_settings())
    eng = FeatureEngine("XAU/USD", params.feature_config())
    for c in candles:
        eng.update(c)

    last = candles[-1]
    ctx = eng.context(
        _book_at("XAU/USD", last.close, last.close_time).top(),
        feed_live=True,
        now=last.close_time,
    )
    dec = strat.evaluate_entry(ctx)
    assert dec.is_entry and dec.signal is not None, f"Blocked by: {dec.no_trade} / {dec.features}"
    assert "gold_velocity_vwap_pullback" in dec.signal.reasons

    # Verify +0.85R Breakeven + Fee Shield locks stop above entry
    opened = last.close_time
    pos = PositionView(
        symbol="XAU/USD",
        quantity=Decimal("0.01"),
        entry_price=Decimal("3618.00"),
        stop_price=Decimal("3614.00"),  # 1R = $4.00
        take_profit_price=Decimal("3627.00"),
        opened_at=opened,
    )
    # Bar reaches +1.0R ($3622.00 >= $3618 + 0.85 * 4 = $3621.40), then bid pulls back to $3618.40
    # Breakeven stop is $3618 + 0.12 * $4 = $3618.48 -> exits with profit/fee shield!
    be_bar = Candle(
        symbol="XAU/USD",
        interval="1m",
        open_time=opened + timedelta(minutes=1),
        open=Decimal("3618.20"),
        high=Decimal("3622.10"),
        low=Decimal("3618.30"),
        close=Decimal("3618.40"),
        volume=Decimal("180"),
        source=CandleSource.REST,
    )
    eng.update(be_bar)
    ctx_be = eng.context(
        _book_at("XAU/USD", be_bar.close, be_bar.close_time).top(),
        feed_live=True,
        now=be_bar.close_time,
    )
    ex_be = strat.evaluate_exit(ctx_be, pos, Decimal("3618.40"), be_bar.close_time)
    assert ex_be is not None
    assert ex_be.reason is ExitReason.STOP_LOSS
    assert "breakeven shield" in ex_be.detail

    # Verify +1.35R Velocity Chandelier Trail locks profit on runner pullback
    runner_bar = Candle(
        symbol="XAU/USD",
        interval="1m",
        open_time=opened + timedelta(minutes=2),
        open=Decimal("3619.00"),
        high=Decimal("3624.50"),  # +1.625R >= 1.35R ($3623.40)
        low=Decimal("3621.50"),
        close=Decimal("3622.00"),
        volume=Decimal("220"),
        source=CandleSource.REST,
    )
    eng.update(runner_bar)
    ctx_tr = eng.context(
        _book_at("XAU/USD", runner_bar.close, runner_bar.close_time).top(),
        feed_live=True,
        now=runner_bar.close_time,
    )
    ex_tr = strat.evaluate_exit(ctx_tr, pos, Decimal("3622.00"), runner_bar.close_time)
    assert ex_tr is not None
    assert ex_tr.reason is ExitReason.SIGNAL
    assert "chandelier trail" in ex_tr.detail


@pytest.mark.asyncio
async def test_gold_velocity_scalper_backtest_and_connected_mt5_sandbox_order(
    tmp_path: Path,
) -> None:
    ny_kz_ts = datetime(2026, 12, 22, 14, 30, tzinfo=UTC)
    candles = _build_squeeze_ignition_series(end_close_ts=ny_kz_ts, bars=80, interval="1m")
    # Append continuation bars for backtester next-open fill & TP exit
    last = candles[-1]
    for k in range(1, 10):
        px = last.close + Decimal(k) * Decimal("1.50")
        candles.append(
            Candle(
                symbol="XAU/USD",
                interval="1m",
                open_time=last.open_time + timedelta(minutes=k),
                open=px - Decimal("0.30"),
                high=px + Decimal("1.80"),
                low=px - Decimal("0.40"),
                close=px + Decimal("1.20"),
                volume=Decimal("210"),
                source=CandleSource.REST,
            )
        )

    bt_cfg = BacktestConfig(
        symbol="XAU/USD",
        candle_interval="1m",
        strategy_code="gold_velocity_scalper",
        strategy_version=1,
        strategy_params={"scalp_mode": "hybrid", "session_filter": "any_open"},
        initial_equity=Decimal("500"),
        maker_fee_rate=Decimal("0.00005"),
        taker_fee_rate=Decimal("0.00005"),
        assumed_spread_bps=Decimal("0.8"),
        slippage_bps=Decimal("1.0"),
        capital_per_trade_pct=Decimal("45"),
        max_position_quote=Decimal("10000"),
        take_profit_pct=Decimal("0.35"),
        stop_loss_pct=Decimal("0.15"),
        max_daily_loss_quote=Decimal("50"),
        max_drawdown_pct=Decimal("15"),
        max_spread_bps=Decimal("25"),
        max_slippage_bps=Decimal("15"),
    )
    bt_res = run_backtest(candles, bt_cfg)
    assert bt_res.metrics.trade_count >= 1
    assert bt_res.trades[0].quantity == Decimal("0.01")

    # Verify gold_velocity_scalper signal sizes 0.01 lot on $500 MT5 account and submits to MT5
    fake_mt5 = FakeWineIpcBackend()
    fake_mt5.balance = "500.00"
    fake_mt5.free_margin = "500.00"
    store = SqliteOrderIdempotencyStore(tmp_path / "mt5_vel_orders.sqlite")
    app = create_mt5_bridge_app(bridge_token=TEST_TOKEN, backend=fake_mt5, order_store=store)
    transport = httpx.ASGITransport(app=app)
    creds = load_mt5_credentials(f"https://mt5-bridge:8443|{fake_mt5.login}", TEST_TOKEN)

    gold = get_instrument_registry().require("XAU/USD", exchange="mt5")
    rules = gold.to_product_rules()
    fees = FeeModel(Decimal("0.00005"), Decimal("0.00005"))
    exec_adapter = Mt5ExecutionAdapter(
        ExchangeEnvironment.SANDBOX,
        creds,
        rules,
        live_trading_enabled=False,
        transport=transport,
    )
    acct_adapter = Mt5AccountAdapter(
        ExchangeEnvironment.SANDBOX,
        creds,
        transport=transport,
    )
    params = GoldVelocityScalperParams(scalp_mode="hybrid", session_filter="killzones_only")
    strat = GoldVelocityScalperStrategy(params, _gold_trade_settings())
    limits = RiskLimits(
        capital_per_trade_pct=Decimal("45"),
        max_position_quote=Decimal("10000"),
        max_open_positions=1,
        max_daily_loss_quote=Decimal("50"),
        max_drawdown_pct=Decimal("15"),
        max_spread_bps=Decimal("25"),
        max_slippage_bps=Decimal("15"),
        min_ai_confidence=Decimal("0.60"),
        use_ai_filter=False,
        max_trades_per_day=20,
        loss_streak_cooldown_n=3,
        cooldown=timedelta(minutes=15),
    )

    entry_bars = _build_squeeze_ignition_series(end_close_ts=ny_kz_ts, bars=80, interval="1m")
    eng = FeatureEngine("XAU/USD", params.feature_config())
    for b in entry_bars:
        eng.update(b)
    trig_bar = entry_bars[-1]
    ob = _book_at("XAU/USD", trig_bar.close, trig_bar.close_time)
    ctx = eng.context(ob.top(), feed_live=True, now=trig_bar.close_time)
    dec = strat.evaluate_entry(ctx)
    assert dec.is_entry and dec.signal is not None

    acc = AccountState(
        available_quote=Decimal("500.00"),
        available_base=Decimal("0"),
        equity_quote=Decimal("500.00"),
        peak_equity_quote=Decimal("500.00"),
        open_positions=0,
        exposure_quote=Decimal("0"),
        realized_pnl_today=Decimal("0"),
        unrealized_pnl=Decimal("0"),
        trades_today=0,
        consecutive_losses=0,
        last_loss_at=None,
        unresolved_orders=0,
    )
    sizing = size_entry(
        limits=limits,
        account=acc,
        price=dec.signal.price_ref,
        rules=rules,
        fees=fees,
        liquidity=Liquidity.TAKER,
        instrument=gold,
        stop_price=dec.signal.stop_price,
    )
    assert sizing.ok and sizing.quantity == Decimal("0.01")

    mkt = MarketState(
        feed_live=True,
        book=ob.top(),
        asks=ob.asks(10),
        bids=ob.bids(10),
        rules=rules,
        now=trig_bar.close_time,
        instrument=gold,
        atr_pct=Decimal("0.0007"),
    )
    intent = OrderIntent(
        purpose=IntentPurpose.ENTRY,
        side=Side.BUY,
        quantity=sizing.quantity,
        price_ref=dec.signal.price_ref,
        order_type=OrderType.MARKET,
        post_only=False,
        signal_present=True,
        contract_multiplier=Decimal("100"),
    )
    r_dec = RiskEngine().evaluate(intent, limits, acc, mkt, fees, KillSwitchState(False))
    assert r_dec.approved is True, r_dec.reasons

    sbx_runner = LiveBotRunner(
        bot_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        exchange_account_id=uuid.uuid4(),
        symbol="XAU/USD",
        rules=rules,
        book=ob,
        health=FeedHealth("XAU/USD"),
        execution_adapter=exec_adapter,
        account_adapter=acct_adapter,
        fees=fees,
        live_trading_enabled=False,
        exchange="mt5",
        mode=TradingMode.SANDBOX,
        broker_sandbox_execution=True,
    )
    assert sbx_runner.mode is TradingMode.SANDBOX

    try:
        sub = await exec_adapter.submit_order(
            ExchangeOrderRequest(
                client_order_id="vel-gold-001",
                symbol="XAU/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=sizing.quantity,
            )
        )
        assert sub.exchange_order_id is not None
        fetched = await exec_adapter.get_order(
            client_order_id="vel-gold-001",
            exchange_order_id=sub.exchange_order_id,
        )
        assert fetched is not None
        assert fetched.state is OrderState.FILLED
        assert len(fetched.fills) == 1
        assert fetched.fills[0].quantity == Decimal("0.01")
    finally:
        await exec_adapter.close()
        await acct_adapter.close()
        store.close()


async def test_live_runner_skips_closed_weekend_exit_and_uninitialized_balance_drawdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test ensuring ``LiveBotRunner._maybe_exit``:
    1. Does NOT submit weekend exit orders when ``GOLD_HOURS.is_open(now)`` is ``False``.
    2. Does NOT trigger a false ``100.00%`` intratrade drawdown halt when ``_latest_balances``
       is ``None`` (before the first successful exchange balance reconciliation).
    """
    from unittest.mock import AsyncMock

    import scalper.execution.live_runner as live_runner_mod
    from scalper.db.models import Bot, Position
    from scalper.domain.enums import BotStatus, PositionStatus

    inst = get_instrument_registry().get_by_symbol("XAU/USD", exchange="mt5")
    assert inst is not None
    rules = inst.to_product_rules()
    fees = FeeModel(Decimal("0"), Decimal("0"))
    ob = OrderBook("XAU/USD")
    open_ts = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)  # Thu 10:00 ET (Gold open)
    sat_ts = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)  # Sat 13:00 ET (Gold closed)
    ob.apply_snapshot(
        (
            BookLevel(BookSide.BID, Decimal("3638.100"), Decimal("100")),
            BookLevel(BookSide.ASK, Decimal("3638.250"), Decimal("100")),
        ),
        open_ts,
    )

    fake_ipc = FakeWineIpcBackend()
    store = SqliteOrderIdempotencyStore(tmp_path / "wknd.db")
    app = create_mt5_bridge_app(bridge_token=TEST_TOKEN, backend=fake_ipc, order_store=store)
    tr = httpx.ASGITransport(app=app)
    creds = load_mt5_credentials(f"https://mt5-bridge:8443|{fake_ipc.login}", TEST_TOKEN)
    exec_adapter = Mt5ExecutionAdapter(
        ExchangeEnvironment.SANDBOX, creds, rules, live_trading_enabled=False, transport=tr
    )
    acct_adapter = Mt5AccountAdapter(ExchangeEnvironment.SANDBOX, creds, transport=tr)

    bot_id = uuid.uuid4()
    user_id = uuid.uuid4()
    acct_id = uuid.uuid4()
    cfg_id = uuid.uuid4()
    runner = LiveBotRunner(
        bot_id=bot_id,
        user_id=user_id,
        exchange_account_id=acct_id,
        symbol="XAU/USD",
        rules=rules,
        book=ob,
        health=FeedHealth("XAU/USD"),
        execution_adapter=exec_adapter,
        account_adapter=acct_adapter,
        fees=fees,
        live_trading_enabled=False,
        exchange="mt5",
        mode=TradingMode.SANDBOX,
        broker_sandbox_execution=True,
    )
    runner._strategy = GoldVelocityScalperStrategy(
        GoldVelocityScalperParams(), _gold_trade_settings()
    )
    runner._limits = RiskLimits(
        capital_per_trade_pct=Decimal("70"),
        max_position_quote=Decimal("4500"),
        max_open_positions=1,
        max_daily_loss_quote=Decimal("80"),
        max_drawdown_pct=Decimal("15"),
        max_spread_bps=Decimal("25"),
        max_slippage_bps=Decimal("15"),
        min_ai_confidence=Decimal("0.60"),
        use_ai_filter=False,
        max_trades_per_day=20,
        loss_streak_cooldown_n=3,
        cooldown=timedelta(minutes=15),
    )
    runner._config_id = cfg_id
    runner._peak_equity = Decimal("982.59")
    runner._latest_balances = None  # Simulates transient 503 during initial startup reconcile

    bot_row = Bot(
        id=bot_id,
        user_id=user_id,
        name="Gold Velocity Scalper MT5",
        symbol="XAU/USD",
        exchange="mt5",
        mode=TradingMode.SANDBOX,
        status=BotStatus.RUNNING,
        peak_equity_quote=Decimal("982.59"),
    )
    open_pos = Position(
        id=uuid.uuid4(),
        bot_id=bot_id,
        mode=TradingMode.SANDBOX,
        symbol="XAU/USD",
        status=PositionStatus.OPEN,
        quantity=Decimal("0.01"),
        avg_entry_price=Decimal("3638.208"),
        cost_basis_quote=Decimal("3638.208"),
        stop_price=Decimal("3634.000"),
        take_profit_price=Decimal("3646.000"),
        opened_at=open_ts - timedelta(minutes=5),
    )

    get_pos_mock = AsyncMock(return_value=open_pos)
    monkeypatch.setattr(live_runner_mod, "get_active_position", get_pos_mock)
    monkeypatch.setattr(runner, "_has_open_orders", AsyncMock(return_value=False))
    fake_db = AsyncMock()

    try:
        # 1. Weekend closure (even 48h past max_hold_bars): must short-circuit before DB/broker I/O
        res_wknd = await runner._maybe_exit(fake_db, bot=bot_row, ctx=None, now=sat_ts)
        assert res_wknd is None
        assert get_pos_mock.await_count == 0
        assert bot_row.status is BotStatus.RUNNING

        # 2. Open market session (5m hold < max_hold_bars, SL/TP untouched) while _latest_balances
        #    is still None: must NOT compute 100% drawdown from placeholder 0 equity or halt bot!
        res_open = await runner._maybe_exit(fake_db, bot=bot_row, ctx=None, now=open_ts)
        assert res_open is None
        assert get_pos_mock.await_count == 1
        assert bot_row.status is BotStatus.RUNNING
        assert bot_row.status_reason is None
    finally:
        await exec_adapter.close()
        await acct_adapter.close()
        store.close()
