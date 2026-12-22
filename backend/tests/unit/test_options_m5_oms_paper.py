"""Unit tests for Options M5 OMS state machine, policy prohibitions, deterministic client_order_id,
and signed preview confirmation tokens."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from scalper.options.domain.enums import (
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsOrderType,
    OptionsTimeInForce,
    OptionsTradingMode,
)
from scalper.options.oms.state_machine import (
    OptionsInvalidTransitionError,
    OptionsPreviewTokenError,
    OptionsProhibitedOrderError,
    assert_valid_transition,
    build_client_order_id,
    enforce_long_single_leg_limit_policy,
    issue_preview_token,
    verify_preview_token,
)


def test_prohibits_naked_shorts_multi_leg_market_orders_margin_and_auto_exercise() -> None:
    # Valid single-leg BTO & STC limit orders succeed
    act, ot, tif = enforce_long_single_leg_limit_policy(
        action="buy_to_open",
        order_type="limit",
        time_in_force="day",
        quantity=1,
        limit_price=Decimal("0.10"),
    )
    assert act is OptionsOrderAction.BUY_TO_OPEN
    assert ot is OptionsOrderType.LIMIT
    assert tif is OptionsTimeInForce.DAY

    # Naked short / uncovered option writing blocked
    for bad_action in ("sell_to_open", "buy_to_close", "short", "write", "exercise"):
        with pytest.raises(OptionsProhibitedOrderError):
            enforce_long_single_leg_limit_policy(
                action=bad_action, order_type="limit", quantity=1, limit_price=Decimal("0.10")
            )

    # Market / stop orders blocked
    for bad_type in ("market", "stop", "stop_limit"):
        with pytest.raises(OptionsProhibitedOrderError):
            enforce_long_single_leg_limit_policy(
                action="buy_to_open", order_type=bad_type, quantity=1, limit_price=Decimal("0.10")
            )

    # Multi-leg spreads blocked
    with pytest.raises(OptionsProhibitedOrderError, match="Multi-leg"):
        enforce_long_single_leg_limit_policy(
            action="buy_to_open",
            order_type="limit",
            quantity=1,
            limit_price=Decimal("0.10"),
            leg_count=2,
        )

    # Margin borrowing blocked
    with pytest.raises(OptionsProhibitedOrderError, match="Margin"):
        enforce_long_single_leg_limit_policy(
            action="buy_to_open",
            order_type="limit",
            quantity=1,
            limit_price=Decimal("0.10"),
            use_margin=True,
        )

    # Automatic exercise blocked
    with pytest.raises(OptionsProhibitedOrderError, match="exercise"):
        enforce_long_single_leg_limit_policy(
            action="buy_to_open",
            order_type="limit",
            quantity=1,
            limit_price=Decimal("0.10"),
            auto_exercise=True,
        )


def test_order_state_machine_transitions_and_unknown_safety() -> None:
    assert_valid_transition(OptionsOrderStatus.PENDING_SUBMIT, OptionsOrderStatus.UNKNOWN)
    assert_valid_transition(OptionsOrderStatus.UNKNOWN, OptionsOrderStatus.ACCEPTED)
    assert_valid_transition(OptionsOrderStatus.UNKNOWN, OptionsOrderStatus.FILLED)
    assert_valid_transition(OptionsOrderStatus.ACCEPTED, OptionsOrderStatus.PARTIALLY_FILLED)
    assert_valid_transition(OptionsOrderStatus.PARTIALLY_FILLED, OptionsOrderStatus.FILLED)

    # Terminal states cannot transition anywhere
    for term in (
        OptionsOrderStatus.FILLED,
        OptionsOrderStatus.CANCELED,
        OptionsOrderStatus.REJECTED,
        OptionsOrderStatus.EXPIRED,
    ):
        assert term.is_terminal
        with pytest.raises(OptionsInvalidTransitionError):
            assert_valid_transition(term, OptionsOrderStatus.ACCEPTED)

    # UNKNOWN cannot move back to PENDING_SUBMIT (no blind re-submission)
    with pytest.raises(OptionsInvalidTransitionError):
        assert_valid_transition(OptionsOrderStatus.UNKNOWN, OptionsOrderStatus.PENDING_SUBMIT)


def test_deterministic_client_order_id_and_preview_token_binding() -> None:
    uid = uuid.uuid4()
    occ = "F     261231C00011000"
    cid1 = build_client_order_id(
        user_id=uid,
        occ_symbol=occ,
        action=OptionsOrderAction.BUY_TO_OPEN,
        idempotency_key="ticket-001",
    )
    cid2 = build_client_order_id(
        user_id=uid,
        occ_symbol=occ,
        action=OptionsOrderAction.BUY_TO_OPEN,
        idempotency_key="ticket-001",
    )
    assert cid1 == cid2
    assert cid1.startswith("opt-")
    assert len(cid1) <= 32

    secret = b"test-preview-hmac-secret-32bytes"
    tok, exp = issue_preview_token(
        secret,
        user_id=uid,
        trading_mode=OptionsTradingMode.PAPER,
        occ_symbol=occ,
        action=OptionsOrderAction.BUY_TO_OPEN,
        quantity=1,
        limit_price=Decimal("0.080"),
        now_epoch=1_700_000_000,
    )
    assert exp == 1_700_000_180

    # Exact match passes (normalized decimal 0.08 == 0.080)
    digest = verify_preview_token(
        secret,
        tok,
        user_id=uid,
        trading_mode=OptionsTradingMode.PAPER,
        occ_symbol=occ,
        action=OptionsOrderAction.BUY_TO_OPEN,
        quantity=1,
        limit_price=Decimal("0.08"),
        now_epoch=1_700_000_050,
    )
    assert len(digest) == 64

    # Parameter tampering fails
    with pytest.raises(OptionsPreviewTokenError, match="changed"):
        verify_preview_token(
            secret,
            tok,
            user_id=uid,
            trading_mode=OptionsTradingMode.PAPER,
            occ_symbol=occ,
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=2,
            limit_price=Decimal("0.08"),
            now_epoch=1_700_000_050,
        )

    # Expired token fails
    with pytest.raises(OptionsPreviewTokenError, match="expired"):
        verify_preview_token(
            secret,
            tok,
            user_id=uid,
            trading_mode=OptionsTradingMode.PAPER,
            occ_symbol=occ,
            action=OptionsOrderAction.BUY_TO_OPEN,
            quantity=1,
            limit_price=Decimal("0.08"),
            now_epoch=1_700_000_200,
        )


def test_is_sandbox_broker_routed_requires_active_sandbox_account_and_executor() -> None:
    from unittest.mock import MagicMock

    from scalper.options.domain.enums import OptionsAccountStatus, OptionsEnvironment
    from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
    from scalper.options.persistence.models import OptionsBrokerageAccount

    sbx_acct = OptionsBrokerageAccount(
        user_id=uuid.uuid4(),
        broker="tastytrade",
        environment=OptionsEnvironment.SANDBOX,
        label="tastytrade-sandbox",
        status=OptionsAccountStatus.ACTIVE,
        broker_account_number="5WP82027",
        trading_mode=OptionsTradingMode.PAPER,
        live_enabled=False,
    )
    prod_acct = OptionsBrokerageAccount(
        user_id=uuid.uuid4(),
        broker="tastytrade",
        environment=OptionsEnvironment.PRODUCTION,
        label="tastytrade-prod",
        status=OptionsAccountStatus.ACTIVE,
        broker_account_number="5WT99999",
        trading_mode=OptionsTradingMode.PAPER,
        live_enabled=False,
    )

    oms_no_exec = OptionsOrderManager(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        preview_secret=derive_preview_secret("sec"),
        live_executor=None,
    )
    assert oms_no_exec._is_sandbox_broker_routed(sbx_acct) is False

    oms_with_exec = OptionsOrderManager(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        preview_secret=derive_preview_secret("sec"),
        live_executor=MagicMock(),
    )
    assert oms_with_exec._is_sandbox_broker_routed(sbx_acct) is True
    # Production account in PAPER mode must NEVER auto-submit orders unless LIVE gates are open!
    assert oms_with_exec._is_sandbox_broker_routed(prod_acct) is False
