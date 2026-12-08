"""PostgreSQL integration tests for Phase 7 AI/ML endpoints & runtime integration:
- RBAC on POST /api/ai/retrain (403 for non-admin, 201 for admin)
- Model registry versioning & automatic retirement of prior active version
- GET /api/ai/model-status (active model, market regime, risk warnings)
- PaperBotRunner decision-support AI filter, AIPrediction persistence, ex-post outcome
  scoring via GET /api/ai/predictions, and strict multi-tenant isolation
- Backtest integration with active ModelVersion (use_ai_filter=true)
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker

from scalper.accounting.fees import FeeModel
from scalper.backtest.service import process_backtest_run
from scalper.core.config import get_settings
from scalper.db.models import AIPrediction, ModelVersion, StrategySignal
from scalper.domain.enums import ModelStatus, SignalOutcome, SignalType
from scalper.marketdata import store
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import BookLevel, BookSide, Candle, CandleSource
from scalper.marketdata.orderbook import OrderBook
from scalper.ml.inference import resolve_pending_predictions
from scalper.ml.registry import clear_model_cache, register_trained_model
from scalper.ml.training import TrainingConfig, train_model
from scalper.paper.runner import PaperBotRunner
from scalper.paper.supervisor import BotSupervisor
from scalper.worker.jobs import process_retrain_job
from tests.integration.conftest import ApiHarness
from tests.trading_helpers import RULES
from tests.unit.test_backtest import synthetic_trend_series
from tests.unit.test_ml import make_regime_candles

pytestmark = pytest.mark.integration
D = Decimal


async def test_ai_retrain_rbac_versioning_status_and_predictions_e2e(
    api: ApiHarness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "ml_artifacts_dir", str(tmp_path / "models"))

    await api.signup_verified("alice@example.com")

    # Seed causal regime candles ending recently so /api/ai/model-status market_regime is live
    bars = make_regime_candles(420, seed=21)
    await store.upsert_candles(api.session, "coinbase", bars)
    await api.session.commit()

    # 1. Non-admin user cannot retrain global ML model -> 403
    r_forbidden = await api.client.post(
        "/api/ai/retrain",
        json={
            "data_start": bars[0].open_time.isoformat(),
            "data_end": (bars[-1].open_time + timedelta(minutes=1)).isoformat(),
            "horizon_bars": 10,
        },
    )
    assert r_forbidden.status_code == 403

    # Before any model is trained, /api/ai/model-status warns no active model is promoted
    st0 = (await api.client.get("/api/ai/model-status")).json()
    assert st0["active_model"] is None
    assert any("No active calibrated ML model" in w for w in st0["risk_warnings"])

    # 2. Promote Alice to admin and train v1 (force_promote=True) and v2 -> v1 becomes RETIRED
    await api.session.execute(text("UPDATE users SET role='admin' WHERE email='alice@example.com'"))
    await api.session.commit()

    retrain_payload = {
        "symbol": "BTC/USD",
        "candle_interval": "1m",
        "data_start": bars[0].open_time.isoformat(),
        "data_end": (bars[-1].open_time + timedelta(minutes=1)).isoformat(),
        "algorithm": "xgboost",
        "calibration": "sigmoid",
        "take_profit_pct": "0.30",
        "stop_loss_pct": "0.20",
        "horizon_bars": 10,
        "candidate_only": False,
        "force_promote": True,
    }
    r_v1_job = await api.client.post("/api/ai/retrain", json=retrain_payload)
    assert r_v1_job.status_code == 202, r_v1_job.text
    j1_id = uuid.UUID(r_v1_job.json()["job_id"])
    assert r_v1_job.json()["status"] == "pending"
    await process_retrain_job(api.session, j1_id, settings=settings)
    j1_done = (await api.client.get(f"/api/ai/jobs/{j1_id}")).json()
    assert j1_done["status"] == "completed"
    v1 = j1_done["model_version"]
    assert v1["version"] == 1 and v1["status"] == "active"
    assert "roc_auc" in v1["metrics"]["test"]

    r_v2_job = await api.client.post(
        "/api/ai/retrain",
        json={**retrain_payload, "algorithm": "logreg"},
    )
    assert r_v2_job.status_code == 202, r_v2_job.text
    j2_id = uuid.UUID(r_v2_job.json()["job_id"])
    await process_retrain_job(api.session, j2_id, settings=settings)
    v2 = (await api.client.get(f"/api/ai/jobs/{j2_id}")).json()["model_version"]
    assert v2["version"] == 2 and v2["status"] == "active"

    api.session.expire_all()
    mvs = list(
        (await api.session.execute(select(ModelVersion).order_by(ModelVersion.version))).scalars()
    )
    assert [m.status for m in mvs] == [ModelStatus.RETIRED, ModelStatus.ACTIVE]

    # 3. PaperBotRunner with use_ai_filter=True logs AIPrediction and vetoes when threshold=0.99
    r_bot = await api.client.post(
        "/api/bots",
        json={
            "name": "ai-filtered-bot",
            "mode": "paper",
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
            "use_ai_filter": True,
            "min_ai_confidence": "0.99",  # high threshold forces AI veto while logging prediction
        },
    )
    assert r_bot.status_code == 201
    bot_id = uuid.UUID(r_bot.json()["id"])
    await api.client.post(
        f"/api/bots/{bot_id}/start",
        json={"maker_fee_rate": "0.0000", "taker_fee_rate": "0.0004"},
    )

    trend_bars = synthetic_trend_series(105)
    await store.upsert_candles(api.session, "coinbase", trend_bars)
    await api.session.commit()

    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
    ob = OrderBook("BTC/USD")
    health = FeedHealth("BTC/USD")
    runner = PaperBotRunner(
        bot_id=bot_id,
        user_id=uid,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        fees=FeeModel(D("0.0000"), D("0.0004")),
    )
    await runner.recover(api.session, warmup_candles=trend_bars[:60])

    for idx in range(60, 80):
        b = trend_bars[idx]
        ts = b.open_time + timedelta(minutes=1)
        ob.apply_snapshot(
            [
                BookLevel(BookSide.BID, b.close - D("0.50"), D("5.0")),
                BookLevel(BookSide.ASK, b.close + D("0.50"), D("5.0")),
            ],
            ts,
        )
        health.on_connected(ts)
        health.on_live(ts)
        health.on_message(ts, ts)
        health.last_book_update_at = ts
        health.last_trade_at = ts
        await runner.on_candle(api.session, b, now=ts)

    # Confirm entry signals were vetoed by AI filter (no order placed) AND AIPrediction rows exist
    entry_sigs = list(
        (
            await api.session.execute(
                select(StrategySignal).where(
                    StrategySignal.bot_id == bot_id,
                    StrategySignal.signal_type == SignalType.ENTRY,
                )
            )
        ).scalars()
    )
    assert len(entry_sigs) >= 1
    assert all(s.outcome is SignalOutcome.FILTERED_BY_AI for s in entry_sigs)

    pred_rows = list((await api.session.execute(select(AIPrediction))).scalars())
    assert len(pred_rows) == len(entry_sigs)

    # 4. GET /api/ai/predictions is strictly read-only (realized_count == 0 prior to resolution);
    #    POST /api/ai/predictions/resolve scores elapsed horizons explicitly.
    preds_before = (await api.client.get(f"/api/ai/predictions?bot_id={bot_id}")).json()
    assert preds_before["stats"]["realized_count"] == 0

    res_trigger = await api.client.post("/api/ai/predictions/resolve")
    assert res_trigger.status_code == 200 and res_trigger.json()["resolved_count"] >= 1

    preds_resp = await api.client.get(f"/api/ai/predictions?bot_id={bot_id}")
    assert preds_resp.status_code == 200, preds_resp.text
    pdata = preds_resp.json()
    assert len(pdata["items"]) == len(entry_sigs)
    assert pdata["stats"]["realized_count"] >= 1
    assert pdata["stats"]["brier_score"] is not None

    # 5a. Backtest with use_ai_filter=True overlapping [train_start, val_end] is rejected -> 422!
    r_bt_leak = await api.client.post(
        "/api/backtests",
        json={
            "symbol": "BTC/USD",
            "candle_interval": "1m",
            "data_start": trend_bars[0].open_time.isoformat(),
            "data_end": (trend_bars[-1].open_time + timedelta(minutes=1)).isoformat(),
            "maker_fee_rate": "0.0000",
            "taker_fee_rate": "0.0004",
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
            "use_ai_filter": True,
            "min_ai_confidence": "0.01",
        },
    )
    assert r_bt_leak.status_code == 422
    assert r_bt_leak.json()["error"]["code"] == "in_sample_model_overlap"

    # 5b. Out-of-sample AI backtest strictly after mv.test_start succeeds and links active model!
    oos_base = bars[-1].open_time + timedelta(minutes=5)
    oos_bars = [
        replace(c, open_time=oos_base + timedelta(minutes=i))
        for i, c in enumerate(synthetic_trend_series(105))
    ]
    await store.upsert_candles(api.session, "coinbase", oos_bars)
    await api.session.commit()

    r_bt = await api.client.post(
        "/api/backtests",
        json={
            "symbol": "BTC/USD",
            "candle_interval": "1m",
            "data_start": oos_bars[0].open_time.isoformat(),
            "data_end": (oos_bars[-1].open_time + timedelta(minutes=1)).isoformat(),
            "maker_fee_rate": "0.0000",
            "taker_fee_rate": "0.0004",
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
            "use_ai_filter": True,
            "min_ai_confidence": "0.01",  # low threshold so trades pass and record ai_probability
        },
    )
    assert r_bt.status_code == 202, r_bt.text
    bt_id = uuid.UUID(r_bt.json()["id"])
    await process_backtest_run(api.session, bt_id)
    bt_done = (await api.client.get(f"/api/backtests/{bt_id}")).json()
    bt_trades = bt_done["trades"]
    assert len(bt_trades) >= 1
    assert all(t["ai_probability"] is not None for t in bt_trades)

    # 6. Multi-tenant isolation: Bob cannot view Alice's bot predictions
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("bob@example.com")
    assert (await api.client.get(f"/api/ai/predictions?bot_id={bot_id}")).status_code == 404
    assert (await api.client.get("/api/ai/predictions")).json()["items"] == []


async def test_batch2_store_coalesce_5m_warmup_hot_reload_concurrent_registry_and_resolution(
    api: ApiHarness,
    conn: AsyncConnection,
    engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_model_cache()
    settings = get_settings()
    monkeypatch.setattr(settings, "ml_artifacts_dir", str(tmp_path / "models_b2"))
    await api.signup_verified("quantb2@example.com")

    # 1. Market store COALESCE: REST backfill (taker_buy_volume=None) must preserve WS trade flow
    base_1m = make_regime_candles(360, seed=17)
    t_target = base_1m[0].open_time
    ws_bar = Candle(
        symbol="BTC/USD",
        interval="1m",
        open_time=t_target,
        open=D("50000"),
        high=D("50020"),
        low=D("49990"),
        close=D("50010"),
        volume=D("12.5"),
        quote_volume=D("625125"),
        trade_count=84,
        taker_buy_volume=D("8.25"),
        source=CandleSource.WS,
    )
    rest_bar = Candle(
        symbol="BTC/USD",
        interval="1m",
        open_time=t_target,
        open=D("50000"),
        high=D("50025"),
        low=D("49988"),
        close=D("50012"),
        volume=D("12.6"),
        quote_volume=None,
        trade_count=None,
        taker_buy_volume=None,
        source=CandleSource.REST,
    )
    await store.upsert_candles(api.session, "coinbase", [ws_bar])
    await store.upsert_candles(api.session, "coinbase", [rest_bar])
    await api.session.commit()

    loaded_bars = await store.load_candles(
        api.session, "coinbase", "BTC/USD", "1m", t_target, t_target + timedelta(minutes=1)
    )
    assert len(loaded_bars) == 1
    assert loaded_bars[0].source is CandleSource.REST
    assert loaded_bars[0].close == D("50012")
    assert loaded_bars[0].taker_buy_volume == D("8.25")
    assert loaded_bars[0].quote_volume == D("625125")
    assert loaded_bars[0].trade_count == 84

    # 2. BotSupervisor 5m warmup + OnlineFeatureExtractor hot-reload on indicator param changes
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    five_min_start = now - timedelta(minutes=5 * 140)
    bars_5m = [
        Candle(
            symbol="BTC/USD",
            interval="5m",
            open_time=five_min_start + timedelta(minutes=5 * i),
            open=D("60000") + D(i),
            high=D("60020") + D(i),
            low=D("59985") + D(i),
            close=D("60005") + D(i),
            volume=D("25"),
            source=CandleSource.REST,
        )
        for i in range(135)
    ]
    await store.upsert_candles(api.session, "coinbase", bars_5m)
    await api.session.commit()

    r_bot5 = await api.client.post(
        "/api/bots",
        json={
            "name": "five-min-scalper",
            "mode": "paper",
            "candle_interval": "5m",
            "take_profit_pct": "1.65",
            "stop_loss_pct": "0.95",
        },
    )
    assert r_bot5.status_code == 201
    bot5_id = uuid.UUID(r_bot5.json()["id"])
    assert (await api.client.post(f"/api/bots/{bot5_id}/start")).status_code == 200

    sessions = async_sessionmaker(
        bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    sup = BotSupervisor(
        exchange="coinbase",
        symbol="BTC/USD",
        sessions=sessions,
        book=OrderBook("BTC/USD"),
        health=FeedHealth("BTC/USD"),
    )
    await sup.sync_once()
    assert bot5_id in sup.active_bot_ids
    managed = sup._bots[bot5_id]
    assert isinstance(managed.runner, PaperBotRunner)
    assert managed.runner._extractor is not None
    assert managed.runner._extractor.bars >= managed.runner._extractor.warmup_bars
    old_extractor = managed.runner._extractor

    # Hot-patch indicator param ema_fast (9 -> 5) and feed next 5m bar -> extractor rebuilds & warms
    await api.client.patch(
        f"/api/bots/{bot5_id}",
        json={"strategy_params": {"ema_fast": 5, "ema_slow": 21}},
    )
    next_5m = Candle(
        symbol="BTC/USD",
        interval="5m",
        open_time=bars_5m[-1].open_time + timedelta(minutes=5),
        open=D("60140"),
        high=D("60160"),
        low=D("60130"),
        close=D("60150"),
        volume=D("30"),
        source=CandleSource.WS,
    )
    async with sessions() as run_db:
        await managed.runner.on_candle(run_db, next_5m)
    assert managed.runner._extractor is not old_extractor
    assert managed.runner._extractor.cfg.ema_fast == 5
    assert managed.runner._extractor.bars >= managed.runner._extractor.warmup_bars
    for m in list(sup._bots.values()):
        await m.shutdown()
    sup._bots.clear()

    # 3. Concurrent register_trained_model calls across separate DB connections serialize
    #    cleanly via _REGISTRY_LOCK + pg_advisory_xact_lock without duplicate version races
    concurrent_name = f"btc_concurrent_{uuid.uuid4().hex[:8]}"
    out_a = train_model(
        base_1m,
        TrainingConfig(model_name=concurrent_name, algorithm="logreg", calibration="sigmoid"),
    )
    out_b = train_model(
        base_1m,
        TrainingConfig(model_name=concurrent_name, algorithm="xgboost", xgb_n_estimators=20),
    )
    pool_sessions = async_sessionmaker(bind=engine, expire_on_commit=False)

    async def _reg(out: object) -> int:
        async with pool_sessions() as reg_db:
            mv_row, _ = await register_trained_model(
                reg_db,
                out,  # type: ignore[arg-type]
                artifacts_dir=settings.ml_artifacts_dir,
                force_promote=True,
            )
            return mv_row.version

    try:
        v_pair = sorted(await asyncio.gather(_reg(out_a), _reg(out_b)))
        assert v_pair == [1, 2]
    finally:
        async with pool_sessions() as clean_db:
            await clean_db.execute(delete(ModelVersion).where(ModelVersion.name == concurrent_name))
            await clean_db.commit()

    # 4. Timeframe-safe prediction resolution: 1m prediction resolves at +20m even when caller
    #    passes interval="5m" (never stretched to 5m * 15 = 75 minutes!)
    await store.upsert_candles(api.session, "coinbase", base_1m[1:])
    out_1m = train_model(base_1m, TrainingConfig(algorithm="logreg", calibration="sigmoid"))
    active_1m, _ = await register_trained_model(
        api.session,
        out_1m,
        artifacts_dir=settings.ml_artifacts_dir,
        force_promote=True,
    )
    pred_ts = base_1m[80].close_time
    pred = AIPrediction(
        model_version_id=active_1m.id,
        bot_id=bot5_id,
        ts=pred_ts,
        probability=D("0.62"),
        threshold=D("0.55"),
        passed=True,
    )
    api.session.add(pred)
    await api.session.commit()
    pred_id = pred.id

    # Only 20 minutes after pred_ts (>= 15+1 1m bars, but < 16 * 5m = 80 minutes!)
    resolved_n = await resolve_pending_predictions(
        api.session,
        exchange="coinbase",
        symbol="BTC/USD",
        interval="5m",
        now=pred_ts + timedelta(minutes=20),
    )
    await api.session.commit()
    assert resolved_n == 1
    api.session.expire_all()
    scored_pred = await api.session.get(AIPrediction, pred_id)
    assert scored_pred is not None and scored_pred.realized_label in {0, 1}
