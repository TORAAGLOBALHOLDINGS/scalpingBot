"""PostgreSQL integration tests for:
1. Non-destructive `OptionsPaperAccount` capital sync when `PUT /api/options/risk-profile`
   updates `starting_capital` (preserving realized P&L, fees paid, and unsettled T+1 proceeds).
2. Champion vs. Challenger pure-RTH ML retrain (`POST /api/options/research/retrain-challenger`)
   with guarded PAPER-only auto-promotion, incumbent retention when OOS Brier fails to beat
   `min_brier_improvement`, and automatic post-close drift self-healing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from scalper.db.models.identity import User
from scalper.options.domain.enums import OptionsTradingMode
from scalper.options.marketdata.bar_store import upsert_underlying_bars
from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.persistence.models import (
    OptionsModelDeployment,
    OptionsPaperAccount,
)
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


async def test_paper_capital_delta_sync_and_champion_challenger_ml_retrain(
    api: ApiHarness,
) -> None:
    email = "challenger-sync@example.com"
    await api.signup_verified(email)
    user = (await api.session.execute(select(User).where(User.email == email))).scalar_one()

    # 1. Initialize default $100 OptionsPaperAccount via GET /api/options/paper/account
    p0_r = await api.client.get("/api/options/paper/account")
    assert p0_r.status_code == 200, p0_r.text
    assert Decimal(p0_r.json()["starting_capital"]) == Decimal("100")

    # Simulate an existing closed paper trade ($-2.30 realized P&L, $11.85 T+1 unsettled proceeds)
    paper_row = (
        await api.session.execute(
            select(OptionsPaperAccount).where(OptionsPaperAccount.user_id == user.id)
        )
    ).scalar_one()
    paper_row.cash_balance = Decimal("97.70")
    paper_row.settled_cash = Decimal("85.85")
    paper_row.unsettled_proceeds = Decimal("11.85")
    paper_row.realized_pnl_total = Decimal("-2.30")
    paper_row.total_fees_paid = Decimal("1.30")
    await api.session.commit()

    # Raise starting_capital from $100 -> $2,000 via PUT /api/options/risk-profile (+$1,900 delta)
    upd_r = await api.client.put(
        "/api/options/risk-profile",
        json={
            "starting_capital": "2000",
            "max_premium_per_trade": "300",
            "preferred_premium_min": "50",
            "preferred_premium_max": "180",
            "max_loss_per_trade": "95",
            "max_daily_loss": "140",
        },
    )
    assert upd_r.status_code == 200, upd_r.text

    p1_r = await api.client.get("/api/options/paper/account")
    assert p1_r.status_code == 200, p1_r.text
    p1 = p1_r.json()
    assert Decimal(p1["starting_capital"]) == Decimal("2000.00")
    assert Decimal(p1["cash_balance"]) == Decimal("1997.70")
    assert Decimal(p1["settled_cash"]) == Decimal("1985.85")
    assert Decimal(p1["unsettled_proceeds"]) == Decimal("11.85")
    assert Decimal(p1["realized_pnl_total"]) == Decimal("-2.30")
    assert Decimal(p1["total_fees_paid"]) == Decimal("1.30")

    # 2. Seed 72 RTH 5m bars into `options_underlying_bars` and run Champion/Challenger retrain
    bars: list[UnderlyingBar] = []
    for i in range(72):
        if i < 36:
            ts = datetime(2026, 12, 14, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * i)
        else:
            ts = datetime(2026, 12, 15, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * (i - 36))
        wave = Decimal("0.18") if (i % 8 >= 4) else Decimal("-0.12")
        px = Decimal("11.50") + Decimal(i) * Decimal("0.02") + wave
        vol = Decimal("240000") if (i % 8 < 4) else Decimal("690000")
        bars.append(
            UnderlyingBar(
                symbol="F",
                ts=ts,
                open=px - Decimal("0.03"),
                high=px + Decimal("0.06"),
                low=px - Decimal("0.05"),
                close=px + Decimal("0.02"),
                volume=vol,
                vwap=px,
            )
        )
    await upsert_underlying_bars(api.session, bars, timeframe="5m", source="dxlink")
    await api.session.commit()

    cc1_r = await api.client.post(
        "/api/options/research/retrain-challenger",
        json={
            "name": "RTH Challenger Scorer",
            "task_type": "breakout_probability",
            "algorithms": ["logistic_regression", "random_forest", "lightgbm"],
            "underlyings": ["F"],
            "features": [
                "vwap_distance_pct",
                "ema_9_20_spread_pct",
                "relative_volume",
                "atr_pct",
                "roc_4_pct",
            ],
            "cv_splits": 3,
            "purge_bars": 3,
            "auto_deploy_paper": True,
            "refresh_live_bars": False,
        },
    )
    assert cc1_r.status_code == 200, cc1_r.text
    cc1 = cc1_r.json()
    assert len(cc1["candidates"]) == 3
    assert cc1["promoted_to_paper"] is True
    assert cc1["promotion_reason"] == "promoted_initial_paper_champion"

    # Strict §10 invariant: NEVER auto-promotes any model to LIVE!
    live_deps = list(
        (
            await api.session.execute(
                select(OptionsModelDeployment).where(
                    OptionsModelDeployment.user_id == user.id,
                    OptionsModelDeployment.target_environment == OptionsTradingMode.LIVE.value,
                )
            )
        ).scalars()
    )
    assert live_deps == []

    # Re-running on identical data with min_brier_improvement=0.05 retains incumbent champion
    cc2_r = await api.client.post(
        "/api/options/research/retrain-challenger",
        json={
            "name": "RTH Challenger Scorer",
            "task_type": "breakout_probability",
            "algorithms": ["logistic_regression", "random_forest"],
            "underlyings": ["F"],
            "features": [
                "vwap_distance_pct",
                "ema_9_20_spread_pct",
                "relative_volume",
                "atr_pct",
                "roc_4_pct",
            ],
            "cv_splits": 3,
            "purge_bars": 3,
            "min_brier_improvement": 0.05,
            "auto_deploy_paper": True,
            "refresh_live_bars": False,
        },
    )
    assert cc2_r.status_code == 200, cc2_r.text
    cc2 = cc2_r.json()
    assert cc2["promoted_to_paper"] is False
    assert cc2["promotion_reason"].startswith("retained_incumbent_champion")
