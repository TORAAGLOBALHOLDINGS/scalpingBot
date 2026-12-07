"""Order lifecycle state machine and purpose encoding.

Valid transitions enforce that:
1. Every order starts at ``PENDING_SUBMIT`` before any network/adapter call.
2. Timeouts / transport failures transition ``SUBMITTED -> UNKNOWN`` (never retried blindly).
3. Terminal states (``FILLED``, ``CANCELED``, ``REJECTED``, ``EXPIRED``) cannot transition.
"""

from __future__ import annotations

from scalper.domain.enums import ExitReason, OrderState
from scalper.risk.models import IntentPurpose

OPEN_STATES: frozenset[OrderState] = frozenset(
    {
        OrderState.PENDING_SUBMIT,
        OrderState.SUBMITTED,
        OrderState.ACCEPTED,
        OrderState.PARTIALLY_FILLED,
        OrderState.UNKNOWN,
    }
)

UNRESOLVED_STATES: frozenset[OrderState] = frozenset(
    {
        OrderState.PENDING_SUBMIT,
        OrderState.SUBMITTED,
        OrderState.UNKNOWN,
    }
)

TERMINAL_STATES: frozenset[OrderState] = frozenset(
    {
        OrderState.FILLED,
        OrderState.CANCELED,
        OrderState.REJECTED,
        OrderState.EXPIRED,
    }
)

_ALLOWED: dict[OrderState | None, frozenset[OrderState]] = {
    None: frozenset({OrderState.PENDING_SUBMIT}),
    OrderState.PENDING_SUBMIT: frozenset(
        {OrderState.SUBMITTED, OrderState.REJECTED, OrderState.CANCELED}
    ),
    OrderState.SUBMITTED: frozenset(
        {
            OrderState.ACCEPTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.REJECTED,
            OrderState.CANCELED,
            OrderState.EXPIRED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.UNKNOWN: frozenset(
        {
            OrderState.ACCEPTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.REJECTED,
            OrderState.CANCELED,
            OrderState.EXPIRED,
        }
    ),
    OrderState.ACCEPTED: frozenset(
        {
            OrderState.ACCEPTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.CANCELED,
            OrderState.EXPIRED,
        }
    ),
    OrderState.PARTIALLY_FILLED: frozenset(
        {
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.CANCELED,
            OrderState.EXPIRED,
        }
    ),
    OrderState.FILLED: frozenset(),
    OrderState.CANCELED: frozenset(),
    OrderState.REJECTED: frozenset(),
    OrderState.EXPIRED: frozenset(),
}


class InvalidOrderTransition(Exception):
    """Raised when an invalid order state transition is attempted."""


def can_transition(from_state: OrderState | None, to_state: OrderState) -> bool:
    return to_state in _ALLOWED.get(from_state, frozenset())


def validate_transition(from_state: OrderState | None, to_state: OrderState) -> None:
    if not can_transition(from_state, to_state):
        raise InvalidOrderTransition(f"invalid order transition: {from_state} -> {to_state}")


def encode_purpose(purpose: IntentPurpose, exit_reason: ExitReason | None = None) -> str:
    if purpose is IntentPurpose.ENTRY:
        return "entry"
    reason = exit_reason or ExitReason.SIGNAL
    return f"exit:{reason.value}"


def decode_exit_reason(purpose: str) -> ExitReason:
    if purpose.startswith("exit:"):
        raw = purpose.split(":", 1)[1]
        try:
            return ExitReason(raw)
        except ValueError:
            return ExitReason.SIGNAL
    return ExitReason.SIGNAL
