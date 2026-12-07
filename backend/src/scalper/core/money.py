"""Decimal money helpers.

Financial values must never pass through ``float``. ``to_decimal`` refuses floats
outright so accidental float contamination fails loudly instead of silently
introducing representation error.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, localcontext

# NUMERIC(38, 18) in the database
DB_PRECISION = 38
DB_SCALE = 18
_QUANTUM = Decimal(1).scaleb(-DB_SCALE)

MONEY_CONTEXT = Context(prec=DB_PRECISION + 4, rounding=ROUND_HALF_EVEN)


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert to Decimal, rejecting floats and non-finite values."""
    if isinstance(value, bool):
        raise TypeError("bool is not a valid monetary value")
    if isinstance(value, float):
        raise TypeError("float is not allowed for monetary values; pass str or Decimal")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int | str):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"invalid decimal value: {value!r}") from exc
    else:
        raise TypeError(f"unsupported type for monetary value: {type(value).__name__}")
    if not result.is_finite():
        raise ValueError("monetary values must be finite")
    return result


def quantize_db(value: Decimal) -> Decimal:
    """Round half-even to the DB scale (18 dp)."""
    with localcontext(MONEY_CONTEXT):
        return value.quantize(_QUANTUM, rounding=ROUND_HALF_EVEN)


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Round DOWN to a multiple of ``step`` (exchange lot size / tick size)."""
    if step <= 0:
        raise ValueError("step must be positive")
    with localcontext(MONEY_CONTEXT):
        units = (value / step).to_integral_value(rounding=ROUND_DOWN)
        return (units * step).quantize(step)


def bps(value: Decimal) -> Decimal:
    """Convert basis points to a fraction: 10 bps -> 0.001."""
    return value / Decimal(10_000)


def compact(value: Decimal) -> Decimal:
    """Drop trailing zeros from DB NUMERIC(38,18) values without scientific notation:
    Decimal('100.500000000000000000') -> Decimal('100.5'); Decimal('100.000') -> Decimal('100')."""
    normalized = value.normalize()
    return normalized.quantize(Decimal(1)) if normalized.as_tuple().exponent > 0 else normalized  # type: ignore[operator]


def plain(value: Decimal) -> str:
    """Fixed-point string, never scientific notation: Decimal('1E-8') -> '0.00000001'."""
    return format(compact(value), "f")
