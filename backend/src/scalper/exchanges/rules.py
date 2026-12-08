"""Exchange order rules: quantity/price rounding and min/max size validation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext

from scalper.core.money import MONEY_CONTEXT
from scalper.domain.enums import Side
from scalper.exchanges.base import ProductRules


def default_product_rules(symbol: str = "BTC/USD", *, exchange: str = "coinbase") -> ProductRules:
    """Resolve offline product rules from ``InstrumentRegistry`` when registered, falling back
    to conservative spot defaults when live catalog rules have not been injected."""
    from scalper.instruments.registry import get_instrument_registry

    registered = get_instrument_registry().get_by_symbol(symbol, exchange=exchange)
    if registered is not None:
        return registered.to_product_rules()

    base, quote = symbol.split("/", 1) if "/" in symbol else (symbol, "USD")
    return ProductRules(
        symbol=symbol,
        exchange_symbol=f"{base}-{quote}",
        base_asset=base,
        quote_asset=quote,
        base_increment=Decimal("0.00000001"),
        price_increment=Decimal("0.01"),
        base_min_size=Decimal("0.00000001"),
        base_max_size=Decimal("3400"),
        quote_min_size=Decimal("1"),
        quote_max_size=Decimal("150000000"),
        trading_enabled=True,
    )


def _round_to_step(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    with localcontext(MONEY_CONTEXT):
        units = (value / step).to_integral_value(rounding=rounding)
        return (units * step).quantize(step)


def round_quantity(qty: Decimal, rules: ProductRules) -> Decimal:
    """Always round DOWN: never order more than intended / affordable."""
    return _round_to_step(qty, rules.base_increment, ROUND_FLOOR)


def round_limit_price(price: Decimal, side: Side, rules: ProductRules) -> Decimal:
    """Round toward the passive side: buys down, sells up (never worse than intended)."""
    rounding = ROUND_FLOOR if side is Side.BUY else ROUND_CEILING
    return _round_to_step(price, rules.price_increment, rounding)


@dataclass(frozen=True, slots=True)
class RuleViolation:
    code: str
    message: str


def validate_order(qty: Decimal, price: Decimal, rules: ProductRules) -> list[RuleViolation]:
    """Check an order (quantity at an approximate price) against the product rules."""
    problems: list[RuleViolation] = []
    if not rules.trading_enabled or rules.cancel_only:
        problems.append(RuleViolation("PRODUCT_NOT_TRADABLE", f"{rules.symbol} is {rules.status}"))
    if qty <= 0:
        problems.append(RuleViolation("QTY_NOT_POSITIVE", "quantity must be positive"))
        return problems
    if round_quantity(qty, rules) != qty:
        problems.append(
            RuleViolation("QTY_STEP", f"quantity not a multiple of {rules.base_increment}")
        )
    if qty < rules.base_min_size:
        problems.append(RuleViolation("QTY_BELOW_MIN", f"quantity below {rules.base_min_size}"))
    if qty > rules.base_max_size:
        problems.append(RuleViolation("QTY_ABOVE_MAX", f"quantity above {rules.base_max_size}"))
    notional = qty * price
    if notional < rules.quote_min_size:
        problems.append(
            RuleViolation("NOTIONAL_BELOW_MIN", f"notional below {rules.quote_min_size}")
        )
    if notional > rules.quote_max_size:
        problems.append(
            RuleViolation("NOTIONAL_ABOVE_MAX", f"notional above {rules.quote_max_size}")
        )
    return problems
