"""Unit tests for the deterministic Options AI proposal validator and scan indicator summary."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from scalper.agents.options_bridge import scan_row_indicators, validate_options_proposal
from scalper.ai_providers.schemas import (
    MarketRegimeLabel,
    OptionsContext,
    OptionsContractCandidateContext,
    OptionsDecisionOutput,
    OptionsExitConditions,
)

TS = datetime(2026, 12, 16, 15, 30, tzinfo=UTC)
OCC = "SPY   270105C00600000"
LIMITS = {
    "max_contracts": 1,
    "max_premium_per_trade": "150",
    "commission_per_contract_open": "1.00",
    "fees_per_contract": "0.10",
}


def _ctx(bp: str = "500") -> OptionsContext:
    return OptionsContext(
        agent_id="a1",
        underlying="SPY",
        as_of=TS,
        underlying_price=Decimal("600"),
        eligible_contracts=[
            OptionsContractCandidateContext(
                contract_id=OCC,
                expiration="2027-01-05",
                dte=20,
                right="call",
                strike=Decimal("600"),
                bid=Decimal("0.98"),
                ask=Decimal("1.00"),
                spread_pct=Decimal("2"),
                volume=100,
                open_interest=1000,
                estimated_debit_usd=Decimal("100"),
                estimated_fees_usd=Decimal("1.10"),
                selector_score=Decimal("80"),
            )
        ],
        available_buying_power_usd=Decimal(bp),
        settled_cash_usd=Decimal(bp),
        risk_limits=LIMITS,
    )


def _out(**kw: object) -> OptionsDecisionOutput:
    base: dict[str, object] = {
        "agent_id": "a1",
        "underlying": "SPY",
        "timestamp": TS,
        "market_regime": MarketRegimeLabel.BULLISH_TREND,
        "decision": "BUY_CALL",
        "contract_id": OCC,
        "expiration": "2027-01-05",
        "strike": Decimal("600"),
        "quantity": 1,
        "limit_price": Decimal("1.00"),
        "confidence": 0.7,
        "strategy": "momentum",
        "exit_conditions": OptionsExitConditions(
            profit_target_percent=Decimal("30"), stop_loss_percent=Decimal("20")
        ),
        "reasoning": ["ok"],
    }
    base.update(kw)
    return OptionsDecisionOutput(**base)  # type: ignore[arg-type]


def test_valid_proposal_recomputes_cost_deterministically() -> None:
    v = validate_options_proposal(_out(), context=_ctx(), limits=LIMITS)
    assert v.approved and v.actionable
    assert v.quantity == 1
    assert v.estimated_debit_usd == Decimal("100.00")
    assert v.estimated_fees_usd == Decimal("1.10")
    assert v.estimated_total_cost_usd == Decimal("101.10")


def test_rejects_wrong_direction_quantity_and_limit_bounds() -> None:
    v = validate_options_proposal(
        _out(decision="BUY_PUT", quantity=4, limit_price=Decimal("1.25")),
        context=_ctx(),
        limits=LIMITS,
    )
    assert not v.approved
    joined = " ".join(v.rejection_reasons)
    assert "direction_mismatch" in joined
    assert "quantity_exceeds_limit" in joined
    assert "limit_above_ask" in joined

    low = validate_options_proposal(
        _out(limit_price=Decimal("0.50")), context=_ctx(), limits=LIMITS
    )
    assert any("limit_below_bid" in r for r in low.rejection_reasons)


def test_rejects_non_whitelisted_contract_and_insufficient_buying_power() -> None:
    off = validate_options_proposal(
        _out(contract_id="SPY   270105C00700000"), context=_ctx(), limits=LIMITS
    )
    assert not off.approved and "contract_not_eligible" in off.rejection_reasons[0]

    poor = validate_options_proposal(_out(), context=_ctx(bp="50"), limits=LIMITS)
    assert any("exceeds_buying_power" in r for r in poor.rejection_reasons)


def test_no_trade_is_non_actionable_and_scan_summary_handles_missing_data() -> None:
    v = validate_options_proposal(
        _out(
            decision="NO_TRADE",
            contract_id=None,
            limit_price=None,
            exit_conditions=None,
            quantity=0,
        ),
        context=_ctx(),
        limits=LIMITS,
    )
    assert not v.actionable and not v.approved
    assert scan_row_indicators(None) == {"data_status": "unavailable"}
