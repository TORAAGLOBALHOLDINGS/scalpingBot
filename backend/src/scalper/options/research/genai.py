"""Read-only grounded Generative AI assistant for Options Trading (§10).

Capabilities:
* Market summaries, trade explanations, strategy analysis, performance reports, risk warnings,
  and natural-language querying of options trading history.

Hard safety invariant:
This module has ZERO imports from ``scalper.options.oms``, ``scalper.options.paper``, or
``scalper.options.brokers`` and can NEVER bypass deterministic risk controls or authorize orders."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from scalper.options.persistence.models import (
    OptionsRiskEvent,
    OptionsRiskProfile,
    OptionsStrategy,
    OptionsTrade,
)

ORDER_AUTHORITY_DECLARATION = (
    "NONE — Read-only analytical assistant. Generative AI cannot submit, modify, cancel, or "
    "authorize orders and can never bypass deterministic OptionsRiskEngine controls."
)


@dataclass(frozen=True, slots=True)
class GenAiGroundedResponse:
    report_type: str
    answer: str
    citations: dict[str, Any]
    risk_warnings: list[str]
    order_authority: str = ORDER_AUTHORITY_DECLARATION


def generate_grounded_options_insight(
    *,
    report_type: str,
    prompt: str,
    profile: OptionsRiskProfile,
    trades: list[OptionsTrade],
    risk_events: list[OptionsRiskEvent],
    strategies: list[OptionsStrategy],
    scanner_snapshot: list[dict[str, Any]],
) -> GenAiGroundedResponse:
    """Synthesize a 100% database-grounded analytical response without fabricating metrics."""
    q = prompt.strip().lower()
    rt = report_type.strip().lower()

    total_trades = len(trades)
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl < 0]
    net_pnl = sum((t.net_pnl for t in trades), Decimal(0))
    total_fees = sum((t.total_fees for t in trades), Decimal(0))
    win_rate = (Decimal(len(wins)) / Decimal(total_trades) * Decimal(100)) if total_trades else None
    rejected_events = [e for e in risk_events if not e.approved]

    warnings: list[str] = [
        "Options stop thresholds trigger Sell-to-Close limit orders at current bid and do not "
        "guarantee fill prices.",
    ]
    if profile.settled_cash_only:
        warnings.append(
            "Cash-account T+1 settlement is active: closed option proceeds settle the next "
            "U.S. session."
        )
    if (
        total_fees > Decimal(0)
        and abs(net_pnl) > Decimal(0)
        and total_fees > abs(net_pnl) * Decimal("0.35")
    ):
        warnings.append(
            f"Fee drag alert: cumulative commissions/fees (${total_fees:.2f}) represent a high "
            f"share of net P&L (${net_pnl:.2f})."
        )
    if rejected_events:
        top_fail = ", ".join(str(x) for x in rejected_events[0].failed_checks[:4])
        warnings.append(
            f"{len(rejected_events)} recent proposal(s) blocked by OptionsRiskEngine "
            f"(latest failed checks: {top_fail})."
        )

    citations: dict[str, Any] = {
        "trades_analyzed": total_trades,
        "risk_events_analyzed": len(risk_events),
        "strategies_configured": len(strategies),
        "scanner_symbols": [s.get("symbol") for s in scanner_snapshot],
        "max_daily_loss_limit": f"${profile.max_daily_loss:.2f}",
        "max_premium_per_trade": f"${profile.max_premium_per_trade:.2f}",
    }

    if rt == "market_summary":
        if not scanner_snapshot:
            body = (
                "No live underlying scanner bars are currently cached. Connect tastytrade under "
                "Brokerage Settings and refresh Market Scanner during U.S. session hours "
                "(09:30-16:00 ET)."
            )
        else:
            lines = [
                f"- {row.get('symbol')}: price={row.get('price') or 'n/a'}, "
                f"VWAP={row.get('vwap') or 'n/a'}, direction={row.get('direction')}, "
                f"regime={row.get('regime')}, signal={row.get('breakout_signal')}"
                for row in scanner_snapshot[:6]
            ]
            body = "Grounded Options Watchlist Summary:\n" + "\n".join(lines)
        return GenAiGroundedResponse(rt, body, citations, warnings)

    if rt == "trade_explanation":
        if not trades:
            body = "No closed options trades exist yet in the ledger to explain."
        else:
            lt = trades[0]
            body = (
                f"Latest closed trade: {lt.occ_symbol} ({lt.quantity}x, "
                f"{lt.trading_mode.value.upper()}). Entered at ${lt.entry_price:.2f}/sh and "
                f"exited at ${lt.exit_price:.2f}/sh via '{lt.exit_reason}'. Gross P&L was "
                f"${lt.gross_pnl:.2f}, round-trip fees were ${lt.total_fees:.2f}, yielding "
                f"net P&L ${lt.net_pnl:.2f} ({lt.return_pct:.1f}%)."
            )
        return GenAiGroundedResponse(rt, body, citations, warnings)

    if rt == "strategy_analysis":
        enabled = [s.name for s in strategies if s.enabled_paper or s.enabled_live]
        exp_cnt = sum(1 for s in strategies if s.is_experimental)
        en_str = ", ".join(enabled) if enabled else "none"
        body = (
            f"{len(strategies)} Options strategies are configured ({exp_cnt} experimental; "
            f"active: {en_str}). With your ${profile.max_premium_per_trade:.2f} max debit "
            "ceiling, lower-priced optionable underlyings (F, SOFI, SLV, XLF) are structurally "
            "more likely to pass ATM delta and spread filters than high-priced index ETFs."
        )
        return GenAiGroundedResponse(rt, body, citations, warnings)

    if rt == "risk_warnings":
        body = "Active Options Risk Posture:\n" + "\n".join(f"- {w}" for w in warnings)
        return GenAiGroundedResponse(rt, body, citations, warnings)

    if rt == "performance_report":
        wr_str = f"{win_rate:.1f}%" if win_rate is not None else "n/a"
        body = (
            f"Options Performance Summary: {total_trades} closed trade(s), win rate {wr_str} "
            f"({len(wins)}W / {len(losses)}L), cumulative net P&L ${net_pnl:.2f} after "
            f"${total_fees:.2f} in commissions and clearing fees."
        )
        return GenAiGroundedResponse(rt, body, citations, warnings)

    matched_trades = trades
    for sym in {t.underlying_symbol for t in trades}:
        if sym.lower() in q.split():
            matched_trades = [t for t in trades if t.underlying_symbol == sym]
            break

    if "reject" in q or "block" in q or "risk" in q:
        recent_fails = (
            ", ".join(str(c) for c in rejected_events[0].failed_checks)
            if rejected_events
            else "none"
        )
        body = (
            f"Found {len(rejected_events)} rejected risk event(s) out of {len(risk_events)} "
            f"validations. Most recent rejection reasons: {recent_fails}."
        )
    elif "fee" in q or "commission" in q:
        mfee = sum((t.total_fees for t in matched_trades), Decimal(0))
        body = (
            f"Total commissions and regulatory fees across {len(matched_trades)} matching "
            f"trade(s): ${mfee:.2f}."
        )
    elif "win" in q or "best" in q:
        best = max(matched_trades, key=lambda t: t.net_pnl) if matched_trades else None
        wcnt = sum(1 for t in matched_trades if t.net_pnl > 0)
        suffix = (
            f"Best trade: {best.occ_symbol} (+${best.net_pnl:.2f}, {best.return_pct:.1f}%)."
            if best
            else "No trades recorded yet."
        )
        body = f"Winning trades: {wcnt}/{len(matched_trades)}. {suffix}"
    else:
        wr_s = f"{win_rate:.1f}%" if win_rate is not None else "n/a"
        mpnl = sum((t.net_pnl for t in matched_trades), Decimal(0))
        mfee = sum((t.total_fees for t in matched_trades), Decimal(0))
        body = (
            f"History query across {len(matched_trades)} matching options trade(s): "
            f"Net P&L ${mpnl:.2f}, Fees ${mfee:.2f}, overall win rate {wr_s}."
        )

    return GenAiGroundedResponse("history_query", body, citations, warnings)
