"""Backtest result records and net-after-cost performance metrics (HYPOTHETICAL)."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from scalper.core.money import plain, quantize_db
from scalper.domain.enums import ExitReason, TradeOutcome

HYPOTHETICAL_DISCLAIMER = (
    "HYPOTHETICAL BACKTEST RESULTS: Simulated on historical OHLCV data with assumed spread, "
    "slippage, and fees. Hypothetical results have inherent limitations, do not reflect actual "
    "trading execution, and do not guarantee or imply future profits."
)

SURVIVORSHIP_NOTE = (
    "Single fixed spot pair (BTC/USD) evaluated continuously over the requested historical window; "
    "delisted-asset survivorship bias does not apply to a single-pair BTC spot universe."
)

BARS_PER_YEAR: dict[str, int] = {
    "1m": 365 * 24 * 60,
    "5m": 365 * 24 * 12,
    "15m": 365 * 24 * 4,
    "1h": 365 * 24,
}


@dataclass(frozen=True, slots=True)
class BacktestTradeRecord:
    entry_price: Decimal
    exit_price: Decimal
    quantity: Decimal
    entry_time: datetime
    exit_time: datetime
    fees_quote: Decimal
    slippage_quote: Decimal
    gross_pnl: Decimal
    net_pnl: Decimal
    return_pct: Decimal
    outcome: TradeOutcome
    exit_reason: ExitReason
    ai_probability: Decimal | None = None


@dataclass(frozen=True, slots=True)
class EquityPoint:
    ts: datetime
    equity: Decimal
    drawdown_pct: Decimal

    def to_json(self) -> dict[str, str]:
        return {
            "ts": self.ts.isoformat(),
            "equity": plain(self.equity),
            "drawdown_pct": plain(self.drawdown_pct),
        }


@dataclass(frozen=True, slots=True)
class BacktestMetrics:
    hypothetical: bool
    disclaimer: str
    survivorship_note: str
    starting_equity: Decimal
    ending_equity: Decimal
    gross_pnl: Decimal
    total_fees: Decimal
    total_slippage_quote: Decimal
    net_pnl: Decimal
    net_return_pct: Decimal
    trade_count: int
    wins: int
    losses: int
    breakevens: int
    win_rate: Decimal
    profit_factor: Decimal | None
    expectancy_quote: Decimal
    avg_win_quote: Decimal
    avg_loss_quote: Decimal
    avg_hold_seconds: float
    max_drawdown_quote: Decimal
    max_drawdown_pct: Decimal
    sharpe_ratio: float | None
    sortino_ratio: float | None
    exposure_pct: Decimal
    total_bars: int
    evaluated_bars: int
    halted_by_risk: bool
    halt_reason: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "hypothetical": True,
            "disclaimer": self.disclaimer,
            "survivorship_note": self.survivorship_note,
            "starting_equity": plain(self.starting_equity),
            "ending_equity": plain(self.ending_equity),
            "gross_pnl": plain(self.gross_pnl),
            "total_fees": plain(self.total_fees),
            "total_slippage_quote": plain(self.total_slippage_quote),
            "net_pnl": plain(self.net_pnl),
            "net_return_pct": plain(self.net_return_pct),
            "trade_count": self.trade_count,
            "wins": self.wins,
            "losses": self.losses,
            "breakevens": self.breakevens,
            "win_rate": plain(self.win_rate),
            "profit_factor": plain(self.profit_factor) if self.profit_factor is not None else None,
            "expectancy_quote": plain(self.expectancy_quote),
            "avg_win_quote": plain(self.avg_win_quote),
            "avg_loss_quote": plain(self.avg_loss_quote),
            "avg_hold_seconds": round(self.avg_hold_seconds, 2),
            "max_drawdown_quote": plain(self.max_drawdown_quote),
            "max_drawdown_pct": plain(self.max_drawdown_pct),
            "sharpe_ratio": round(self.sharpe_ratio, 4) if self.sharpe_ratio is not None else None,
            "sortino_ratio": (
                round(self.sortino_ratio, 4) if self.sortino_ratio is not None else None
            ),
            "exposure_pct": plain(self.exposure_pct),
            "total_bars": self.total_bars,
            "evaluated_bars": self.evaluated_bars,
            "halted_by_risk": self.halted_by_risk,
            "halt_reason": self.halt_reason,
        }


def compute_metrics(
    *,
    starting_equity: Decimal,
    ending_equity: Decimal,
    trades: list[BacktestTradeRecord],
    curve: list[EquityPoint],
    candle_interval: str,
    total_bars: int,
    evaluated_bars: int,
    bars_in_position: int,
    halted_by_risk: bool,
    halt_reason: str | None,
) -> BacktestMetrics:
    gross = quantize_db(sum((t.gross_pnl for t in trades), Decimal(0)))
    fees = quantize_db(sum((t.fees_quote for t in trades), Decimal(0)))
    slippage = quantize_db(sum((t.slippage_quote for t in trades), Decimal(0)))
    net = quantize_db(ending_equity - starting_equity)
    net_ret_pct = (
        quantize_db(net / starting_equity * Decimal(100)) if starting_equity > 0 else Decimal(0)
    )

    n = len(trades)
    win_trades = [t for t in trades if t.outcome is TradeOutcome.WIN]
    loss_trades = [t for t in trades if t.outcome is TradeOutcome.LOSS]
    be_trades = [t for t in trades if t.outcome is TradeOutcome.BREAKEVEN]

    win_rate = quantize_db(Decimal(len(win_trades)) / Decimal(n)) if n > 0 else Decimal(0)
    win_sum = sum((t.net_pnl for t in win_trades), Decimal(0))
    loss_sum = abs(sum((t.net_pnl for t in loss_trades), Decimal(0)))
    pf = quantize_db(win_sum / loss_sum) if loss_sum > 0 else None
    expectancy = quantize_db(net / Decimal(n)) if n > 0 else Decimal(0)
    avg_win = quantize_db(win_sum / Decimal(len(win_trades))) if win_trades else Decimal(0)
    avg_loss = quantize_db(-loss_sum / Decimal(len(loss_trades))) if loss_trades else Decimal(0)
    avg_hold = (
        sum((t.exit_time - t.entry_time).total_seconds() for t in trades) / n if n > 0 else 0.0
    )

    peak = starting_equity
    max_dd_quote = Decimal(0)
    max_dd_pct = Decimal(0)
    for pt in curve:
        if pt.equity > peak:
            peak = pt.equity
        dd_q = peak - pt.equity
        if dd_q > max_dd_quote:
            max_dd_quote = dd_q
        if pt.drawdown_pct > max_dd_pct:
            max_dd_pct = pt.drawdown_pct

    sharpe, sortino = _risk_adjusted_ratios(curve, starting_equity)
    exposure = (
        quantize_db(Decimal(bars_in_position) / Decimal(evaluated_bars) * Decimal(100))
        if evaluated_bars > 0
        else Decimal(0)
    )

    return BacktestMetrics(
        hypothetical=True,
        disclaimer=HYPOTHETICAL_DISCLAIMER,
        survivorship_note=SURVIVORSHIP_NOTE,
        starting_equity=quantize_db(starting_equity),
        ending_equity=quantize_db(ending_equity),
        gross_pnl=gross,
        total_fees=fees,
        total_slippage_quote=slippage,
        net_pnl=net,
        net_return_pct=net_ret_pct,
        trade_count=n,
        wins=len(win_trades),
        losses=len(loss_trades),
        breakevens=len(be_trades),
        win_rate=win_rate,
        profit_factor=pf,
        expectancy_quote=expectancy,
        avg_win_quote=avg_win,
        avg_loss_quote=avg_loss,
        avg_hold_seconds=avg_hold,
        max_drawdown_quote=quantize_db(max_dd_quote),
        max_drawdown_pct=quantize_db(max_dd_pct),
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        exposure_pct=exposure,
        total_bars=total_bars,
        evaluated_bars=evaluated_bars,
        halted_by_risk=halted_by_risk,
        halt_reason=halt_reason,
    )


def downsample_curve(curve: list[EquityPoint], max_points: int = 500) -> list[dict[str, str]]:
    if len(curve) <= max_points:
        return [p.to_json() for p in curve]
    step = max(1, (len(curve) - 1) // (max_points - 1))
    picked = [curve[i] for i in range(0, len(curve), step)]
    if picked[-1] is not curve[-1]:
        picked.append(curve[-1])
    return [p.to_json() for p in picked]


def _risk_adjusted_ratios(
    curve: list[EquityPoint], starting_equity: Decimal
) -> tuple[float | None, float | None]:
    """Annualized daily Sharpe & Sortino ratios (``sqrt(365)`` over UTC calendar days).

    Computing bar-to-bar ratios on 1m bars and multiplying by ``sqrt(525600)`` wildly distorts
    Sharpe when 95%+ of bars are flat. Instead, aggregate the equity curve to end-of-day UTC
    equity and require at least 3 daily return observations before reporting annualized ratios.
    """
    if len(curve) < 3 or starting_equity <= 0:
        return None, None

    eod_by_day: dict[date, float] = {}
    for pt in curve:
        eod_by_day[pt.ts.date()] = float(pt.equity)

    if len(eod_by_day) < 3:
        return None, None

    ordered_equities = [float(starting_equity), *(eod_by_day[d] for d in sorted(eod_by_day))]
    rets = [(b - a) / a for a, b in itertools.pairwise(ordered_equities) if a > 0]
    if len(rets) < 3:
        return None, None

    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    stdev = math.sqrt(var)
    ann = math.sqrt(365.0)
    sharpe = (mean / stdev * ann) if stdev > 1e-12 else None

    downside_sq = [min(0.0, r) ** 2 for r in rets]
    down_stdev = math.sqrt(sum(downside_sq) / len(rets))
    sortino = (mean / down_stdev * ann) if down_stdev > 1e-12 else None
    return sharpe, sortino
