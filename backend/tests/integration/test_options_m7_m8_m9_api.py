"""Integration tests for Options M7 (Backtesting + CSV export + Journal + Performance),
M8 (Purged Walk-Forward ML Research + Model Deployment gate + Grounded GenAI), and
M9 (Triple-gated Live Execution authorization + Health endpoint)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from scalper.options.marketdata.quotes import UnderlyingBar, get_options_quote_cache
from tests.integration.conftest import ApiHarness
from tests.options_fixtures import (
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_REFRESH_TOKEN,
    TastyMock,
)

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")


def _seed_intraday_bars(symbol: str = "F", count: int = 85) -> None:
    cache = get_options_quote_cache()
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars: list[UnderlyingBar] = []
    for i in range(count):
        wave = Decimal(str(0.12 * ((i % 7) - 3)))
        px = Decimal("11.20") + Decimal(i) * Decimal("0.015") + wave
        bars.append(
            UnderlyingBar(
                symbol=symbol,
                ts=start + timedelta(minutes=5 * i),
                open=px - Decimal("0.03"),
                high=px + Decimal("0.09"),
                low=px - Decimal("0.08"),
                close=px,
                volume=Decimal(str(120_000 + (i % 6) * 30_000)),
            )
        )
    cache.put_bars(symbol, "5m", bars)


async def test_m7_m8_m9_backtest_journal_performance_ml_genai_and_live_gate(
    api: ApiHarness,
) -> None:
    from scalper.options.api.router import get_options_broker_factory
    from scalper.options.brokers.tastytrade.adapter import TastytradeAdapter

    tasty = TastyMock()
    api.app.dependency_overrides[get_options_broker_factory] = lambda: (  # type: ignore[attr-defined]
        lambda _b, env, creds: TastytradeAdapter(
            env, creds, transport=tasty.transport(), backoff_base=0.001
        )
    )
    try:
        await api.signup_verified()
        _seed_intraday_bars("F", 85)

        # --- M7: Backtest with missing historical option chains MUST be labeled approximation!
        strats = (await api.client.get("/api/options/strategies")).json()
        bt_res = await api.client.post(
            "/api/options/backtests",
            json={
                "strategy_id": strats[0]["id"],
                "underlyings": ["F"],
                "start_date": "2026-12-14",
                "end_date": "2026-12-16",
                "starting_capital": "1000",
                "slippage_bps": "25",
                "refresh_live_bars": False,
            },
        )
        assert bt_res.status_code == 201, bt_res.text
        bt = bt_res.json()
        assert bt["is_approximation"] is True
        assert bt["data_quality"] == "approximation_synthetic"
        assert "APPROXIMATION" in bt["data_quality_notice"]

        csv_exp = await api.client.get(f"/api/options/backtests/{bt['id']}/export?fmt=csv")
        assert csv_exp.status_code == 200
        assert "IS_APPROXIMATION=True" in csv_exp.text

        # --- M7b: Import historical two-sided option chain quotes -> QUALIFIED backtest!
        start_5m = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
        csv_lines = ["occ_symbol,ts,bid,ask,delta,implied_volatility,underlying_price"]
        for i in range(85):
            bar_ts = (start_5m + timedelta(minutes=5 * i)).isoformat()
            bid_px = Decimal("0.10") + Decimal(i % 8) * Decimal("0.01")
            ask_px = bid_px + Decimal("0.01")
            spot_px = Decimal("11.20") + Decimal(i) * Decimal("0.015")
            csv_lines.append(f"F261231C00011000,{bar_ts},{bid_px},{ask_px},0.52,0.34,{spot_px}")
            csv_lines.append(f"F261231P00011000,{bar_ts},{bid_px},{ask_px},-0.48,0.34,{spot_px}")
        # Also include 1 crossed row and 1 zero-bid row to verify strict rejection
        csv_lines.append("F261231C00011000,2026-12-15T18:00:00Z,0.16,0.12,0.50,0.34,11.50")
        csv_lines.append("F261231C00011000,2026-12-15T18:05:00Z,0.00,0.12,0.50,0.34,11.50")

        imp_r = await api.client.post(
            "/api/options/backtests/import-quotes",
            json={
                "format": "csv",
                "payload": "\n".join(csv_lines),
                "source": "opra_csv",
                "derive_underlying_bars": True,
            },
        )
        assert imp_r.status_code == 201, imp_r.text
        imp = imp_r.json()
        assert imp["contracts_upserted"] == 2
        assert imp["quotes_upserted"] == 170
        assert imp["skipped_invalid_rows"] == 2
        assert imp["rejection_reasons"]["crossed_bid_ask"] == 1
        assert imp["rejection_reasons"]["missing_or_nonpositive_bid_ask"] == 1

        cov_r = await api.client.get("/api/options/backtests/quote-coverage")
        assert cov_r.status_code == 200
        assert any(c["underlying_symbol"] == "F" and c["quote_rows"] >= 170 for c in cov_r.json())

        # Run backtest over the qualified chain archive -> is_approximation MUST be False!
        bt_qual_r = await api.client.post(
            "/api/options/backtests",
            json={
                "strategy_id": strats[0]["id"],
                "underlyings": ["F"],
                "start_date": "2026-12-15",
                "end_date": "2026-12-15",
                "starting_capital": "1000",
                "slippage_bps": "25",
                "refresh_live_bars": False,
            },
        )
        assert bt_qual_r.status_code == 201, bt_qual_r.text
        bt_qual = bt_qual_r.json()
        assert bt_qual["is_approximation"] is False
        assert bt_qual["data_quality"] == "qualified_historical_chains"

        # --- M7d: 4-Strategy Walk-Forward Tournament & PAPER-Only Promotion (§5 & §9)
        tour_r = await api.client.post(
            "/api/options/backtests/tournament",
            json={
                "underlyings": ["F"],
                "start_date": "2026-12-15",
                "end_date": "2026-12-15",
                "starting_capital": "200",
                "max_premium_per_trade": "50",
                "slippage_bps": "20",
                "train_ratio": 0.65,
                "purge_bars": 2,
                "persist_winner_run": True,
                "refresh_live_bars": False,
            },
        )
        assert tour_r.status_code == 200, tour_r.text
        tour_json = tour_r.json()
        assert tour_json["is_approximation"] is False
        assert tour_json["data_quality"] == "qualified_historical_chains"
        assert tour_json["candidates_evaluated"] == 16
        assert tour_json["persisted_winner_run_id"] is not None
        winner = tour_json["entries"][0]
        assert winner["rank"] == 1
        assert winner["strategy_id"] is not None

        promo_r = await api.client.post(
            f"/api/options/strategies/{winner['strategy_id']}/promote-paper",
            json={
                "variant_label": winner["variant_label"],
                "parameters": winner["parameters"],
                "exit_rules": winner["exit_rules"],
                "underlyings": ["F"],
            },
        )
        assert promo_r.status_code == 200, promo_r.text
        promo_strat = promo_r.json()
        assert promo_strat["active_version"] >= 2
        assert promo_strat["enabled_paper"] is True
        assert promo_strat["enabled_live"] is False

        # --- M7c: Empirical 6-factor contract-scoring weight calibration (§6)
        recent_base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(
            hours=3
        )
        cal_csv = ["occ_symbol,ts,bid,ask,delta,implied_volatility,underlying_price"]
        for i in range(8):
            q_ts = (recent_base + timedelta(minutes=5 * i)).isoformat()
            atm_bid = Decimal("0.11") + Decimal(i) * Decimal("0.02")
            atm_ask = atm_bid + Decimal("0.01")
            spot_now = Decimal("11.10") + Decimal(i) * Decimal("0.04")
            cal_csv.append(f"F261231C00011000,{q_ts},{atm_bid},{atm_ask},0.52,0.30,{spot_now}")
            cal_csv.append(f"F261231C00014000,{q_ts},0.03,0.05,0.11,0.52,{spot_now}")
        cal_imp = await api.client.post(
            "/api/options/backtests/import-quotes",
            json={
                "format": "csv",
                "payload": "\n".join(cal_csv),
                "source": "opra_csv",
                "derive_underlying_bars": False,
            },
        )
        assert cal_imp.status_code == 201, cal_imp.text

        cal_res = await api.client.post(
            "/api/options/selection/weights/calibrate",
            json={"underlyings": ["F"], "lookback_days": 30, "apply_if_validated": True},
        )
        assert cal_res.status_code == 200, cal_res.text
        cal_json = cal_res.json()
        assert cal_json["empirically_validated"] is True
        assert cal_json["applied"] is True
        assert cal_json["snapshots_evaluated"] >= 8
        assert cal_json["oos_snapshots"] >= 2
        assert cal_json["weights"]["empirically_validated"] is True

        w_after_cal = (await api.client.get("/api/options/selection/weights")).json()
        assert w_after_cal["empirically_validated"] is True
        assert "Empirically calibrated" in w_after_cal["validation_note"]

        # Manual PUT override resets empirically_validated back to False (honest provenance)
        w_manual = await api.client.put(
            "/api/options/selection/weights",
            json={
                "liquidity": "20",
                "spread": "20",
                "strategy_alignment": "20",
                "delta_suitability": "15",
                "affordability": "15",
                "iv_suitability": "10",
            },
        )
        assert w_manual.status_code == 200, w_manual.text
        assert w_manual.json()["empirically_validated"] is False

        # --- M7: Trade Journal, Fee-Drag Attribution & 16:05 ET Post-Market Performance Rollup
        j_create = await api.client.post(
            "/api/options/journal",
            json={
                "occ_symbol": "F     261231C00011000",
                "setup_tag": "vwap_breakout_retest",
                "emotion_tag": "disciplined",
                "rating": 5,
                "notes": "Waited for resistance retest and verified spread < 10%.",
                "lessons_learned": "Stick to fresh quotes only.",
                "adhered_to_plan": True,
            },
        )
        assert j_create.status_code == 201, j_create.text
        j_list = (await api.client.get("/api/options/journal")).json()
        assert len(j_list) == 1
        assert j_list[0]["rating"] == 5

        import uuid as _uuid
        from datetime import date as _date

        from sqlalchemy import select as _select

        from scalper.db.models.identity import User
        from scalper.options.domain.enums import OptionRight, OptionsTradingMode
        from scalper.options.persistence.models import OptionsTrade

        me_id = _uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
        user_obj = (await api.session.execute(_select(User).where(User.id == me_id))).scalar_one()
        api.session.add(
            OptionsTrade(
                user_id=user_obj.id,
                trading_mode=OptionsTradingMode.PAPER,
                strategy_id=_uuid.UUID(strats[0]["id"]),
                occ_symbol="F     261231C00011000",
                underlying_symbol="F",
                option_right=OptionRight.CALL,
                strike=Decimal("11"),
                expiration_date=_date(2026, 12, 31),
                multiplier=100,
                quantity=1,
                entry_price=Decimal("0.10"),
                exit_price=Decimal("0.14"),
                gross_pnl=Decimal("4.00"),
                total_fees=Decimal("1.15"),
                net_pnl=Decimal("2.85"),
                return_pct=Decimal("25.56"),
                opened_at=datetime(2026, 12, 15, 15, 0, tzinfo=UTC),
                closed_at=datetime(2026, 12, 15, 16, 0, tzinfo=UTC),
                exit_reason="profit_target",
            )
        )
        await api.session.flush()

        rollup_r = await api.client.post(
            "/api/options/performance/rollup?mode=paper&snapshot_date=2026-12-15"
        )
        assert rollup_r.status_code == 200, rollup_r.text
        assert rollup_r.json()["snapshot_date"] == "2026-12-15"
        assert Decimal(rollup_r.json()["realized_pnl_day"]) == Decimal("2.85")
        assert Decimal(rollup_r.json()["fees_day"]) == Decimal("1.15")

        perf = await api.client.get("/api/options/performance?mode=paper")
        assert perf.status_code == 200
        pjson = perf.json()
        assert pjson["trading_mode"] == "paper"
        assert Decimal(pjson["fee_drag"]["avg_fee_per_trade"]) == Decimal("1.15")
        assert Decimal(pjson["fee_drag"]["fee_to_gross_win_pct"]) == Decimal("28.75")
        assert len(pjson["by_strategy"]) == 1
        assert pjson["by_strategy"][0]["expectancy"] == "2.85"
        assert len(pjson["daily_snapshots"]) == 1

        # --- M8: Purged Walk-Forward ML Experiment, Model Registry, Paper Deploy, Live Gate & GenAI
        exp_r = await api.client.post(
            "/api/options/research/experiments",
            json={
                "name": "Ford Intraday Breakout LR",
                "task_type": "breakout_probability",
                "algorithm": "logistic_regression",
                "underlyings": ["F"],
                "cv_splits": 3,
                "purge_bars": 3,
                "register_model": True,
                "refresh_live_bars": False,
            },
        )
        assert exp_r.status_code == 201, exp_r.text
        model_id = exp_r.json()["registered_model_id"]
        assert model_id

        dep_paper = await api.client.post(
            f"/api/options/research/models/{model_id}/deploy",
            json={"target_environment": "paper", "approval_note": "Paper validation"},
        )
        assert dep_paper.status_code == 201
        assert dep_paper.json()["target_environment"] == "paper"

        # Promoting model to LIVE without explicit approval or with server live flag off is blocked
        dep_live_blocked = await api.client.post(
            f"/api/options/research/models/{model_id}/deploy",
            json={"target_environment": "live", "confirmed_live_approval": False},
        )
        assert dep_live_blocked.status_code in {400, 409}

        genai_r = await api.client.post(
            "/api/options/genai/query",
            json={
                "report_type": "risk_warnings",
                "prompt": "What risk rules apply to my options account?",
            },
        )
        assert genai_r.status_code == 200
        assert genai_r.json()["order_authority"].startswith("NONE")

        # --- M9: Health check, SSE live stream, & Triple-Gated Live Execution Authorization
        hlth = await api.client.get("/api/options/health")
        assert hlth.status_code == 200
        hlth_json = hlth.json()
        assert hlth_json["options_live_trading_enabled"] is False
        assert "account_streamer_up" in hlth_json
        assert hlth_json["position_discrepancies_count"] == 0

        # Verify OptionsReconciler materializes live fills, positions, and closed trades
        from scalper.options.domain.enums import (
            OptionsOrderAction,
            OptionsOrderStatus,
            OptionsOrderType,
            OptionsPositionStatus,
            OptionsTimeInForce,
        )
        from scalper.options.oms.reconciler import BrokerOrderSnapshot, OptionsReconciler
        from scalper.options.persistence.models import OptionsFill, OptionsOrder, OptionsPosition

        reconciler = OptionsReconciler()
        live_bto = OptionsOrder(
            user_id=user_obj.id,
            trading_mode=OptionsTradingMode.LIVE,
            client_order_id="opt-live-bto-001",
            occ_symbol="F     261231C00011000",
            underlying_symbol="F",
            option_right=OptionRight.CALL,
            strike=Decimal("11"),
            expiration_date=_date(2026, 12, 31),
            multiplier=100,
            action=OptionsOrderAction.BUY_TO_OPEN,
            order_type=OptionsOrderType.LIMIT,
            time_in_force=OptionsTimeInForce.DAY,
            quantity=1,
            filled_quantity=0,
            limit_price=Decimal("0.10"),
            estimated_fees=Decimal("1.12"),
            realized_fees=Decimal(0),
            status=OptionsOrderStatus.UNKNOWN,
        )
        api.session.add(live_bto)
        await api.session.flush()

        checked, resolved_u, updated, unres = await reconciler.reconcile_live_orders(
            api.session,
            user_obj.id,
            [
                BrokerOrderSnapshot(
                    broker_order_id="brk-9001",
                    client_order_id="opt-live-bto-001",
                    occ_symbol="F     261231C00011000",
                    action=OptionsOrderAction.BUY_TO_OPEN,
                    status=OptionsOrderStatus.FILLED,
                    quantity=1,
                    filled_quantity=1,
                    limit_price=Decimal("0.10"),
                    avg_fill_price=Decimal("0.10"),
                    fees=Decimal("1.12"),
                )
            ],
        )
        assert (checked, resolved_u, updated, unres) == (1, 1, 1, ())
        live_pos = (
            await api.session.execute(
                _select(OptionsPosition).where(
                    OptionsPosition.user_id == user_obj.id,
                    OptionsPosition.trading_mode == OptionsTradingMode.LIVE,
                    OptionsPosition.status == OptionsPositionStatus.OPEN,
                )
            )
        ).scalar_one()
        assert live_pos.quantity == 1
        assert live_pos.avg_entry_price == Decimal("0.10")

        # Reconcile SELL_TO_CLOSE fill -> closes live position and records live OptionsTrade
        live_stc = OptionsOrder(
            user_id=user_obj.id,
            trading_mode=OptionsTradingMode.LIVE,
            client_order_id="opt-live-stc-001",
            occ_symbol="F     261231C00011000",
            underlying_symbol="F",
            option_right=OptionRight.CALL,
            strike=Decimal("11"),
            expiration_date=_date(2026, 12, 31),
            multiplier=100,
            action=OptionsOrderAction.SELL_TO_CLOSE,
            order_type=OptionsOrderType.LIMIT,
            time_in_force=OptionsTimeInForce.DAY,
            quantity=1,
            filled_quantity=0,
            limit_price=Decimal("0.15"),
            estimated_fees=Decimal("0.15"),
            realized_fees=Decimal(0),
            status=OptionsOrderStatus.ACCEPTED,
        )
        api.session.add(live_stc)
        await api.session.flush()

        await reconciler.reconcile_live_orders(
            api.session,
            user_obj.id,
            [
                BrokerOrderSnapshot(
                    broker_order_id="brk-9002",
                    client_order_id="opt-live-stc-001",
                    occ_symbol="F     261231C00011000",
                    action=OptionsOrderAction.SELL_TO_CLOSE,
                    status=OptionsOrderStatus.FILLED,
                    quantity=1,
                    filled_quantity=1,
                    limit_price=Decimal("0.15"),
                    avg_fill_price=Decimal("0.15"),
                    fees=Decimal("0.15"),
                )
            ],
        )
        assert live_pos.status is OptionsPositionStatus.CLOSED
        live_fills = list(
            (
                await api.session.execute(
                    _select(OptionsFill).where(
                        OptionsFill.user_id == user_obj.id,
                        OptionsFill.trading_mode == OptionsTradingMode.LIVE,
                    )
                )
            ).scalars()
        )
        assert len(live_fills) == 2

        import json as _json

        from scalper.options.api.router import reset_local_options_sse_leases

        reset_local_options_sse_leases()
        sse_res = await api.client.get("/api/options/stream?max_events=2&interval_ms=250")
        assert sse_res.status_code == 200, sse_res.text
        assert sse_res.headers["content-type"].startswith("text/event-stream")
        data_lines = [ln for ln in sse_res.text.splitlines() if ln.startswith("data: ")]
        assert len(data_lines) == 2
        first_frame = _json.loads(data_lines[0][len("data: ") :])
        assert first_frame["overview"]["trading_mode"] == "paper"
        assert "working_orders_count" in first_frame
        assert "quote_cache" in first_frame

        conn = await api.client.post(
            "/api/options/brokers/connect",
            json={
                "broker": "tastytrade",
                "environment": "sandbox",
                "label": "m9-gate-test",
                "client_id": TEST_CLIENT_ID,
                "client_secret": TEST_CLIENT_SECRET,
                "refresh_token": TEST_REFRESH_TOKEN,
            },
        )
        assert conn.status_code == 201
        acct_id = conn.json()["account"]["id"]

        live_gate = await api.client.post(
            f"/api/options/brokers/{acct_id}/enable-live",
            json={
                "confirmation_phrase": "I AUTHORIZE LIVE OPTIONS ORDERS",
                "confirmed": True,
            },
        )
        assert live_gate.status_code == 409
        assert "SCALPER_OPTIONS_LIVE_TRADING_ENABLED" in live_gate.text

        # Verify 8-gate Micro-Live Readiness Scorecard & hard sandbox-live prohibition
        rdy = await api.client.get("/api/options/readiness")
        assert rdy.status_code == 200, rdy.text
        rdy_json = rdy.json()
        assert rdy_json["total_count"] == 8
        assert rdy_json["ready_for_live"] is False
        assert rdy_json["soak_ready"] is False
        assert rdy_json["completed_paper_trades"] >= 1
        gate_names = {g["name"] for g in rdy_json["gates"]}
        assert gate_names == {
            "paper_trade_sample",
            "net_expectancy_after_fees",
            "daily_loss_discipline",
            "empirical_weights_calibrated",
            "reconciliation_clean",
            "mfa_enabled",
            "production_broker_validated",
            "server_live_flag",
        }

        from scalper.core.config import get_settings
        from scalper.core.errors import AppError
        from scalper.options.brokers.registry import build_broker_adapter
        from scalper.options.services.brokerage import OptionsBrokerageService
        from scalper.security.crypto import KeyRing

        user_obj.mfa_enabled = True
        await api.session.flush()
        brok_svc = OptionsBrokerageService(
            api.session,
            KeyRing.from_settings(get_settings()),
            build_broker_adapter,
        )
        with pytest.raises(AppError) as sandbox_exc:
            await brok_svc.enable_live_trading(
                user_obj,
                _uuid.UUID(acct_id),
                confirmation_phrase="I AUTHORIZE LIVE OPTIONS ORDERS",
                confirmed=True,
                server_live_enabled=True,
            )
        assert sandbox_exc.value.code == "sandbox_account_live_blocked"
    finally:
        api.app.dependency_overrides.pop(get_options_broker_factory, None)  # type: ignore[attr-defined]
