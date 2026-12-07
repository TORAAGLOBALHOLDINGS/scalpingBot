"""Order lifecycle state machine (pure, no I/O).

The execution engine must route every state change through
``assert_transition`` so impossible transitions (e.g. FILLED -> ACCEPTED) are
caught instead of silently corrupting position state.
"""

from __future__ import annotations

from scalper.domain.enums import OrderState as S

TERMINAL_STATES: frozenset[S] = frozenset({S.FILLED, S.CANCELED, S.REJECTED, S.EXPIRED})

# States in which the order may still be live on the exchange.
OPEN_STATES: frozenset[S] = frozenset(
    {S.PENDING_SUBMIT, S.SUBMITTED, S.ACCEPTED, S.PARTIALLY_FILLED, S.UNKNOWN}
)

ALLOWED_TRANSITIONS: dict[S, frozenset[S]] = {
    S.PENDING_SUBMIT: frozenset({S.SUBMITTED, S.REJECTED}),
    # A fast exchange may report fills before we process the ack.
    S.SUBMITTED: frozenset(
        {S.ACCEPTED, S.PARTIALLY_FILLED, S.FILLED, S.REJECTED, S.UNKNOWN, S.EXPIRED, S.CANCELED}
    ),
    S.UNKNOWN: frozenset(
        {S.ACCEPTED, S.PARTIALLY_FILLED, S.FILLED, S.CANCELED, S.REJECTED, S.EXPIRED}
    ),
    S.ACCEPTED: frozenset({S.PARTIALLY_FILLED, S.FILLED, S.CANCELED, S.EXPIRED}),
    S.PARTIALLY_FILLED: frozenset({S.PARTIALLY_FILLED, S.FILLED, S.CANCELED, S.EXPIRED}),
    S.FILLED: frozenset(),
    S.CANCELED: frozenset(),
    S.REJECTED: frozenset(),
    S.EXPIRED: frozenset(),
}


class InvalidOrderTransition(Exception):
    def __init__(self, current: S, target: S) -> None:
        super().__init__(f"illegal order transition {current.value} -> {target.value}")
        self.current = current
        self.target = target


def can_transition(current: S, target: S) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def assert_transition(current: S, target: S) -> None:
    if not can_transition(current, target):
        raise InvalidOrderTransition(current, target)


def is_terminal(state: S) -> bool:
    return state in TERMINAL_STATES
