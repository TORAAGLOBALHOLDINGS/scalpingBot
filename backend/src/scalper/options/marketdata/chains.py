"""Options Chain Explorer enrichment & filtering (§3.4).

Combines brokerage ``OptionChain`` strikes with live ``OptionQuote`` bid/ask + Greeks from
``OptionsQuoteCache``, computes intrinsic/extrinsic/break-even values, validates quote freshness
(never substituting ``last`` for executable ``ask``/``bid``), and filters contracts against
explicit user filters and the active ``OptionsRiskProfile``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from scalper.options.brokers.base import ChainExpiration, OptionChain
from scalper.options.domain.enums import OptionRight
from scalper.options.marketdata.quotes import (
    OptionQuote,
    OptionsQuoteCache,
    compute_intrinsic_extrinsic_breakeven,
    evaluate_quote_freshness,
)
from scalper.options.persistence.models import OptionsRiskProfile

HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class ChainFilterSpec:
    expiration: date | None = None
    right: Literal["all", "call", "put"] = "all"
    max_strike_distance_pct: Decimal | None = Decimal("10")
    min_delta: Decimal | None = None
    max_delta: Decimal | None = None
    max_debit: Decimal | None = None
    min_iv: Decimal | None = None
    max_iv: Decimal | None = None
    min_volume: Decimal | None = None
    min_open_interest: Decimal | None = None
    max_spread_pct: Decimal | None = None
    affordable_only: bool = False
    profile_eligible_only: bool = False


@dataclass(frozen=True, slots=True)
class EnrichedOptionLeg:
    occ_symbol: str
    streamer_symbol: str | None
    underlying_symbol: str
    expiration: date
    days_to_expiration: int
    right: OptionRight
    strike: Decimal
    multiplier: int
    bid: Decimal | None
    ask: Decimal | None
    mid: Decimal | None
    last: Decimal | None  # display only; NEVER treated as executable
    spread: Decimal | None
    spread_pct: Decimal | None
    volume: Decimal | None
    open_interest: Decimal | None
    implied_volatility: Decimal | None
    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None
    intrinsic_value: Decimal | None
    extrinsic_value: Decimal | None
    breakeven_price: Decimal | None
    total_debit: Decimal | None
    estimated_open_fees: Decimal
    total_entry_cost: Decimal | None
    quote_fresh: bool
    quote_executable: bool
    quote_age_seconds: float | None
    freshness_reasons: tuple[str, ...]
    affordable: bool
    profile_eligible: bool
    ineligible_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EnrichedStrikeRow:
    strike: Decimal
    strike_distance_pct: Decimal | None
    call: EnrichedOptionLeg | None
    put: EnrichedOptionLeg | None


@dataclass(frozen=True, slots=True)
class EnrichedOptionChain:
    underlying_symbol: str
    underlying_price: Decimal | None
    shares_per_contract: int
    selected_expiration: date | None
    days_to_expiration: int | None
    available_expirations: tuple[ChainExpiration, ...]
    rows: tuple[EnrichedStrikeRow, ...]
    available_capital: Decimal
    max_debit_limit: Decimal


def _build_leg(
    *,
    occ_symbol: str,
    streamer_symbol: str | None,
    underlying_symbol: str,
    expiration: date,
    dte: int,
    right: OptionRight,
    strike: Decimal,
    multiplier: int,
    underlying_price: Decimal | None,
    quote: OptionQuote | None,
    profile: OptionsRiskProfile,
    available_capital: Decimal,
    now: datetime,
) -> EnrichedOptionLeg:
    fresh = evaluate_quote_freshness(
        quote, now=now, max_quote_age_seconds=profile.max_quote_age_seconds
    )
    bid = quote.bid if quote else None
    ask = quote.ask if quote else None
    mid = quote.mid if quote else None
    sp = quote.spread if quote else None
    sp_pct = quote.spread_pct_of_mid if quote else None

    open_fees = profile.commission_per_contract_open + profile.fees_per_contract
    fees_per_share = open_fees / Decimal(max(1, multiplier))

    # Strictly use `ask` (when positive and >= bid) for entry debit & break-even; NEVER `last`.
    exec_ask = ask if (ask is not None and ask > 0 and (bid is None or ask >= bid)) else None
    intrinsic, extrinsic, breakeven = compute_intrinsic_extrinsic_breakeven(
        right=right,
        strike=strike,
        underlying_price=underlying_price,
        option_price=exec_ask,
        fees_per_share=fees_per_share,
    )

    total_debit = (exec_ask * Decimal(multiplier)) if exec_ask is not None else None
    total_cost = (total_debit + open_fees) if total_debit is not None else None

    affordable = (
        total_debit is not None
        and total_cost is not None
        and total_debit <= profile.max_premium_per_trade
        and total_cost <= available_capital
    )

    ineligible: list[str] = []
    if underlying_symbol.upper() not in {str(s).upper() for s in profile.allowed_underlyings}:
        ineligible.append("underlying_not_allowed")
    if right.value not in {str(r).lower() for r in profile.allowed_rights}:
        ineligible.append("option_right_not_allowed")
    if dte == 0 and not profile.allow_0dte:
        ineligible.append("0dte_disabled")
    if not (profile.min_dte <= dte <= profile.max_dte):
        ineligible.append(f"dte_{dte}_outside_{profile.min_dte}_{profile.max_dte}")
    if not fresh.is_executable:
        ineligible.extend(fresh.reasons)
    if sp_pct is not None and sp_pct > profile.max_spread_pct:
        ineligible.append("spread_exceeds_profile_max")
    if total_debit is None:
        ineligible.append("no_executable_ask")
    else:
        if total_debit > profile.max_premium_per_trade:
            ineligible.append("debit_exceeds_max_premium")
        if total_cost is not None and total_cost > available_capital:
            ineligible.append("cost_exceeds_available_capital")

    return EnrichedOptionLeg(
        occ_symbol=occ_symbol,
        streamer_symbol=streamer_symbol,
        underlying_symbol=underlying_symbol,
        expiration=expiration,
        days_to_expiration=dte,
        right=right,
        strike=strike,
        multiplier=multiplier,
        bid=bid,
        ask=ask,
        mid=mid,
        last=quote.last if quote else None,
        spread=sp,
        spread_pct=sp_pct,
        volume=quote.volume if quote else None,
        open_interest=quote.open_interest if quote else None,
        implied_volatility=quote.implied_volatility if quote else None,
        delta=quote.delta if quote else None,
        gamma=quote.gamma if quote else None,
        theta=quote.theta if quote else None,
        vega=quote.vega if quote else None,
        intrinsic_value=intrinsic,
        extrinsic_value=extrinsic,
        breakeven_price=breakeven,
        total_debit=total_debit,
        estimated_open_fees=open_fees,
        total_entry_cost=total_cost,
        quote_fresh=fresh.is_fresh,
        quote_executable=fresh.is_executable,
        quote_age_seconds=fresh.age_seconds,
        freshness_reasons=fresh.reasons,
        affordable=affordable,
        profile_eligible=not ineligible,
        ineligible_reasons=tuple(dict.fromkeys(ineligible)),
    )


def _leg_matches_filters(leg: EnrichedOptionLeg | None, flt: ChainFilterSpec) -> bool:
    if leg is None:
        return False
    if flt.affordable_only and not leg.affordable:
        return False
    if flt.profile_eligible_only and not leg.profile_eligible:
        return False
    if flt.max_debit is not None and (leg.total_debit is None or leg.total_debit > flt.max_debit):
        return False
    if flt.max_spread_pct is not None and (
        leg.spread_pct is None or leg.spread_pct > flt.max_spread_pct
    ):
        return False
    if flt.min_volume is not None and (leg.volume is None or leg.volume < flt.min_volume):
        return False
    if flt.min_open_interest is not None and (
        leg.open_interest is None or leg.open_interest < flt.min_open_interest
    ):
        return False
    if flt.min_iv is not None and (
        leg.implied_volatility is None or leg.implied_volatility < flt.min_iv
    ):
        return False
    if flt.max_iv is not None and (
        leg.implied_volatility is None or leg.implied_volatility > flt.max_iv
    ):
        return False
    if flt.min_delta is not None:
        if leg.delta is None or abs(leg.delta) < flt.min_delta:
            return False
    if flt.max_delta is not None:
        if leg.delta is None or abs(leg.delta) > flt.max_delta:
            return False
    return True


def select_target_expiration(
    chain: OptionChain,
    profile: OptionsRiskProfile,
    requested: date | None,
) -> ChainExpiration | None:
    if not chain.expirations:
        return None
    if requested is not None:
        exact = next((e for e in chain.expirations if e.expiration == requested), None)
        if exact is not None:
            return exact
    # Default to the first expiration inside [profile.min_dte, profile.max_dte]
    in_window = [
        e
        for e in chain.expirations
        if profile.min_dte <= e.days_to_expiration <= profile.max_dte
        and (e.days_to_expiration > 0 or profile.allow_0dte)
    ]
    if in_window:
        return in_window[0]
    non_zero = [e for e in chain.expirations if e.days_to_expiration > 0]
    return non_zero[0] if non_zero else chain.expirations[0]


def build_enriched_chain(
    chain: OptionChain,
    cache: OptionsQuoteCache,
    profile: OptionsRiskProfile,
    *,
    filters: ChainFilterSpec | None = None,
    available_capital: Decimal | None = None,
    now: datetime | None = None,
) -> EnrichedOptionChain:
    flt = filters or ChainFilterSpec()
    ref_now = now or datetime.now(UTC)
    cap = available_capital if available_capital is not None else profile.starting_capital

    uq = cache.get_underlying_quote(chain.underlying_symbol)
    u_px = uq.mark if uq is not None else None

    exp = select_target_expiration(chain, profile, flt.expiration)
    if exp is None:
        return EnrichedOptionChain(
            underlying_symbol=chain.underlying_symbol,
            underlying_price=u_px,
            shares_per_contract=chain.shares_per_contract,
            selected_expiration=None,
            days_to_expiration=None,
            available_expirations=chain.expirations,
            rows=(),
            available_capital=cap,
            max_debit_limit=profile.max_premium_per_trade,
        )

    rows: list[EnrichedStrikeRow] = []
    for st in exp.strikes:
        dist_pct: Decimal | None = None
        if u_px is not None and u_px > 0:
            dist_pct = abs(st.strike - u_px) / u_px * HUNDRED
            if flt.max_strike_distance_pct is not None and dist_pct > flt.max_strike_distance_pct:
                continue

        call_leg: EnrichedOptionLeg | None = None
        put_leg: EnrichedOptionLeg | None = None

        if flt.right in {"all", "call"} and st.call_symbol:
            cq = cache.get_option_quote(st.call_symbol)
            call_leg = _build_leg(
                occ_symbol=st.call_symbol,
                streamer_symbol=st.call_streamer_symbol,
                underlying_symbol=chain.underlying_symbol,
                expiration=exp.expiration,
                dte=exp.days_to_expiration,
                right=OptionRight.CALL,
                strike=st.strike,
                multiplier=chain.shares_per_contract,
                underlying_price=u_px,
                quote=cq,
                profile=profile,
                available_capital=cap,
                now=ref_now,
            )
            if not _leg_matches_filters(call_leg, flt):
                call_leg = None

        if flt.right in {"all", "put"} and st.put_symbol:
            pq = cache.get_option_quote(st.put_symbol)
            put_leg = _build_leg(
                occ_symbol=st.put_symbol,
                streamer_symbol=st.put_streamer_symbol,
                underlying_symbol=chain.underlying_symbol,
                expiration=exp.expiration,
                dte=exp.days_to_expiration,
                right=OptionRight.PUT,
                strike=st.strike,
                multiplier=chain.shares_per_contract,
                underlying_price=u_px,
                quote=pq,
                profile=profile,
                available_capital=cap,
                now=ref_now,
            )
            if not _leg_matches_filters(put_leg, flt):
                put_leg = None

        if call_leg is None and put_leg is None:
            continue
        rows.append(
            EnrichedStrikeRow(
                strike=st.strike, strike_distance_pct=dist_pct, call=call_leg, put=put_leg
            )
        )

    return EnrichedOptionChain(
        underlying_symbol=chain.underlying_symbol,
        underlying_price=u_px,
        shares_per_contract=chain.shares_per_contract,
        selected_expiration=exp.expiration,
        days_to_expiration=exp.days_to_expiration,
        available_expirations=chain.expirations,
        rows=tuple(rows),
        available_capital=cap,
        max_debit_limit=profile.max_premium_per_trade,
    )
