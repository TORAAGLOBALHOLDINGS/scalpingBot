"""Fee model and trading-cost estimates (Decimal only)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from scalper.core.money import bps

# Conservative fallback when the exchange fee tier is unknown: Coinbase Advanced
# entry-tier spot fees for U.S. users (verify periodically; ADR-001).
DEFAULT_MAKER_RATE = Decimal("0.006")
DEFAULT_TAKER_RATE = Decimal("0.012")


class Liquidity(StrEnum):
    MAKER = "maker"
    TAKER = "taker"


@dataclass(frozen=True, slots=True)
class FeeModel:
    maker_rate: Decimal
    taker_rate: Decimal

    def __post_init__(self) -> None:
        if not (Decimal(0) <= self.maker_rate < 1 and Decimal(0) <= self.taker_rate < 1):
            raise ValueError("fee rates must be fractions in [0, 1)")

    @classmethod
    def from_fee_tier(cls, tier: dict[str, Any] | None) -> FeeModel:
        """Build from ``exchange_accounts.fee_tier`` JSON; fall back to conservative defaults."""
        if tier and tier.get("maker_rate") is not None and tier.get("taker_rate") is not None:
            return cls(Decimal(str(tier["maker_rate"])), Decimal(str(tier["taker_rate"])))
        return cls(DEFAULT_MAKER_RATE, DEFAULT_TAKER_RATE)

    def rate(self, liquidity: Liquidity) -> Decimal:
        return self.maker_rate if liquidity is Liquidity.MAKER else self.taker_rate

    def fee(self, quote_amount: Decimal, liquidity: Liquidity) -> Decimal:
        """Fee in quote currency for a fill of ``quote_amount`` notional."""
        if quote_amount < 0:
            raise ValueError("quote_amount must be non-negative")
        return quote_amount * self.rate(liquidity)


@dataclass(frozen=True, slots=True)
class RoundTripCost:
    """Expected cost of entering and exiting, as a fraction of notional."""

    entry_fee: Decimal
    exit_fee: Decimal
    spread: Decimal
    slippage: Decimal

    @property
    def total(self) -> Decimal:
        return self.entry_fee + self.exit_fee + self.spread + self.slippage


def round_trip_cost(
    fees: FeeModel,
    *,
    spread_bps: Decimal,
    slippage_bps: Decimal,
    entry: Liquidity = Liquidity.TAKER,
    exit_: Liquidity = Liquidity.TAKER,
) -> RoundTripCost:
    """Crossing the spread once (buy at ask, sell at bid) plus slippage on both legs."""
    return RoundTripCost(
        entry_fee=fees.rate(entry),
        exit_fee=fees.rate(exit_),
        spread=bps(spread_bps),
        slippage=bps(slippage_bps) * 2,
    )
