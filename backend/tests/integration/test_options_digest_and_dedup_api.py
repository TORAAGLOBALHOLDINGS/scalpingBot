"""Integration tests for:
1. Optional `max_paper_trades_per_day` in `GET/PUT /api/options/risk-profile`.
2. 5-Minute Bar Signal Deduplication & Pre-Chain Short-Circuit in `run_options_engine_cycle`.
3. Automated Post-Close RTH Readiness & Qualified Walk-Forward Tournament Digest
   (`POST /api/options/readiness/digest`, `GET /api/options/readiness/digests`, and `api.outbox`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from scalper.core.config import get_settings
from scalper.db.models.identity import User
from scalper.options.domain.enums import OptionsStrategyKind
from scalper.options.engine.runtime import run_options_engine_cycle
from scalper.options.marketdata.quotes import (
    OptionsQuoteCache,
    UnderlyingBar,
    get_options_quote_cache,
)
from scalper.options.persistence.models import (
    OptionsSignal,
    OptionsStrategy,
    OptionsStrategyVersion,
)
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


def _seed_rth_breakout_bars(cache: OptionsQuoteCache, symbol: str) -> list[UnderlyingBar]:
    """Seed 60 5m RTH bars across two sessions ending with a bullish Trend Continuation bar."""
    bars: list[UnderlyingBar] = []
    for i in range(60):
        if i < 30:
            ts = datetime(2026, 12, 14, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * i)
        else:
            ts = datetime(2026, 12, 15, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * (i - 30))
        px = Decimal("11.00") + Decimal(i) * Decimal("0.03")
        vol = Decimal("220000") if i < 57 else Decimal("780000")
        bars.append(
            UnderlyingBar(
                symbol=symbol,
                ts=ts,
                open=px - Decimal("0.02"),
                high=px + Decimal("0.04"),
                low=px - Decimal("0.04"),
                close=px + Decimal("0.02"),
                volume=vol,
            )
        )
    cache.put_bars(symbol, "5m", bars)
    cache.upsert_underlying_quote(
        symbol,
        bid=bars[-1].close - Decimal("0.01"),
        ask=bars[-1].close + Decimal("0.01"),
        last=bars[-1].close,
        prev_close=bars[0].close,
        day_volume=Decimal("15000000"),
        ts=bars[-1].ts,
        source="test",
    )
    return bars


async def test_risk_profile_paper_cap_5m_signal_dedup_and_post_close_qualified_digest(
    api: ApiHarness,
) -> None:
    email = "digest-dedup@example.com"
    await api.signup_verified(email)
    cache = get_options_quote_cache()
    bars = _seed_rth_breakout_bars(cache, "F")
    latest_bar_ts = bars[-1].ts

    # 1. Verify PUT /api/options/risk-profile persists & clears max_paper_trades_per_day
    get_p = await api.client.get("/api/options/risk-profile")
    assert get_p.status_code == 200, get_p.text
    assert get_p.json()["max_paper_trades_per_day"] is None

    put_p = await api.client.put(
        "/api/options/risk-profile",
        json={"max_paper_trades_per_day": 3, "max_trades_per_day": 0},
    )
    assert put_p.status_code == 200, put_p.text
    assert put_p.json()["max_paper_trades_per_day"] == 3
    assert put_p.json()["max_trades_per_day"] == 0

    # Clear max_paper_trades_per_day back to null so max_trades_per_day=0 triggers pre-chain block
    clear_p = await api.client.put(
        "/api/options/risk-profile",
        json={"max_paper_trades_per_day": None},
    )
    assert clear_p.status_code == 200, clear_p.text
    assert clear_p.json()["max_paper_trades_per_day"] is None
    assert clear_p.json()["max_trades_per_day"] == 0

    # 2. Enable a PAPER strategy on F and verify pre-chain short-circuit + 5m bar deduplication
    user = (await api.session.execute(select(User).where(User.email == email))).scalar_one()
    strat = OptionsStrategy(
        user_id=user.id,
        name="Dedup Trend F",
        strategy_kind=OptionsStrategyKind.TREND_CONTINUATION,
        description="Verify 5m bar dedup & pre-chain short-circuit",
        timeframe="5m",
        enabled_paper=True,
        enabled_live=False,
        is_experimental=False,
        active_version=1,
        underlyings=["F"],
        risk_overrides={},
    )
    api.session.add(strat)
    await api.session.flush()
    api.session.add(
        OptionsStrategyVersion(
            user_id=user.id,
            strategy_id=strat.id,
            version=1,
            parameters={"min_relative_volume": 1.0, "min_roc_pct": 0.05},
            entry_rules={},
            exit_rules={"profit_target_pct": 25, "stop_threshold_pct": 30, "max_hold_minutes": 90},
            backtest_config={},
        )
    )
    await api.session.commit()

    # Tick #1 at latest_bar_ts: emits 1 signal with outcome == "portfolio_limit_reached"
    stats_1 = await run_options_engine_cycle(
        api.session,
        get_settings(),
        cache,
        refresh_live_quotes=False,
        reconcile_brokers=False,
        now=latest_bar_ts,
    )
    await api.session.commit()
    assert stats_1["signals"] == 1
    assert stats_1.get("portfolio_blocked", 0) == 1

    # Tick #2 15s later on the SAME 5m candle: deduplicated (zero duplicate OptionsSignal rows!)
    stats_2 = await run_options_engine_cycle(
        api.session,
        get_settings(),
        cache,
        refresh_live_quotes=False,
        reconcile_brokers=False,
        now=latest_bar_ts + timedelta(seconds=15),
    )
    await api.session.commit()
    assert stats_2["signals"] == 0
    assert stats_2.get("deduplicated_bar_signals", 0) == 1

    sig_count = (
        await api.session.execute(
            select(func.count(OptionsSignal.id)).where(OptionsSignal.strategy_id == strat.id)
        )
    ).scalar_one()
    assert sig_count == 1

    diag_r = await api.client.get("/api/options/signals/diagnostics")
    assert diag_r.status_code == 200, diag_r.text
    diag = diag_r.json()
    assert diag["outcomes"]["portfolio_limit_reached"] == 1
    assert diag["top_rejection_reasons"]["max_trades_per_day_reached"] == 1

    # Restore max_trades_per_day=1 before running the post-close tournament digest
    restore_p = await api.client.put(
        "/api/options/risk-profile",
        json={"max_trades_per_day": 1, "max_paper_trades_per_day": 2},
    )
    assert restore_p.status_code == 200, restore_p.text

    # 3. Import two-sided historical option chain quotes across the 60 5m bars on F so the
    # post-close digest runs a QUALIFIED (`is_approximation=False`) walk-forward tournament!
    csv_lines = [
        "occ_symbol,ts,bid,ask,delta,implied_volatility,volume,open_interest,underlying_price"
    ]
    for b in bars:
        intr = max(Decimal("0.01"), (b.close - Decimal("11.50")) * Decimal("0.55"))
        bid_c = (Decimal("0.07") + intr * Decimal("0.05")).quantize(Decimal("0.01"))
        ask_c = (bid_c + Decimal("0.01")).quantize(Decimal("0.01"))
        csv_lines.append(
            f"F261231C00012000,{b.ts.isoformat()},{bid_c},{ask_c},0.48,0.34,800,3200,{b.close}"
        )
        csv_lines.append(
            f"F261231P00012000,{b.ts.isoformat()},0.08,0.09,-0.46,0.35,650,2900,{b.close}"
        )

    imp_r = await api.client.post(
        "/api/options/backtests/import-quotes",
        json={"format": "csv", "source": "opra_test", "payload": "\n".join(csv_lines)},
    )
    assert imp_r.status_code == 201, imp_r.text
    assert imp_r.json()["quotes_upserted"] == 120

    emails_before = len(api.outbox.outbox)
    dig_r = await api.client.post(
        "/api/options/readiness/digest",
        json={"session_date": "2026-12-15", "send_email": True, "force": True},
    )
    assert dig_r.status_code == 200, dig_r.text
    dig = dig_r.json()
    assert dig["session_date"] == "2026-12-15"
    assert dig["tournament_data_quality"] == "qualified_historical_chains"
    assert dig["tournament_is_approximation"] is False
    assert "F" in dig["tournament_underlyings"]
    assert dig["email_delivered"] is True

    # Verify email was delivered to outbox with plain-text digest and zero credentials/tokens
    assert len(api.outbox.outbox) == emails_before + 1
    sent_msg = api.outbox.outbox[-1]
    assert sent_msg.to == email
    assert "2026-12-15 RTH Digest" in sent_msg.subject
    assert "qualified_historical_chains" in sent_msg.body
    assert "refresh_token" not in sent_msg.body.lower()
    assert "client_secret" not in sent_msg.body.lower()

    # Verify GET /api/options/readiness/digests returns the persisted digest
    list_r = await api.client.get("/api/options/readiness/digests?limit=5")
    assert list_r.status_code == 200, list_r.text
    listed = list_r.json()
    assert len(listed) >= 1
    assert listed[0]["session_date"] == "2026-12-15"
    assert listed[0]["tournament_is_approximation"] is False
