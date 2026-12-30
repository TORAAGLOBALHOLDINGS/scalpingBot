"""Unit tests for ``SmcProGoldStrategy`` (``smc_pro_v3`` port of ``smc_pro_v3_3_strategy.pine``)
and connected-MT5 Demo/Sandbox ``LiveBotRunner`` execution + leveraged margin risk gating.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.backtest.engine import BacktestConfig, run_backtest
from scalper.domain.enums import (
    ExchangeEnvironment,
    ExitReason,
    OrderType,
    Side,
    TradingMode,
)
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
from scalper.strategies.base import PositionView
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.features import FeatureEngine
from scalper.strategies.registry import STRATEGIES, get_strategy
from scalper.strategies.smc_pro_gold import (
    SmcProGoldParams,
    SmcProGoldStrategy,
    evaluate_smc_pro_snapshot,
)
from tests.unit.test_mt5_bridge_server import TEST_TOKEN, FakeWineIpcBackend


def _build_smc_bullish_gold_series(
    *,
    start: datetime,
    bars: int = 95,
    interval: str = "5m",
) -> list[Candle]:
    """Construct a causal multi-wave bullish XAU/USD series with swing HH/HL pivots,
    high-RVOL BOS displacement, Bullish FVG, and Order Block retest."""
    step = timedelta(minutes=5 if interval == "5m" else 1)
    out: list[Candle] = []
    # Multi-wave staircase creating clear confirmed L=3 swing highs and higher swing lows
    base = 3600.0
    for i in range(bars):
        # Wave cycle every 12 bars rising +2.8 per cycle with controlled 1.6 pullbacks
        cycle = i // 12
        phase = i % 12
        if phase <= 7:
            mid = base + cycle * 3.2 + phase * 0.65
            is_bull = True
        else:
            pull = (phase - 7) * 0.45
            mid = base + cycle * 3.2 + 7 * 0.65 - pull
            is_bull = False

        # Final 3 bars: strong institutional displacement BOS + Bullish FVG inside Silver Bullet
        if i == bars - 3:
            o, c = mid - 0.8, mid - 0.1
            h, lo = o + 0.3, o - 0.4
            vol = 180.0
        elif i == bars - 2:
            o, c = mid, mid + 2.6
            h, lo = c + 0.25, o - 0.1
            vol = 420.0
        elif i == bars - 1:
            # Opens and closes decisively above prior swing high leaving FVG (low > high[-3])
            prev2_h = float(out[-2].high)
            lo = prev2_h + 0.45
            o = lo + 0.10
            c = o + 2.40
            h = c + 0.25
            vol = 480.0
        else:
            o = mid - (0.30 if is_bull else -0.30)
            c = mid + (0.35 if is_bull else -0.35)
            h = max(o, c) + 0.40
            lo = min(o, c) - 0.40
            vol = 150.0 + (25.0 if is_bull else 0.0)

        out.append(
            Candle(
                symbol="XAU/USD",
                interval=interval,
                open_time=start + step * i,
                open=Decimal(f"{o:.3f}"),
                high=Decimal(f"{h:.3f}"),
                low=Decimal(f"{lo:.3f}"),
                close=Decimal(f"{c:.3f}"),
                volume=Decimal(f"{vol:.1f}"),
                source=CandleSource.REST,
            )
        )
    return out


def test_smc_pro_v3_registration_and_gold_instrument_compatibility() -> None:
    assert "smc_pro_v3" in STRATEGIES
    spec = get_strategy("smc_pro_v3")
    reg = get_instrument_registry()

    gold = reg.require("XAU/USD", exchange="mt5")
    btc = reg.require("BTC/USD", exchange="coinbase")
    spy = reg.require("SPY/USD", exchange="alpaca")

    assert spec.is_compatible(gold) == (True, None)
    ok_btc, _ = spec.is_compatible(btc)
    ok_spy, _ = spec.is_compatible(spy)
    assert ok_btc is False
    assert ok_spy is False

    with pytest.raises(ValueError):
        SmcProGoldParams(tp1_weight_pct=70.0, tp2_weight_pct=40.0)


def test_smc_pro_v3_bullish_entry_silver_bullet_session_gate_and_be_trailing_exits() -> None:
    # End at Wednesday 2026-12-23 15:30 UTC == 10:30 ET (inside NY AM ICT Silver Bullet 10-11 ET!)
    end_ts = datetime(2026, 12, 23, 15, 30, tzinfo=UTC)
    bars = 96
    start_ts = end_ts - timedelta(minutes=5 * bars)
    candles = _build_smc_bullish_gold_series(start=start_ts, bars=bars, interval="5m")

    params = SmcProGoldParams(
        swing_len=3,
        min_conf=60,
        min_grade="B",
        use_sess_flt=True,
        use_sb_boost=True,
        use_walls=True,
        use_be=True,
        use_trail=True,
        entry_liquidity="taker",
    )
    settings = TradeSettings(
        fees=FeeModel(Decimal("0.00005"), Decimal("0.00005")),
        expected_slippage_bps=Decimal("1.0"),
        max_spread_bps=Decimal("25.0"),
        take_profit_pct=Decimal("0.65"),
        stop_loss_pct=Decimal("0.30"),
        max_hold=timedelta(hours=4),
        trading_hours=GOLD_HOURS,
    )
    strat = SmcProGoldStrategy(params, settings)

    snap = evaluate_smc_pro_snapshot(candles, params, ts=candles[-1].close_time)
    assert snap is not None
    assert snap.is_silver_bullet is True
    assert snap.session_label == "Silver Bullet"
    assert snap.htf_is_bull is True
    assert snap.bull_fvg_active is True
    assert snap.long_conf >= 60
    assert snap.grade in {"B", "A", "A+"}
    assert snap.long_triggered is True, snap.block_reasons

    eng = FeatureEngine("XAU/USD", params.feature_config())
    for c in candles:
        eng.update(c)
    last_c = candles[-1]
    book = OrderBook("XAU/USD")
    book.apply_snapshot(
        (
            BookLevel(BookSide.BID, last_c.close - Decimal("0.050"), Decimal("50")),
            BookLevel(BookSide.ASK, last_c.close + Decimal("0.050"), Decimal("50")),
        ),
        last_c.close_time,
    )
    ctx = eng.context(book.top(), feed_live=True, now=last_c.close_time)
    dec = strat.evaluate_entry(ctx)
    assert dec.is_entry and dec.signal is not None
    assert dec.signal.side is Side.BUY
    assert dec.signal.stop_price < dec.signal.price_ref
    assert dec.signal.take_profit_price > dec.signal.price_ref
    assert any(r.startswith("smc_pro_v3_grade_") for r in dec.signal.reasons)
    assert "ict_silver_bullet" in dec.signal.reasons

    # Asian session (02:00 UTC == 21:00 ET) must be blocked when use_sess_flt=True
    asian_ts = datetime(2026, 12, 23, 2, 0, tzinfo=UTC)
    asian_snap = evaluate_smc_pro_snapshot(candles, params, ts=asian_ts)
    assert asian_snap is not None
    assert asian_snap.session_ok is False
    assert "session_filtered" in asian_snap.block_reasons

    # Test TP1 Breakeven Lock exit after TP1 is tagged on a post-entry bar
    sig = dec.signal
    risk_dist = sig.price_ref - sig.stop_price
    tp1_px = sig.price_ref + risk_dist * Decimal(str(params.rr_ratio))
    spike_bar = Candle(
        symbol="XAU/USD",
        interval="5m",
        open_time=last_c.close_time,
        open=sig.price_ref,
        high=tp1_px + Decimal("0.500"),
        low=sig.price_ref - Decimal("0.100"),
        close=sig.price_ref + Decimal("0.300"),
        volume=Decimal("300"),
        source=CandleSource.REST,
    )
    eng.update(spike_bar)
    exit_ctx = eng.context(book.top(), feed_live=True, now=spike_bar.close_time)
    pos_view = PositionView(
        symbol="XAU/USD",
        quantity=Decimal("0.01"),
        entry_price=sig.price_ref,
        opened_at=last_c.close_time,
        stop_price=sig.stop_price,
        take_profit_price=sig.take_profit_price,
    )
    be_exit = strat.evaluate_exit(exit_ctx, pos_view, sig.price_ref, spike_bar.close_time)
    assert be_exit is not None
    assert be_exit.reason is ExitReason.SIGNAL
    assert "breakeven" in be_exit.detail.lower()


def test_smc_pro_v3_backtester_on_mt5_gold_100oz_contract_multiplier() -> None:
    start_ts = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    candles = _build_smc_bullish_gold_series(start=start_ts, bars=110, interval="5m")
    # Append rally bars so any entry opened at next bar open closes cleanly on TP
    last = candles[-1]
    for k in range(1, 10):
        px = last.close + Decimal(k * 3)
        candles.append(
            Candle(
                symbol="XAU/USD",
                interval="5m",
                open_time=last.open_time + timedelta(minutes=5 * k),
                open=px - Decimal("1.0"),
                high=px + Decimal("2.5"),
                low=px - Decimal("1.2"),
                close=px + Decimal("1.5"),
                volume=Decimal("260"),
                source=CandleSource.REST,
            )
        )

    bt_cfg = BacktestConfig(
        symbol="XAU/USD",
        candle_interval="5m",
        strategy_code="smc_pro_v3",
        strategy_version=3,
        strategy_params={"swing_len": 3, "min_conf": 55, "use_sess_flt": False},
        initial_equity=Decimal("500"),
        maker_fee_rate=Decimal("0.00005"),
        taker_fee_rate=Decimal("0.00005"),
        assumed_spread_bps=Decimal("0.8"),
        slippage_bps=Decimal("1.0"),
        capital_per_trade_pct=Decimal("45"),
        max_position_quote=Decimal("10000"),
        take_profit_pct=Decimal("0.65"),
        stop_loss_pct=Decimal("0.30"),
        max_daily_loss_quote=Decimal("50"),
        max_drawdown_pct=Decimal("15"),
        max_spread_bps=Decimal("25"),
        max_slippage_bps=Decimal("15"),
    )
    res = run_backtest(candles, bt_cfg)
    assert res.metrics.trade_count >= 1
    tr0 = res.trades[0]
    assert tr0.quantity >= Decimal("0.01")
    # Verify 100 oz/lot contract_multiplier dollar accounting: 0.01 lot * 100 oz = 1 oz * price_diff
    expected_gross = (tr0.exit_price - tr0.entry_price) * tr0.quantity * Decimal("100")
    assert abs(tr0.gross_pnl - expected_gross) < Decimal("0.0001")
    assert abs(
        (res.metrics.starting_equity + res.metrics.net_pnl) - res.metrics.ending_equity
    ) < Decimal("0.0001")


@pytest.mark.asyncio
async def test_mt5_500usd_account_margin_risk_gate_and_live_runner_sandbox_guard(
    tmp_path: Path,
) -> None:
    import uuid

    gold = get_instrument_registry().require("XAU/USD", exchange="mt5")
    rules = gold.to_product_rules()
    assert rules.contract_multiplier == Decimal("100")

    # 1. Verify $500 Exness MT5 account passes RiskEngine & size_entry for 0.01 lot ($3,615)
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
        max_trades_per_day=12,
        loss_streak_cooldown_n=3,
        cooldown=timedelta(minutes=15),
    )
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
    fees = FeeModel(Decimal("0.00005"), Decimal("0.00005"))
    ts = datetime(2026, 12, 23, 15, 30, tzinfo=UTC)
    sizing = size_entry(
        limits=limits,
        account=acc,
        price=Decimal("3615.000"),
        rules=rules,
        fees=fees,
        liquidity=Liquidity.TAKER,
        instrument=gold,
        stop_price=Decimal("3610.000"),
    )
    assert sizing.ok, sizing.reason
    assert sizing.quantity == Decimal("0.01")

    book = OrderBook("XAU/USD")
    book.apply_snapshot(
        (
            BookLevel(BookSide.BID, Decimal("3614.900"), Decimal("50")),
            BookLevel(BookSide.ASK, Decimal("3615.000"), Decimal("50")),
        ),
        ts,
    )
    mkt = MarketState(
        feed_live=True,
        book=book.top(),
        asks=book.asks(10),
        bids=book.bids(10),
        rules=rules,
        now=ts,
        instrument=gold,
        atr_pct=Decimal("0.0008"),
    )
    intent = OrderIntent(
        purpose=IntentPurpose.ENTRY,
        side=Side.BUY,
        quantity=sizing.quantity,
        price_ref=Decimal("3615.000"),
        order_type=OrderType.MARKET,
        post_only=False,
        signal_present=True,
        contract_multiplier=Decimal("100"),
    )
    r_dec = RiskEngine().evaluate(intent, limits, acc, mkt, fees, KillSwitchState(False))
    assert r_dec.approved is True, r_dec.reasons

    # 2. Verify LiveBotRunner allows SANDBOX mode ONLY when broker_sandbox_execution=True
    fake_ipc = FakeWineIpcBackend()
    fake_ipc.balance = "500.00"
    fake_ipc.free_margin = "500.00"
    app = create_mt5_bridge_app(
        bridge_token=TEST_TOKEN,
        backend=fake_ipc,
        order_store=SqliteOrderIdempotencyStore(tmp_path / "sbx.db"),
    )
    tr = httpx.ASGITransport(app=app)
    creds = load_mt5_credentials(f"https://mt5-bridge:8443|{fake_ipc.login}", TEST_TOKEN)
    mt5_exec = Mt5ExecutionAdapter(
        ExchangeEnvironment.SANDBOX, creds, rules, live_trading_enabled=False, transport=tr
    )
    mt5_acct = Mt5AccountAdapter(ExchangeEnvironment.SANDBOX, creds, transport=tr)

    # LIVE mode with live_trading_enabled=False MUST still raise PermissionError
    with pytest.raises(PermissionError):
        LiveBotRunner(
            bot_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            exchange_account_id=uuid.uuid4(),
            symbol="XAU/USD",
            rules=rules,
            book=book,
            health=FeedHealth("XAU/USD"),
            execution_adapter=mt5_exec,
            account_adapter=mt5_acct,
            fees=fees,
            live_trading_enabled=False,
            mode=TradingMode.LIVE,
        )

    # SANDBOX mode without explicit broker_sandbox_execution=True MUST raise PermissionError
    with pytest.raises(PermissionError):
        LiveBotRunner(
            bot_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            exchange_account_id=uuid.uuid4(),
            symbol="XAU/USD",
            rules=rules,
            book=book,
            health=FeedHealth("XAU/USD"),
            execution_adapter=mt5_exec,
            account_adapter=mt5_acct,
            fees=fees,
            live_trading_enabled=False,
            mode=TradingMode.SANDBOX,
            broker_sandbox_execution=False,
        )

    # SANDBOX mode with broker_sandbox_execution=True initializes cleanly on connected MT5 Demo
    sbx_runner = LiveBotRunner(
        bot_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        exchange_account_id=uuid.uuid4(),
        symbol="XAU/USD",
        rules=rules,
        book=book,
        health=FeedHealth("XAU/USD"),
        execution_adapter=mt5_exec,
        account_adapter=mt5_acct,
        fees=fees,
        live_trading_enabled=False,
        exchange="mt5",
        mode=TradingMode.SANDBOX,
        broker_sandbox_execution=True,
    )
    assert sbx_runner.mode is TradingMode.SANDBOX
    assert sbx_runner.venue_id == "mt5"
    assert sbx_runner.supports_post_only is False

    await mt5_exec.close()
    await mt5_acct.close()


def test_smc_pro_early_data_incomplete_in_ny_session_reports_data_incomplete() -> None:
    """When ``candle_complete=False`` during an active New York session, ``smc_block_reasons``
    must report ``data_incomplete`` rather than misleadingly claiming ``session_filtered``."""
    from scalper.strategies.base import MarketContext, NoTradeReason

    ny_ts = datetime(2026, 12, 24, 18, 25, tzinfo=UTC)  # 13:25 ET (New York session)
    bars = _build_smc_bullish_gold_series(start=ny_ts - timedelta(hours=10), bars=120)
    strat = SmcProGoldStrategy(
        SmcProGoldParams(),
        TradeSettings(
            take_profit_pct=Decimal("0.60"),
            stop_loss_pct=Decimal("0.30"),
            max_spread_bps=Decimal("15"),
            expected_slippage_bps=Decimal("1"),
            fees=FeeModel(Decimal("0.00005"), Decimal("0.00005")),
        ),
    )
    ctx = MarketContext(
        symbol="XAU/USD",
        ts=ny_ts,
        bars=400,
        close=Decimal("3638.20"),
        candle_complete=False,
        feed_live=True,
        ema_fast=3638.0,
        ema_slow=3636.0,
        rsi=55.0,
        atr=3.5,
        vwap=3637.0,
        momentum=0.001,
        volume_ratio=1.2,
        best_bid=Decimal("3638.12"),
        best_ask=Decimal("3638.26"),
        spread_bps=Decimal("0.38"),
        imbalance=Decimal("0.10"),
        book_age_seconds=1.2,
        recent_candles=tuple(bars),
    )
    dec = strat.evaluate_entry(ctx)
    assert dec.is_entry is False
    assert NoTradeReason.DATA_INCOMPLETE in dec.no_trade
    assert dec.features["smc_session"] == "New York"
    assert dec.features["smc_block_reasons"] == ["data_incomplete"]


def test_smc_pro_delayed_ob_pullback_ote_grading_and_bearish_selloff_protection() -> None:
    """Verify:
    1. ``history_bars=1440`` is accepted for 5-day 5m MTF history.
    2. A delayed Order-Block / FVG pullback 20 bars after BOS inside Bullish Discount/OTE
       achieves Grade ``B``+ and ``long_triggered=True`` (no longer starved by 12-bar expiry
       or mutually-exclusive 12-flag probability penalty).
    3. A sustained bearish selloff remains strictly blocked by ``mtf_not_bullish``.
    """
    end_ts = datetime(2026, 12, 23, 15, 30, tzinfo=UTC)  # 10:30 ET (NY Silver Bullet)
    base_bars = _build_smc_bullish_gold_series(
        start=end_ts - timedelta(minutes=5 * 116),
        bars=96,
        interval="5m",
    )
    bos_bar = base_bars[-1]
    ob_zone_px = float(base_bars[-3].high)

    # 19 gradual drift/pullback bars followed by a strong bullish rejection candle off OB/FVG
    cur_t = bos_bar.open_time
    top_px = float(bos_bar.close) + 1.5
    for j in range(1, 20):
        frac = j / 19.0
        px = top_px - frac * (top_px - (ob_zone_px + 0.25))
        o_p = px + 0.15
        c_p = px - 0.10
        base_bars.append(
            Candle(
                symbol="XAU/USD",
                interval="5m",
                open_time=cur_t + timedelta(minutes=5 * j),
                open=Decimal(f"{o_p:.3f}"),
                high=Decimal(f"{o_p + 0.20:.3f}"),
                low=Decimal(f"{c_p - 0.20:.3f}"),
                close=Decimal(f"{c_p:.3f}"),
                volume=Decimal("140.0"),
                source=CandleSource.REST,
            )
        )
    # Bar +20 (100 minutes after BOS): taps OB/FVG zone in Discount and closes bullishly
    tap_low = ob_zone_px - 0.10
    rej_open = ob_zone_px + 0.02
    rej_close = ob_zone_px + 0.45
    rej_high = rej_close + 0.10
    base_bars.append(
        Candle(
            symbol="XAU/USD",
            interval="5m",
            open_time=cur_t + timedelta(minutes=5 * 20),
            open=Decimal(f"{rej_open:.3f}"),
            high=Decimal(f"{rej_high:.3f}"),
            low=Decimal(f"{tap_low:.3f}"),
            close=Decimal(f"{rej_close:.3f}"),
            volume=Decimal("310.0"),
            source=CandleSource.REST,
        )
    )

    params = SmcProGoldParams(
        swing_len=3,
        min_conf=64,
        min_grade="B",
        avoid_premium_retest=True,
        retest_window_bars=48,
        history_bars=1440,
        use_walls=False,
    )
    snap = evaluate_smc_pro_snapshot(base_bars, params, ts=base_bars[-1].close_time)
    assert snap is not None
    assert snap.in_discount is True
    assert snap.long_conf >= 64
    assert snap.grade in {"B", "A", "A+"}
    assert snap.long_triggered is True, snap.block_reasons

    # Sustained bearish selloff (-$85/oz across 120 5m bars) must stay strictly flat
    selloff_bars: list[Candle] = []
    s_start = datetime(2026, 12, 29, 6, 0, tzinfo=UTC)
    for k in range(120):
        px = 3624.0 - k * 0.72
        selloff_bars.append(
            Candle(
                symbol="XAU/USD",
                interval="5m",
                open_time=s_start + timedelta(minutes=5 * k),
                open=Decimal(f"{px + 0.35:.3f}"),
                high=Decimal(f"{px + 0.55:.3f}"),
                low=Decimal(f"{px - 0.55:.3f}"),
                close=Decimal(f"{px - 0.35:.3f}"),
                volume=Decimal("220.0"),
                source=CandleSource.REST,
            )
        )
    bear_snap = evaluate_smc_pro_snapshot(selloff_bars, params, ts=selloff_bars[-1].close_time)
    assert bear_snap is not None
    assert bear_snap.htf_is_bull is False
    assert bear_snap.long_triggered is False
    assert "mtf_not_bullish" in bear_snap.block_reasons
