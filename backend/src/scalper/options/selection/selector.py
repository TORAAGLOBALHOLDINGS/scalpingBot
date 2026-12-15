"""Configurable Options Contract Selection Engine (§6).

Design invariants:
1. Hard risk & buying-power filters run FIRST: contracts exceeding available settled cash / buying
   power, exceeding the premium ceiling, violating DTE / 0DTE / spread / quote-freshness rules, or
   rejected by ``OptionsRiskEngine`` are excluded from actionable picks.
2. NEVER selects contracts exclusively because of low premiums:
   * Delta suitability peaks around ATM / slightly ITM (``|delta|`` 0.45-0.60) and penalizes
     far-OTM lottery tickets (``|delta| < 0.25``).
   * Affordability peaks inside ``[preferred_premium_min, preferred_premium_max]``, not at $0.
3. Weights are user-configurable (defaulting to §6: liquidity 20%, spread 20%, strategy alignment
   20%, delta suitability 15%, affordability 15%, IV suitability 10%) and explicitly labeled
   ``empirically_validated=False`` until calibrated on qualified historical options data.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from scalper.options.domain.enums import OptionRight, OptionsOrderAction
from scalper.options.marketdata.chains import EnrichedOptionLeg
from scalper.options.marketdata.quotes import OptionQuote
from scalper.options.marketdata.scanner import UnderlyingScanRow
from scalper.options.risk.engine import (
    OptionsOrderProposal,
    OptionsPortfolioState,
    OptionsRiskDecision,
    OptionsRiskEngine,
    OptionsRiskLimits,
)

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class ContractScoringWeights:
    liquidity: Decimal = Decimal("20")
    spread: Decimal = Decimal("20")
    strategy_alignment: Decimal = Decimal("20")
    delta_suitability: Decimal = Decimal("15")
    affordability: Decimal = Decimal("15")
    iv_suitability: Decimal = Decimal("10")
    empirically_validated: bool = False

    def validate(self) -> None:
        parts = (
            self.liquidity,
            self.spread,
            self.strategy_alignment,
            self.delta_suitability,
            self.affordability,
            self.iv_suitability,
        )
        if any(p < ZERO for p in parts):
            raise ValueError("All contract scoring weights must be non-negative.")
        total = sum(parts, ZERO)
        if abs(total - HUNDRED) > Decimal("0.01"):
            raise ValueError(f"Contract scoring weights must sum to 100 (got {total}).")

    def to_json(self) -> dict[str, Any]:
        return {
            "liquidity": str(self.liquidity),
            "spread": str(self.spread),
            "strategy_alignment": str(self.strategy_alignment),
            "delta_suitability": str(self.delta_suitability),
            "affordability": str(self.affordability),
            "iv_suitability": str(self.iv_suitability),
            "empirically_validated": self.empirically_validated,
        }


def _clamp01(val: Decimal) -> Decimal:
    return max(ZERO, min(ONE, val))


def _score_liquidity(volume: Decimal | None, open_interest: Decimal | None) -> Decimal:
    vol_s = _clamp01((volume or ZERO) / Decimal(500))
    oi_s = _clamp01((open_interest or ZERO) / Decimal(2000))
    if volume is None and open_interest is None:
        return Decimal("0.35")
    return Decimal("0.45") * vol_s + Decimal("0.55") * oi_s


def _score_spread(spread_pct: Decimal | None, max_spread_pct: Decimal) -> Decimal:
    if spread_pct is None or max_spread_pct <= ZERO:
        return ZERO
    return _clamp01(ONE - (spread_pct / max_spread_pct))


def _score_delta(delta: Decimal | None, target_abs_delta: Decimal = Decimal("0.52")) -> Decimal:
    """Peak at ATM / slightly ITM (~0.52 |delta|); sharply penalize deep OTM (<0.25 |delta|)."""
    if delta is None:
        return Decimal("0.35")
    ad = abs(delta)
    if ad < Decimal("0.15"):
        return Decimal("0.05")
    dist = abs(ad - target_abs_delta)
    raw = _clamp01(ONE - dist / Decimal("0.40"))
    return raw * Decimal("0.5") if ad < Decimal("0.25") else raw


def _score_affordability(
    debit: Decimal,
    pref_min: Decimal,
    pref_max: Decimal,
    max_debit: Decimal,
    round_trip_fees: Decimal = ZERO,
) -> Decimal:
    """Peak inside ``[pref_min, pref_max]`` and penalize round-trip fee drag (> 8% of debit)."""
    if debit <= ZERO or debit > max_debit:
        return ZERO
    if pref_min <= debit <= pref_max:
        base = ONE
    elif debit < pref_min and pref_min > ZERO:
        # Penalize contracts far below preferred range (typically illiquid far-OTM contracts)
        base = Decimal("0.35") + Decimal("0.65") * _clamp01(debit / pref_min)
    else:
        span = max(Decimal("0.01"), max_debit - pref_max)
        base = Decimal("0.40") + Decimal("0.60") * _clamp01(ONE - (debit - pref_max) / span)

    if round_trip_fees > ZERO:
        fee_ratio = round_trip_fees / debit
        if fee_ratio > Decimal("0.08"):
            fee_mult = max(
                Decimal("0.15"),
                _clamp01(ONE - (fee_ratio - Decimal("0.08")) * Decimal("2.2")),
            )
            return _clamp01(base * fee_mult)
    return base


def _score_iv_and_theta(
    iv: Decimal | None,
    theta: Decimal | None,
    ask: Decimal | None,
) -> Decimal:
    # Moderate IV (~0.18 - 0.55) preferred for long intraday options; penalize extreme IV crush risk
    if iv is None:
        iv_score = Decimal("0.50")
    elif Decimal("0.15") <= iv <= Decimal("0.55"):
        iv_score = ONE
    elif iv < Decimal("0.15"):
        iv_score = Decimal("0.60")
    else:
        iv_score = _clamp01(ONE - (iv - Decimal("0.55")) / Decimal("0.95"))

    # Penalize severe daily theta bleed (> 8% of option premium per day)
    theta_pen = ZERO
    if theta is not None and ask is not None and ask > ZERO:
        daily_decay_ratio = abs(theta) / ask
        if daily_decay_ratio > Decimal("0.08"):
            theta_pen = min(Decimal("0.35"), (daily_decay_ratio - Decimal("0.08")) * Decimal(2))
    return _clamp01(iv_score - theta_pen)


def _score_strategy_alignment(
    right: OptionRight,
    scan: UnderlyingScanRow | None,
    signal_quality: Decimal,
) -> Decimal:
    sq = _clamp01(signal_quality)
    if scan is None or scan.market_direction == "awaiting_data":
        return Decimal("0.50") * sq
    aligned = (right is OptionRight.CALL and scan.market_direction == "bullish") or (
        right is OptionRight.PUT and scan.market_direction == "bearish"
    )
    opposed = (right is OptionRight.CALL and scan.market_direction == "bearish") or (
        right is OptionRight.PUT and scan.market_direction == "bullish"
    )
    trend_factor = Decimal(scan.trend_strength) / HUNDRED
    breakout_bonus = (
        Decimal("0.15")
        if (
            (
                right is OptionRight.CALL
                and scan.breakout_signal in {"resistance_breakout", "bullish_retest"}
            )
            or (
                right is OptionRight.PUT
                and scan.breakout_signal in {"support_breakdown", "bearish_retest"}
            )
        )
        else ZERO
    )
    if aligned:
        base = Decimal("0.60") + Decimal("0.30") * trend_factor + breakout_bonus
    elif opposed:
        base = Decimal("0.15")
    else:
        base = Decimal("0.45")
    return _clamp01(base * (Decimal("0.5") + Decimal("0.5") * sq))


@dataclass(frozen=True, slots=True)
class RankedContract:
    leg: EnrichedOptionLeg
    total_score: Decimal  # 0..100
    component_scores: dict[str, Decimal]  # each 0..100 before weighting
    weighted_contributions: dict[str, Decimal]
    risk_decision: OptionsRiskDecision


@dataclass(frozen=True, slots=True)
class ContractSelectionReport:
    underlying_symbol: str
    evaluated_count: int
    eligible_count: int
    rejected_count: int
    rejection_counts: dict[str, int]
    weights: ContractScoringWeights
    ranked: tuple[RankedContract, ...]


class OptionsContractSelector:
    def __init__(self, risk_engine: OptionsRiskEngine | None = None) -> None:
        self._risk = risk_engine or OptionsRiskEngine()

    def rank_contracts(
        self,
        candidates: Sequence[EnrichedOptionLeg],
        *,
        limits: OptionsRiskLimits,
        portfolio: OptionsPortfolioState,
        quotes_by_occ: dict[str, OptionQuote],
        weights: ContractScoringWeights | None = None,
        underlying_scan: UnderlyingScanRow | None = None,
        desired_right: OptionRight | None = None,
        signal_quality: Decimal = Decimal("0.75"),
        planned_stop_loss_pct: Decimal | None = Decimal("30"),
        now: datetime,
        top_n: int = 15,
    ) -> ContractSelectionReport:
        w = weights or ContractScoringWeights()
        w.validate()

        rejection_counts: dict[str, int] = {}
        ranked_list: list[RankedContract] = []
        underlying = (
            candidates[0].underlying_symbol
            if candidates
            else (underlying_scan.symbol if underlying_scan else "")
        )

        round_trip_fees = (
            limits.commission_per_contract_open
            + limits.commission_per_contract_close
            + (limits.fees_per_contract * Decimal(2))
        )

        for leg in candidates:
            if desired_right is not None and leg.right is not desired_right:
                rejection_counts["direction_mismatch"] = (
                    rejection_counts.get("direction_mismatch", 0) + 1
                )
                continue

            if leg.ask is None or leg.ask <= ZERO or leg.total_debit is None:
                for r in leg.ineligible_reasons or ("no_executable_ask",):
                    rejection_counts[r] = rejection_counts.get(r, 0) + 1
                continue

            proposal = OptionsOrderProposal(
                occ_symbol=leg.occ_symbol,
                underlying_symbol=leg.underlying_symbol,
                right=leg.right,
                strike=leg.strike,
                days_to_expiration=leg.days_to_expiration,
                contract_active=True,
                action=OptionsOrderAction.BUY_TO_OPEN.value,
                order_type="limit",
                quantity=1,
                limit_price=leg.ask,
                multiplier=leg.multiplier,
                planned_stop_loss_pct=planned_stop_loss_pct,
            )
            rdec = self._risk.evaluate(
                proposal,
                limits,
                portfolio,
                quotes_by_occ.get(leg.occ_symbol),
                now=now,
            )
            if not rdec.approved:
                for f in rdec.failures:
                    rejection_counts[f.name] = rejection_counts.get(f.name, 0) + 1
                continue

            comp_01 = {
                "liquidity": _score_liquidity(leg.volume, leg.open_interest),
                "spread": _score_spread(leg.spread_pct, limits.max_spread_pct),
                "strategy_alignment": _score_strategy_alignment(
                    leg.right, underlying_scan, signal_quality
                ),
                "delta_suitability": _score_delta(leg.delta),
                "affordability": _score_affordability(
                    leg.total_debit,
                    limits.preferred_premium_min,
                    limits.preferred_premium_max,
                    limits.max_premium_per_trade,
                    round_trip_fees,
                ),
                "iv_suitability": _score_iv_and_theta(leg.implied_volatility, leg.theta, leg.ask),
            }
            comp_100 = {k: (v * HUNDRED).quantize(Decimal("0.01")) for k, v in comp_01.items()}
            w_map = {
                "liquidity": w.liquidity,
                "spread": w.spread,
                "strategy_alignment": w.strategy_alignment,
                "delta_suitability": w.delta_suitability,
                "affordability": w.affordability,
                "iv_suitability": w.iv_suitability,
            }
            contrib = {k: (comp_01[k] * w_map[k]).quantize(Decimal("0.01")) for k in comp_01}
            total = sum(contrib.values(), ZERO).quantize(Decimal("0.01"))
            ranked_list.append(
                RankedContract(
                    leg=leg,
                    total_score=total,
                    component_scores=comp_100,
                    weighted_contributions=contrib,
                    risk_decision=rdec,
                )
            )

        ranked_list.sort(
            key=lambda r: (r.total_score, -(r.leg.spread_pct or HUNDRED)), reverse=True
        )
        return ContractSelectionReport(
            underlying_symbol=underlying,
            evaluated_count=len(candidates),
            eligible_count=len(ranked_list),
            rejected_count=len(candidates) - len(ranked_list),
            rejection_counts=rejection_counts,
            weights=w,
            ranked=tuple(ranked_list[: max(1, top_n)]),
        )
