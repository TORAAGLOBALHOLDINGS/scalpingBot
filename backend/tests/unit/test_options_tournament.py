"""Unit tests for the Multi-Strategy Walk-Forward Tournament & Fee-Aware Optimizer (§5 & §9)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from scalper.options.backtest.engine import BacktestConfigSpec, HistoricalOptionQuotePoint
from scalper.options.backtest.tournament import (
    compute_summary_fee_drag_pct,
    run_walk_forward_tournament,
    split_walk_forward_bars_and_quotes,
)
from scalper.options.domain.enums import OptionRight, OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar

NY = ZoneInfo("America/New_York")


def _build_trending_session(
    count: int = 84,
) -> tuple[list[UnderlyingBar], list[HistoricalOptionQuotePoint]]:
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars: list[UnderlyingBar] = []
    quotes: list[HistoricalOptionQuotePoint] = []
    exp = date(2026, 12, 31)

    for i in range(count):
        ts = start + timedelta(minutes=5 * i)
        # Controlled intraday uptrend with periodic 2-bar pullbacks so all strategies can fire
        pullback = Decimal("-0.07") if (i % 9 in {5, 6}) else Decimal("0.00")
        px = Decimal("11.00") + Decimal(i) * Decimal("0.022") + pullback
        is_bull = pullback == Decimal("0.00")
        o_px = px - Decimal("0.04") if is_bull else px + Decimal("0.03")
        c_px = px + Decimal("0.02") if is_bull else px - Decimal("0.02")
        h_px = max(o_px, c_px) + Decimal("0.05")
        l_px = min(o_px, c_px) - Decimal("0.05")
        vol = Decimal("260000") if (i % 9 in {0, 7, 8}) else Decimal("120000")
        bars.append(
            UnderlyingBar(
                symbol="F",
                ts=ts,
                open=o_px,
                high=h_px,
                low=l_px,
                close=c_px,
                volume=vol,
            )
        )

        call_bid = max(
            Decimal("0.05"), Decimal("0.09") + (c_px - Decimal("11.00")) * Decimal("0.18")
        )
        put_bid = max(
            Decimal("0.03"), Decimal("0.32") - (c_px - Decimal("11.00")) * Decimal("0.10")
        )
        quotes.append(
            HistoricalOptionQuotePoint(
                ts=ts,
                occ_symbol="F     261231C00011000",
                underlying_symbol="F",
                expiration_date=exp,
                right=OptionRight.CALL,
                strike=Decimal("11"),
                bid=call_bid.quantize(Decimal("0.01")),
                ask=(call_bid + Decimal("0.01")).quantize(Decimal("0.01")),
            )
        )
        quotes.append(
            HistoricalOptionQuotePoint(
                ts=ts,
                occ_symbol="F     261231P00011000",
                underlying_symbol="F",
                expiration_date=exp,
                right=OptionRight.PUT,
                strike=Decimal("11"),
                bid=put_bid.quantize(Decimal("0.01")),
                ask=(put_bid + Decimal("0.01")).quantize(Decimal("0.01")),
            )
        )
    return bars, quotes


def test_split_walk_forward_enforces_embargo_and_warmup_boundary() -> None:
    bars, quotes = _build_trending_session(80)
    split = split_walk_forward_bars_and_quotes(
        {"F": bars},
        {"F": quotes},
        train_ratio=0.70,
        purge_bars=3,
    )
    assert split.train_bar_count == 56
    assert split.purge_bars == 3
    assert split.oos_bar_count == 21
    assert split.train_end_ts is not None and split.oos_start_ts is not None
    # Embargo gap of 3 x 5m bars -> oos_start_ts is strictly 20 minutes after train_end_ts
    assert split.oos_start_ts - split.train_end_ts == timedelta(minutes=20)

    # Verify OOS evaluation start index points strictly >= oos_start_ts (zero train leakage)
    oos_slice = split.oos_bars_with_warmup["F"]
    eval_start = split.oos_start_eval_index["F"]
    assert oos_slice[eval_start].ts >= split.oos_start_ts
    assert all(b.ts <= split.train_end_ts for b in split.train_bars["F"])


def test_tournament_qualified_vs_approximation_and_fee_drag_sensitivity() -> None:
    bars, quotes = _build_trending_session(76)
    low_fee_spec = BacktestConfigSpec(
        strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
        min_dte=10,
        max_dte=30,
        starting_capital=Decimal("200"),
        max_premium_per_trade=Decimal("60"),
        commission_open=Decimal("0.65"),
        commission_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.12"),
        slippage_bps=Decimal("15"),
    )
    qual_tour = run_walk_forward_tournament(
        {"F": bars},
        historical_quotes_by_symbol={"F": quotes},
        base_spec=low_fee_spec,
        train_ratio=0.65,
        purge_bars=2,
    )
    assert qual_tour.is_approximation is False
    assert qual_tour.data_quality == "qualified_historical_chains"
    assert qual_tour.candidates_evaluated == 16
    assert [e.rank for e in qual_tour.entries] == list(range(1, 17))
    assert any(e.oos_trades > 0 for e in qual_tour.entries)

    # Every OOS trade entry timestamp must be strictly after train_end_ts (anti-lookahead / purge)
    assert qual_tour.train_end_ts is not None
    for entry in qual_tour.entries:
        for tr in entry.oos_summary.trades_ledger:
            assert datetime.fromisoformat(tr["entry_ts"]) > qual_tour.train_end_ts

    # Higher commission schedule increases fee drag and reduces top candidate's OOS net PnL / score
    high_fee_spec = BacktestConfigSpec(
        strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
        min_dte=10,
        max_dte=30,
        starting_capital=Decimal("200"),
        max_premium_per_trade=Decimal("60"),
        commission_open=Decimal("3.50"),
        commission_close=Decimal("3.50"),
        fees_per_contract=Decimal("0.50"),
        slippage_bps=Decimal("15"),
    )
    high_fee_tour = run_walk_forward_tournament(
        {"F": bars},
        historical_quotes_by_symbol={"F": quotes},
        base_spec=high_fee_spec,
        train_ratio=0.65,
        purge_bars=2,
    )
    active_low = next(e for e in qual_tour.entries if e.oos_trades > 0)
    matching_high = next(
        e for e in high_fee_tour.entries if e.variant_label == active_low.variant_label
    )
    assert matching_high.oos_total_fees > active_low.oos_total_fees
    assert matching_high.oos_net_pnl < active_low.oos_net_pnl
    assert compute_summary_fee_drag_pct(matching_high.oos_summary) is not None

    # Running WITHOUT historical option chain quotes MUST be flagged as synthetic approximation!
    approx_tour = run_walk_forward_tournament(
        {"F": bars},
        historical_quotes_by_symbol=None,
        base_spec=low_fee_spec,
        train_ratio=0.65,
        purge_bars=2,
    )
    assert approx_tour.is_approximation is True
    assert approx_tour.data_quality == "approximation_synthetic"
    assert "APPROXIMATION" in approx_tour.data_quality_notice
