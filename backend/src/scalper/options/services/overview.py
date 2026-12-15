"""Options kill switch (independent of the scalping ``kill_switches`` table) and overview
aggregation for the Options Overview dashboard."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.domain.enums import (
    OptionsKillSwitchScope,
    OptionsPositionStatus,
    OptionsTradingMode,
)
from scalper.options.oms.state_machine import WORKING_ORDER_STATUSES
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsFill,
    OptionsKillSwitch,
    OptionsOrder,
    OptionsPaperAccount,
    OptionsPosition,
    OptionsRiskProfile,
    OptionsTrade,
)

NY = ZoneInfo("America/New_York")


def us_equity_options_session(now: datetime) -> str:
    """Regular-session status for U.S. equity/ETF options (09:30-16:00 ET, Mon-Fri).

    Exchange holidays and early closes are NOT modelled yet; the broker remains the
    authority and orders are additionally validated by broker dry-run before submission.
    """
    local = now.astimezone(NY)
    if local.weekday() >= 5:
        return "closed_weekend"
    minutes = local.hour * 60 + local.minute
    if minutes < 9 * 60 + 30:
        return "pre_market"
    if minutes >= 16 * 60:
        return "after_hours"
    return "open"


async def active_kill_switches(db: AsyncSession, user_id: uuid.UUID) -> list[OptionsKillSwitch]:
    return list(
        (
            await db.execute(
                select(OptionsKillSwitch).where(
                    OptionsKillSwitch.user_id == user_id,
                    OptionsKillSwitch.cleared_at.is_(None),
                )
            )
        ).scalars()
    )


async def activate_kill_switch(
    db: AsyncSession,
    user: User,
    *,
    reason: str,
    ip: str | None = None,
    request_id: str | None = None,
) -> OptionsKillSwitch:
    existing = [
        k for k in await active_kill_switches(db, user.id) if k.scope is OptionsKillSwitchScope.USER
    ]
    if existing:
        return existing[0]
    ks = OptionsKillSwitch(
        user_id=user.id,
        scope=OptionsKillSwitchScope.USER,
        account_id=None,
        reason=reason[:255],
        activated_by=user.id,
        activated_at=datetime.now(UTC),
    )
    db.add(ks)
    record_audit(
        db,
        action="options.kill_switch.activate",
        user_id=user.id,
        entity_type="options_kill_switch",
        ip_address=ip,
        request_id=request_id,
        details={"reason": reason[:255]},
    )
    await db.commit()
    return ks


async def clear_kill_switch(
    db: AsyncSession, user: User, *, ip: str | None = None, request_id: str | None = None
) -> int:
    active = await active_kill_switches(db, user.id)
    if not active:
        raise AppError(404, "not_active", "No active options kill switch")
    now = datetime.now(UTC)
    for k in active:
        k.cleared_at = now
        k.cleared_by = user.id
    record_audit(
        db,
        action="options.kill_switch.clear",
        user_id=user.id,
        entity_type="options_kill_switch",
        ip_address=ip,
        request_id=request_id,
        details={"cleared": len(active)},
    )
    await db.commit()
    return len(active)


@dataclass(frozen=True, slots=True)
class OverviewData:
    account: OptionsBrokerageAccount | None
    snapshot: OptionsAccountSnapshot | None
    paper_account: OptionsPaperAccount | None
    profile: OptionsRiskProfile
    kill_switch_active: bool
    kill_switch_reason: str | None
    market_status: str
    server_live_enabled: bool
    open_positions: int = 0
    realized_pnl_today: Decimal = Decimal(0)
    unrealized_pnl: Decimal = Decimal(0)
    fees_today: Decimal = Decimal(0)
    trades_today: int = 0
    win_rate: Decimal | None = None
    profit_factor: Decimal | None = None
    max_drawdown_pct: Decimal = Decimal(0)
    paper_equity: Decimal | None = None

    @property
    def trading_mode(self) -> OptionsTradingMode:
        if (
            self.account is not None
            and self.account.live_enabled
            and self.account.trading_mode is OptionsTradingMode.LIVE
            and self.server_live_enabled
        ):
            return OptionsTradingMode.LIVE
        return OptionsTradingMode.PAPER

    @property
    def daily_risk_used(self) -> Decimal:
        return max(Decimal(0), -self.realized_pnl_today)


def _compute_trade_analytics(
    trades: list[OptionsTrade], starting_capital: Decimal
) -> tuple[Decimal | None, Decimal | None, Decimal]:
    if not trades:
        return None, None, Decimal(0)
    ordered = sorted(trades, key=lambda t: t.closed_at)
    wins = sum(1 for t in ordered if t.net_pnl > 0)
    win_rate = (Decimal(wins) / Decimal(len(ordered))) * Decimal(100)
    gross_profit = sum((t.net_pnl for t in ordered if t.net_pnl > 0), Decimal(0))
    gross_loss = abs(sum((t.net_pnl for t in ordered if t.net_pnl < 0), Decimal(0)))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else None

    equity = starting_capital
    peak = starting_capital
    max_dd = Decimal(0)
    for t in ordered:
        equity += t.net_pnl
        if equity > peak:
            peak = equity
        if peak > 0:
            dd = ((peak - equity) / peak) * Decimal(100)
            if dd > max_dd:
                max_dd = dd
    return win_rate, profit_factor, max_dd


async def build_overview(
    db: AsyncSession, user: User, profile: OptionsRiskProfile, *, server_live_enabled: bool
) -> OverviewData:
    now = datetime.now(UTC)
    acct = (
        await db.execute(
            select(OptionsBrokerageAccount)
            .where(OptionsBrokerageAccount.user_id == user.id)
            .order_by(
                OptionsBrokerageAccount.live_enabled.desc(),
                OptionsBrokerageAccount.created_at,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    snap = None
    if acct is not None:
        snap = (
            await db.execute(
                select(OptionsAccountSnapshot)
                .where(OptionsAccountSnapshot.account_id == acct.id)
                .order_by(OptionsAccountSnapshot.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    mode = (
        OptionsTradingMode.LIVE
        if (
            acct is not None
            and acct.live_enabled
            and acct.trading_mode is OptionsTradingMode.LIVE
            and server_live_enabled
        )
        else OptionsTradingMode.PAPER
    )
    paper_acct = (
        await db.execute(select(OptionsPaperAccount).where(OptionsPaperAccount.user_id == user.id))
    ).scalar_one_or_none()

    open_pos = list(
        (
            await db.execute(
                select(OptionsPosition).where(
                    OptionsPosition.user_id == user.id,
                    OptionsPosition.trading_mode == mode,
                    OptionsPosition.status == OptionsPositionStatus.OPEN,
                )
            )
        ).scalars()
    )
    unrealized = sum((p.unrealized_pnl for p in open_pos), Decimal(0))
    pos_mkt_val = sum(
        (
            (p.current_mark if p.current_mark is not None else p.avg_entry_price)
            * Decimal(p.multiplier)
            * Decimal(p.quantity)
            for p in open_pos
        ),
        Decimal(0),
    )

    tz = ZoneInfo(profile.timezone)
    today_local = now.astimezone(tz).date()
    trades = list(
        (
            await db.execute(
                select(OptionsTrade)
                .where(OptionsTrade.user_id == user.id, OptionsTrade.trading_mode == mode)
                .order_by(OptionsTrade.closed_at.desc())
                .limit(500)
            )
        ).scalars()
    )
    realized_today = sum(
        (t.net_pnl for t in trades if t.closed_at.astimezone(tz).date() == today_local),
        Decimal(0),
    )
    trades_today = sum(1 for t in trades if t.closed_at.astimezone(tz).date() == today_local)

    fills_recent = list(
        (
            await db.execute(
                select(OptionsFill)
                .where(OptionsFill.user_id == user.id, OptionsFill.trading_mode == mode)
                .order_by(OptionsFill.filled_at.desc())
                .limit(200)
            )
        ).scalars()
    )
    fees_today = sum(
        (
            f.commission + f.regulatory_fees
            for f in fills_recent
            if f.filled_at.astimezone(tz).date() == today_local
        ),
        Decimal(0),
    )

    base_cap = (
        paper_acct.starting_capital
        if (mode is OptionsTradingMode.PAPER and paper_acct is not None)
        else profile.starting_capital
    )
    win_rate, pf, max_dd = _compute_trade_analytics(trades, Decimal(str(base_cap)))
    paper_eq = (
        (paper_acct.cash_balance + pos_mkt_val)
        if paper_acct is not None
        else profile.starting_capital
    )

    # Touch WORKING_ORDER_STATUSES import for future live overview badges
    _ = WORKING_ORDER_STATUSES
    _ = OptionsOrder

    ks = await active_kill_switches(db, user.id)
    return OverviewData(
        account=acct,
        snapshot=snap,
        paper_account=paper_acct,
        profile=profile,
        kill_switch_active=bool(ks),
        kill_switch_reason=ks[0].reason if ks else None,
        market_status=us_equity_options_session(now),
        server_live_enabled=server_live_enabled,
        open_positions=len(open_pos),
        realized_pnl_today=realized_today,
        unrealized_pnl=unrealized,
        fees_today=fees_today,
        trades_today=trades_today,
        win_rate=win_rate,
        profit_factor=pf,
        max_drawdown_pct=max_dd,
        paper_equity=paper_eq,
    )
