import pytest

from scalper.domain.enums import OrderState as S
from scalper.domain.order_state import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    InvalidOrderTransition,
    assert_transition,
    can_transition,
)


def test_every_state_has_transition_entry() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(S)


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATES))
def test_terminal_states_have_no_exits(terminal: S) -> None:
    for target in S:
        assert not can_transition(terminal, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.PENDING_SUBMIT, S.SUBMITTED),
        (S.SUBMITTED, S.ACCEPTED),
        (S.SUBMITTED, S.UNKNOWN),
        (S.UNKNOWN, S.FILLED),
        (S.ACCEPTED, S.PARTIALLY_FILLED),
        (S.PARTIALLY_FILLED, S.PARTIALLY_FILLED),
        (S.PARTIALLY_FILLED, S.FILLED),
        (S.PARTIALLY_FILLED, S.CANCELED),
    ],
)
def test_legal_transitions(current: S, target: S) -> None:
    assert_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.PENDING_SUBMIT, S.FILLED),  # cannot be filled without being submitted
        (S.PENDING_SUBMIT, S.ACCEPTED),
        (S.FILLED, S.ACCEPTED),
        (S.CANCELED, S.FILLED),
        (S.ACCEPTED, S.SUBMITTED),
        (S.ACCEPTED, S.REJECTED),
        (S.PARTIALLY_FILLED, S.ACCEPTED),
    ],
)
def test_illegal_transitions(current: S, target: S) -> None:
    with pytest.raises(InvalidOrderTransition):
        assert_transition(current, target)
