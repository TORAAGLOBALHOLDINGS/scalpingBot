"""Options OMS state machine, policy guardrails, deterministic idempotency keys, and signed
preview confirmation tokens (§8 & §3.6)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from base64 import urlsafe_b64decode, urlsafe_b64encode
from decimal import Decimal

from scalper.options.domain.enums import (
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsOrderType,
    OptionsTimeInForce,
    OptionsTradingMode,
)

PREVIEW_TTL_SECONDS = 180

WORKING_ORDER_STATUSES: frozenset[OptionsOrderStatus] = frozenset(
    {
        OptionsOrderStatus.PENDING_SUBMIT,
        OptionsOrderStatus.SUBMITTED,
        OptionsOrderStatus.ACCEPTED,
        OptionsOrderStatus.PARTIALLY_FILLED,
        OptionsOrderStatus.UNKNOWN,
    }
)

ALLOWED_TRANSITIONS: dict[OptionsOrderStatus, frozenset[OptionsOrderStatus]] = {
    OptionsOrderStatus.PENDING_SUBMIT: frozenset(
        {
            OptionsOrderStatus.SUBMITTED,
            OptionsOrderStatus.ACCEPTED,
            OptionsOrderStatus.PARTIALLY_FILLED,
            OptionsOrderStatus.FILLED,
            OptionsOrderStatus.CANCELED,
            OptionsOrderStatus.REJECTED,
            OptionsOrderStatus.UNKNOWN,
        }
    ),
    OptionsOrderStatus.SUBMITTED: frozenset(
        {
            OptionsOrderStatus.ACCEPTED,
            OptionsOrderStatus.PARTIALLY_FILLED,
            OptionsOrderStatus.FILLED,
            OptionsOrderStatus.CANCELED,
            OptionsOrderStatus.REJECTED,
            OptionsOrderStatus.EXPIRED,
            OptionsOrderStatus.UNKNOWN,
        }
    ),
    OptionsOrderStatus.ACCEPTED: frozenset(
        {
            OptionsOrderStatus.ACCEPTED,
            OptionsOrderStatus.PARTIALLY_FILLED,
            OptionsOrderStatus.FILLED,
            OptionsOrderStatus.CANCELED,
            OptionsOrderStatus.REJECTED,
            OptionsOrderStatus.EXPIRED,
        }
    ),
    OptionsOrderStatus.PARTIALLY_FILLED: frozenset(
        {
            OptionsOrderStatus.PARTIALLY_FILLED,
            OptionsOrderStatus.FILLED,
            OptionsOrderStatus.CANCELED,
            OptionsOrderStatus.EXPIRED,
        }
    ),
    # UNKNOWN orders are NEVER re-submitted; they transition only when reconciliation resolves them.
    OptionsOrderStatus.UNKNOWN: frozenset(
        {
            OptionsOrderStatus.SUBMITTED,
            OptionsOrderStatus.ACCEPTED,
            OptionsOrderStatus.PARTIALLY_FILLED,
            OptionsOrderStatus.FILLED,
            OptionsOrderStatus.CANCELED,
            OptionsOrderStatus.REJECTED,
            OptionsOrderStatus.EXPIRED,
        }
    ),
    OptionsOrderStatus.FILLED: frozenset(),
    OptionsOrderStatus.CANCELED: frozenset(),
    OptionsOrderStatus.REJECTED: frozenset(),
    OptionsOrderStatus.EXPIRED: frozenset(),
}


class OptionsOmsError(Exception):
    """Base domain exception for Options OMS violations."""


class OptionsProhibitedOrderError(OptionsOmsError):
    """Raised when an order attempts naked shorts, multi-leg spreads, market orders, margin, etc."""


class OptionsInvalidTransitionError(OptionsOmsError):
    """Raised on an illegal order lifecycle transition."""


class OptionsPreviewTokenError(OptionsOmsError):
    """Raised when a submit call lacks a valid, unexpired preview token matching order params."""


def assert_valid_transition(current: OptionsOrderStatus, target: OptionsOrderStatus) -> None:
    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise OptionsInvalidTransitionError(
            f"Illegal options order transition: {current.value} -> {target.value}"
        )


def enforce_long_single_leg_limit_policy(
    *,
    action: str,
    order_type: str,
    time_in_force: str = "day",
    quantity: int,
    limit_price: Decimal,
    leg_count: int = 1,
    use_margin: bool = False,
    auto_exercise: bool = False,
) -> tuple[OptionsOrderAction, OptionsOrderType, OptionsTimeInForce]:
    """Hard code-level gate enforcing §8 prohibitions BEFORE any order row or broker payload."""
    if leg_count != 1:
        raise OptionsProhibitedOrderError(
            "Multi-leg options orders are prohibited; only single-leg long calls/puts "
            "are permitted."
        )
    if use_margin:
        raise OptionsProhibitedOrderError("Margin borrowing is prohibited for options orders.")
    if auto_exercise:
        raise OptionsProhibitedOrderError("Automatic exercise strategies are prohibited.")

    act_norm = action.strip().lower()
    if act_norm in {"sell_to_open", "buy_to_close", "short", "write"}:
        raise OptionsProhibitedOrderError(
            f"Prohibited options action '{action}': naked/short options writing is disabled. "
            "Only buy_to_open and sell_to_close are permitted."
        )
    try:
        parsed_action = OptionsOrderAction(act_norm)
    except ValueError:
        raise OptionsProhibitedOrderError(
            f"Unsupported options action '{action}'. Permitted: buy_to_open, sell_to_close."
        ) from None

    ot_norm = order_type.strip().lower()
    if ot_norm != OptionsOrderType.LIMIT.value:
        raise OptionsProhibitedOrderError(
            f"Unsupported order type '{order_type}': only limit orders are permitted for options."
        )
    parsed_type = OptionsOrderType.LIMIT

    try:
        parsed_tif = OptionsTimeInForce(time_in_force.strip().lower())
    except ValueError:
        raise OptionsProhibitedOrderError(
            f"Unsupported time_in_force '{time_in_force}'. Permitted: day, ioc, gtc."
        ) from None

    if quantity <= 0:
        raise OptionsProhibitedOrderError("Contract quantity must be a positive integer.")
    if limit_price <= 0:
        raise OptionsProhibitedOrderError("Limit price must be positive.")

    return parsed_action, parsed_type, parsed_tif


def build_client_order_id(
    *,
    user_id: uuid.UUID,
    occ_symbol: str,
    action: OptionsOrderAction,
    idempotency_key: str,
) -> str:
    """Deterministic broker-safe client order id (<= 36 chars) for idempotent submissions."""
    clean_key = idempotency_key.strip()
    if not clean_key:
        raise OptionsOmsError("idempotency_key is required")
    digest = hashlib.sha256(
        f"{user_id}:{occ_symbol.strip()}:{action.value}:{clean_key}".encode()
    ).hexdigest()[:24]
    return f"opt-{digest}"


def _canonical_price(p: Decimal) -> str:
    return format(p.normalize(), "f")


def issue_preview_token(
    secret: bytes,
    *,
    user_id: uuid.UUID,
    trading_mode: OptionsTradingMode,
    occ_symbol: str,
    action: OptionsOrderAction,
    quantity: int,
    limit_price: Decimal,
    now_epoch: int | None = None,
    ttl_seconds: int = PREVIEW_TTL_SECONDS,
) -> tuple[str, int]:
    """Create an HMAC-signed preview token proving pre-trade risk review occurred."""
    now_s = int(now_epoch if now_epoch is not None else time.time())
    exp = now_s + ttl_seconds
    payload = {
        "u": str(user_id),
        "m": trading_mode.value,
        "s": occ_symbol,
        "a": action.value,
        "q": quantity,
        "p": _canonical_price(limit_price),
        "exp": exp,
    }
    body = urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    ).decode()
    sig = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}", exp


def verify_preview_token(
    secret: bytes,
    token: str,
    *,
    user_id: uuid.UUID,
    trading_mode: OptionsTradingMode,
    occ_symbol: str,
    action: OptionsOrderAction,
    quantity: int,
    limit_price: Decimal,
    now_epoch: int | None = None,
) -> str:
    """Verify preview token signature, expiry, and exact parameter binding. Returns token sha256."""
    if not token or "." not in token:
        raise OptionsPreviewTokenError("Missing or malformed preview confirmation token.")
    body, sig = token.split(".", 1)
    expected = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        raise OptionsPreviewTokenError("Invalid preview confirmation token signature.")
    try:
        raw = urlsafe_b64decode(body.encode()).decode()
        data = json.loads(raw)
    except Exception as exc:
        raise OptionsPreviewTokenError("Corrupted preview confirmation token.") from exc

    now_s = int(now_epoch if now_epoch is not None else time.time())
    if int(data.get("exp", 0)) < now_s:
        raise OptionsPreviewTokenError(
            "Preview confirmation token expired; re-preview the order with fresh quotes."
        )
    if (
        data.get("u") != str(user_id)
        or data.get("m") != trading_mode.value
        or data.get("s") != occ_symbol
        or data.get("a") != action.value
        or int(data.get("q", -1)) != quantity
        or data.get("p") != _canonical_price(limit_price)
    ):
        raise OptionsPreviewTokenError(
            "Order parameters changed since preview; run preview again before confirming."
        )
    return hashlib.sha256(token.encode()).hexdigest()
