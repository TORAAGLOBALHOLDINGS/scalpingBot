from decimal import Decimal

import pytest

from scalper.core.money import bps, compact, floor_to_step, plain, quantize_db, to_decimal


def test_float_is_rejected() -> None:
    with pytest.raises(TypeError):
        to_decimal(0.1)  # type: ignore[arg-type]


def test_bool_is_rejected() -> None:
    with pytest.raises(TypeError):
        to_decimal(True)


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        to_decimal(bad)


def test_invalid_string_rejected() -> None:
    with pytest.raises(ValueError):
        to_decimal("12abc")


def test_str_and_int_accepted_exactly() -> None:
    assert to_decimal("0.1") + to_decimal("0.2") == Decimal("0.3")
    assert to_decimal(5) == Decimal(5)


def test_quantize_db_half_even() -> None:
    assert quantize_db(Decimal("1.0000000000000000005")) == Decimal("1.000000000000000000")
    assert quantize_db(Decimal("1.0000000000000000015")) == Decimal("1.000000000000000002")


@pytest.mark.parametrize(
    ("value", "step", "expected"),
    [
        (Decimal("0.123456789"), Decimal("0.00001"), Decimal("0.12345")),
        (Decimal("65432.17"), Decimal("0.01"), Decimal("65432.17")),
        (Decimal("65432.179"), Decimal("0.01"), Decimal("65432.17")),
        (Decimal("0.000009"), Decimal("0.00001"), Decimal("0.00000")),
        (Decimal("10"), Decimal("0.5"), Decimal("10.0")),
    ],
)
def test_floor_to_step_rounds_down(value: Decimal, step: Decimal, expected: Decimal) -> None:
    result = floor_to_step(value, step)
    assert result == expected
    assert result <= value


def test_floor_to_step_rejects_nonpositive_step() -> None:
    with pytest.raises(ValueError):
        floor_to_step(Decimal(1), Decimal(0))


def test_bps() -> None:
    assert bps(Decimal(10)) == Decimal("0.001")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("100.500000000000000000", "100.5"), ("100.000000000000000000", "100"),
     ("0.000000010000000000", "0.00000001"), ("0E-18", "0"), ("47700.01", "47700.01")],
)  # fmt: skip
def test_compact(raw: str, expected: str) -> None:
    out = compact(Decimal(raw))
    assert plain(out) == expected and out == Decimal(raw)
