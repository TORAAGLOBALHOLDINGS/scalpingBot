"""Anti-lookahead Options Strategy Backtesting Engine (§9).

Key invariants:
1. Zero look-ahead bias: at bar index ``i``, the strategy sees ONLY ``bars[: i + 1]`` and any
   resulting entry executes at bar ``i + 1`` (never at bar ``i``'s close).
2. Honest data qualification: if historical option chain quotes (``HistoricalOptionQuotePoint``)
   are missing for any entry or exit, ``is_approximation`` is forced ``True`` with
   ``data_quality = "approximation_synthetic"`` and an explicit warning banner so synthetic
   Black-Scholes estimates are NEVER presented as realistic options performance."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from scalper.options.domain.enums import OptionRight, OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.risk.exits import OpenOptionPositionView, evaluate_option_exit
from scalper.options.strategies.implementations import evaluate_strategy_bars

CENT = Decimal("0.01")
BPS = Decimal(10000)
HUNDRED = Decimal(100)

QUALIFIED_NOTICE = (
    "QUALIFIED HISTORICAL OPTIONS DATA: All option entries and exits used recorded historical "
    "two-sided bid/ask option chain quotes."
)
APPROXIMATION_NOTICE = (
    "APPROXIMATION — SYNTHETIC OPTIONS PRICING: Historical options chain quotes were unavailable "
    "for one or more intervals. Option bid/ask prices were approximated from trailing underlying "
    "volatility (Black-Scholes + spread/fee/slippage penalties) and MUST NOT be treated as "
    "realistic options performance."
)


def _q_cent(val: Decimal) -> Decimal:
    return max(CENT, val.quantize(CENT, rounding=ROUND_HALF_UP))


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _synthetic_bs_bid_ask(
    *,
    spot: Decimal,
    strike: Decimal,
    dte_days: float,
    sigma: float,
    right: OptionRight,
    half_spread_pct: float = 0.035,
) -> tuple[Decimal, Decimal]:
    """Conservative Black-Scholes theoretical mid + bid/ask spread (labeled synthetic)."""
    s = max(0.01, float(spot))
    k = max(0.01, float(strike))
    t = max(1.0 / 365.0, dte_days / 365.0)
    vol = max(0.15, min(1.80, sigma))
    r = 0.045
    sqrt_t = math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * vol * vol) * t) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    if right is OptionRight.CALL:
        theo = s * _norm_cdf(d1) - k * math.exp(-r * t) * _norm_cdf(d2)
    else:
        theo = k * math.exp(-r * t) * _norm_cdf(-d2) - s * _norm_cdf(-d1)
    mid = max(0.03, theo)
    bid = _q_cent(Decimal(str(mid * (1.0 - half_spread_pct))))
    ask = _q_cent(Decimal(str(max(float(bid) + 0.01, mid * (1.0 + half_spread_pct)))))
    return bid, ask


def _trailing_annualized_vol(bars: Sequence[UnderlyingBar], bar_minutes: int = 5) -> float:
    """Estimate annualized realized volatility strictly from trailing bars (zero future leakage)."""
    if len(bars) < 6:
        return 0.28
    window = bars[-30:]
    rets: list[float] = []
    for idx in range(1, len(window)):
        p0 = float(window[idx - 1].close)
        p1 = float(window[idx].close)
        if p0 > 0 and p1 > 0:
            rets.append(math.log(p1 / p0))
    if len(rets) < 4:
        return 0.28
    mean_r = sum(rets) / len(rets)
    var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    bars_per_year = 252.0 * (390.0 / max(1, bar_minutes))
    return max(0.16, min(1.50, math.sqrt(var * bars_per_year)))


@dataclass(frozen=True, slots=True)
class HistoricalOptionQuotePoint:
    ts: datetime
    occ_symbol: str
    underlying_symbol: str
    expiration_date: date
    right: OptionRight
    strike: Decimal
    bid: Decimal
    ask: Decimal


@dataclass(frozen=True, slots=True)
class BacktestConfigSpec:
    strategy_kind: OptionsStrategyKind
    parameters: dict[str, Any] = field(default_factory=dict)
    exit_rules: dict[str, Any] = field(default_factory=dict)
    min_dte: int = 14
    max_dte: int = 30
    starting_capital: Decimal = Decimal("1000")
    max_premium_per_trade: Decimal = Decimal("250")
    commission_open: Decimal = Decimal("1.00")
    commission_close: Decimal = Decimal("0.00")
    fees_per_contract: Decimal = Decimal("0.15")
    slippage_bps: Decimal = Decimal("25")
    allow_overnight: bool = False
    force_exit_time: str = "15:45"
    timezone: str = "America/New_York"
    bar_minutes: int = 5


@dataclass(frozen=True, slots=True)
class BacktestExecutionSummary:
    data_quality: str
    is_approximation: bool
    data_quality_notice: str
    trades_count: int
    win_rate: Decimal | None
    avg_return_pct: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    profit_factor: Decimal | None
    max_drawdown_pct: Decimal
    expectancy: Decimal | None
    sharpe_ratio: Decimal | None
    total_fees: Decimal
    total_slippage: Decimal
    net_pnl: Decimal
    ending_equity: Decimal
    equity_curve: list[dict[str, Any]]
    trades_ledger: list[dict[str, Any]]


def _lookup_historical_quote(
    points: Sequence[HistoricalOptionQuotePoint],
    *,
    ts: datetime,
    right: OptionRight,
    spot: Decimal,
    min_dte: int,
    max_dte: int,
    occ_symbol: str | None = None,
) -> HistoricalOptionQuotePoint | None:
    if not points:
        return None
    cutoff = ts - timedelta(minutes=10)
    candidates: list[HistoricalOptionQuotePoint] = []
    for p in points:
        if not (cutoff <= p.ts <= ts):
            continue
        if p.bid <= 0 or p.ask < p.bid:
            continue
        if occ_symbol is not None:
            if p.occ_symbol == occ_symbol:
                candidates.append(p)
        else:
            dte = (p.expiration_date - ts.date()).days
            if p.right is right and min_dte <= dte <= max_dte:
                candidates.append(p)
    if not candidates:
        return None
    if occ_symbol is not None:
        return max(candidates, key=lambda c: c.ts)
    # Pick contract closest to ATM at latest timestamp <= ts
    return min(candidates, key=lambda c: (abs(c.strike - spot), -c.ts.timestamp()))


def run_options_backtest(
    bars_by_symbol: dict[str, Sequence[UnderlyingBar]],
    spec: BacktestConfigSpec,
    *,
    historical_quotes_by_symbol: dict[str, Sequence[HistoricalOptionQuotePoint]] | None = None,
    start_eval_index_by_symbol: dict[str, int] | None = None,
) -> BacktestExecutionSummary:
    """Execute a strict chronological options backtest across one or more underlyings."""
    hist_map = historical_quotes_by_symbol or {}
    start_idx_map = start_eval_index_by_symbol or {}
    cash = spec.starting_capital
    equity_curve: list[dict[str, Any]] = []
    trades_ledger: list[dict[str, Any]] = []
    total_fees = Decimal(0)
    total_slippage = Decimal(0)
    used_synthetic = False
    used_qualified = False

    tp_pct = Decimal(str(spec.exit_rules.get("profit_target_pct", "25")))
    sl_pct = Decimal(str(spec.exit_rules.get("stop_threshold_pct", "30")))
    hold_min = int(spec.exit_rules.get("max_hold_minutes", 120))
    target_dte = max(1, (spec.min_dte + spec.max_dte) // 2)
    tz = ZoneInfo(spec.timezone)

    for sym, raw_bars in bars_by_symbol.items():
        ordered = sorted(raw_bars, key=lambda b: b.ts)
        if len(ordered) < 10:
            continue
        sym_quotes = hist_map.get(sym.upper(), ())

        active_pos: dict[str, Any] | None = None

        # Iterate up to len(ordered) - 1 so decisions at bar i execute on bar i + 1 (no look-ahead!)
        first_i = max(5, start_idx_map.get(sym.upper(), start_idx_map.get(sym, 5)))
        for i in range(first_i, len(ordered) - 1):
            visible_bars = ordered[: i + 1]
            exec_bar = ordered[i + 1]
            exec_spot = exec_bar.open if exec_bar.open > 0 else exec_bar.close

            if active_pos is not None:
                hq = _lookup_historical_quote(
                    sym_quotes,
                    ts=exec_bar.ts,
                    right=active_pos["right"],
                    spot=exec_spot,
                    min_dte=0,
                    max_dte=365,
                    occ_symbol=active_pos["occ_symbol"],
                )
                if hq is not None:
                    cur_bid = hq.bid
                    used_qualified = True
                else:
                    used_synthetic = True
                    rem_dte = max(
                        0.2,
                        (active_pos["expiration_date"] - exec_bar.ts.astimezone(tz).date()).days,
                    )
                    vol = _trailing_annualized_vol(visible_bars, spec.bar_minutes)
                    cur_bid, _ = _synthetic_bs_bid_ask(
                        spot=exec_spot,
                        strike=active_pos["strike"],
                        dte_days=rem_dte,
                        sigma=vol,
                        right=active_pos["right"],
                    )

                view = OpenOptionPositionView(
                    occ_symbol=active_pos["occ_symbol"],
                    underlying_symbol=sym.upper(),
                    right=active_pos["right"],
                    quantity=active_pos["qty"],
                    entry_price=active_pos["entry_price"],
                    opened_at=active_pos["opened_at"],
                    profit_target_pct=tp_pct,
                    stop_threshold_pct=sl_pct,
                    underlying_invalidation_price=active_pos["invalidation_price"],
                    max_hold_minutes=hold_min,
                )
                is_last_bar = i == len(ordered) - 2
                exit_sig = evaluate_option_exit(
                    view,
                    current_bid=cur_bid,
                    underlying_price=exec_spot,
                    now=exec_bar.ts,
                    allow_overnight=spec.allow_overnight,
                    force_exit_time=spec.force_exit_time,
                    timezone=spec.timezone,
                    manual_emergency=is_last_bar,
                )
                if exit_sig is not None:
                    slip_mult = max(Decimal(0), Decimal(1) - spec.slippage_bps / BPS)
                    exit_fill = _q_cent(cur_bid * slip_mult)
                    slip_cost = max(Decimal(0), cur_bid - exit_fill) * HUNDRED
                    close_fee = spec.commission_close + spec.fees_per_contract
                    gross_pnl = (exit_fill - active_pos["entry_price"]) * HUNDRED
                    trade_fees = active_pos["entry_fee"] + close_fee
                    net_pnl = gross_pnl - trade_fees
                    entry_cost = active_pos["entry_price"] * HUNDRED + active_pos["entry_fee"]
                    ret_pct = (net_pnl / entry_cost * HUNDRED) if entry_cost > 0 else Decimal(0)

                    cash += max(Decimal(0), exit_fill * HUNDRED - close_fee)
                    total_fees += close_fee
                    total_slippage += slip_cost

                    trades_ledger.append(
                        {
                            "underlying": sym.upper(),
                            "occ_symbol": active_pos["occ_symbol"],
                            "right": active_pos["right"].value,
                            "strike": str(active_pos["strike"]),
                            "entry_ts": active_pos["opened_at"].isoformat(),
                            "exit_ts": exec_bar.ts.isoformat(),
                            "entry_price": str(active_pos["entry_price"]),
                            "exit_price": str(exit_fill),
                            "fees": str(trade_fees),
                            "net_pnl": str(net_pnl.quantize(CENT)),
                            "return_pct": str(ret_pct.quantize(CENT)),
                            "exit_reason": (
                                "end_of_window"
                                if is_last_bar and exit_sig.reason.value == "manual_emergency"
                                else exit_sig.reason.value
                            ),
                            "pricing_source": active_pos["pricing_source"],
                        }
                    )
                    equity_curve.append(
                        {"ts": exec_bar.ts.isoformat(), "equity": str(cash.quantize(CENT))}
                    )
                    active_pos = None
                continue

            # No open position: evaluate strategy strictly on visible_bars (bars[: i + 1])
            cand = evaluate_strategy_bars(
                spec.strategy_kind,
                sym.upper(),
                visible_bars,
                spec.parameters,
                timezone=spec.timezone,
            )
            if cand is None:
                continue

            hq_entry = _lookup_historical_quote(
                sym_quotes,
                ts=exec_bar.ts,
                right=cand.direction,
                spot=exec_spot,
                min_dte=spec.min_dte,
                max_dte=spec.max_dte,
            )
            if hq_entry is not None:
                entry_ask = hq_entry.ask
                occ_sym = hq_entry.occ_symbol
                strike = hq_entry.strike
                exp_date = hq_entry.expiration_date
                pricing_src = "historical_chain"
            else:
                strike = Decimal(str(round(float(exec_spot), 0)))
                if strike <= 0:
                    strike = _q_cent(exec_spot)
                exp_date = exec_bar.ts.astimezone(tz).date() + timedelta(days=target_dte)
                vol = _trailing_annualized_vol(visible_bars, spec.bar_minutes)
                _, entry_ask = _synthetic_bs_bid_ask(
                    spot=exec_spot,
                    strike=strike,
                    dte_days=float(target_dte),
                    sigma=vol,
                    right=cand.direction,
                )
                cp = "C" if cand.direction is OptionRight.CALL else "P"
                occ_sym = f"{sym.upper():<6}{exp_date:%y%m%d}{cp}{int(strike * 1000):08d}"
                pricing_src = "synthetic_bs_approximation"

            slip_mult = Decimal(1) + spec.slippage_bps / BPS
            entry_fill = _q_cent(entry_ask * slip_mult)
            slip_cost = max(Decimal(0), entry_fill - entry_ask) * HUNDRED
            debit = entry_fill * HUNDRED
            open_fee = spec.commission_open + spec.fees_per_contract
            if debit > spec.max_premium_per_trade or (debit + open_fee) > cash:
                continue

            if pricing_src == "historical_chain":
                used_qualified = True
            else:
                used_synthetic = True

            cash -= debit + open_fee
            total_fees += open_fee
            total_slippage += slip_cost
            active_pos = {
                "occ_symbol": occ_sym,
                "right": cand.direction,
                "strike": strike,
                "expiration_date": exp_date,
                "qty": 1,
                "entry_price": entry_fill,
                "entry_fee": open_fee,
                "opened_at": exec_bar.ts,
                "invalidation_price": cand.invalidation_price,
                "pricing_source": pricing_src,
            }

    if used_synthetic or (not trades_ledger and not hist_map):
        is_approx = True
        dq = (
            "mixed_partial_chains"
            if (used_synthetic and used_qualified)
            else "approximation_synthetic"
        )
        notice = APPROXIMATION_NOTICE
    else:
        is_approx = False
        dq = "qualified_historical_chains"
        notice = QUALIFIED_NOTICE

    # Aggregate statistics
    ending_eq = cash
    net_pnl = ending_eq - spec.starting_capital
    n_trades = len(trades_ledger)
    if n_trades == 0:
        return BacktestExecutionSummary(
            data_quality=dq,
            is_approximation=is_approx,
            data_quality_notice=notice,
            trades_count=0,
            win_rate=None,
            avg_return_pct=None,
            avg_win=None,
            avg_loss=None,
            profit_factor=None,
            max_drawdown_pct=Decimal(0),
            expectancy=None,
            sharpe_ratio=None,
            total_fees=total_fees,
            total_slippage=total_slippage,
            net_pnl=net_pnl,
            ending_equity=ending_eq,
            equity_curve=equity_curve,
            trades_ledger=trades_ledger,
        )

    pnls = [Decimal(t["net_pnl"]) for t in trades_ledger]
    rets = [Decimal(t["return_pct"]) for t in trades_ledger]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]

    win_rate = (Decimal(len(wins)) / Decimal(n_trades)) * HUNDRED
    avg_ret = sum(rets, Decimal(0)) / Decimal(n_trades)
    avg_win = (sum(wins, Decimal(0)) / Decimal(len(wins))) if wins else None
    avg_loss = (sum(losses, Decimal(0)) / Decimal(len(losses))) if losses else None
    gross_win = sum(wins, Decimal(0))
    gross_loss = abs(sum(losses, Decimal(0)))
    pf = (gross_win / gross_loss) if gross_loss > 0 else None
    expectancy = sum(pnls, Decimal(0)) / Decimal(n_trades)

    eq_track = spec.starting_capital
    peak = spec.starting_capital
    max_dd = Decimal(0)
    for p in pnls:
        eq_track += p
        if eq_track > peak:
            peak = eq_track
        if peak > 0:
            dd = ((peak - eq_track) / peak) * HUNDRED
            if dd > max_dd:
                max_dd = dd

    sharpe: Decimal | None = None
    if len(rets) >= 2:
        rf = [float(r) for r in rets]
        mean_r = sum(rf) / len(rf)
        std_r = math.sqrt(sum((x - mean_r) ** 2 for x in rf) / (len(rf) - 1))
        if std_r > 1e-9:
            sharpe = Decimal(str(round((mean_r / std_r) * math.sqrt(252.0), 4)))

    return BacktestExecutionSummary(
        data_quality=dq,
        is_approximation=is_approx,
        data_quality_notice=notice,
        trades_count=n_trades,
        win_rate=win_rate,
        avg_return_pct=avg_ret,
        avg_win=avg_win,
        avg_loss=avg_loss,
        profit_factor=pf,
        max_drawdown_pct=max_dd,
        expectancy=expectancy,
        sharpe_ratio=sharpe,
        total_fees=total_fees,
        total_slippage=total_slippage,
        net_pnl=net_pnl,
        ending_equity=ending_eq,
        equity_curve=equity_curve,
        trades_ledger=trades_ledger,
    )
