"""Unit & simulation tests for historical backtesting: determinism, anti-leakage,
next-bar execution, intrabar SL/TP priority, gap slippage, and net-after-cost accounting."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from scalper.backtest.engine import BacktestConfig, run_backtest
from scalper.domain.enums import ExitReason
from scalper.marketdata.models import Candle, CandleSource

D = Decimal
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def make_bar(
    minute: int,
    o: str,
    h: str,
    lo: str,
    c: str,
    vol: str = "10",
) -> Candle:
    return Candle(
        symbol="BTC/USD",
        interval="1m",
        open_time=T0 + timedelta(minutes=minute),
        open=D(o),
        high=D(h),
        low=D(lo),
        close=D(c),
        volume=D(vol),
        quote_volume=D(c) * D(vol),
        trade_count=50,
        taker_buy_volume=D(vol) / D(2),
        source=CandleSource.REST,
    )


def synthetic_trend_series(n: int = 120) -> list[Candle]:
    """Warm-up gentle drift followed by an actionable breakout and subsequent swings."""
    bars: list[Candle] = []
    px = D("50000")
    for i in range(n):
        if i < 65:
            # Gentle oscillation with slight upward drift (~0.08% ATR regime)
            step = D("12") if i % 2 == 0 else D("-8")
            vol = "10"
        elif i < 75:
            # Strong breakout with volume surge to trigger ema_scalper entry
            step = D("35")
            vol = "28"
        elif i < 90:
            # Pullback to trigger stop-loss or exit
            step = D("-45")
            vol = "18"
        else:
            step = D("25")
            vol = "22"
        o = px
        c = px + step
        h = max(o, c) + D("25")
        lo = min(o, c) - D("25")
        bars.append(make_bar(i, str(o), str(h), str(lo), str(c), vol))
        px = c
    return bars


def low_fee_cfg(**kw: object) -> BacktestConfig:
    base = BacktestConfig(
        initial_equity=D("10000"),
        maker_fee_rate=D("0.0000"),
        taker_fee_rate=D("0.0004"),
        assumed_spread_bps=D("1"),
        slippage_bps=D("1"),
        take_profit_pct=D("0.30"),
        stop_loss_pct=D("0.20"),
        capital_per_trade_pct=D("10"),
        max_position_quote=D("1500"),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def test_unsorted_or_duplicate_candles_rejected() -> None:
    b0 = make_bar(0, "50000", "50010", "49990", "50000")
    b1 = make_bar(1, "50000", "50010", "49990", "50005")
    with pytest.raises(ValueError, match="chronological"):
        run_backtest([b1, b0], low_fee_cfg())
    with pytest.raises(ValueError, match="chronological"):
        run_backtest([b0, b0], low_fee_cfg())


def test_determinism_hypothetical_labeling_and_exact_accounting_identity() -> None:
    bars = synthetic_trend_series(120)
    cfg = low_fee_cfg()
    r1 = run_backtest(bars, cfg)
    r2 = run_backtest(bars, cfg)

    assert r1.metrics == r2.metrics
    assert r1.trades == r2.trades
    assert r1.metrics.hypothetical is True
    assert "HYPOTHETICAL" in r1.metrics.disclaimer
    assert r1.metrics.trade_count >= 1

    # Accounting identity: starting_equity + sum(net_pnl) == ending_equity
    sum_net = sum((t.net_pnl for t in r1.trades), D(0))
    assert cfg.initial_equity + sum_net == r1.metrics.ending_equity
    for t in r1.trades:
        assert t.net_pnl == t.gross_pnl - t.fees_quote
        assert t.fees_quote > 0
        assert t.slippage_quote > 0


def test_no_lookahead_future_bars_cannot_change_past_entries() -> None:
    """Mutating wildly divergent future bars after bar K must not alter any entry at or before K."""
    bars = synthetic_trend_series(110)
    full = run_backtest(bars, low_fee_cfg())
    assert full.trades, "expected at least one trade in synthetic series"

    first_entry_time = full.trades[0].entry_time
    cutoff_idx = next(i for i, b in enumerate(bars) if b.open_time > first_entry_time) + 2

    # Replace everything after cutoff_idx with a catastrophic crash
    altered = list(bars[:cutoff_idx])
    px = altered[-1].close
    for i in range(cutoff_idx, len(bars)):
        nxt = px - D("500")
        altered.append(make_bar(i, str(px), str(px + D("5")), str(nxt), str(nxt), "50"))
        px = nxt

    alt_res = run_backtest(altered, low_fee_cfg())
    assert alt_res.trades
    assert alt_res.trades[0].entry_time == full.trades[0].entry_time
    assert alt_res.trades[0].entry_price == full.trades[0].entry_price
    assert alt_res.trades[0].quantity == full.trades[0].quantity


def test_next_bar_open_execution_and_intrabar_sl_wins_tie_over_tp() -> None:
    """When a signal fires on bar t close, it fills at bar t+1 open; if bar t+1 touches
    BOTH stop-loss and take-profit intrabar, STOP_LOSS must execute first."""
    bars = synthetic_trend_series(75)
    probe = run_backtest(bars, low_fee_cfg())
    assert probe.trades
    entry_ts = probe.trades[0].entry_time
    entry_idx = next(i for i, b in enumerate(bars) if b.open_time == entry_ts)

    # Signal was generated at bar (entry_idx - 1) close and executed at bar entry_idx open!
    assert entry_idx >= 60
    entry_bar = bars[entry_idx]

    # Force bar entry_idx to have a huge intrabar range touching BOTH -1% and +1%
    wide_bar = make_bar(
        entry_idx,
        str(entry_bar.open),
        str(entry_bar.open * D("1.02")),  # well above +0.30% TP
        str(entry_bar.open * D("0.98")),  # well below -0.20% SL
        str(entry_bar.open * D("1.01")),
        "30",
    )
    tie_series = [*bars[:entry_idx], wide_bar, *bars[entry_idx + 1 : entry_idx + 3]]
    tie_res = run_backtest(tie_series, low_fee_cfg())
    first_trade = tie_res.trades[0]
    assert first_trade.entry_time == entry_bar.open_time
    assert first_trade.exit_reason is ExitReason.STOP_LOSS
    assert first_trade.net_pnl < 0


def test_gap_down_below_stop_fills_at_worse_open_price() -> None:
    bars = synthetic_trend_series(75)
    probe = run_backtest(bars, low_fee_cfg())
    entry_ts = probe.trades[0].entry_time
    entry_idx = next(i for i, b in enumerate(bars) if b.open_time == entry_ts)

    # Keep entry bar narrow so position stays open, then gap down -2% on the next bar's open
    calm_entry = make_bar(
        entry_idx,
        str(bars[entry_idx].open),
        str(bars[entry_idx].open + D("10")),
        str(bars[entry_idx].open - D("10")),
        str(bars[entry_idx].open),
        "20",
    )
    gap_open = bars[entry_idx].open * D("0.97")  # -3% gap below -0.20% stop
    gap_bar = make_bar(
        entry_idx + 1,
        str(gap_open),
        str(gap_open + D("20")),
        str(gap_open - D("20")),
        str(gap_open),
        "40",
    )
    res = run_backtest([*bars[:entry_idx], calm_entry, gap_bar], low_fee_cfg())
    t = res.trades[0]
    assert t.exit_reason is ExitReason.STOP_LOSS
    # Exit price must reflect the gapped open (~97% of entry), not the -0.20% stop price
    assert t.exit_price <= gap_open


def test_high_entry_tier_fees_prevent_unprofitable_churn() -> None:
    bars = synthetic_trend_series(120)
    # Default Coinbase entry-tier fees (0.60% maker / 1.20% taker) vs 0.60% TP -> 0 trades
    res = run_backtest(bars, BacktestConfig())
    assert res.metrics.trade_count == 0
    assert res.metrics.ending_equity == res.metrics.starting_equity
