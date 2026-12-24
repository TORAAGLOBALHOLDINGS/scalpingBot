"""Profit & loss for spot long round trips (Decimal only, fees in quote currency)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from scalper.domain.enums import TradeOutcome


@dataclass(frozen=True, slots=True)
class Fill:
    price: Decimal
    quantity: Decimal
    fee_quote: Decimal  # fee converted to quote currency
    quote_qty: Decimal | None = None

    def __post_init__(self) -> None:
        if self.price <= 0 or self.quantity <= 0 or self.fee_quote < 0:
            raise ValueError("invalid fill")
        if self.quote_qty is not None and self.quote_qty <= 0:
            raise ValueError("invalid fill quote_qty")

    @property
    def notional(self) -> Decimal:
        return self.quote_qty if self.quote_qty is not None else (self.price * self.quantity)


@dataclass(frozen=True, slots=True)
class RoundTripPnl:
    quantity: Decimal
    avg_entry: Decimal
    avg_exit: Decimal
    gross: Decimal
    fees: Decimal
    net: Decimal
    return_pct: Decimal  # net / entry cost (including entry fees), in percent
    outcome: TradeOutcome


def vwap_price(fills: list[Fill]) -> Decimal:
    qty = sum((f.quantity for f in fills), Decimal(0))
    if qty == 0:
        raise ValueError("no quantity")
    return sum((f.price * f.quantity for f in fills), Decimal(0)) / qty


def long_round_trip(entries: list[Fill], exits: list[Fill]) -> RoundTripPnl:
    """P&L of a fully closed long position (entry quantity must equal exit quantity)."""
    if not entries or not exits:
        raise ValueError("entries and exits are required")
    qty_in = sum((f.quantity for f in entries), Decimal(0))
    qty_out = sum((f.quantity for f in exits), Decimal(0))
    if qty_in != qty_out:
        raise ValueError(f"position not fully closed: in={qty_in} out={qty_out}")
    cost = sum((f.notional for f in entries), Decimal(0))
    proceeds = sum((f.notional for f in exits), Decimal(0))
    fees = sum((f.fee_quote for f in entries + exits), Decimal(0))
    gross = proceeds - cost
    net = gross - fees
    entry_fees = sum((f.fee_quote for f in entries), Decimal(0))
    basis = cost + entry_fees
    outcome = (
        TradeOutcome.WIN if net > 0 else TradeOutcome.LOSS if net < 0 else TradeOutcome.BREAKEVEN
    )
    return RoundTripPnl(
        quantity=qty_in, avg_entry=vwap_price(entries), avg_exit=vwap_price(exits), gross=gross,
        fees=fees, net=net, return_pct=net / basis * 100, outcome=outcome,
    )  # fmt: skip


def unrealized_long(
    quantity: Decimal,
    avg_entry: Decimal,
    mark: Decimal,
    exit_fee_rate: Decimal,
    *,
    contract_multiplier: Decimal = Decimal("1"),
) -> Decimal:
    """Mark-to-market P&L of an open long, net of the fee to exit at ``mark``."""
    if quantity <= 0:
        return Decimal(0)
    mult = contract_multiplier if contract_multiplier > 0 else Decimal("1")
    return (mark - avg_entry) * quantity * mult - mark * quantity * mult * exit_fee_rate
