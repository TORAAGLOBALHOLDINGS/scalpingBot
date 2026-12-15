"""Unit tests for `merge_bar_series`, `_score_affordability` fee-drag down-ranking,
`build_risk_profile_debit_note` proportional loss-cap coherence warning, and the 12-panel
Grafana Options Operations Dashboard JSON."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from scalper.options.domain.enums import OptionsAccountType
from scalper.options.marketdata.bar_store import merge_bar_series
from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.persistence.models import OptionsRiskProfile
from scalper.options.selection.selector import _score_affordability
from scalper.options.services.config import build_risk_profile_debit_note


def test_merge_bar_series_chronological_and_live_wins_on_collision() -> None:
    t0 = datetime(2026, 12, 15, 14, 30, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=5)
    t2 = t0 + timedelta(minutes=10)

    persisted = [
        UnderlyingBar(
            "IWM",
            t1,
            Decimal("220"),
            Decimal("221"),
            Decimal("219"),
            Decimal("220.5"),
            Decimal("100000"),
        ),
        UnderlyingBar(
            "IWM",
            t0,
            Decimal("219"),
            Decimal("220"),
            Decimal("218.5"),
            Decimal("219.8"),
            Decimal("95000"),
        ),
    ]
    live = [
        UnderlyingBar(
            "IWM",
            t1,
            Decimal("220"),
            Decimal("221.4"),
            Decimal("219"),
            Decimal("221.1"),
            Decimal("145000"),
        ),
        UnderlyingBar(
            "IWM",
            t2,
            Decimal("221.1"),
            Decimal("222"),
            Decimal("221"),
            Decimal("221.8"),
            Decimal("160000"),
        ),
    ]

    merged = merge_bar_series(persisted, live)
    assert [b.ts for b in merged] == [t0, t1, t2]
    assert merged[1].close == Decimal("221.1")
    assert merged[1].volume == Decimal("145000")


def test_score_affordability_penalizes_high_fee_drag_penny_contracts() -> None:
    # $6.00 penny contract in [$5, $10] preferred range with $1.30 fees (21.7% fee drag!)
    no_fee_score = _score_affordability(
        Decimal("6.00"),
        Decimal("5.00"),
        Decimal("10.00"),
        Decimal("15.00"),
        round_trip_fees=Decimal("0"),
    )
    high_fee_score = _score_affordability(
        Decimal("6.00"),
        Decimal("5.00"),
        Decimal("10.00"),
        Decimal("15.00"),
        round_trip_fees=Decimal("1.30"),
    )
    assert no_fee_score == Decimal("1")
    assert high_fee_score < Decimal("0.75")

    # $120 ATM contract in [$80, $180] range with $1.30 round-trip fees (1.08% < 8% threshold)
    atm_low_drag = _score_affordability(
        Decimal("120.00"),
        Decimal("80.00"),
        Decimal("180.00"),
        Decimal("300.00"),
        round_trip_fees=Decimal("1.30"),
    )
    assert atm_low_drag == Decimal("1")


def test_build_risk_profile_debit_note_flags_incoherent_loss_cap() -> None:
    incoherent = OptionsRiskProfile(
        name="Scaled Capital Unscaled Loss Cap",
        account_type=OptionsAccountType.CASH,
        starting_capital=Decimal("2000"),
        max_premium_per_trade=Decimal("300"),
        preferred_premium_min=Decimal("60"),
        preferred_premium_max=Decimal("180"),
        max_contracts=1,
        max_loss_per_trade=Decimal("5"),
        max_daily_loss=Decimal("7"),
        max_trades_per_day=1,
        max_open_positions=1,
        max_consecutive_losses=2,
        allow_overnight=False,
        allow_0dte=False,
        settled_cash_only=True,
        allowed_rights=["call", "put"],
        min_dte=14,
        max_dte=30,
        allowed_underlyings=["IWM", "SPY", "QQQ"],
        trading_start="09:45",
        trading_end="15:30",
        force_exit_time="15:45",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("10"),
        max_quote_age_seconds=5,
    )
    warn_note = build_risk_profile_debit_note(incoherent)
    assert "Coherence Warning:" in warn_note
    assert "~$12.33" in warn_note

    incoherent.max_loss_per_trade = Decimal("95")
    clean_note = build_risk_profile_debit_note(incoherent)
    assert "Coherence Warning:" not in clean_note


def test_grafana_options_dashboard_has_12_valid_panels() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    dash_path = repo_root / "infra" / "grafana" / "dashboards" / "scalper-options-trading.json"
    payload = json.loads(dash_path.read_text(encoding="utf-8"))
    panels = payload["panels"]
    assert payload["uid"] == "scalper-options-trading"
    assert len(panels) == 12
    ids = [p["id"] for p in panels]
    assert len(ids) == len(set(ids))
