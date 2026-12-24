"""Independent deterministic Risk Management Engine for AI Trading Agent proposals.

Invariants:
1. The LLM can NEVER bypass or override these risk controls.
2. Risk-to-reward ratio, position size, notional exposure, transaction fees, and remaining
   daily risk budget are recomputed deterministically from live market quotes & ledger state.
3. Global account-level risk limits stored in ``user.preferences["agent_global_risk_limits"]``
   always cap (take the stricter minimum of) per-agent ``risk_config`` limits.
4. Gold/Spot risk profiles are strictly separated from ``scalper.options`` risk profiles.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.agents.context_builder import LiveQuoteSnapshot
from scalper.ai_providers.schemas import DecisionAction, TradeDecisionOutput
from scalper.core.money import quantize_db
from scalper.db.models import (
    Bot,
    ExchangeAccount,
    ExchangeBalanceSnapshot,
    Order,
    PaperSession,
    Position,
    Trade,
)
from scalper.db.models.ai_agents import AITradeDecision
from scalper.db.models.identity import User
from scalper.domain.enums import (
    ExchangeAccountStatus,
    PositionStatus,
    RunStatus,
    TradeOutcome,
    TradingMode,
)
from scalper.exchanges.base import ProductRules
from scalper.execution.state_machine import OPEN_STATES
from scalper.indicators.market_structure import GOLD_HOURS, classify_gold_session
from scalper.instruments.registry import get_instrument_registry
from scalper.paper.session import PaperWallet
from scalper.risk import kill_switch as ks


class GoldAgentRiskProfile(BaseModel):
    """Deterministic risk parameters for Gold (``XAU/USD``) and Spot AI Trading Agents."""

    model_config = ConfigDict(extra="ignore")

    starting_equity_usd: Decimal = Field(default=Decimal("10000"), gt=0)
    max_risk_per_trade_pct: Decimal = Field(default=Decimal("1.0"), gt=0, le=Decimal("25"))
    max_risk_per_trade_usd: Decimal = Field(default=Decimal("100"), gt=0)
    max_daily_loss_usd: Decimal = Field(default=Decimal("250"), gt=0)
    max_weekly_loss_usd: Decimal = Field(default=Decimal("600"), gt=0)
    max_drawdown_pct: Decimal = Field(default=Decimal("8.0"), gt=0, le=Decimal("100"))
    max_open_positions: int = Field(default=1, ge=1, le=20)
    max_position_size_base: Decimal = Field(default=Decimal("5.0"), gt=0)
    max_position_notional_usd: Decimal = Field(default=Decimal("15000"), gt=0)
    max_trades_per_day: int = Field(default=8, ge=1, le=200)
    max_consecutive_losses: int = Field(default=3, ge=1, le=25)
    max_spread_bps: Decimal = Field(default=Decimal("25.0"), gt=0, le=Decimal("500"))
    min_risk_reward_ratio: Decimal = Field(default=Decimal("1.5"), gt=0, le=Decimal("20"))
    min_available_buying_power_usd: Decimal = Field(default=Decimal("50"), ge=0)
    max_instrument_exposure_usd: Decimal = Field(default=Decimal("15000"), gt=0)
    max_strategy_exposure_usd: Decimal = Field(default=Decimal("15000"), gt=0)
    allowed_sessions: list[str] = Field(
        default_factory=lambda: [
            "asian",
            "london",
            "london_ny_overlap",
            "new_york",
            "rollover_off_hours",
            "regular",
        ]
    )
    block_during_high_impact_macro: bool = True
    max_data_age_seconds: float = Field(default=180.0, gt=0, le=3600.0)
    cooldown_minutes_after_loss: int = Field(default=15, ge=0, le=1440)
    commission_bps: Decimal = Field(default=Decimal("1.0"), ge=0, le=Decimal("100"))
    max_entry_price_drift_pct: Decimal = Field(default=Decimal("0.35"), gt=0, le=Decimal("5.0"))
    allow_short_entries: bool = False

    def merge_global_overrides(self, global_raw: dict[str, Any] | None) -> GoldAgentRiskProfile:
        """Apply stricter global user-level overrides over per-agent risk configs."""
        if not global_raw:
            return self
        g = GoldAgentRiskProfile.model_validate(global_raw)
        return GoldAgentRiskProfile(
            starting_equity_usd=self.starting_equity_usd,
            max_risk_per_trade_pct=min(self.max_risk_per_trade_pct, g.max_risk_per_trade_pct),
            max_risk_per_trade_usd=min(self.max_risk_per_trade_usd, g.max_risk_per_trade_usd),
            max_daily_loss_usd=min(self.max_daily_loss_usd, g.max_daily_loss_usd),
            max_weekly_loss_usd=min(self.max_weekly_loss_usd, g.max_weekly_loss_usd),
            max_drawdown_pct=min(self.max_drawdown_pct, g.max_drawdown_pct),
            max_open_positions=min(self.max_open_positions, g.max_open_positions),
            max_position_size_base=min(self.max_position_size_base, g.max_position_size_base),
            max_position_notional_usd=min(
                self.max_position_notional_usd, g.max_position_notional_usd
            ),
            max_trades_per_day=min(self.max_trades_per_day, g.max_trades_per_day),
            max_consecutive_losses=min(self.max_consecutive_losses, g.max_consecutive_losses),
            max_spread_bps=min(self.max_spread_bps, g.max_spread_bps),
            min_risk_reward_ratio=max(self.min_risk_reward_ratio, g.min_risk_reward_ratio),
            min_available_buying_power_usd=max(
                self.min_available_buying_power_usd, g.min_available_buying_power_usd
            ),
            max_instrument_exposure_usd=min(
                self.max_instrument_exposure_usd, g.max_instrument_exposure_usd
            ),
            max_strategy_exposure_usd=min(
                self.max_strategy_exposure_usd, g.max_strategy_exposure_usd
            ),
            allowed_sessions=[s for s in self.allowed_sessions if s in set(g.allowed_sessions)]
            or self.allowed_sessions,
            block_during_high_impact_macro=(
                self.block_during_high_impact_macro or g.block_during_high_impact_macro
            ),
            max_data_age_seconds=min(self.max_data_age_seconds, g.max_data_age_seconds),
            cooldown_minutes_after_loss=max(
                self.cooldown_minutes_after_loss, g.cooldown_minutes_after_loss
            ),
            commission_bps=max(self.commission_bps, g.commission_bps),
            max_entry_price_drift_pct=min(
                self.max_entry_price_drift_pct, g.max_entry_price_drift_pct
            ),
            allow_short_entries=(self.allow_short_entries and g.allow_short_entries),
        )


class AgentRiskAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool
    actionable: bool
    rejection_reasons: list[str] = Field(default_factory=list)
    calculated_risk_usd: Decimal = Decimal(0)
    calculated_reward_usd: Decimal = Decimal(0)
    actual_risk_reward_ratio: Decimal | None = None
    position_size: Decimal = Decimal(0)
    estimated_exposure_usd: Decimal = Decimal(0)
    estimated_transaction_cost_usd: Decimal = Decimal(0)
    available_buying_power_usd: Decimal = Decimal(0)
    remaining_daily_risk_budget_usd: Decimal = Decimal(0)
    checks_run: list[str] = Field(default_factory=list)


def _floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0 or value <= 0:
        return Decimal(0)
    units = (value / step).to_integral_value(rounding=ROUND_DOWN)
    return units * step


def resolve_product_rules(symbol: str, exchange: str | None = None) -> ProductRules:
    norm = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
    ex = exchange or ("mt5" if norm == "XAU/USD" else "coinbase")
    reg = get_instrument_registry()
    inst = reg.get_by_symbol(norm, exchange=ex)
    if inst is not None:
        return inst.to_product_rules()
    base, _, quote = norm.partition("/")
    return ProductRules(
        symbol=norm,
        exchange_symbol=f"{base}{quote or 'USD'}",
        base_asset=base,
        quote_asset=quote or "USD",
        base_increment=Decimal("0.01"),
        price_increment=Decimal("0.01"),
        base_min_size=Decimal("0.01"),
        base_max_size=Decimal("1000"),
        quote_min_size=Decimal("10"),
        quote_max_size=Decimal("10000000"),
        trading_enabled=True,
        status="online",
    )


class AgentTradeRiskValidator:
    """Deterministic pre-trade risk gate operating independently of any LLM."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    def build_effective_profile(
        self, user: User, agent_risk_config: dict[str, Any] | None
    ) -> GoldAgentRiskProfile:
        base = GoldAgentRiskProfile.model_validate(agent_risk_config or {})
        prefs = user.preferences if isinstance(user.preferences, dict) else {}
        global_raw = prefs.get("agent_global_risk_limits")
        return base.merge_global_overrides(global_raw if isinstance(global_raw, dict) else None)

    async def _resolve_available_cash_and_equity(
        self,
        user: User,
        profile: GoldAgentRiskProfile,
        *,
        symbol: str,
        operating_mode: str,
        mark_price: Decimal,
        contract_multiplier: Decimal = Decimal("1"),
    ) -> tuple[Decimal, Decimal, Decimal]:
        """Return ``(available_cash_usd, current_equity_usd, peak_equity_usd)``."""
        mult = contract_multiplier if contract_multiplier > 0 else Decimal("1")
        if operating_mode != "live":
            sessions = list(
                (
                    await self.db.execute(
                        select(PaperSession)
                        .join(Bot, Bot.id == PaperSession.bot_id)
                        .where(
                            Bot.user_id == user.id,
                            Bot.symbol == symbol,
                            PaperSession.status == RunStatus.RUNNING,
                        )
                    )
                ).scalars()
            )
            if sessions:
                base_asset = symbol.partition("/")[0]
                avail_usd = Decimal(0)
                eq_usd = Decimal(0)
                peak_usd = Decimal(0)
                for s in sessions:
                    w = PaperWallet.from_json(s.balances, quote_asset="USD", base_asset=base_asset)
                    avail_usd += w.avail("USD")
                    cur_eq = w.equity(mark_price, contract_multiplier=mult)
                    eq_usd += cur_eq
                    peak_usd += max(w.peak_equity, cur_eq)
                return quantize_db(avail_usd), quantize_db(eq_usd), quantize_db(peak_usd)
        else:
            ex = "mt5" if symbol == "XAU/USD" else "coinbase"
            snap = (
                (
                    await self.db.execute(
                        select(ExchangeBalanceSnapshot)
                        .join(
                            ExchangeAccount,
                            ExchangeAccount.id == ExchangeBalanceSnapshot.exchange_account_id,
                        )
                        .where(
                            ExchangeAccount.user_id == user.id,
                            ExchangeAccount.exchange == ex,
                            ExchangeAccount.status == ExchangeAccountStatus.ACTIVE,
                            ExchangeBalanceSnapshot.asset == "USD",
                        )
                        .order_by(desc(ExchangeBalanceSnapshot.fetched_at))
                        .limit(1)
                    )
                )
                .scalars()
                .first()
            )
            if snap is not None and (snap.available > 0 or snap.hold > 0):
                tot = quantize_db(snap.available + snap.hold)
                return quantize_db(snap.available), tot, tot
        return (
            profile.starting_equity_usd,
            profile.starting_equity_usd,
            profile.starting_equity_usd,
        )

    async def validate_spot_or_gold_decision(
        self,
        user: User,
        decision: TradeDecisionOutput,
        *,
        quote: LiveQuoteSnapshot | None,
        profile: GoldAgentRiskProfile,
        operating_mode: str = "paper",
        economic_context: dict[str, Any] | None = None,
        exclude_decision_id: Any = None,
        now: datetime | None = None,
    ) -> AgentRiskAssessment:
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        norm_sym = (
            "XAU/USD"
            if decision.symbol.strip().upper() == "XAUUSD"
            else decision.symbol.strip().upper()
        )
        rules = resolve_product_rules(norm_sym)
        mult = rules.contract_multiplier if rules.contract_multiplier > 0 else Decimal("1")
        ex_name = "mt5" if norm_sym == "XAU/USD" else "coinbase"
        inst = get_instrument_registry().get_by_symbol(norm_sym, exchange=ex_name)
        mark_px = (
            quote.spot
            if quote is not None
            else (decision.entry.price if decision.entry is not None else Decimal("1"))
        )
        avail_cash, cur_equity, peak_equity = await self._resolve_available_cash_and_equity(
            user,
            profile,
            symbol=norm_sym,
            operating_mode=operating_mode,
            mark_price=mark_px,
            contract_multiplier=mult,
        )

        # Compute today's & last 7 days' realized P&L across the user's ledger in this mode.
        t_mode = TradingMode.LIVE if operating_mode == "live" else TradingMode.PAPER
        day_start = ref_now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = day_start - timedelta(days=7)

        recent_trades = list(
            (
                await self.db.execute(
                    select(Trade)
                    .join(Bot, Bot.id == Trade.bot_id)
                    .where(
                        Bot.user_id == user.id,
                        Trade.mode == t_mode,
                        Trade.exit_time >= week_start,
                    )
                    .order_by(desc(Trade.exit_time))
                )
            ).scalars()
        )
        today_trades = [t for t in recent_trades if t.exit_time.astimezone(UTC) >= day_start]
        daily_pnl = sum((t.net_pnl for t in today_trades), Decimal(0))
        weekly_pnl = sum((t.net_pnl for t in recent_trades), Decimal(0))
        rem_daily_budget = max(
            Decimal(0), quantize_db(profile.max_daily_loss_usd + min(Decimal(0), daily_pnl))
        )

        checks_run: list[str] = ["decision_schema"]
        reasons: list[str] = []

        # Non-actionable advisory decisions (HOLD / NO_TRADE) never authorize broker execution.
        if decision.decision in {DecisionAction.NO_TRADE, DecisionAction.HOLD}:
            return AgentRiskAssessment(
                approved=False,
                actionable=False,
                rejection_reasons=[f"non_actionable_decision:{decision.decision.value}"],
                available_buying_power_usd=avail_cash,
                remaining_daily_risk_budget_usd=rem_daily_budget,
                checks_run=checks_run,
            )

        # 1. Expiration check
        checks_run.append("decision_expiry")
        if decision.is_expired(now=ref_now):
            reasons.append("decision_expired: recommendation validity window has elapsed")

        # 2. Quote presence & market data freshness check
        checks_run.append("market_data_freshness")
        if quote is None:
            reasons.append("market_data_unavailable: no live bid/ask quote available")
        elif quote.freshness_seconds > profile.max_data_age_seconds:
            reasons.append(
                f"stale_market_data: age {quote.freshness_seconds:.1f}s exceeds "
                f"max {profile.max_data_age_seconds:.1f}s"
            )

        # Load open positions for position/exposure/exit checks
        open_positions = list(
            (
                await self.db.execute(
                    select(Position)
                    .join(Bot, Bot.id == Position.bot_id)
                    .where(
                        Bot.user_id == user.id,
                        Position.mode == t_mode,
                        Position.status != PositionStatus.CLOSED,
                    )
                )
            ).scalars()
        )
        sym_open_positions = [p for p in open_positions if p.symbol == norm_sym]

        # Handle CLOSE_POSITION / REDUCE_POSITION (exit path allowed even under kill switch)
        if decision.decision in {DecisionAction.CLOSE_POSITION, DecisionAction.REDUCE_POSITION}:
            checks_run.append("exit_position_exists")
            if not sym_open_positions:
                reasons.append(f"no_open_position: no open {norm_sym} position to close/reduce")
                return AgentRiskAssessment(
                    approved=False,
                    actionable=True,
                    rejection_reasons=reasons,
                    available_buying_power_usd=avail_cash,
                    remaining_daily_risk_budget_usd=rem_daily_budget,
                    checks_run=checks_run,
                )
            target_pos = sym_open_positions[0]
            exit_qty = (
                target_pos.quantity
                if decision.decision is DecisionAction.CLOSE_POSITION
                else _floor_to_step(target_pos.quantity / Decimal(2), rules.base_increment)
            )
            if exit_qty < rules.base_min_size:
                exit_qty = target_pos.quantity
            ref_px = quote.bid if quote is not None else (target_pos.avg_entry_price or Decimal(1))
            notional = quantize_db(exit_qty * ref_px * mult)
            est_fee = quantize_db(notional * profile.commission_bps / Decimal("10000"))
            return AgentRiskAssessment(
                approved=(len(reasons) == 0),
                actionable=True,
                rejection_reasons=reasons,
                position_size=exit_qty,
                estimated_exposure_usd=notional,
                estimated_transaction_cost_usd=est_fee,
                available_buying_power_usd=avail_cash,
                remaining_daily_risk_budget_usd=rem_daily_budget,
                checks_run=checks_run,
            )

        # 3. Emergency Kill Switch check (blocks all new entries immediately)
        checks_run.append("emergency_kill_switch")
        switches = await ks.active_switches(self.db, user_id=user.id)
        if switches:
            reasons.append(f"kill_switch_active: {switches[0].reason}")

        # 4. Short-selling spot constraint check
        checks_run.append("direction_permissions")
        if decision.decision is DecisionAction.SELL and not profile.allow_short_entries:
            reasons.append(
                "short_entry_disabled: SELL entry rejected because spot shorting/margin is disabled"
            )

        # 5. Trading session & 24/5 market hours check
        checks_run.append("session_and_hours")
        if norm_sym == "XAU/USD":
            cur_session = classify_gold_session(ref_now)
            if (
                not GOLD_HOURS.is_open(ref_now, apply_buffers=False)
                or cur_session == "weekend_closed"
            ):
                reasons.append("market_closed: Gold (XAU/USD) 24/5 market is closed for weekend")
            elif profile.allowed_sessions and cur_session not in profile.allowed_sessions:
                reasons.append(
                    f"session_restricted: current session {cur_session!r} not in allowed sessions"
                )

        # 6. High-impact economic blackout check
        checks_run.append("economic_event_blackout")
        if (
            profile.block_during_high_impact_macro
            and isinstance(economic_context, dict)
            and bool(economic_context.get("high_impact_blackout_active"))
        ):
            reasons.append("economic_blackout: high-impact macro release window active")

        # 7. Spread check
        checks_run.append("spread_limit")
        if quote is not None and quote.spread_bps > profile.max_spread_bps:
            reasons.append(
                f"spread_too_wide: {quote.spread_bps:.2f} bps > "
                f"max {profile.max_spread_bps:.2f} bps"
            )

        # 8. Entry price drift vs current live quote
        checks_run.append("price_drift")
        assert (
            decision.entry is not None
            and decision.stop_loss is not None
            and decision.take_profit is not None
        )
        entry_px = decision.entry.price
        stop_px = decision.stop_loss
        tp_px = decision.take_profit
        if quote is not None and quote.spot > 0:
            drift_pct = abs(quote.spot - entry_px) / entry_px * Decimal(100)
            if drift_pct > profile.max_entry_price_drift_pct:
                reasons.append(
                    f"entry_price_drifted: live spot {quote.spot} drifted {drift_pct:.3f}% "
                    f"from proposed entry {entry_px} (max {profile.max_entry_price_drift_pct}%)"
                )

        # 9. Deterministic Risk-to-Reward check
        checks_run.append("risk_reward_ratio")
        unit_risk = abs(entry_px - stop_px)
        unit_reward = abs(tp_px - entry_px)
        actual_rr: Decimal | None = None
        if unit_risk <= 0:
            reasons.append("invalid_stop_distance: stop_loss equals entry_price")
        else:
            actual_rr = (unit_reward / unit_risk).quantize(Decimal("0.01"))
            if actual_rr < profile.min_risk_reward_ratio:
                reasons.append(
                    f"risk_reward_below_minimum: actual R:R {actual_rr} < "
                    f"min {profile.min_risk_reward_ratio}"
                )

        # 10. Buying power, Daily/Weekly Loss, Drawdown, Streak & Cooldown checks
        checks_run.append("buying_power_and_loss_limits")
        if avail_cash < profile.min_available_buying_power_usd:
            reasons.append(
                f"insufficient_buying_power: ${avail_cash:.2f} < "
                f"minimum ${profile.min_available_buying_power_usd:.2f}"
            )
        if daily_pnl <= -profile.max_daily_loss_usd:
            reasons.append(
                f"daily_loss_limit_exceeded: daily P&L ${daily_pnl:.2f} <= "
                f"-${profile.max_daily_loss_usd:.2f}"
            )
        if weekly_pnl <= -profile.max_weekly_loss_usd:
            reasons.append(
                f"weekly_loss_limit_exceeded: 7d P&L ${weekly_pnl:.2f} <= "
                f"-${profile.max_weekly_loss_usd:.2f}"
            )
        if peak_equity > 0:
            dd_pct = max(Decimal(0), (peak_equity - cur_equity) / peak_equity * Decimal(100))
            if dd_pct >= profile.max_drawdown_pct:
                reasons.append(
                    f"max_drawdown_exceeded: {dd_pct:.2f}% >= max {profile.max_drawdown_pct:.2f}%"
                )

        if len(today_trades) >= profile.max_trades_per_day:
            reasons.append(
                f"max_trades_per_day_reached: {len(today_trades)} >= {profile.max_trades_per_day}"
            )

        streak = 0
        for tr in today_trades:
            if tr.outcome is TradeOutcome.LOSS:
                streak += 1
            else:
                break
        if streak >= profile.max_consecutive_losses:
            reasons.append(
                f"consecutive_losses_reached: {streak} losses in a row >= "
                f"max {profile.max_consecutive_losses}"
            )
        if (
            today_trades
            and today_trades[0].outcome is TradeOutcome.LOSS
            and profile.cooldown_minutes_after_loss > 0
        ):
            elapsed_m = (ref_now - today_trades[0].exit_time.astimezone(UTC)).total_seconds() / 60.0
            if elapsed_m < profile.cooldown_minutes_after_loss:
                reasons.append(
                    f"loss_cooldown_active: {elapsed_m:.1f}m elapsed < "
                    f"{profile.cooldown_minutes_after_loss}m cooldown"
                )

        # 11. Open positions, Exposure & Duplicate Order checks
        checks_run.append("position_and_duplicate_guards")
        if len(open_positions) >= profile.max_open_positions:
            reasons.append(
                f"max_open_positions_reached: {len(open_positions)} >= {profile.max_open_positions}"
            )
        if sym_open_positions:
            reasons.append(f"duplicate_position: position already open for {norm_sym}")

        open_orders = list(
            (
                await self.db.execute(
                    select(Order)
                    .join(Bot, Bot.id == Order.bot_id)
                    .where(
                        Bot.user_id == user.id,
                        Order.symbol == norm_sym,
                        Order.mode == t_mode,
                        Order.state.in_(list(OPEN_STATES)),
                    )
                )
            ).scalars()
        )
        if open_orders:
            cid = open_orders[0].client_order_id
            reasons.append(f"duplicate_open_order: open order {cid} exists for {norm_sym}")

        pending_stmt = select(AITradeDecision).where(
            AITradeDecision.user_id == user.id,
            AITradeDecision.symbol == norm_sym,
            AITradeDecision.approval_status == "pending",
            AITradeDecision.expires_at > ref_now,
        )
        if exclude_decision_id is not None:
            pending_stmt = pending_stmt.where(AITradeDecision.id != exclude_decision_id)
        dup_pending = (await self.db.execute(pending_stmt.limit(1))).scalar_one_or_none()
        if dup_pending is not None:
            reasons.append(
                f"duplicate_pending_proposal: decision {dup_pending.id} already awaits approval"
            )

        # 12. Deterministic Position Sizing & Broker Constraint Validation
        checks_run.append("position_sizing_and_broker_rules")
        pct_budget = cur_equity * profile.max_risk_per_trade_pct / Decimal(100)
        risk_budget_usd = min(pct_budget, profile.max_risk_per_trade_usd, rem_daily_budget)

        fee_rate = profile.commission_bps / Decimal("10000")
        lot_notional = entry_px * mult
        lot_loss_with_fees = (unit_risk * mult) + (lot_notional * fee_rate * Decimal(2))
        raw_qty = risk_budget_usd / lot_loss_with_fees if lot_loss_with_fees > 0 else Decimal(0)
        # Keep a 0.5% cash buffer so fill-time slippage/spread cannot make the order unaffordable.
        spendable_cash = avail_cash * Decimal("0.995")
        margin_rate = (
            inst.margin_requirement.initial_margin_rate
            if (
                operating_mode == "live"
                and inst is not None
                and inst.margin_requirement is not None
                and inst.margin_requirement.initial_margin_rate > 0
            )
            else Decimal("1")
        )
        max_notional_cap = min(
            profile.max_position_notional_usd,
            profile.max_instrument_exposure_usd,
            profile.max_strategy_exposure_usd,
            spendable_cash / (margin_rate + fee_rate),
        )
        max_qty_by_notional = max_notional_cap / lot_notional if lot_notional > 0 else Decimal(0)
        capped_qty = min(
            raw_qty,
            profile.max_position_size_base,
            max_qty_by_notional,
            rules.base_max_size,
        )
        sized_qty = _floor_to_step(capped_qty, rules.base_increment)

        if not rules.trading_enabled:
            reasons.append(f"instrument_halted: {norm_sym} is not enabled for trading")
        if sized_qty < rules.base_min_size:
            reasons.append(
                f"position_size_below_minimum: computed size {sized_qty} < "
                f"broker min lot {rules.base_min_size} under risk budget ${risk_budget_usd:.2f}"
            )

        exposure_usd = quantize_db(sized_qty * lot_notional)
        if sized_qty >= rules.base_min_size and exposure_usd < rules.quote_min_size:
            reasons.append(
                f"notional_below_minimum: ${exposure_usd:.2f} < min ${rules.quote_min_size:.2f}"
            )

        est_fees_usd = quantize_db(exposure_usd * fee_rate * Decimal(2))
        calc_risk_usd = quantize_db(sized_qty * unit_risk * mult + est_fees_usd)
        calc_reward_usd = quantize_db(
            max(Decimal(0), sized_qty * unit_reward * mult - est_fees_usd)
        )

        return AgentRiskAssessment(
            approved=(len(reasons) == 0),
            actionable=True,
            rejection_reasons=reasons,
            calculated_risk_usd=calc_risk_usd,
            calculated_reward_usd=calc_reward_usd,
            actual_risk_reward_ratio=actual_rr,
            position_size=sized_qty,
            estimated_exposure_usd=exposure_usd,
            estimated_transaction_cost_usd=est_fees_usd,
            available_buying_power_usd=avail_cash,
            remaining_daily_risk_budget_usd=rem_daily_budget,
            checks_run=checks_run,
        )
