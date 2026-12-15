"""Options Trade Journal & Performance Analytics service (§11, §12)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.domain.enums import OptionsTradingMode
from scalper.options.persistence.models import (
    OptionsRiskProfile,
    OptionsTrade,
    OptionsTradeJournal,
)

HUNDRED = Decimal(100)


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

    async def build_performance_report(
        self,
        user: User,
        profile: OptionsRiskProfile,
        *,
        mode: OptionsTradingMode = OptionsTradingMode.PAPER,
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
        start_cap = Decimal(str(profile.starting_capital))
        if not trades:
            return OptionsPerformanceReport(
                trading_mode=mode,
                starting_capital=start_cap,
                current_equity=start_cap,
                net_pnl=Decimal(0),
                gross_pnl=Decimal(0),
                total_fees=Decimal(0),
                trades_count=0,
                win_rate=None,
                avg_return_pct=None,
                avg_win=None,
                avg_loss=None,
                profit_factor=None,
                expectancy=None,
                sharpe_ratio=None,
                max_drawdown_pct=Decimal(0),
                by_underlying={},
                by_exit_reason={},
                equity_curve=[],
            )

        pnls = [t.net_pnl for t in trades]
        rets = [t.return_pct for t in trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        n = len(trades)

        net_pnl = sum(pnls, Decimal(0))
        gross_pnl = sum((t.gross_pnl for t in trades), Decimal(0))
        total_fees = sum((t.total_fees for t in trades), Decimal(0))
        win_rate = (Decimal(len(wins)) / Decimal(n)) * HUNDRED
        avg_ret = sum(rets, Decimal(0)) / Decimal(n)
        avg_win = (sum(wins, Decimal(0)) / Decimal(len(wins))) if wins else None
        avg_loss = (sum(losses, Decimal(0)) / Decimal(len(losses))) if losses else None
        gw = sum(wins, Decimal(0))
        gl = abs(sum(losses, Decimal(0)))
        pf = (gw / gl) if gl > 0 else None
        expectancy = net_pnl / Decimal(n)

        eq = start_cap
        peak = start_cap
        max_dd = Decimal(0)
        curve: list[dict[str, str]] = []
        by_und: dict[str, dict[str, Any]] = {}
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
                t.underlying_symbol, {"trades": 0, "wins": 0, "net_pnl": Decimal(0)}
            )
            bucket["trades"] += 1
            if t.net_pnl > 0:
                bucket["wins"] += 1
            bucket["net_pnl"] += t.net_pnl

            by_reason[t.exit_reason] = by_reason.get(t.exit_reason, 0) + 1

        by_und_out = {
            sym: {
                "trades": b["trades"],
                "win_rate": f"{(b['wins'] / b['trades'] * 100):.1f}",
                "net_pnl": f"{b['net_pnl']:.2f}",
            }
            for sym, b in by_und.items()
        }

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
        )
