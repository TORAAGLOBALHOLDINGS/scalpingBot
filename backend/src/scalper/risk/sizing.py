"""Position sizing and slippage estimation.

Sizing is FIXED-FRACTIONAL on current equity. Because equity falls after a loss, the
next position can only shrink, never grow, after losses (no martingale). Size is also
capped by ``max_position_quote`` minus existing exposure and by available cash net of
the entry fee, then rounded DOWN to the exchange step.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.domain.enums import Side
from scalper.exchanges.base import ProductRules
from scalper.exchanges.rules import round_quantity
from scalper.risk.models import AccountState, RiskLimits

if TYPE_CHECKING:
    from scalper.instruments.models import Instrument

BPS = Decimal(10_000)


@dataclass(frozen=True, slots=True)
class SizingResult:
    quantity: Decimal
    quote: Decimal
    entry_fee: Decimal
    limited_by: str  # which constraint bound the size
    reason: str | None = None  # set when quantity == 0

    @property
    def ok(self) -> bool:
        return self.quantity > 0


def size_entry(
    limits: RiskLimits,
    account: AccountState,
    price: Decimal,
    rules: ProductRules,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
    *,
    instrument: Instrument | None = None,
    stop_price: Decimal | None = None,
) -> SizingResult:
    if instrument is not None:
        from scalper.risk.asset_profiles import size_by_instrument

        out = size_by_instrument(
            instrument=instrument,
            limits=limits,
            account=account,
            price=price,
            fees=fees,
            liquidity=liquidity,
            stop_price=stop_price,
        )
        return SizingResult(
            quantity=out.quantity,
            quote=out.notional_quote,
            entry_fee=out.entry_fee_quote,
            limited_by=out.limited_by,
            reason=out.reason,
        )

    if price <= 0:
        return SizingResult(Decimal(0), Decimal(0), Decimal(0), "price", "price must be positive")
    candidates = {
        "capital_per_trade": max(account.equity_quote, Decimal(0))
        * limits.capital_per_trade_pct
        / Decimal(100),
        "max_position": max(limits.max_position_quote - account.exposure_quote, Decimal(0)),
        "available_cash": max(account.available_quote, Decimal(0)) / (1 + fees.rate(liquidity)),
    }
    limited_by, quote = min(candidates.items(), key=lambda kv: kv[1])
    qty = round_quantity(quote / price, rules)
    notional = qty * price

    def rejected(reason: str) -> SizingResult:
        return SizingResult(Decimal(0), Decimal(0), Decimal(0), limited_by, reason)

    if qty <= 0 or qty < rules.base_min_size:
        return rejected("size below exchange minimum quantity")
    if notional < rules.quote_min_size:
        return rejected(f"notional {notional} below exchange minimum {rules.quote_min_size}")
    if qty > rules.base_max_size:
        qty = round_quantity(rules.base_max_size, rules)
        notional = qty * price
        limited_by = "exchange_max"
    return SizingResult(qty, notional, fees.fee(notional, liquidity), limited_by)


@dataclass(frozen=True, slots=True)
class FillEstimate:
    avg_price: Decimal
    slippage_bps: Decimal  # vs best price on the consumed side; >= 0
    fillable: bool  # visible depth covers the full quantity
    levels_used: int


def estimate_market_fill(
    side: Side,
    quantity: Decimal,
    asks: list[tuple[Decimal, Decimal]],
    bids: list[tuple[Decimal, Decimal]],
) -> FillEstimate | None:
    """Walk the visible book: buys consume asks, sells consume bids."""
    levels = asks if side is Side.BUY else bids
    if not levels or quantity <= 0:
        return None
    best = levels[0][0]
    remaining, cost, used = quantity, Decimal(0), 0
    for price, qty in levels:
        take = min(remaining, qty)
        cost += take * price
        remaining -= take
        used += 1
        if remaining <= 0:
            break
    filled = quantity - remaining
    if filled <= 0:
        return None
    avg = cost / filled
    slip = (avg - best) / best * BPS if side is Side.BUY else (best - avg) / best * BPS
    return FillEstimate(avg, max(slip, Decimal(0)), remaining <= 0, used)
