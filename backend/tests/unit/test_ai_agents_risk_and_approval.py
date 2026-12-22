"""Unit tests for ``GoldAgentRiskProfile`` global overrides and structured AI decision geometry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from scalper.agents.risk_validator import GoldAgentRiskProfile
from scalper.ai_providers.schemas import (
    DecisionAction,
    EntryOrderProposal,
    MarketRegimeLabel,
    TradeDecisionOutput,
)


def test_global_risk_overrides_enforce_stricter_bounds() -> None:
    agent_prof = GoldAgentRiskProfile(
        max_risk_per_trade_pct=Decimal("3.0"),
        max_daily_loss_usd=Decimal("500"),
        min_risk_reward_ratio=Decimal("1.2"),
        max_spread_bps=Decimal("40"),
        cooldown_minutes_after_loss=5,
        allow_short_entries=True,
    )
    merged = agent_prof.merge_global_overrides(
        {
            "max_risk_per_trade_pct": "1.0",
            "max_daily_loss_usd": "150",
            "min_risk_reward_ratio": "1.8",
            "max_spread_bps": "20",
            "cooldown_minutes_after_loss": 20,
            "allow_short_entries": False,
        }
    )
    assert merged.max_risk_per_trade_pct == Decimal("1.0")
    assert merged.max_daily_loss_usd == Decimal("150")
    assert merged.min_risk_reward_ratio == Decimal("1.8")
    assert merged.max_spread_bps == Decimal("20")
    assert merged.cooldown_minutes_after_loss == 20
    assert merged.allow_short_entries is False


def test_trade_decision_schema_rejects_inverted_stops_and_checks_expiry() -> None:
    ts = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        TradeDecisionOutput(
            agent_id="gold_1",
            symbol="XAU/USD",
            timestamp=ts,
            market_regime=MarketRegimeLabel.BULLISH_TREND,
            decision=DecisionAction.BUY,
            strategy="breakout_retest",
            timeframe="5m",
            confidence=0.75,
            entry=EntryOrderProposal(order_type="LIMIT", price=Decimal("2650.00")),
            stop_loss=Decimal("2652.00"),  # invalid: stop above BUY entry
            take_profit=Decimal("2658.00"),
            reasoning=["Invalid stop"],
        )

    valid = TradeDecisionOutput(
        agent_id="gold_1",
        symbol="XAU/USD",
        timestamp=ts,
        market_regime=MarketRegimeLabel.BULLISH_TREND,
        decision=DecisionAction.BUY,
        strategy="breakout_retest",
        timeframe="5m",
        confidence=0.78,
        entry=EntryOrderProposal(order_type="LIMIT", price=Decimal("2650.00")),
        stop_loss=Decimal("2647.00"),
        take_profit=Decimal("2656.00"),
        validity_seconds=60,
        reasoning=["HTF bullish", "Support retest"],
    )
    assert valid.is_expired(now=ts + timedelta(seconds=30)) is False
    assert valid.is_expired(now=ts + timedelta(seconds=61)) is True
