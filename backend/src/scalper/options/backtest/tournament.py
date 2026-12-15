"""Multi-Strategy Walk-Forward Tournament & Fee-Aware Parameter Optimizer (§5 & §9).

Evaluates curated parameter + exit-rule candidates across the 4 canonical Options Day-Trading
Strategies (`vwap_breakout_retest`, `opening_range_breakout`, `momentum_pullback`,
`trend_continuation`) using a strict chronological Purged Walk-Forward split:

1. **Zero Look-Ahead & Embargo Purge**:
   - Global chronological timestamp split (`train_ratio`, default 70% Train / 30% Out-of-Sample)
     with `purge_bars` embargo between Train end and Out-of-Sample start.
   - Trailing causal warmup bars (`<= 24` bars prior to OOS start) are supplied strictly for
     EMA/ATR/VWAP warmup via `start_eval_index_by_symbol` so zero trades or P&L from Train/Embargo
     bars can enter the Out-of-Sample ledger.
2. **Fee-Drag Awareness (Small Cash Account Protection)**:
   - Scores candidates on Out-of-Sample net expectancy *after* commissions, clearing fees, and
     bid/ask spread + slippage, penalized by fee drag (`fees / gross_profit`) and drawdown, with
     in-sample consistency regularization so over-trading tight targets cannot win.
3. **Honest Data Qualification**:
   - Explicitly propagates `data_quality` and `is_approximation` (`qualified_historical_chains` vs
     `approximation_synthetic`) so synthetic Black-Scholes runs are never misrepresented as
     realistic options performance.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from scalper.options.backtest.engine import (
    APPROXIMATION_NOTICE,
    QUALIFIED_NOTICE,
    BacktestConfigSpec,
    BacktestExecutionSummary,
    HistoricalOptionQuotePoint,
    run_options_backtest,
)
from scalper.options.domain.enums import OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar

CENT = Decimal("0.01")
HUNDRED = Decimal(100)
ZERO = Decimal(0)
WARMUP_BARS = 24


@dataclass(frozen=True, slots=True)
class TournamentCandidateVariant:
    strategy_kind: OptionsStrategyKind
    variant_label: str
    parameters: dict[str, Any]
    exit_rules: dict[str, Any]


STRATEGY_TOURNAMENT_GRIDS: dict[OptionsStrategyKind, tuple[TournamentCandidateVariant, ...]] = {
    OptionsStrategyKind.VWAP_BREAKOUT_RETEST: (
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
            variant_label="vwap_baseline_v1",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "level_lookback_bars": 12,
                "min_rvol": "1.15",
                "retest_tolerance_atr": "0.45",
            },
            exit_rules={
                "profit_target_pct": "25",
                "stop_threshold_pct": "30",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
            variant_label="vwap_fee_aware_asymmetric",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "level_lookback_bars": 10,
                "min_rvol": "1.25",
                "retest_tolerance_atr": "0.40",
            },
            exit_rules={
                "profit_target_pct": "35",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
            variant_label="vwap_high_conviction_runner",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "level_lookback_bars": 14,
                "min_rvol": "1.35",
                "retest_tolerance_atr": "0.35",
            },
            exit_rules={
                "profit_target_pct": "45",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 150,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
            variant_label="vwap_fast_structure_retest",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "level_lookback_bars": 8,
                "min_rvol": "1.05",
                "retest_tolerance_atr": "0.50",
            },
            exit_rules={
                "profit_target_pct": "30",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 90,
            },
        ),
    ),
    OptionsStrategyKind.OPENING_RANGE_BREAKOUT: (
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
            variant_label="orb_15m_retest_baseline",
            parameters={
                "opening_range_minutes": 15,
                "min_rvol": "1.15",
                "require_retest": True,
                "retest_tolerance_atr": "0.40",
            },
            exit_rules={
                "profit_target_pct": "30",
                "stop_threshold_pct": "30",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 90,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
            variant_label="orb_15m_fee_aware_runner",
            parameters={
                "opening_range_minutes": 15,
                "min_rvol": "1.25",
                "require_retest": True,
                "retest_tolerance_atr": "0.45",
            },
            exit_rules={
                "profit_target_pct": "40",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
            variant_label="orb_30m_institutional",
            parameters={
                "opening_range_minutes": 30,
                "min_rvol": "1.20",
                "require_retest": True,
                "retest_tolerance_atr": "0.40",
            },
            exit_rules={
                "profit_target_pct": "35",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
            variant_label="orb_10m_momentum_break",
            parameters={
                "opening_range_minutes": 10,
                "min_rvol": "1.05",
                "require_retest": False,
                "retest_tolerance_atr": "0.45",
            },
            exit_rules={
                "profit_target_pct": "35",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 75,
            },
        ),
    ),
    OptionsStrategyKind.MOMENTUM_PULLBACK: (
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.MOMENTUM_PULLBACK,
            variant_label="pullback_baseline_v1",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "impulse_bars": 5,
                "min_impulse_atr": "1.40",
                "min_retracement_pct": "0.25",
                "max_retracement_pct": "0.65",
            },
            exit_rules={
                "profit_target_pct": "25",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 90,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.MOMENTUM_PULLBACK,
            variant_label="pullback_shallow_flag_runner",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "impulse_bars": 5,
                "min_impulse_atr": "1.50",
                "min_retracement_pct": "0.20",
                "max_retracement_pct": "0.50",
            },
            exit_rules={
                "profit_target_pct": "40",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.MOMENTUM_PULLBACK,
            variant_label="pullback_fast_4bar_impulse",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "impulse_bars": 4,
                "min_impulse_atr": "1.10",
                "min_retracement_pct": "0.20",
                "max_retracement_pct": "0.70",
            },
            exit_rules={
                "profit_target_pct": "35",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 90,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.MOMENTUM_PULLBACK,
            variant_label="pullback_deep_value",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "impulse_bars": 6,
                "min_impulse_atr": "1.30",
                "min_retracement_pct": "0.35",
                "max_retracement_pct": "0.65",
            },
            exit_rules={
                "profit_target_pct": "35",
                "stop_threshold_pct": "20",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 105,
            },
        ),
    ),
    OptionsStrategyKind.TREND_CONTINUATION: (
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.TREND_CONTINUATION,
            variant_label="trend_baseline_v1",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "momentum_lookback": 4,
                "min_rvol": "1.10",
                "min_roc_pct": "0.25",
            },
            exit_rules={
                "profit_target_pct": "25",
                "stop_threshold_pct": "30",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.TREND_CONTINUATION,
            variant_label="trend_fee_aware_runner",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "momentum_lookback": 4,
                "min_rvol": "1.20",
                "min_roc_pct": "0.30",
            },
            exit_rules={
                "profit_target_pct": "40",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 150,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.TREND_CONTINUATION,
            variant_label="trend_early_continuation",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "momentum_lookback": 3,
                "min_rvol": "1.00",
                "min_roc_pct": "0.15",
            },
            exit_rules={
                "profit_target_pct": "35",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 120,
            },
        ),
        TournamentCandidateVariant(
            strategy_kind=OptionsStrategyKind.TREND_CONTINUATION,
            variant_label="trend_strong_rvol",
            parameters={
                "ema_fast": 9,
                "ema_slow": 20,
                "momentum_lookback": 5,
                "min_rvol": "1.30",
                "min_roc_pct": "0.35",
            },
            exit_rules={
                "profit_target_pct": "45",
                "stop_threshold_pct": "25",
                "use_underlying_invalidation": True,
                "max_hold_minutes": 150,
            },
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class WalkForwardSplitWindow:
    train_bars: dict[str, Sequence[UnderlyingBar]]
    oos_bars_with_warmup: dict[str, Sequence[UnderlyingBar]]
    oos_start_eval_index: dict[str, int]
    train_quotes: dict[str, Sequence[HistoricalOptionQuotePoint]]
    oos_quotes: dict[str, Sequence[HistoricalOptionQuotePoint]]
    train_start_ts: datetime | None
    train_end_ts: datetime | None
    oos_start_ts: datetime | None
    oos_end_ts: datetime | None
    train_bar_count: int
    oos_bar_count: int
    purge_bars: int


@dataclass(frozen=True, slots=True)
class TournamentEntryResult:
    rank: int
    strategy_kind: OptionsStrategyKind
    variant_label: str
    parameters: dict[str, Any]
    exit_rules: dict[str, Any]
    tournament_score: Decimal
    data_quality: str
    is_approximation: bool
    train_trades: int
    train_net_pnl: Decimal
    train_expectancy: Decimal | None
    train_win_rate: Decimal | None
    oos_trades: int
    oos_net_pnl: Decimal
    oos_expectancy: Decimal | None
    oos_win_rate: Decimal | None
    oos_profit_factor: Decimal | None
    oos_max_drawdown_pct: Decimal
    oos_total_fees: Decimal
    oos_fee_drag_pct: Decimal | None
    oos_summary: BacktestExecutionSummary


@dataclass(frozen=True, slots=True)
class WalkForwardTournamentSummary:
    data_quality: str
    is_approximation: bool
    data_quality_notice: str
    underlyings: list[str]
    train_bar_count: int
    oos_bar_count: int
    purge_bars: int
    train_start_ts: datetime | None
    train_end_ts: datetime | None
    oos_start_ts: datetime | None
    oos_end_ts: datetime | None
    candidates_evaluated: int
    entries: list[TournamentEntryResult]


def compute_summary_fee_drag_pct(summary: BacktestExecutionSummary) -> Decimal | None:
    """Compute commission + clearing fee drag as % of gross positive PnL before fees."""
    if summary.trades_count == 0 or summary.total_fees <= ZERO:
        return None
    gross_wins_before_fees = ZERO
    for tr in summary.trades_ledger:
        net = Decimal(str(tr.get("net_pnl") or "0"))
        fees = Decimal(str(tr.get("fees") or "0"))
        gross = net + fees
        if gross > ZERO:
            gross_wins_before_fees += gross
    if gross_wins_before_fees <= ZERO:
        return HUNDRED
    pct = (summary.total_fees / gross_wins_before_fees) * HUNDRED
    return min(Decimal("999.99"), pct.quantize(CENT, rounding=ROUND_HALF_UP))


def split_walk_forward_bars_and_quotes(
    bars_by_symbol: dict[str, Sequence[UnderlyingBar]],
    quotes_by_symbol: dict[str, Sequence[HistoricalOptionQuotePoint]] | None = None,
    *,
    train_ratio: float = 0.70,
    purge_bars: int = 2,
) -> WalkForwardSplitWindow:
    """Split multi-underlying bars and option quotes chronologically with an embargo purge."""
    clamped_ratio = max(0.50, min(0.85, train_ratio))
    eff_purge = max(1, min(20, purge_bars))
    q_map = quotes_by_symbol or {}

    all_ts = sorted({b.ts for seq in bars_by_symbol.values() for b in seq})
    if len(all_ts) < 16:
        return WalkForwardSplitWindow(
            train_bars={},
            oos_bars_with_warmup={},
            oos_start_eval_index={},
            train_quotes={},
            oos_quotes={},
            train_start_ts=all_ts[0] if all_ts else None,
            train_end_ts=all_ts[-1] if all_ts else None,
            oos_start_ts=None,
            oos_end_ts=None,
            train_bar_count=len(all_ts),
            oos_bar_count=0,
            purge_bars=eff_purge,
        )

    split_idx = max(8, min(len(all_ts) - eff_purge - 5, int(len(all_ts) * clamped_ratio)))
    train_end_ts = all_ts[split_idx - 1]
    oos_first_idx = min(len(all_ts) - 4, split_idx + eff_purge)
    oos_start_ts = all_ts[oos_first_idx]

    train_bars: dict[str, Sequence[UnderlyingBar]] = {}
    oos_bars: dict[str, Sequence[UnderlyingBar]] = {}
    oos_eval_idx: dict[str, int] = {}

    for sym, seq in bars_by_symbol.items():
        ordered = sorted(seq, key=lambda b: b.ts)
        tr_list = [b for b in ordered if b.ts <= train_end_ts]
        train_bars[sym.upper()] = tr_list

        # Locate first bar >= oos_start_ts, prepend up to WARMUP_BARS strictly for indicator warmup
        first_oos_pos = next((i for i, b in enumerate(ordered) if b.ts >= oos_start_ts), None)
        if first_oos_pos is not None and (len(ordered) - first_oos_pos) >= 3:
            warm_start = max(0, first_oos_pos - WARMUP_BARS)
            oos_slice = ordered[warm_start:]
            oos_bars[sym.upper()] = oos_slice
            oos_eval_idx[sym.upper()] = max(5, first_oos_pos - warm_start)

    train_quotes: dict[str, Sequence[HistoricalOptionQuotePoint]] = {}
    oos_quotes: dict[str, Sequence[HistoricalOptionQuotePoint]] = {}
    for sym, q_seq in q_map.items():
        su = sym.upper()
        tr_q = [q for q in q_seq if q.ts <= train_end_ts]
        # Allow quote lookup starting at oos_start_ts - 10m so the very first OOS execution bar
        # can match its fresh historical chain quote without leaking any future prices
        oos_q = [q for q in q_seq if q.ts > train_end_ts]
        if tr_q:
            train_quotes[su] = tr_q
        if oos_q:
            oos_quotes[su] = oos_q

    return WalkForwardSplitWindow(
        train_bars=train_bars,
        oos_bars_with_warmup=oos_bars,
        oos_start_eval_index=oos_eval_idx,
        train_quotes=train_quotes,
        oos_quotes=oos_quotes,
        train_start_ts=all_ts[0],
        train_end_ts=train_end_ts,
        oos_start_ts=oos_start_ts,
        oos_end_ts=all_ts[-1],
        train_bar_count=split_idx,
        oos_bar_count=max(0, len(all_ts) - oos_first_idx),
        purge_bars=eff_purge,
    )


def score_tournament_candidate(
    train_summary: BacktestExecutionSummary,
    oos_summary: BacktestExecutionSummary,
    fee_drag_pct: Decimal | None,
) -> Decimal:
    """Compute fee-aware walk-forward score prioritizing OOS net expectancy after fees."""
    if oos_summary.trades_count == 0:
        # No OOS trades: rank slightly below active positive-expectancy strategies, above losers
        tr_exp = train_summary.expectancy or ZERO
        base = Decimal("-0.25") + (tr_exp * Decimal("0.05"))
        return base.quantize(CENT, rounding=ROUND_HALF_UP)

    oos_exp = oos_summary.expectancy or ZERO
    oos_pnl = oos_summary.net_pnl
    tr_exp = train_summary.expectancy or ZERO
    dd_penalty = oos_summary.max_drawdown_pct * Decimal("0.35")

    fee_penalty = ZERO
    if fee_drag_pct is not None and fee_drag_pct > Decimal("45"):
        fee_penalty = min(Decimal("15.00"), (fee_drag_pct - Decimal("45")) * Decimal("0.08"))

    consistency_bonus = (
        min(Decimal("5.00"), tr_exp * Decimal("0.30"))
        if tr_exp >= ZERO
        else max(Decimal("-8.00"), tr_exp * Decimal("0.50"))
    )
    raw_score = (
        (oos_exp * Decimal("2.50"))
        + (oos_pnl * Decimal("0.35"))
        + consistency_bonus
        - dd_penalty
        - fee_penalty
    )
    return raw_score.quantize(CENT, rounding=ROUND_HALF_UP)


def run_walk_forward_tournament(
    bars_by_symbol: dict[str, Sequence[UnderlyingBar]],
    *,
    historical_quotes_by_symbol: dict[str, Sequence[HistoricalOptionQuotePoint]] | None = None,
    strategy_kinds: Sequence[OptionsStrategyKind] | None = None,
    base_spec: BacktestConfigSpec,
    train_ratio: float = 0.70,
    purge_bars: int = 2,
) -> WalkForwardTournamentSummary:
    """Evaluate parameter grids across strategies on a chronological Purged Walk-Forward split."""
    kinds = list(
        strategy_kinds
        if strategy_kinds
        else (
            OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
            OptionsStrategyKind.OPENING_RANGE_BREAKOUT,
            OptionsStrategyKind.MOMENTUM_PULLBACK,
            OptionsStrategyKind.TREND_CONTINUATION,
        )
    )
    split = split_walk_forward_bars_and_quotes(
        bars_by_symbol,
        historical_quotes_by_symbol,
        train_ratio=train_ratio,
        purge_bars=purge_bars,
    )

    unranked: list[TournamentEntryResult] = []
    any_approx = False
    any_qualified = False

    for kind in kinds:
        variants = STRATEGY_TOURNAMENT_GRIDS.get(kind, ())
        for var in variants:
            cand_spec = BacktestConfigSpec(
                strategy_kind=var.strategy_kind,
                parameters=dict(var.parameters),
                exit_rules=dict(var.exit_rules),
                min_dte=base_spec.min_dte,
                max_dte=base_spec.max_dte,
                starting_capital=base_spec.starting_capital,
                max_premium_per_trade=base_spec.max_premium_per_trade,
                commission_open=base_spec.commission_open,
                commission_close=base_spec.commission_close,
                fees_per_contract=base_spec.fees_per_contract,
                slippage_bps=base_spec.slippage_bps,
                allow_overnight=base_spec.allow_overnight,
                force_exit_time=base_spec.force_exit_time,
                timezone=base_spec.timezone,
                bar_minutes=base_spec.bar_minutes,
            )
            tr_sum = run_options_backtest(
                split.train_bars,
                cand_spec,
                historical_quotes_by_symbol=split.train_quotes or None,
            )
            oos_sum = run_options_backtest(
                split.oos_bars_with_warmup,
                cand_spec,
                historical_quotes_by_symbol=split.oos_quotes or None,
                start_eval_index_by_symbol=split.oos_start_eval_index,
            )

            entry_approx = tr_sum.is_approximation or oos_sum.is_approximation
            if entry_approx:
                any_approx = True
            else:
                any_qualified = True

            fee_drag = compute_summary_fee_drag_pct(oos_sum)
            score = score_tournament_candidate(tr_sum, oos_sum, fee_drag)
            unranked.append(
                TournamentEntryResult(
                    rank=0,
                    strategy_kind=var.strategy_kind,
                    variant_label=var.variant_label,
                    parameters=dict(var.parameters),
                    exit_rules=dict(var.exit_rules),
                    tournament_score=score,
                    data_quality=oos_sum.data_quality,
                    is_approximation=entry_approx,
                    train_trades=tr_sum.trades_count,
                    train_net_pnl=tr_sum.net_pnl,
                    train_expectancy=tr_sum.expectancy,
                    train_win_rate=tr_sum.win_rate,
                    oos_trades=oos_sum.trades_count,
                    oos_net_pnl=oos_sum.net_pnl,
                    oos_expectancy=oos_sum.expectancy,
                    oos_win_rate=oos_sum.win_rate,
                    oos_profit_factor=oos_sum.profit_factor,
                    oos_max_drawdown_pct=oos_sum.max_drawdown_pct,
                    oos_total_fees=oos_sum.total_fees,
                    oos_fee_drag_pct=fee_drag,
                    oos_summary=oos_sum,
                )
            )

    # Sort descending by tournament_score, then oos_net_pnl, then train_net_pnl
    unranked.sort(
        key=lambda e: (
            e.tournament_score,
            e.oos_net_pnl,
            e.train_net_pnl,
            -int(e.oos_total_fees * HUNDRED),
        ),
        reverse=True,
    )
    ranked = [
        TournamentEntryResult(
            rank=idx + 1,
            strategy_kind=e.strategy_kind,
            variant_label=e.variant_label,
            parameters=e.parameters,
            exit_rules=e.exit_rules,
            tournament_score=e.tournament_score,
            data_quality=e.data_quality,
            is_approximation=e.is_approximation,
            train_trades=e.train_trades,
            train_net_pnl=e.train_net_pnl,
            train_expectancy=e.train_expectancy,
            train_win_rate=e.train_win_rate,
            oos_trades=e.oos_trades,
            oos_net_pnl=e.oos_net_pnl,
            oos_expectancy=e.oos_expectancy,
            oos_win_rate=e.oos_win_rate,
            oos_profit_factor=e.oos_profit_factor,
            oos_max_drawdown_pct=e.oos_max_drawdown_pct,
            oos_total_fees=e.oos_total_fees,
            oos_fee_drag_pct=e.oos_fee_drag_pct,
            oos_summary=e.oos_summary,
        )
        for idx, e in enumerate(unranked)
    ]

    if not ranked or any_approx or not any_qualified:
        overall_approx = True
        overall_dq = (
            "mixed_partial_chains" if (any_approx and any_qualified) else "approximation_synthetic"
        )
        overall_notice = APPROXIMATION_NOTICE
    else:
        overall_approx = False
        overall_dq = "qualified_historical_chains"
        overall_notice = QUALIFIED_NOTICE

    return WalkForwardTournamentSummary(
        data_quality=overall_dq,
        is_approximation=overall_approx,
        data_quality_notice=overall_notice,
        underlyings=sorted({s.upper() for s in bars_by_symbol}),
        train_bar_count=split.train_bar_count,
        oos_bar_count=split.oos_bar_count,
        purge_bars=split.purge_bars,
        train_start_ts=split.train_start_ts,
        train_end_ts=split.train_end_ts,
        oos_start_ts=split.oos_start_ts,
        oos_end_ts=split.oos_end_ts,
        candidates_evaluated=len(ranked),
        entries=ranked,
    )
