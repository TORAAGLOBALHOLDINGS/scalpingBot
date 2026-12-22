"""Bridge between the isolated ``scalper.options`` domain and the AI Options Trading Agent.

Safety invariants:
1. The LLM only ever sees contracts that ALREADY passed the deterministic
   ``OptionsContractSelector`` + 13-check ``OptionsRiskEngine`` (affordability, liquidity,
   spread, DTE, quote freshness, buying power, small-account limits).
2. Prices handed to the LLM are executable two-sided bid/ask quotes, never last-trade prints.
3. ``validate_options_proposal`` re-derives quantity caps, limit-price bounds, and total debit
   deterministically. An LLM proposal can only narrow risk; it can never widen it.
4. ``scalper.options`` never imports ``scalper.agents``; the dependency only flows this way.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.agents.context_builder import build_economic_context
from scalper.ai_providers.schemas import (
    OptionsContext,
    OptionsContractCandidateContext,
    OptionsDecisionOutput,
)
from scalper.db.models.identity import User
from scalper.options.domain.enums import (
    OptionRight,
    OptionsPositionStatus,
)
from scalper.options.marketdata.scanner import UnderlyingScanRow, compute_underlying_scan
from scalper.options.persistence.models import OptionsPosition, OptionsRiskProfile
from scalper.options.risk.engine import OptionsRiskLimits
from scalper.options.selection.selector import ContractSelectionReport
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService

OptionsContextProvider = Callable[
    [User, str, str, OptionRight | None], Awaitable["OptionsContextBundle"]
]

MAX_LLM_CONTRACTS = 12


@dataclass(frozen=True, slots=True)
class OptionsContextBundle:
    context: OptionsContext
    limits: dict[str, Any]
    selection_summary: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OptionsProposalValidation:
    approved: bool
    actionable: bool
    rejection_reasons: list[str]
    contract: OptionsContractCandidateContext | None
    quantity: int
    limit_price: Decimal | None
    estimated_debit_usd: Decimal
    estimated_fees_usd: Decimal
    estimated_total_cost_usd: Decimal
    max_possible_loss_usd: Decimal

    def to_json(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "actionable": self.actionable,
            "rejection_reasons": list(self.rejection_reasons),
            "contract_id": self.contract.contract_id if self.contract else None,
            "quantity": self.quantity,
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "estimated_debit_usd": str(self.estimated_debit_usd),
            "estimated_fees_usd": str(self.estimated_fees_usd),
            "estimated_total_cost_usd": str(self.estimated_total_cost_usd),
            "max_possible_loss_usd": str(self.max_possible_loss_usd),
            "checks_run": [
                "decision_schema",
                "contract_whitelist",
                "direction_matches_right",
                "quantity_cap",
                "limit_within_bid_ask",
                "premium_cap",
                "buying_power",
            ],
        }


def _d(val: Decimal | None) -> Decimal | None:
    return val if val is not None else None


def scan_row_indicators(scan: UnderlyingScanRow | None) -> dict[str, Any]:
    """Compact, JSON-safe underlying indicator summary computed by the deterministic scanner."""
    if scan is None:
        return {"data_status": "unavailable"}

    def s(v: Decimal | None) -> str | None:
        return str(v) if v is not None else None

    return {
        "price": s(scan.underlying_price),
        "bid": s(scan.bid),
        "ask": s(scan.ask),
        "daily_change_pct": s(scan.daily_change_pct),
        "vwap": s(scan.vwap),
        "ema_9": s(scan.ema_9),
        "ema_20": s(scan.ema_20),
        "relative_volume": s(scan.relative_volume),
        "atr_14": s(scan.atr_14),
        "support": s(scan.support_level),
        "resistance": s(scan.resistance_level),
        "market_direction": scan.market_direction,
        "trend_strength": scan.trend_strength,
        "breakout_signal": scan.breakout_signal,
        "market_regime": scan.market_regime,
        "bars_count": scan.bars_count,
        "as_of": scan.as_of.astimezone(UTC).isoformat() if scan.as_of else None,
        "data_source": scan.data_source,
    }


def candidates_from_selection(
    report: ContractSelectionReport,
    *,
    limit: int = MAX_LLM_CONTRACTS,
) -> list[OptionsContractCandidateContext]:
    """Convert ONLY risk-approved ranked contracts into LLM candidate contexts."""
    out: list[OptionsContractCandidateContext] = []
    for rc in report.ranked:
        leg = rc.leg
        if not rc.risk_decision.approved:
            continue
        if leg.bid is None or leg.ask is None or leg.bid <= 0 or leg.ask <= 0:
            continue
        if leg.total_debit is None or leg.total_debit <= 0:
            continue
        spread_pct = leg.spread_pct if leg.spread_pct is not None else Decimal(0)
        out.append(
            OptionsContractCandidateContext(
                contract_id=leg.occ_symbol,
                expiration=leg.expiration.isoformat(),
                dte=max(0, leg.days_to_expiration),
                right="call" if leg.right is OptionRight.CALL else "put",
                strike=leg.strike,
                bid=leg.bid,
                ask=leg.ask,
                spread_pct=max(Decimal(0), spread_pct),
                volume=int(leg.volume or 0),
                open_interest=int(leg.open_interest or 0),
                implied_volatility=_d(leg.implied_volatility),
                delta=_d(leg.delta),
                gamma=_d(leg.gamma),
                theta=_d(leg.theta),
                vega=_d(leg.vega),
                estimated_debit_usd=leg.total_debit,
                estimated_fees_usd=leg.estimated_open_fees,
                selector_score=min(Decimal(100), max(Decimal(0), rc.total_score)),
            )
        )
        if len(out) >= limit:
            break
    return out


def limits_payload(limits: OptionsRiskLimits) -> dict[str, Any]:
    return {
        "account_type": limits.account_type,
        "starting_capital": str(limits.starting_capital),
        "max_premium_per_trade": str(limits.max_premium_per_trade),
        "max_contracts": limits.max_contracts,
        "max_loss_per_trade": str(limits.max_loss_per_trade),
        "max_daily_loss": str(limits.max_daily_loss),
        "max_trades_per_day": limits.max_trades_per_day,
        "max_open_positions": limits.max_open_positions,
        "allow_overnight": limits.allow_overnight,
        "allow_0dte": limits.allow_0dte,
        "settled_cash_only": limits.settled_cash_only,
        "allowed_rights": sorted(limits.allowed_rights),
        "min_dte": limits.min_dte,
        "max_dte": limits.max_dte,
        "max_spread_pct": str(limits.max_spread_pct),
        "commission_per_contract_open": str(limits.commission_per_contract_open),
        "commission_per_contract_close": str(limits.commission_per_contract_close),
        "fees_per_contract": str(limits.fees_per_contract),
        "strategy_scope": "long_single_leg_calls_and_puts_only",
    }


def validate_options_proposal(
    out: OptionsDecisionOutput,
    *,
    context: OptionsContext,
    limits: dict[str, Any],
    multiplier: int = 100,
) -> OptionsProposalValidation:
    """Deterministically validate an LLM options decision against the whitelist and limits."""
    zero = Decimal(0)
    if out.decision in {"HOLD", "NO_TRADE"}:
        return OptionsProposalValidation(
            approved=False,
            actionable=False,
            rejection_reasons=[f"non_actionable_decision:{out.decision}"],
            contract=None,
            quantity=0,
            limit_price=None,
            estimated_debit_usd=zero,
            estimated_fees_usd=zero,
            estimated_total_cost_usd=zero,
            max_possible_loss_usd=zero,
        )

    if out.decision == "CLOSE_POSITION":
        # Exits are reduce-only and validated against live positions by the Options OMS.
        return OptionsProposalValidation(
            approved=True,
            actionable=True,
            rejection_reasons=[],
            contract=None,
            quantity=out.quantity,
            limit_price=out.limit_price,
            estimated_debit_usd=zero,
            estimated_fees_usd=zero,
            estimated_total_cost_usd=zero,
            max_possible_loss_usd=zero,
        )

    reasons: list[str] = []
    by_id = {c.contract_id: c for c in context.eligible_contracts}
    cand = by_id.get(out.contract_id or "")
    if cand is None:
        reasons.append(
            f"contract_not_eligible: {out.contract_id!r} is outside the deterministic "
            "ContractSelector whitelist"
        )
        return OptionsProposalValidation(
            approved=False,
            actionable=True,
            rejection_reasons=reasons,
            contract=None,
            quantity=0,
            limit_price=None,
            estimated_debit_usd=zero,
            estimated_fees_usd=zero,
            estimated_total_cost_usd=zero,
            max_possible_loss_usd=zero,
        )

    expected_right = "call" if out.decision == "BUY_CALL" else "put"
    if cand.right != expected_right:
        reasons.append(f"direction_mismatch: {out.decision} cannot buy a {cand.right} contract")

    max_contracts = int(limits.get("max_contracts", 1) or 1)
    qty = min(int(out.quantity), max_contracts)
    if out.quantity > max_contracts:
        reasons.append(
            f"quantity_exceeds_limit: requested {out.quantity} > max_contracts {max_contracts}"
        )
    if qty < 1:
        reasons.append("invalid_quantity: at least one contract is required")

    limit_px = out.limit_price
    if limit_px is None:
        reasons.append("missing_limit_price")
        limit_px = cand.ask
    elif limit_px > cand.ask:
        reasons.append(f"limit_above_ask: limit {limit_px} exceeds executable ask {cand.ask}")
    elif limit_px < cand.bid:
        reasons.append(f"limit_below_bid: limit {limit_px} below bid {cand.bid} (would not fill)")

    fee_open = Decimal(str(limits.get("commission_per_contract_open", "0"))) + Decimal(
        str(limits.get("fees_per_contract", "0"))
    )
    debit = (limit_px * Decimal(multiplier) * Decimal(max(qty, 0))).quantize(Decimal("0.01"))
    fees = (fee_open * Decimal(max(qty, 0))).quantize(Decimal("0.01"))
    total = debit + fees

    max_premium = Decimal(str(limits.get("max_premium_per_trade", "0")))
    if max_premium > 0 and debit > max_premium:
        reasons.append(
            f"premium_exceeds_cap: debit ${debit} > max_premium_per_trade ${max_premium}"
        )
    bp = min(context.available_buying_power_usd, context.settled_cash_usd)
    if total > bp:
        reasons.append(f"exceeds_buying_power: total ${total} > available ${bp}")

    return OptionsProposalValidation(
        approved=len(reasons) == 0,
        actionable=True,
        rejection_reasons=reasons,
        contract=cand,
        quantity=max(qty, 0),
        limit_price=limit_px,
        estimated_debit_usd=debit,
        estimated_fees_usd=fees,
        estimated_total_cost_usd=total,
        max_possible_loss_usd=total,
    )


class OptionsAgentContextBridge:
    """Builds an ``OptionsContext`` from live Options-domain services for AI analysis."""

    def __init__(
        self,
        db: AsyncSession,
        market_and_risk: OptionsMarketAndRiskService,
        config: OptionsConfigService,
    ) -> None:
        self.db = db
        self.mr = market_and_risk
        self.config = config

    async def _open_positions_payload(self, user: User) -> list[dict[str, Any]]:
        rows = list(
            (
                await self.db.execute(
                    select(OptionsPosition)
                    .where(
                        OptionsPosition.user_id == user.id,
                        OptionsPosition.status == OptionsPositionStatus.OPEN,
                    )
                    .limit(10)
                )
            ).scalars()
        )
        return [
            {
                "position_id": str(p.id),
                "occ_symbol": p.occ_symbol,
                "underlying": p.underlying_symbol,
                "quantity": p.quantity,
                "trading_mode": p.trading_mode.value,
            }
            for p in rows
        ]

    async def build(
        self,
        user: User,
        agent_identifier: str,
        underlying: str,
        desired_right: OptionRight | None = None,
        *,
        refresh_live: bool = True,
        now: datetime | None = None,
    ) -> OptionsContextBundle:
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        sym = underlying.strip().upper()

        watchlist = [s.upper() for s in await self.config.get_watchlist(user)]
        profile: OptionsRiskProfile = await self.config.get_default_profile(user)
        limits_obj = OptionsRiskLimits.from_profile_model(profile)
        if limits_obj.allowed_underlyings and sym not in limits_obj.allowed_underlyings:
            raise ValueError(
                f"{sym} is not in the Options profile's allowed underlyings "
                f"({', '.join(sorted(limits_obj.allowed_underlyings))})."
            )
        if watchlist and sym not in watchlist:
            raise ValueError(f"{sym} is not on your Options watchlist ({', '.join(watchlist)}).")

        report = await self.mr.rank_contracts_for_underlying(
            user,
            underlying=sym,
            desired_right=desired_right,
            refresh_live=refresh_live,
            top_n=MAX_LLM_CONTRACTS,
            now=ref_now,
        )
        portfolio, usable_cap = await self.mr.build_portfolio_state(user, profile, now=ref_now)

        scan = compute_underlying_scan(
            sym,
            self.mr.cache.get_underlying_quote(sym),
            self.mr.cache.get_bars(sym, "5m"),
        )
        candidates = candidates_from_selection(report)
        underlying_px = scan.underlying_price
        if underlying_px is None or underlying_px <= 0:
            underlying_px = (
                candidates[0].strike if candidates else Decimal("1")
            )  # display-only fallback; never used for order pricing

        limits = limits_payload(limits_obj)
        ctx = OptionsContext(
            agent_id=agent_identifier,
            underlying=sym,
            as_of=ref_now,
            underlying_price=underlying_px,
            underlying_indicators=scan_row_indicators(scan),
            strategy_signals=[],
            eligible_contracts=candidates,
            available_buying_power_usd=max(Decimal(0), usable_cap),
            settled_cash_usd=max(Decimal(0), portfolio.settled_cash),
            open_positions=await self._open_positions_payload(user),
            risk_limits=limits,
            economic_context=build_economic_context(ref_now, symbol=sym),
        )
        summary = {
            "evaluated": report.evaluated_count,
            "eligible": report.eligible_count,
            "rejected": report.rejected_count,
            "rejection_counts": dict(report.rejection_counts),
            "trading_mode": portfolio.trading_mode.value,
            "buying_power_usd": str(ctx.available_buying_power_usd),
            "candidates_sent_to_llm": len(candidates),
        }
        return OptionsContextBundle(context=ctx, limits=limits, selection_summary=summary)
