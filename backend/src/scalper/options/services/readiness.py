"""RTH Paper Soak Gate & Micro-Live ($100 Cash Account) Readiness Scorecard (§7, §8, §13).

Evaluates 8 deterministic pre-live readiness gates before a production brokerage account can be
promoted from `PAPER` to `LIVE` options execution:

1. `paper_trade_sample`: >= 20 completed paper options trades.
2. `net_expectancy_after_fees`: positive net expectancy (> $0.00) and profit factor >= 1.15 net
   of commissions and clearing fees.
3. `daily_loss_discipline`: worst single-day realized paper P&L >= -max_daily_loss (default -$7)
   and zero active Options Kill Switches.
4. `empirical_weights_calibrated`: 6-factor contract scoring weights empirically calibrated on
   historical multi-strike option chains (`empirically_validated == True`).
5. `reconciliation_clean`: 0 unresolved `UNKNOWN` orders and 0 broker position discrepancies.
6. `mfa_enabled`: user account has TOTP MFA enabled (`user.mfa_enabled == True`).
7. `production_broker_validated`: active `production` brokerage account connected with settled
   cash >= `profile.max_premium_per_trade`.
8. `server_live_flag`: `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true` enabled at server boundary.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.db.models.identity import User
from scalper.options.domain.enums import (
    OptionsAccountStatus,
    OptionsEnvironment,
    OptionsOrderStatus,
    OptionsTradingMode,
)
from scalper.options.marketdata.redis_bus import read_options_reconcile_status_from_redis
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsOrder,
    OptionsRiskProfile,
    OptionsTrade,
)
from scalper.options.services.market_and_risk import WEIGHTS_PREF_KEY
from scalper.options.services.overview import active_kill_switches

CENT = Decimal("0.01")
HUNDRED = Decimal(100)
ZERO = Decimal(0)
DEFAULT_MIN_PAPER_TRADES = 20
MIN_PROFIT_FACTOR = Decimal("1.15")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class ReadinessGateCheck:
    name: str
    label: str
    category: str  # "paper_soak" | "safety" | "security" | "brokerage" | "infrastructure"
    passed: bool
    current_value: str
    required_value: str
    detail: str


@dataclass(frozen=True, slots=True)
class OptionsLiveReadinessReport:
    evaluated_at: datetime
    ready_for_live: bool
    soak_ready: bool
    passed_count: int
    total_count: int
    min_required_paper_trades: int
    completed_paper_trades: int
    paper_net_pnl: Decimal
    paper_net_expectancy: Decimal | None
    paper_profit_factor: Decimal | None
    paper_fee_drag_pct: Decimal | None
    worst_daily_paper_pnl: Decimal
    max_daily_loss_limit: Decimal
    gates: tuple[ReadinessGateCheck, ...]
    blocking_reasons: tuple[str, ...]
    summary_note: str


async def evaluate_options_live_readiness(
    db: AsyncSession,
    user: User,
    profile: OptionsRiskProfile,
    *,
    server_live_enabled: bool,
    redis: Redis | None = None,
    min_paper_trades: int = DEFAULT_MIN_PAPER_TRADES,
    now: datetime | None = None,
) -> OptionsLiveReadinessReport:
    """Compute the 8-gate Micro-Live Readiness Scorecard for ``user``."""
    ts = now or datetime.now(UTC)
    req_trades = max(1, min_paper_trades)
    tz = ZoneInfo(profile.timezone)

    paper_trades = list(
        (
            await db.execute(
                select(OptionsTrade)
                .where(
                    OptionsTrade.user_id == user.id,
                    OptionsTrade.trading_mode == OptionsTradingMode.PAPER,
                )
                .order_by(OptionsTrade.closed_at.asc())
            )
        ).scalars()
    )
    n_paper = len(paper_trades)
    net_pnl = sum((t.net_pnl for t in paper_trades), ZERO)
    total_fees = sum((t.total_fees for t in paper_trades), ZERO)
    expectancy = _q2(net_pnl / Decimal(n_paper)) if n_paper > 0 else None

    gross_wins_net = sum((t.net_pnl for t in paper_trades if t.net_pnl > ZERO), ZERO)
    gross_losses_net = abs(sum((t.net_pnl for t in paper_trades if t.net_pnl < ZERO), ZERO))
    profit_factor = _q2(gross_wins_net / gross_losses_net) if gross_losses_net > ZERO else None

    gross_wins_before_fees = sum((t.gross_pnl for t in paper_trades if t.gross_pnl > ZERO), ZERO)
    fee_drag_pct = (
        _q2((total_fees / gross_wins_before_fees) * HUNDRED)
        if gross_wins_before_fees > ZERO
        else (HUNDRED if total_fees > ZERO else None)
    )

    by_day: dict[date, Decimal] = defaultdict(lambda: ZERO)
    for t in paper_trades:
        local_d = t.closed_at.astimezone(tz).date()
        by_day[local_d] += t.net_pnl
    worst_day = _q2(min(by_day.values())) if by_day else ZERO
    max_daily_loss = _q2(Decimal(str(profile.max_daily_loss)))

    ks_rows = await active_kill_switches(db, user.id)
    ks_active = len(ks_rows) > 0

    # Gate 1: RTH Paper Trade Sample Size
    g1_pass = n_paper >= req_trades
    g1 = ReadinessGateCheck(
        name="paper_trade_sample",
        label="RTH Paper Trade Sample",
        category="paper_soak",
        passed=g1_pass,
        current_value=f"{n_paper} trades",
        required_value=f">= {req_trades} trades",
        detail=(f"Completed {n_paper} of {req_trades} required closed paper options trades."),
    )

    # Gate 2: Post-Fee Net Expectancy & Profit Factor
    pf_ok = (profit_factor is not None and profit_factor >= MIN_PROFIT_FACTOR) or (
        n_paper >= req_trades and gross_losses_net == ZERO and net_pnl > ZERO
    )
    g2_pass = expectancy is not None and expectancy > ZERO and pf_ok
    pf_str = (
        f"{profit_factor:.2f}" if profit_factor is not None else ("INF" if net_pnl > ZERO else "—")
    )
    exp_str = f"${expectancy:.2f}" if expectancy is not None else "—"
    g2 = ReadinessGateCheck(
        name="net_expectancy_after_fees",
        label="Post-Fee Net Expectancy & Profit Factor",
        category="paper_soak",
        passed=g2_pass,
        current_value=f"Exp {exp_str} · PF {pf_str}",
        required_value=f"Exp > $0.00 · PF >= {MIN_PROFIT_FACTOR}",
        detail=(
            f"Net P&L ${net_pnl:.2f} after ${total_fees:.2f} commissions & clearing fees"
            + (f" (fee drag {fee_drag_pct:.1f}%)." if fee_drag_pct is not None else ".")
        ),
    )

    # Gate 3: Daily Loss Cap & Kill Switch Discipline
    g3_pass = (worst_day >= -max_daily_loss) and (not ks_active)
    g3 = ReadinessGateCheck(
        name="daily_loss_discipline",
        label="Daily Loss Discipline & Kill Switch",
        category="paper_soak",
        passed=g3_pass,
        current_value=(f"Worst day ${worst_day:.2f} · KS {'ACTIVE' if ks_active else 'clear'}"),
        required_value=f"Worst day >= -${max_daily_loss:.2f} · KS clear",
        detail=(
            "Options Kill Switch is currently active."
            if ks_active
            else f"Worst single-day paper P&L ${worst_day:.2f} vs -${max_daily_loss:.2f} limit."
        ),
    )

    # Gate 4: Empirical Contract-Scoring Weights Calibrated
    raw_w: Any = (user.preferences or {}).get(WEIGHTS_PREF_KEY)
    emp_valid = bool(isinstance(raw_w, dict) and raw_w.get("empirically_validated"))
    g4 = ReadinessGateCheck(
        name="empirical_weights_calibrated",
        label="Empirical Contract-Scoring Weights",
        category="paper_soak",
        passed=emp_valid,
        current_value="empirically_validated" if emp_valid else "heuristic_defaults",
        required_value="empirically_validated",
        detail=(
            "6-factor contract selector weights calibrated on archived multi-strike chains."
            if emp_valid
            else "Run 'Calibrate on Historical Chains' under Options Trading -> Contract Analysis."
        ),
    )

    # Gate 5: Clean Broker Reconciliation & Zero UNKNOWN Orders
    unknown_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(OptionsOrder)
                .where(
                    OptionsOrder.user_id == user.id,
                    OptionsOrder.status == OptionsOrderStatus.UNKNOWN,
                )
            )
        ).scalar_one()
    )
    rec_redis = await read_options_reconcile_status_from_redis(redis) or {}
    pos_disc = int(rec_redis.get("position_discrepancies_count") or 0)
    g5_pass = unknown_count == 0 and pos_disc == 0
    g5 = ReadinessGateCheck(
        name="reconciliation_clean",
        label="Clean Order & Position Reconciliation",
        category="safety",
        passed=g5_pass,
        current_value=f"{unknown_count} UNKNOWN · {pos_disc} discrepancies",
        required_value="0 UNKNOWN · 0 discrepancies",
        detail="Zero unresolved UNKNOWN orders and zero broker position discrepancies.",
    )

    # Gate 6: TOTP MFA Enabled
    mfa_ok = bool(user.mfa_enabled)
    g6 = ReadinessGateCheck(
        name="mfa_enabled",
        label="Account TOTP Multi-Factor Auth",
        category="security",
        passed=mfa_ok,
        current_value="enabled" if mfa_ok else "disabled",
        required_value="enabled",
        detail=(
            "TOTP MFA is enabled on your operator account."
            if mfa_ok
            else "Enable TOTP MFA under System Administration -> Settings before live mode."
        ),
    )

    # Gate 7: Production Brokerage Account Connected & Funded
    prod_accts = list(
        (
            await db.execute(
                select(OptionsBrokerageAccount)
                .where(
                    OptionsBrokerageAccount.user_id == user.id,
                    OptionsBrokerageAccount.environment == OptionsEnvironment.PRODUCTION,
                    OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE,
                )
                .order_by(OptionsBrokerageAccount.created_at.asc())
            )
        ).scalars()
    )
    prod_acct = next((a for a in prod_accts if a.broker_account_number), None)
    prod_settled = ZERO
    if prod_acct is not None:
        snap = (
            await db.execute(
                select(OptionsAccountSnapshot)
                .where(OptionsAccountSnapshot.account_id == prod_acct.id)
                .order_by(OptionsAccountSnapshot.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if snap is not None:
            prod_settled = _q2(Decimal(str(snap.settled_cash_estimate)))

    min_settled = _q2(Decimal(str(profile.max_premium_per_trade)))
    g7_pass = prod_acct is not None and prod_settled >= min_settled
    if prod_acct is None:
        g7_cur = "sandbox only / no production account"
        g7_det = "Connect and validate a production brokerage account under Brokerage Settings."
    else:
        g7_cur = (
            f"{prod_acct.broker} {prod_acct.broker_account_number} (${prod_settled:.2f} settled)"
        )
        g7_det = (
            f"Production account {prod_acct.broker_account_number} settled cash "
            f"${prod_settled:.2f} vs ${min_settled:.2f} max contract debit."
        )
    g7 = ReadinessGateCheck(
        name="production_broker_validated",
        label="Validated Production Cash Account",
        category="brokerage",
        passed=g7_pass,
        current_value=g7_cur,
        required_value=f"production active · settled >= ${min_settled:.2f}",
        detail=g7_det,
    )

    # Gate 8: Server Master Live Flag
    g8 = ReadinessGateCheck(
        name="server_live_flag",
        label="Server Options Live Master Gate",
        category="infrastructure",
        passed=bool(server_live_enabled),
        current_value="enabled" if server_live_enabled else "disabled",
        required_value="SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true",
        detail=(
            "Server environment permits live options execution."
            if server_live_enabled
            else "Blocked at server boundary (SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false)."
        ),
    )

    gates = (g1, g2, g3, g4, g5, g6, g7, g8)
    soak_gates = (g1, g2, g3, g4)
    soak_ready = all(g.passed for g in soak_gates)
    ready_for_live = all(g.passed for g in gates)
    passed_count = sum(1 for g in gates if g.passed)
    blocking = tuple(f"{g.name}: {g.detail}" for g in gates if not g.passed)

    if ready_for_live:
        summary_note = (
            "All 8 Micro-Live Readiness Gates passed. Production cash account is eligible for "
            "explicit live execution authorization."
        )
    elif not soak_ready:
        summary_note = (
            f"{passed_count}/8 readiness gates passed — complete the RTH Paper Soak "
            f"({n_paper}/{req_trades} paper trades, positive post-fee expectancy, and daily loss "
            f"within -${max_daily_loss:.2f}) before enabling live execution."
        )
    else:
        summary_note = (
            f"RTH Paper Soak passed ({passed_count}/8 total gates). Complete remaining "
            "security/production-broker/server gates to authorize live execution."
        )

    return OptionsLiveReadinessReport(
        evaluated_at=ts,
        ready_for_live=ready_for_live,
        soak_ready=soak_ready,
        passed_count=passed_count,
        total_count=len(gates),
        min_required_paper_trades=req_trades,
        completed_paper_trades=n_paper,
        paper_net_pnl=_q2(net_pnl),
        paper_net_expectancy=expectancy,
        paper_profit_factor=profit_factor,
        paper_fee_drag_pct=fee_drag_pct,
        worst_daily_paper_pnl=worst_day,
        max_daily_loss_limit=max_daily_loss,
        gates=gates,
        blocking_reasons=blocking,
        summary_note=summary_note,
    )
