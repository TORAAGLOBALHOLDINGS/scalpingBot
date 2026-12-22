"""Automatic post-trade journaling (Spot, Gold XAU/USD, and Options), MFE/MAE & slippage
computation strictly from stored market data, advisory ``TradeReviewAgent`` execution, and
per-agent net-of-AI-cost performance analytics.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.agents.orchestrator import AgentOrchestrator
from scalper.ai_providers.schemas import TradeReviewContext
from scalper.core.audit import record_audit
from scalper.core.money import plain, quantize_db
from scalper.db.models import Bot, Order, Position, Trade
from scalper.db.models.ai_agents import (
    AIAgent,
    AIAgentRun,
    AITradeDecision,
    AITradeReview,
    AIUsageRecord,
    TradeJournalEntry,
)
from scalper.db.models.identity import User
from scalper.db.models.market import Candle as DbCandle
from scalper.options.persistence.models import (
    OptionsFill,
    OptionsMarketQuote,
    OptionsOrder,
    OptionsTrade,
)

JournalDomain = Literal["gold", "spot", "options"]


def compute_spot_excursions(
    *,
    entry_price: Decimal,
    quantity: Decimal,
    side: str,
    highs: Sequence[Decimal],
    lows: Sequence[Decimal],
) -> tuple[Decimal | None, Decimal | None]:
    """Compute MFE and MAE in quote currency strictly from stored candle highs/lows.

    Returns ``(None, None)`` when no stored bars cover the trade window (never fabricates).
    """
    if not highs or not lows or entry_price <= Decimal(0) or quantity <= Decimal(0):
        return None, None
    max_high = max(highs)
    min_low = min(lows)
    if side.lower() == "sell":
        mfe = max(Decimal(0), quantize_db((entry_price - min_low) * quantity))
        mae = max(Decimal(0), quantize_db((max_high - entry_price) * quantity))
    else:
        mfe = max(Decimal(0), quantize_db((max_high - entry_price) * quantity))
        mae = max(Decimal(0), quantize_db((entry_price - min_low) * quantity))
    return mfe, mae


def compute_options_excursions(
    *,
    entry_price: Decimal,
    contracts: int,
    multiplier: int,
    bids: Sequence[Decimal],
) -> tuple[Decimal | None, Decimal | None]:
    """Compute long-option MFE and MAE in USD strictly from stored executable ``bid`` quotes."""
    if not bids or entry_price <= Decimal(0) or contracts <= 0 or multiplier <= 0:
        return None, None
    mult_qty = Decimal(contracts) * Decimal(multiplier)
    max_bid = max(bids)
    min_bid = min(bids)
    mfe = max(Decimal(0), quantize_db((max_bid - entry_price) * mult_qty))
    mae = max(Decimal(0), quantize_db((entry_price - min_bid) * mult_qty))
    return mfe, mae


def compute_entry_slippage_bps(
    expected_price: Decimal | None,
    fill_price: Decimal | None,
    *,
    side: str = "buy",
) -> Decimal | None:
    """Signed unfavorable entry slippage in basis points (positive = worse fill than reference)."""
    if (
        expected_price is None
        or fill_price is None
        or expected_price <= Decimal(0)
        or fill_price <= Decimal(0)
    ):
        return None
    if side.lower() == "sell":
        raw = (expected_price - fill_price) / expected_price * Decimal(10000)
    else:
        raw = (fill_price - expected_price) / expected_price * Decimal(10000)
    return raw.quantize(Decimal("0.01"))


@dataclass(frozen=True, slots=True)
class AgentPerformanceRow:
    agent_id: uuid.UUID | None
    agent_name: str
    agent_type: str
    provider: str
    model: str
    operating_mode: str
    runs_count: int
    succeeded_runs: int
    failed_runs: int
    avg_latency_ms: float
    total_tokens: int
    proposals_count: int
    risk_approved_count: int
    risk_approval_rate: Decimal
    closed_trades: int
    wins: int
    losses: int
    breakevens: int
    win_rate: Decimal
    gross_pnl_usd: Decimal
    trading_fees_usd: Decimal
    net_trading_pnl_usd: Decimal
    ai_api_cost_usd: Decimal
    net_pnl_after_ai_costs_usd: Decimal

    def to_json(self) -> dict[str, Any]:
        return {
            "agent_id": str(self.agent_id) if self.agent_id is not None else None,
            "agent_name": self.agent_name,
            "agent_type": self.agent_type,
            "provider": self.provider,
            "model": self.model,
            "operating_mode": self.operating_mode,
            "runs_count": self.runs_count,
            "succeeded_runs": self.succeeded_runs,
            "failed_runs": self.failed_runs,
            "avg_latency_ms": round(self.avg_latency_ms, 2),
            "total_tokens": self.total_tokens,
            "proposals_count": self.proposals_count,
            "risk_approved_count": self.risk_approved_count,
            "risk_approval_rate": plain(self.risk_approval_rate),
            "closed_trades": self.closed_trades,
            "wins": self.wins,
            "losses": self.losses,
            "breakevens": self.breakevens,
            "win_rate": plain(self.win_rate),
            "gross_pnl_usd": plain(self.gross_pnl_usd),
            "trading_fees_usd": plain(self.trading_fees_usd),
            "net_trading_pnl_usd": plain(self.net_trading_pnl_usd),
            "ai_api_cost_usd": plain(self.ai_api_cost_usd),
            "net_pnl_after_ai_costs_usd": plain(self.net_pnl_after_ai_costs_usd),
        }


@dataclass(frozen=True, slots=True)
class AgentPerformanceReport:
    total_journaled_trades: int
    total_ai_attributed_trades: int
    total_non_ai_trades: int
    total_trading_net_pnl_usd: Decimal
    total_ai_spend_usd: Decimal
    net_platform_pnl_after_ai_usd: Decimal
    agents: list[AgentPerformanceRow]
    non_ai_baseline: AgentPerformanceRow


class TradeJournalService:
    """Idempotently synchronizes closed Spot, Gold, and Options trades into ``TradeJournalEntry``
    and orchestrates advisory post-trade AI reviews.
    """

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _load_spot_window_candles(
        self,
        *,
        symbol: str,
        entry_time: datetime,
        exit_time: datetime,
    ) -> list[DbCandle]:
        rows = list(
            (
                await self.db.execute(
                    select(DbCandle)
                    .where(
                        DbCandle.symbol == symbol,
                        DbCandle.close_time >= entry_time,
                        DbCandle.open_time <= exit_time,
                    )
                    .order_by(DbCandle.open_time.asc())
                    .limit(2000)
                )
            ).scalars()
        )
        one_min = [r for r in rows if r.interval == "1m"]
        return one_min if one_min else rows

    async def _load_options_window_quotes(
        self,
        *,
        occ_symbol: str,
        opened_at: datetime,
        closed_at: datetime,
    ) -> list[OptionsMarketQuote]:
        return list(
            (
                await self.db.execute(
                    select(OptionsMarketQuote)
                    .where(
                        OptionsMarketQuote.occ_symbol == occ_symbol,
                        OptionsMarketQuote.ts >= opened_at,
                        OptionsMarketQuote.ts <= closed_at,
                    )
                    .order_by(OptionsMarketQuote.ts.asc())
                    .limit(2000)
                )
            ).scalars()
        )

    def _match_decision(
        self,
        *,
        domain: str,
        symbol: str,
        entry_order_id: uuid.UUID | None,
        entry_time: datetime,
        decisions_by_order: dict[str, AITradeDecision],
        approved_decisions: Sequence[AITradeDecision],
        contract_identifier: str | None = None,
    ) -> AITradeDecision | None:
        if entry_order_id is not None:
            direct = decisions_by_order.get(str(entry_order_id))
            if direct is not None:
                return direct
        window_start = entry_time - timedelta(minutes=15)
        candidates: list[AITradeDecision] = []
        for dec in approved_decisions:
            if dec.domain != domain:
                continue
            if contract_identifier is not None:
                if dec.contract_identifier != contract_identifier:
                    continue
            elif dec.symbol != symbol:
                continue
            created = (
                dec.created_at.astimezone(UTC)
                if dec.created_at.tzinfo
                else dec.created_at.replace(tzinfo=UTC)
            )
            if window_start <= created <= entry_time + timedelta(seconds=5):
                candidates.append(dec)
        if not candidates:
            return None
        return max(candidates, key=lambda d: d.created_at)

    async def sync_user_trade_journal(
        self,
        user: User,
        *,
        max_source_trades: int = 300,
    ) -> None:
        """Synchronize closed ``trades`` and ``options_trades`` into ``trade_journal_entries``."""
        existing_rows = list(
            (
                await self.db.execute(
                    select(TradeJournalEntry).where(TradeJournalEntry.user_id == user.id)
                )
            ).scalars()
        )
        existing_map: dict[tuple[str, str], TradeJournalEntry] = {
            (row.domain, row.trade_ref_id): row for row in existing_rows
        }

        reviews = list(
            (
                await self.db.execute(select(AITradeReview).where(AITradeReview.user_id == user.id))
            ).scalars()
        )
        review_map: dict[tuple[str, str], AITradeReview] = {
            (rev.domain, rev.trade_ref_id): rev for rev in reviews
        }

        decisions = list(
            (
                await self.db.execute(
                    select(AITradeDecision)
                    .where(AITradeDecision.user_id == user.id)
                    .order_by(desc(AITradeDecision.created_at))
                    .limit(1000)
                )
            ).scalars()
        )
        decisions_by_order: dict[str, AITradeDecision] = {
            dec.executed_order_id: dec for dec in decisions if dec.executed_order_id is not None
        }
        approved_decisions = [
            dec for dec in decisions if dec.approval_status in {"executed", "approved"}
        ]
        run_ids = [dec.run_id for dec in decisions if dec.run_id is not None]
        runs_by_id: dict[uuid.UUID, AIAgentRun] = {}
        if run_ids:
            run_rows = list(
                (
                    await self.db.execute(
                        select(AIAgentRun).where(
                            AIAgentRun.user_id == user.id,
                            AIAgentRun.id.in_(run_ids),
                        )
                    )
                ).scalars()
            )
            runs_by_id = {r.id: r for r in run_rows}

        # 1. Spot & Gold trades
        spot_trades = list(
            (
                await self.db.execute(
                    select(Trade)
                    .join(Bot, Bot.id == Trade.bot_id)
                    .where(Bot.user_id == user.id)
                    .order_by(desc(Trade.exit_time))
                    .limit(max_source_trades)
                )
            ).scalars()
        )
        entry_order_ids = [t.entry_order_id for t in spot_trades if t.entry_order_id is not None]
        orders_by_id: dict[uuid.UUID, Order] = {}
        if entry_order_ids:
            ord_rows = list(
                (
                    await self.db.execute(select(Order).where(Order.id.in_(entry_order_ids)))
                ).scalars()
            )
            orders_by_id = {o.id: o for o in ord_rows}

        pos_ids = [t.position_id for t in spot_trades]
        pos_by_id: dict[uuid.UUID, Position] = {}
        if pos_ids:
            pos_rows = list(
                (await self.db.execute(select(Position).where(Position.id.in_(pos_ids)))).scalars()
            )
            pos_by_id = {p.id: p for p in pos_rows}

        for tr in spot_trades:
            domain: str = "gold" if tr.symbol == "XAU/USD" else "spot"
            ref_id = str(tr.id)
            rev = review_map.get((domain, ref_id))
            existing = existing_map.get((domain, ref_id))
            if existing is not None:
                if existing.review_id is None and rev is not None:
                    existing.review_id = rev.id
                if existing.mfe_quote is None or existing.mae_quote is None:
                    bars = await self._load_spot_window_candles(
                        symbol=tr.symbol,
                        entry_time=tr.entry_time,
                        exit_time=tr.exit_time,
                    )
                    if bars:
                        mfe_q, mae_q = compute_spot_excursions(
                            entry_price=tr.entry_price,
                            quantity=tr.quantity,
                            side=existing.side,
                            highs=[b.high for b in bars],
                            lows=[b.low for b in bars],
                        )
                        existing.mfe_quote = mfe_q
                        existing.mae_quote = mae_q
                        existing.data_quality = {
                            **dict(existing.data_quality or {}),
                            "excursion_source": "stored_ohlcv_candles",
                            "bars_sampled": len(bars),
                        }
                continue

            entry_ord = orders_by_id.get(tr.entry_order_id) if tr.entry_order_id else None
            pos_row = pos_by_id.get(tr.position_id)
            side = entry_ord.side.value if entry_ord is not None else "buy"
            slip_bps = (
                compute_entry_slippage_bps(
                    entry_ord.expected_price,
                    entry_ord.avg_fill_price or tr.entry_price,
                    side=side,
                )
                if entry_ord is not None
                else None
            )
            bars = await self._load_spot_window_candles(
                symbol=tr.symbol,
                entry_time=tr.entry_time,
                exit_time=tr.exit_time,
            )
            mfe_q, mae_q = compute_spot_excursions(
                entry_price=tr.entry_price,
                quantity=tr.quantity,
                side=side,
                highs=[b.high for b in bars],
                lows=[b.low for b in bars],
            )
            dec = self._match_decision(
                domain=domain,
                symbol=tr.symbol,
                entry_order_id=tr.entry_order_id,
                entry_time=tr.entry_time,
                decisions_by_order=decisions_by_order,
                approved_decisions=approved_decisions,
            )
            linked_run = runs_by_id.get(dec.run_id) if dec and dec.run_id else None

            stop_loss = (
                dec.stop_loss
                if dec is not None and dec.stop_loss is not None
                else (pos_row.stop_price if pos_row is not None else None)
            )
            take_profit = (
                dec.take_profit
                if dec is not None and dec.take_profit is not None
                else (pos_row.take_profit_price if pos_row is not None else None)
            )
            quality: dict[str, Any] = {
                "excursion_source": (
                    "stored_ohlcv_candles" if bars else "unavailable_no_stored_candles"
                ),
                "bars_sampled": len(bars),
                "slippage_source": (
                    "order_expected_vs_avg_fill"
                    if slip_bps is not None
                    else "unavailable_no_expected_price"
                ),
            }
            new_entry = TradeJournalEntry(
                user_id=user.id,
                domain=domain,
                trade_ref_id=ref_id,
                symbol=tr.symbol,
                strategy_code=tr.strategy_code,
                trading_mode=tr.mode.value,
                agent_id=dec.agent_id if dec is not None else None,
                decision_id=dec.id if dec is not None else None,
                review_id=rev.id if rev is not None else None,
                provider=linked_run.provider if linked_run is not None else None,
                model=linked_run.model if linked_run is not None else None,
                side=side,
                entry_time=tr.entry_time,
                exit_time=tr.exit_time,
                entry_price=quantize_db(tr.entry_price),
                exit_price=quantize_db(tr.exit_price),
                quantity=quantize_db(tr.quantity),
                stop_loss=quantize_db(stop_loss) if stop_loss is not None else None,
                take_profit=quantize_db(take_profit) if take_profit is not None else None,
                fees=quantize_db(tr.fees_quote),
                gross_pnl=quantize_db(tr.gross_pnl),
                net_pnl=quantize_db(tr.net_pnl),
                return_pct=quantize_db(tr.return_pct),
                outcome=tr.outcome.value,
                exit_reason=tr.exit_reason.value,
                mfe_quote=mfe_q,
                mae_quote=mae_q,
                slippage_bps=slip_bps,
                market_regime=dec.market_regime if dec is not None else None,
                entry_reasoning=list(dec.reasoning) if dec is not None else [],
                ai_recommendation=dict(dec.decision_payload) if dec is not None else {},
                risk_assessment=dict(dec.risk_assessment) if dec is not None else {},
                data_quality=quality,
                notes=None,
            )
            self.db.add(new_entry)
            existing_map[(domain, ref_id)] = new_entry

        # 2. Isolated Options domain trades
        opt_trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade)
                    .where(OptionsTrade.user_id == user.id)
                    .order_by(desc(OptionsTrade.closed_at))
                    .limit(max_source_trades)
                )
            ).scalars()
        )
        opt_order_ids = [ot.entry_order_id for ot in opt_trades if ot.entry_order_id is not None]
        opt_orders_by_id: dict[uuid.UUID, OptionsOrder] = {}
        opt_fills_by_order: dict[uuid.UUID, list[OptionsFill]] = {}
        if opt_order_ids:
            o_rows = list(
                (
                    await self.db.execute(
                        select(OptionsOrder).where(
                            OptionsOrder.user_id == user.id,
                            OptionsOrder.id.in_(opt_order_ids),
                        )
                    )
                ).scalars()
            )
            opt_orders_by_id = {o.id: o for o in o_rows}
            f_rows = list(
                (
                    await self.db.execute(
                        select(OptionsFill).where(
                            OptionsFill.user_id == user.id,
                            OptionsFill.order_id.in_(opt_order_ids),
                        )
                    )
                ).scalars()
            )
            for fl in f_rows:
                opt_fills_by_order.setdefault(fl.order_id, []).append(fl)

        for ot in opt_trades:
            ref_id = str(ot.id)
            rev = review_map.get(("options", ref_id))
            existing = existing_map.get(("options", ref_id))
            if existing is not None:
                if existing.review_id is None and rev is not None:
                    existing.review_id = rev.id
                if existing.mfe_quote is None or existing.mae_quote is None:
                    quotes = await self._load_options_window_quotes(
                        occ_symbol=ot.occ_symbol,
                        opened_at=ot.opened_at,
                        closed_at=ot.closed_at,
                    )
                    if quotes:
                        mfe_q, mae_q = compute_options_excursions(
                            entry_price=ot.entry_price,
                            contracts=ot.quantity,
                            multiplier=ot.multiplier,
                            bids=[q.bid for q in quotes],
                        )
                        existing.mfe_quote = mfe_q
                        existing.mae_quote = mae_q
                        existing.data_quality = {
                            **dict(existing.data_quality or {}),
                            "excursion_source": "stored_options_bid_quotes",
                            "quotes_sampled": len(quotes),
                        }
                continue

            quotes = await self._load_options_window_quotes(
                occ_symbol=ot.occ_symbol,
                opened_at=ot.opened_at,
                closed_at=ot.closed_at,
            )
            mfe_q, mae_q = compute_options_excursions(
                entry_price=ot.entry_price,
                contracts=ot.quantity,
                multiplier=ot.multiplier,
                bids=[q.bid for q in quotes],
            )
            opt_ord = opt_orders_by_id.get(ot.entry_order_id) if ot.entry_order_id else None
            fills = opt_fills_by_order.get(ot.entry_order_id, []) if ot.entry_order_id else []
            slip_bps = None
            total_notional = ot.entry_price * Decimal(ot.multiplier) * Decimal(ot.quantity)
            if fills and total_notional > Decimal(0):
                slip_usd = sum((f.slippage for f in fills), Decimal(0))
                slip_bps = (slip_usd / total_notional * Decimal(10000)).quantize(Decimal("0.01"))
            elif opt_ord is not None and opt_ord.limit_price is not None:
                slip_bps = compute_entry_slippage_bps(
                    opt_ord.limit_price, ot.entry_price, side="buy"
                )

            dec = self._match_decision(
                domain="options",
                symbol=ot.underlying_symbol,
                entry_order_id=ot.entry_order_id,
                entry_time=ot.opened_at,
                decisions_by_order=decisions_by_order,
                approved_decisions=approved_decisions,
                contract_identifier=ot.occ_symbol,
            )
            linked_run = runs_by_id.get(dec.run_id) if dec and dec.run_id else None
            outcome_str = (
                "win"
                if ot.net_pnl > Decimal(0)
                else ("loss" if ot.net_pnl < Decimal(0) else "breakeven")
            )
            opt_quality: dict[str, Any] = {
                "excursion_source": (
                    "stored_options_bid_quotes" if quotes else "unavailable_no_stored_option_quotes"
                ),
                "quotes_sampled": len(quotes),
                "underlying_symbol": ot.underlying_symbol,
                "option_right": ot.option_right.value,
                "strike": plain(ot.strike),
                "expiration_date": ot.expiration_date.isoformat(),
                "multiplier": ot.multiplier,
            }
            new_opt_entry = TradeJournalEntry(
                user_id=user.id,
                domain="options",
                trade_ref_id=ref_id,
                symbol=ot.occ_symbol,
                strategy_code=dec.strategy_name if dec is not None else "options_single_leg",
                trading_mode=ot.trading_mode.value,
                agent_id=dec.agent_id if dec is not None else None,
                decision_id=dec.id if dec is not None else None,
                review_id=rev.id if rev is not None else None,
                provider=linked_run.provider if linked_run is not None else None,
                model=linked_run.model if linked_run is not None else None,
                side="buy",
                entry_time=ot.opened_at,
                exit_time=ot.closed_at,
                entry_price=quantize_db(ot.entry_price),
                exit_price=quantize_db(ot.exit_price),
                quantity=Decimal(ot.quantity),
                stop_loss=quantize_db(dec.stop_loss) if dec and dec.stop_loss else None,
                take_profit=quantize_db(dec.take_profit) if dec and dec.take_profit else None,
                fees=quantize_db(ot.total_fees),
                gross_pnl=quantize_db(ot.gross_pnl),
                net_pnl=quantize_db(ot.net_pnl),
                return_pct=quantize_db(ot.return_pct),
                outcome=outcome_str,
                exit_reason=ot.exit_reason,
                mfe_quote=mfe_q,
                mae_quote=mae_q,
                slippage_bps=slip_bps,
                market_regime=dec.market_regime if dec is not None else None,
                entry_reasoning=list(dec.reasoning) if dec is not None else [],
                ai_recommendation=dict(dec.decision_payload) if dec is not None else {},
                risk_assessment=dict(dec.risk_assessment) if dec is not None else {},
                data_quality=opt_quality,
                notes=None,
            )
            self.db.add(new_opt_entry)
            existing_map[("options", ref_id)] = new_opt_entry

        await self.db.flush()

    async def list_entries(
        self,
        user: User,
        *,
        domain: str | None = None,
        symbol: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
        sync: bool = True,
    ) -> list[tuple[TradeJournalEntry, AITradeReview | None]]:
        if sync:
            await self.sync_user_trade_journal(user)
        stmt = (
            select(TradeJournalEntry)
            .where(TradeJournalEntry.user_id == user.id)
            .order_by(desc(TradeJournalEntry.exit_time))
            .limit(limit)
        )
        if domain:
            stmt = stmt.where(TradeJournalEntry.domain == domain)
        if symbol:
            norm = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
            stmt = stmt.where(TradeJournalEntry.symbol == norm)
        if outcome:
            stmt = stmt.where(TradeJournalEntry.outcome == outcome.lower())
        entries = list((await self.db.execute(stmt)).scalars())
        review_ids = [e.review_id for e in entries if e.review_id is not None]
        rev_map: dict[uuid.UUID, AITradeReview] = {}
        if review_ids:
            revs = list(
                (
                    await self.db.execute(
                        select(AITradeReview).where(
                            AITradeReview.user_id == user.id,
                            AITradeReview.id.in_(review_ids),
                        )
                    )
                ).scalars()
            )
            rev_map = {r.id: r for r in revs}
        return [(e, rev_map.get(e.review_id) if e.review_id else None) for e in entries]

    async def get_entry(
        self, user: User, entry_id: uuid.UUID
    ) -> tuple[TradeJournalEntry, AITradeReview | None]:
        entry = (
            await self.db.execute(
                select(TradeJournalEntry).where(
                    TradeJournalEntry.id == entry_id,
                    TradeJournalEntry.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if entry is None:
            raise LookupError("Trade journal entry not found")
        rev = None
        if entry.review_id is not None:
            rev = (
                await self.db.execute(
                    select(AITradeReview).where(
                        AITradeReview.id == entry.review_id,
                        AITradeReview.user_id == user.id,
                    )
                )
            ).scalar_one_or_none()
        return entry, rev

    async def update_notes(
        self,
        user: User,
        entry_id: uuid.UUID,
        *,
        notes: str | None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> tuple[TradeJournalEntry, AITradeReview | None]:
        entry, rev = await self.get_entry(user, entry_id)
        cleaned = notes.strip() if notes is not None else None
        entry.notes = cleaned if cleaned else None
        record_audit(
            self.db,
            action="trade_journal_notes_updated",
            user_id=user.id,
            entity_type="trade_journal_entry",
            entity_id=entry.id,
            ip_address=ip_address,
            request_id=request_id,
            details={"domain": entry.domain, "symbol": entry.symbol},
        )
        await self.db.flush()
        return entry, rev

    async def _resolve_review_agent(
        self,
        user: User,
        orchestrator: AgentOrchestrator,
        *,
        agent_id: uuid.UUID | None,
    ) -> AIAgent:
        if agent_id is not None:
            chosen = await orchestrator.get_agent(user, agent_id)
            if chosen.agent_type != "trade_review":
                raise ValueError(
                    f"Agent {chosen.name!r} has type {chosen.agent_type!r}; "
                    "expected 'trade_review'."
                )
            return chosen

        existing = list(await orchestrator.list_agents(user, agent_type="trade_review"))
        if existing:
            enabled = [a for a in existing if a.enabled]
            return enabled[0] if enabled else existing[0]

        settings = await orchestrator.provider_service.get_or_create_settings(user)
        default_model = settings.default_model or (
            "gpt-4o-mini" if settings.default_provider == "openai" else "gemini-2.5-flash"
        )
        return await orchestrator.create_agent(
            user,
            name="Post-Trade Review & Coaching Agent",
            agent_type="trade_review",
            provider=settings.default_provider,
            model=default_model,
            operating_mode="analysis_only",
            description=(
                "Advisory post-trade evaluator for completed Gold, Spot, and Options trades."
            ),
            supported_instruments=["XAU/USD", "BTC/USD", "SPY", "QQQ", "IWM"],
            supported_timeframes=["5m"],
            enabled=True,
        )

    async def generate_review(
        self,
        user: User,
        entry_id: uuid.UUID,
        orchestrator: AgentOrchestrator,
        *,
        agent_id: uuid.UUID | None = None,
        now: datetime | None = None,
    ) -> tuple[TradeJournalEntry, AITradeReview, AIAgentRun]:
        """Run ``TradeReviewAgent`` on a journaled trade (advisory only; never mutates params)."""
        entry, _ = await self.get_entry(user, entry_id)
        review_agent = await self._resolve_review_agent(user, orchestrator, agent_id=agent_id)
        domain_lit: JournalDomain = (
            "gold"
            if entry.domain == "gold"
            else ("options" if entry.domain == "options" else "spot")
        )
        rev_ctx = TradeReviewContext(
            trade_id=entry.trade_ref_id,
            domain=domain_lit,
            symbol=entry.symbol,
            strategy=entry.strategy_code,
            market_regime_at_entry=entry.market_regime or "unknown",
            side_or_action=entry.side,
            entry_time=entry.entry_time,
            exit_time=entry.exit_time,
            entry_price=entry.entry_price,
            exit_price=entry.exit_price,
            quantity=entry.quantity,
            stop_loss=entry.stop_loss,
            take_profit=entry.take_profit,
            gross_pnl_usd=entry.gross_pnl,
            fees_usd=max(Decimal(0), entry.fees),
            net_pnl_usd=entry.net_pnl,
            mfe_usd=entry.mfe_quote,
            mae_usd=entry.mae_quote,
            slippage_bps=entry.slippage_bps,
            entry_reasoning=[str(x) for x in (entry.entry_reasoning or [])],
            exit_reason=entry.exit_reason,
        )
        outcome = await orchestrator.run_agent_analysis(
            user,
            review_agent.id,
            symbol=entry.symbol,
            trigger_type="manual",
            trade_review_override=rev_ctx,
            now=now,
        )
        if outcome.review is None:
            raise RuntimeError("TradeReviewAgent completed without producing an AITradeReview.")
        entry.review_id = outcome.review.id
        await self.db.flush()
        return entry, outcome.review, outcome.run

    async def compute_agent_performance(self, user: User) -> AgentPerformanceReport:
        """Aggregate trading & AI API spend performance per agent vs non-AI baseline."""
        await self.sync_user_trade_journal(user)
        agents = list(
            (
                await self.db.execute(
                    select(AIAgent)
                    .where(AIAgent.user_id == user.id)
                    .order_by(AIAgent.created_at.asc())
                )
            ).scalars()
        )
        runs = list(
            (
                await self.db.execute(select(AIAgentRun).where(AIAgentRun.user_id == user.id))
            ).scalars()
        )
        decisions = list(
            (
                await self.db.execute(
                    select(AITradeDecision).where(AITradeDecision.user_id == user.id)
                )
            ).scalars()
        )
        entries = list(
            (
                await self.db.execute(
                    select(TradeJournalEntry).where(TradeJournalEntry.user_id == user.id)
                )
            ).scalars()
        )
        usage_by_agent_rows = list(
            (
                await self.db.execute(
                    select(
                        AIUsageRecord.agent_id,
                        func.coalesce(func.sum(AIUsageRecord.estimated_cost_usd), Decimal(0)),
                        func.coalesce(func.sum(AIUsageRecord.total_tokens), 0),
                    )
                    .where(AIUsageRecord.user_id == user.id)
                    .group_by(AIUsageRecord.agent_id)
                )
            ).all()
        )
        cost_by_agent: dict[uuid.UUID | None, Decimal] = {}
        tokens_by_agent: dict[uuid.UUID | None, int] = {}
        total_ai_spend = Decimal(0)
        for aid, cost_sum, tok_sum in usage_by_agent_rows:
            c_dec = quantize_db(Decimal(str(cost_sum)))
            cost_by_agent[aid] = c_dec
            tokens_by_agent[aid] = int(tok_sum or 0)
            total_ai_spend = quantize_db(total_ai_spend + c_dec)

        def _build_row(
            *,
            aid: uuid.UUID | None,
            name: str,
            atype: str,
            provider: str,
            model: str,
            mode: str,
            a_runs: list[AIAgentRun],
            a_decs: list[AITradeDecision],
            a_trades: list[TradeJournalEntry],
            ai_cost: Decimal,
            tok_total: int,
        ) -> AgentPerformanceRow:
            succ = [r for r in a_runs if r.status == "succeeded"]
            fail = [r for r in a_runs if r.status != "succeeded"]
            avg_lat = sum(r.latency_ms for r in succ) / len(succ) if succ else 0.0
            actionable_decs = [d for d in a_decs if d.approval_status != "non_actionable"]
            approved_decs = [d for d in actionable_decs if d.risk_approved]
            appr_rate = (
                quantize_db(Decimal(len(approved_decs)) / Decimal(len(actionable_decs)))
                if actionable_decs
                else Decimal(0)
            )
            n_tr = len(a_trades)
            wins = sum(1 for t in a_trades if t.outcome == "win")
            losses = sum(1 for t in a_trades if t.outcome == "loss")
            bes = n_tr - wins - losses
            w_rate = quantize_db(Decimal(wins) / Decimal(n_tr)) if n_tr > 0 else Decimal(0)
            gross = quantize_db(sum((t.gross_pnl for t in a_trades), Decimal(0)))
            fees = quantize_db(sum((t.fees for t in a_trades), Decimal(0)))
            net_tr = quantize_db(sum((t.net_pnl for t in a_trades), Decimal(0)))
            return AgentPerformanceRow(
                agent_id=aid,
                agent_name=name,
                agent_type=atype,
                provider=provider,
                model=model,
                operating_mode=mode,
                runs_count=len(a_runs),
                succeeded_runs=len(succ),
                failed_runs=len(fail),
                avg_latency_ms=avg_lat,
                total_tokens=tok_total,
                proposals_count=len(actionable_decs),
                risk_approved_count=len(approved_decs),
                risk_approval_rate=appr_rate,
                closed_trades=n_tr,
                wins=wins,
                losses=losses,
                breakevens=bes,
                win_rate=w_rate,
                gross_pnl_usd=gross,
                trading_fees_usd=fees,
                net_trading_pnl_usd=net_tr,
                ai_api_cost_usd=ai_cost,
                net_pnl_after_ai_costs_usd=quantize_db(net_tr - ai_cost),
            )

        agent_rows: list[AgentPerformanceRow] = []
        for ag in agents:
            ag_runs = [r for r in runs if r.agent_id == ag.id]
            ag_decs = [d for d in decisions if d.agent_id == ag.id]
            ag_trades = [t for t in entries if t.agent_id == ag.id]
            ag_cost = cost_by_agent.get(
                ag.id,
                quantize_db(sum((r.estimated_cost_usd for r in ag_runs), Decimal(0))),
            )
            ag_toks = tokens_by_agent.get(
                ag.id,
                sum(r.prompt_tokens + r.completion_tokens for r in ag_runs),
            )
            agent_rows.append(
                _build_row(
                    aid=ag.id,
                    name=ag.name,
                    atype=ag.agent_type,
                    provider=ag.provider,
                    model=ag.model,
                    mode=ag.operating_mode,
                    a_runs=ag_runs,
                    a_decs=ag_decs,
                    a_trades=ag_trades,
                    ai_cost=ag_cost,
                    tok_total=ag_toks,
                )
            )

        non_ai_trades = [t for t in entries if t.agent_id is None]
        baseline_row = _build_row(
            aid=None,
            name="Deterministic Strategies (Without AI Agent)",
            atype="deterministic_baseline",
            provider="none",
            model="deterministic_rules",
            mode="paper_or_live",
            a_runs=[],
            a_decs=[],
            a_trades=non_ai_trades,
            ai_cost=Decimal(0),
            tok_total=0,
        )

        total_tr_net = quantize_db(sum((t.net_pnl for t in entries), Decimal(0)))
        ai_tr_count = len(entries) - len(non_ai_trades)
        return AgentPerformanceReport(
            total_journaled_trades=len(entries),
            total_ai_attributed_trades=ai_tr_count,
            total_non_ai_trades=len(non_ai_trades),
            total_trading_net_pnl_usd=total_tr_net,
            total_ai_spend_usd=total_ai_spend,
            net_platform_pnl_after_ai_usd=quantize_db(total_tr_net - total_ai_spend),
            agents=agent_rows,
            non_ai_baseline=baseline_row,
        )
