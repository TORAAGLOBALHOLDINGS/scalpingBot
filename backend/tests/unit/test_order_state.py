"""Unit tests for the authoritative order state machine (``scalper.execution.state_machine``)."""

from __future__ import annotations

import pytest

from scalper.domain.enums import ExitReason
from scalper.domain.enums import OrderState as S
from scalper.execution.state_machine import (
    _ALLOWED,
    OPEN_STATES,
    TERMINAL_STATES,
    UNRESOLVED_STATES,
    InvalidOrderTransition,
    can_transition,
    decode_exit_reason,
    encode_purpose,
    validate_transition,
)
from scalper.risk.models import IntentPurpose


def test_every_state_has_transition_entry() -> None:
    assert set(_ALLOWED) == {None, *set(S)}
    assert UNRESOLVED_STATES.issubset(OPEN_STATES)
    assert OPEN_STATES.isdisjoint(TERMINAL_STATES)


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATES))
def test_terminal_states_have_no_exits(terminal: S) -> None:
    for target in S:
        assert not can_transition(terminal, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (None, S.PENDING_SUBMIT),
        (S.PENDING_SUBMIT, S.SUBMITTED),
        (S.PENDING_SUBMIT, S.CANCELED),
        (S.SUBMITTED, S.ACCEPTED),
        (S.SUBMITTED, S.UNKNOWN),
        (S.UNKNOWN, S.FILLED),
        (S.ACCEPTED, S.PARTIALLY_FILLED),
        (S.PARTIALLY_FILLED, S.PARTIALLY_FILLED),
        (S.PARTIALLY_FILLED, S.FILLED),
        (S.PARTIALLY_FILLED, S.CANCELED),
    ],
)
def test_legal_transitions(current: S | None, target: S) -> None:
    validate_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (None, S.FILLED),
        (S.PENDING_SUBMIT, S.FILLED),  # cannot be filled without being submitted
        (S.PENDING_SUBMIT, S.ACCEPTED),
        (S.FILLED, S.ACCEPTED),
        (S.CANCELED, S.FILLED),
        (S.ACCEPTED, S.SUBMITTED),
        (S.ACCEPTED, S.REJECTED),
        (S.PARTIALLY_FILLED, S.ACCEPTED),
    ],
)
def test_illegal_transitions(current: S | None, target: S) -> None:
    with pytest.raises(InvalidOrderTransition):
        validate_transition(current, target)


def test_purpose_encoding_round_trip() -> None:
    assert encode_purpose(IntentPurpose.ENTRY) == "entry"
    assert encode_purpose(IntentPurpose.EXIT, ExitReason.STOP_LOSS) == "exit:stop_loss"
    assert decode_exit_reason("exit:take_profit") is ExitReason.TAKE_PROFIT
    assert decode_exit_reason("exit:unknown_reason") is ExitReason.SIGNAL
