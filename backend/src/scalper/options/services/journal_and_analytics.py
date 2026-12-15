"""Options Trade Journal, Fee-Drag Attribution, Strategy Analytics & 16:05 ET Rollup (§11, §12)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.domain.enums import OptionsPositionStatus, OptionsTradingMode
from scalper.options.marketdata.calendar import (
    EARLY_CLOSE_MINUTES,
    NY,
    REGULAR_CLOSE_MINUTES,
    describe_us_options_session,
)
from scalper.options.marketdata.quotes import OptionsQuoteCache, get_options_quote_cache
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsPaperAccount,
    OptionsPerformanceSnapshot,
    OptionsPosition,
    OptionsRiskProfile,
    OptionsStrategy,
    OptionsTrade,
    OptionsTradeJournal,
)

HUNDRED = Decimal(100)
ZERO = Decimal(0)
POST_CLOSE_ROLLUP_DELAY_MIN = 5  # 16:05 ET regular close, 13:05 ET early close


def should_run_post_market_rollup(now: datetime) -> tuple[bool, date]:
    """Return `(True, ny_date)` once a U.S. options trading day reaches 5 minutes past session close
    (16:05 ET regular close, or 13:05 ET on early-close sessions)."""
    sess = describe_us_options_session(now)
    if not sess.is_trading_day:
        return False, sess.local_date
    ny_loc = now.astimezone(NY)
    mins = ny_loc.hour * 60 + ny_loc.minute
    close_min = EARLY_CLOSE_MINUTES if sess.is_early_close else REGULAR_CLOSE_MINUTES
    return mins >= (close_min + POST_CLOSE_ROLLUP_DELAY_MIN), sess.local_date


@dataclass(frozen=True, slots=True)
class FeeDragAttribution:
    avg_fee_per_trade: Decimal
    fee_to_gross_win_pct: Decimal | None
    fee_pct_of_starting_capital: Decimal
    breakeven_win_rate_after_fees_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class OptionsPerformanceReport:
    trading_mode: OptionsTradingMode
    starting_capital: Decimal
    current_equity: Decimal
    net_pnl: Decimal
    gross_pnl: Decimal
    total_fees: Decimal
    trades_count: int
    win_rate: Decimal | None
    avg_return_pct: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    profit_factor: Decimal | None
    expectancy: Decimal | None
    sharpe_ratio: Decimal | None
    max_drawdown_pct: Decimal
    by_underlying: dict[str, dict[str, Any]]
    by_exit_reason: dict[str, int]
    equity_curve: list[dict[str, str]]
    fee_drag: FeeDragAttribution = field(
        default_factory=lambda: FeeDragAttribution(ZERO, None, ZERO, None)
    )
    by_strategy: list[dict[str, Any]] = field(default_factory=list)
    daily_snapshots: list[OptionsPerformanceSnapshot] = field(default_factory=list)


class OptionsJournalAndAnalyticsService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_journal_entries(
        self, user: User, *, limit: int = 100
    ) -> list[OptionsTradeJournal]:
        return list(
            (
                await self.db.execute(
                    select(OptionsTradeJournal)
                    .where(OptionsTradeJournal.user_id == user.id)
                    .order_by(OptionsTradeJournal.created_at.desc())
                    .limit(min(300, max(1, limit)))
                )
            ).scalars()
        )

    async def create_journal_entry(
        self,
        user: User,
        *,
        trade_id: uuid.UUID | None = None,
        position_id: uuid.UUID | None = None,
        occ_symbol: str | None = None,
        setup_tag: str | None = None,
        emotion_tag: str | None = None,
        rating: int | None = None,
        notes: str,
        lessons_learned: str | None = None,
        adhered_to_plan: bool = True,
    ) -> OptionsTradeJournal:
        if rating is not None and not (1 <= rating <= 5):
            raise AppError(422, "invalid_rating", "Journal rating must be between 1 and 5.")
        clean_notes = notes.strip()
        if not clean_notes:
            raise AppError(422, "empty_notes", "Journal notes cannot be empty.")

        row = OptionsTradeJournal(
            user_id=user.id,
            trade_id=trade_id,
            position_id=position_id,
            occ_symbol=occ_symbol.strip().upper()[:32] if occ_symbol else None,
            setup_tag=setup_tag.strip()[:64] if setup_tag else None,
            emotion_tag=emotion_tag.strip()[:32] if emotion_tag else None,
            rating=rating,
            notes=clean_notes[:4000],
            lessons_learned=lessons_learned.strip()[:2000] if lessons_learned else None,
            adhered_to_plan=adhered_to_plan,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def delete_journal_entry(self, user: User, entry_id: uuid.UUID) -> None:
        row = await self.db.get(OptionsTradeJournal, entry_id)
        if row is None or row.user_id != user.id:
            raise AppError(404, "journal_not_found", "Trade journal entry not found.")
        await self.db.delete(row)
        await self.db.commit()

    async def list_performance_snapshots(
        self,
        user: User,
        *,
        mode: OptionsTradingMode = OptionsTradingMode.PAPER,
        limit: int = 60,
    ) -> list[OptionsPerformanceSnapshot]:
        rows = list(
            (
                await self.db.execute(
                    select(OptionsPerformanceSnapshot)
                    .where(
                        OptionsPerformanceSnapshot.user_id == user.id,
                        OptionsPerformanceSnapshot.trading_mode == mode,
                    )
                    .order_by(OptionsPerformanceSnapshot.snapshot_date.desc())
                    .limit(min(365, max(1, limit)))
                )
            ).scalars()
        )
        rows.reverse()
        return rows

    async def rollup_daily_performance_snapshot(
        self,
        user: User,
        profile: OptionsRiskProfile,
        *,
        mode: OptionsTradingMode = OptionsTradingMode.PAPER,
        snapshot_date: date | None = None,
        quote_cache: OptionsQuoteCache | None = None,
    ) -> OptionsPerformanceSnapshot:
        """Idempotently compute & upsert the daily performance snapshot for `(user, mode, date)`."""
        target_date = snapshot_date or datetime.now(UTC).astimezone(NY).date()
        cache = quote_cache or get_options_quote_cache()
        rep = await self.build_performance_report(user, profile, mode=mode, include_snapshots=False)

        # Compute day-specific realized P&L & fees in America/New_York calendar date
        trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade).where(
                        OptionsTrade.user_id == user.id,
                        OptionsTrade.trading_mode == mode,
                    )
                )
            ).scalars()
        )
        day_trades = [t for t in trades if t.closed_at.astimezone(NY).date() == target_date]
        realized_day = sum((t.net_pnl for t in day_trades), ZERO)
        fees_day = sum((t.total_fees for t in day_trades), ZERO)

        # Compute open positions unrealized P&L + cash/equity from authoritative ledger
        open_positions = list(
            (
                await self.db.execute(
                    select(OptionsPosition).where(
                        OptionsPosition.user_id == user.id,
                        OptionsPosition.trading_mode == mode,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                )
            ).scalars()
        )
        unrealized = ZERO
        open_mkt_val = ZERO
        for pos in open_positions:
            oq = cache.get_option_quote(pos.occ_symbol)
            mark_bid = (
                oq.bid
                if (oq is not None and oq.bid is not None and oq.bid >= 0)
                else (pos.current_bid if pos.current_bid is not None else pos.avg_entry_price)
            )
            mult = Decimal(max(1, pos.multiplier))
            qty = Decimal(max(0, pos.quantity))
            mkt_v = mark_bid * mult * qty
            cost_v = pos.avg_entry_price * mult * qty
            open_mkt_val += mkt_v
            unrealized += mkt_v - cost_v

        cash_bal = rep.current_equity
        equity_val = rep.current_equity + unrealized
        if mode is OptionsTradingMode.PAPER:
            paper = (
                await self.db.execute(
                    select(OptionsPaperAccount).where(OptionsPaperAccount.user_id == user.id)
                )
            ).scalar_one_or_none()
            if paper is not None:
                cash_bal = paper.cash_balance
                equity_val = paper.cash_balance + open_mkt_val
        else:
            acct = (
                await self.db.execute(
                    select(OptionsBrokerageAccount)
                    .where(OptionsBrokerageAccount.user_id == user.id)
                    .order_by(OptionsBrokerageAccount.live_enabled.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if acct is not None:
                snap = (
                    await self.db.execute(
                        select(OptionsAccountSnapshot)
                        .where(OptionsAccountSnapshot.account_id == acct.id)
                        .order_by(OptionsAccountSnapshot.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if snap is not None:
                    cash_bal = snap.cash_balance
                    equity_val = snap.net_liquidating_value

        existing = (
            await self.db.execute(
                select(OptionsPerformanceSnapshot).where(
                    OptionsPerformanceSnapshot.user_id == user.id,
                    OptionsPerformanceSnapshot.trading_mode == mode,
                    OptionsPerformanceSnapshot.snapshot_date == target_date,
                )
            )
        ).scalar_one_or_none()

        if existing is not None:
            existing.equity = equity_val
            existing.cash_balance = cash_bal
            existing.realized_pnl_day = realized_day
            existing.unrealized_pnl = unrealized
            existing.fees_day = fees_day
            existing.trades_count = rep.trades_count
            existing.win_rate = rep.win_rate
            existing.profit_factor = rep.profit_factor
            existing.max_drawdown_pct = rep.max_drawdown_pct
            snap_row = existing
        else:
            snap_row = OptionsPerformanceSnapshot(
                user_id=user.id,
                trading_mode=mode,
                snapshot_date=target_date,
                equity=equity_val,
                cash_balance=cash_bal,
                realized_pnl_day=realized_day,
                unrealized_pnl=unrealized,
                fees_day=fees_day,
                trades_count=rep.trades_count,
                win_rate=rep.win_rate,
                profit_factor=rep.profit_factor,
                max_drawdown_pct=rep.max_drawdown_pct,
            )
            self.db.add(snap_row)

        await self.db.commit()
        await self.db.refresh(snap_row)
        return snap_row

    async def build_performance_report(
        self,
        user: User,
        profile: OptionsRiskProfile,
        *,
        mode: OptionsTradingMode = OptionsTradingMode.PAPER,
        include_snapshots: bool = True,
    ) -> OptionsPerformanceReport:
        trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade)
                    .where(
                        OptionsTrade.user_id == user.id,
                        OptionsTrade.trading_mode == mode,
                    )
                    .order_by(OptionsTrade.closed_at.asc())
                )
            ).scalars()
        )
        snapshots = (
            await self.list_performance_snapshots(user, mode=mode) if include_snapshots else []
        )
        start_cap = Decimal(str(profile.starting_capital))
        if not trades:
            return OptionsPerformanceReport(
                trading_mode=mode,
                starting_capital=start_cap,
                current_equity=start_cap,
                net_pnl=ZERO,
                gross_pnl=ZERO,
                total_fees=ZERO,
                trades_count=0,
                win_rate=None,
                avg_return_pct=None,
                avg_win=None,
                avg_loss=None,
                profit_factor=None,
                expectancy=None,
                sharpe_ratio=None,
                max_drawdown_pct=ZERO,
                by_underlying={},
                by_exit_reason={},
                equity_curve=[],
                fee_drag=FeeDragAttribution(ZERO, None, ZERO, None),
                by_strategy=[],
                daily_snapshots=snapshots,
            )

        strat_ids = {t.strategy_id for t in trades if t.strategy_id is not None}
        strat_names: dict[uuid.UUID, str] = {}
        if strat_ids:
            for st in (
                await self.db.execute(
                    select(OptionsStrategy).where(OptionsStrategy.id.in_(strat_ids))
                )
            ).scalars():
                strat_names[st.id] = st.name

        pnls = [t.net_pnl for t in trades]
        rets = [t.return_pct for t in trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        gross_wins = sum((t.gross_pnl for t in trades if t.gross_pnl > 0), ZERO)
        n = len(trades)

        net_pnl = sum(pnls, ZERO)
        gross_pnl = sum((t.gross_pnl for t in trades), ZERO)
        total_fees = sum((t.total_fees for t in trades), ZERO)
        win_rate = (Decimal(len(wins)) / Decimal(n)) * HUNDRED
        avg_ret = sum(rets, ZERO) / Decimal(n)
        avg_win = (sum(wins, ZERO) / Decimal(len(wins))) if wins else None
        avg_loss = (sum(losses, ZERO) / Decimal(len(losses))) if losses else None
        gw = sum(wins, ZERO)
        gl = abs(sum(losses, ZERO))
        pf = (gw / gl) if gl > 0 else None
        expectancy = net_pnl / Decimal(n)

        # Fee-drag attribution
        avg_fee = total_fees / Decimal(n)
        fee_to_gross_win_pct = (total_fees / gross_wins) * HUNDRED if gross_wins > 0 else None
        fee_pct_start_cap = (total_fees / start_cap) * HUNDRED if start_cap > 0 else ZERO
        breakeven_wr: Decimal | None = None
        if avg_win is not None and avg_loss is not None and (avg_win + abs(avg_loss)) > 0:
            breakeven_wr = (abs(avg_loss) / (avg_win + abs(avg_loss))) * HUNDRED

        eq = start_cap
        peak = start_cap
        max_dd = ZERO
        curve: list[dict[str, str]] = []
        by_und: dict[str, dict[str, Any]] = {}
        by_strat: dict[str, dict[str, Any]] = {}
        by_reason: dict[str, int] = {}

        for t in trades:
            eq += t.net_pnl
            if eq > peak:
                peak = eq
            if peak > 0:
                dd = ((peak - eq) / peak) * HUNDRED
                if dd > max_dd:
                    max_dd = dd
            curve.append({"ts": t.closed_at.isoformat(), "equity": f"{eq:.2f}"})

            bucket = by_und.setdefault(
                t.underlying_symbol,
                {"trades": 0, "wins": 0, "gross_pnl": ZERO, "fees": ZERO, "net_pnl": ZERO},
            )
            bucket["trades"] += 1
            if t.net_pnl > 0:
                bucket["wins"] += 1
            bucket["gross_pnl"] += t.gross_pnl
            bucket["fees"] += t.total_fees
            bucket["net_pnl"] += t.net_pnl

            s_key = str(t.strategy_id) if t.strategy_id is not None else "manual"
            s_name = (
                strat_names.get(t.strategy_id, "Deleted Strategy")
                if t.strategy_id is not None
                else "Manual / Discretion"
            )
            sb = by_strat.setdefault(
                s_key,
                {
                    "strategy_id": str(t.strategy_id) if t.strategy_id is not None else None,
                    "strategy_name": s_name,
                    "trades": 0,
                    "wins": 0,
                    "gross_pnl": ZERO,
                    "gross_wins": ZERO,
                    "total_fees": ZERO,
                    "net_pnl": ZERO,
                },
            )
            sb["trades"] += 1
            if t.net_pnl > 0:
                sb["wins"] += 1
            if t.gross_pnl > 0:
                sb["gross_wins"] += t.gross_pnl
            sb["gross_pnl"] += t.gross_pnl
            sb["total_fees"] += t.total_fees
            sb["net_pnl"] += t.net_pnl

            by_reason[t.exit_reason] = by_reason.get(t.exit_reason, 0) + 1

        by_und_out = {
            sym: {
                "trades": b["trades"],
                "win_rate": f"{(b['wins'] / b['trades'] * 100):.1f}",
                "gross_pnl": f"{b['gross_pnl']:.2f}",
                "fees": f"{b['fees']:.2f}",
                "net_pnl": f"{b['net_pnl']:.2f}",
            }
            for sym, b in by_und.items()
        }

        by_strat_out: list[dict[str, Any]] = []
        for sb in by_strat.values():
            cnt = int(sb["trades"])
            exp_val = sb["net_pnl"] / Decimal(cnt)
            s_drag = (
                f"{(sb['total_fees'] / sb['gross_wins'] * HUNDRED):.1f}"
                if sb["gross_wins"] > 0
                else None
            )
            by_strat_out.append(
                {
                    "strategy_id": sb["strategy_id"],
                    "strategy_name": sb["strategy_name"],
                    "trades": cnt,
                    "win_rate": f"{(sb['wins'] / cnt * 100):.1f}",
                    "gross_pnl": f"{sb['gross_pnl']:.2f}",
                    "total_fees": f"{sb['total_fees']:.2f}",
                    "net_pnl": f"{sb['net_pnl']:.2f}",
                    "expectancy": f"{exp_val:.2f}",
                    "fee_drag_pct": s_drag,
                }
            )
        by_strat_out.sort(key=lambda r: Decimal(r["net_pnl"]), reverse=True)

        sharpe: Decimal | None = None
        if len(rets) >= 2:
            rf = [float(r) for r in rets]
            m = sum(rf) / len(rf)
            sd = math.sqrt(sum((x - m) ** 2 for x in rf) / (len(rf) - 1))
            if sd > 1e-9:
                sharpe = Decimal(str(round((m / sd) * math.sqrt(252.0), 4)))

        return OptionsPerformanceReport(
            trading_mode=mode,
            starting_capital=start_cap,
            current_equity=eq,
            net_pnl=net_pnl,
            gross_pnl=gross_pnl,
            total_fees=total_fees,
            trades_count=n,
            win_rate=win_rate,
            avg_return_pct=avg_ret,
            avg_win=avg_win,
            avg_loss=avg_loss,
            profit_factor=pf,
            expectancy=expectancy,
            sharpe_ratio=sharpe,
            max_drawdown_pct=max_dd,
            by_underlying=by_und_out,
            by_exit_reason=by_reason,
            equity_curve=curve,
            fee_drag=FeeDragAttribution(
                avg_fee_per_trade=avg_fee,
                fee_to_gross_win_pct=fee_to_gross_win_pct,
                fee_pct_of_starting_capital=fee_pct_start_cap,
                breakeven_win_rate_after_fees_pct=breakeven_wr,
            ),
            by_strategy=by_strat_out,
            daily_snapshots=snapshots,
        )
