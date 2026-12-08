"""AI Insights & ML registry endpoints: ``/api/ai/predictions``, ``/api/ai/model-status``,
and ``POST /api/ai/retrain``."""

from __future__ import annotations

import asyncio
import math
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, select

from scalper.api.deps import (
    AdminUser,
    CurrentUser,
    DbSession,
    Limiter,
    ReqCtx,
    SettingsDep,
    enforce_limit,
)
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.core.money import plain
from scalper.core.ratelimit import AI_RETRAIN_USER
from scalper.db.models import AIPrediction, BackgroundJob, Bot, BotConfig, ModelVersion
from scalper.domain.enums import BotStatus, ModelStatus, RunStatus
from scalper.indicators.batch import realized_volatility
from scalper.marketdata import store
from scalper.ml.bundle import LoadedModel
from scalper.ml.features import OnlineFeatureExtractor
from scalper.ml.inference import resolve_pending_predictions
from scalper.ml.registry import load_model_version
from scalper.risk import kill_switch as ks
from scalper.worker.jobs import enqueue_retrain_job, process_retrain_job

router = APIRouter(prefix="/api/ai", tags=["ai"])


class ModelVersionOut(BaseModel):
    id: uuid.UUID
    name: str
    version: int
    algorithm: str
    calibration: str | None
    status: ModelStatus
    feature_set_hash: str
    feature_names: list[str]
    label_spec: dict[str, Any]
    hyperparams: dict[str, Any]
    train_start: datetime
    train_end: datetime
    val_start: datetime
    val_end: datetime
    test_start: datetime
    test_end: datetime
    metrics: dict[str, Any]
    artifact_sha256: str
    promoted_at: datetime | None
    notes: str | None
    created_at: datetime


class AIPredictionOut(BaseModel):
    id: uuid.UUID
    model_version_id: uuid.UUID
    bot_id: uuid.UUID | None
    signal_id: uuid.UUID | None
    ts: datetime
    probability: DecimalStr
    threshold: DecimalStr
    passed: bool
    realized_label: int | None
    realized_at: datetime | None


class PredictionStatsOut(BaseModel):
    total_predictions: int
    realized_count: int
    recent_accuracy: float | None
    passed_precision: float | None
    empirical_win_rate: float | None
    brier_score: float | None
    mean_probability: float | None


class PredictionsResponse(BaseModel):
    items: list[AIPredictionOut]
    stats: PredictionStatsOut


class MarketRegimeOut(BaseModel):
    symbol: str
    data_available: bool
    trend: Literal["uptrend", "downtrend", "range", "unknown"]
    volatility_regime: Literal["low", "normal", "high", "unknown"]
    atr_pct: float | None
    realized_vol_1h: float | None
    rsi_14: float | None
    latest_model_confidence: DecimalStr | None
    as_of: datetime | None


class ModelStatusResponse(BaseModel):
    role_note: str
    active_model: ModelVersionOut | None
    latest_version: ModelVersionOut | None
    market_regime: MarketRegimeOut
    recent_prediction_stats: PredictionStatsOut
    risk_warnings: list[str]


class RetrainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: Literal["BTC/USD"] = "BTC/USD"
    candle_interval: Literal["1m", "5m"] = "1m"
    lookback_days: float = Field(default=7.0, gt=0.05, le=365.0)
    data_start: datetime | None = None
    data_end: datetime | None = None
    algorithm: Literal["xgboost", "logreg"] = "xgboost"
    calibration: Literal["auto", "sigmoid", "isotonic", "none"] = "auto"
    take_profit_pct: Decimal = Field(default=Decimal("0.30"), gt=0, lt=20)
    stop_loss_pct: Decimal = Field(default=Decimal("0.20"), gt=0, lt=20)
    horizon_bars: int = Field(default=15, ge=2, le=240)
    assumed_spread_bps: Decimal = Field(default=Decimal("1"), ge=0, le=200)
    slippage_bps: Decimal = Field(default=Decimal("2"), ge=0, le=200)
    maker_fee_rate: Decimal = Field(default=Decimal("0.0000"), ge=0, lt=Decimal("0.1"))
    taker_fee_rate: Decimal = Field(default=Decimal("0.0005"), ge=0, lt=Decimal("0.1"))
    entry_liquidity: Literal["maker", "taker"] = "maker"
    candidate_only: bool = True
    confidence_threshold: Decimal = Field(default=Decimal("0.55"), ge=0, le=1)
    auto_promote: bool = True
    force_promote: bool = False


class PredictionResolveResponse(BaseModel):
    resolved_count: int


class RetrainJobOut(BaseModel):
    job_id: uuid.UUID
    status: RunStatus
    error: str | None
    model_version: ModelVersionOut | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@router.get("/predictions", response_model=PredictionsResponse)
async def list_predictions(
    user: CurrentUser,
    db: DbSession,
    bot_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PredictionsResponse:
    if bot_id is not None:
        owned = (
            await db.execute(select(Bot.id).where(Bot.id == bot_id, Bot.user_id == user.id))
        ).first()
        if owned is None:
            raise ApiError(404, "not_found", "Bot not found")

    stmt = (
        select(AIPrediction)
        .join(Bot, Bot.id == AIPrediction.bot_id)
        .where(Bot.user_id == user.id)
        .order_by(AIPrediction.ts.desc())
        .limit(limit)
        .offset(offset)
    )
    if bot_id is not None:
        stmt = stmt.where(AIPrediction.bot_id == bot_id)

    rows = list((await db.execute(stmt)).scalars())

    stats_stmt = (
        select(AIPrediction)
        .join(Bot, Bot.id == AIPrediction.bot_id)
        .where(Bot.user_id == user.id)
        .order_by(AIPrediction.ts.desc())
        .limit(200)
    )
    if bot_id is not None:
        stats_stmt = stats_stmt.where(AIPrediction.bot_id == bot_id)
    recent_rows = list((await db.execute(stats_stmt)).scalars())

    return PredictionsResponse(
        items=[
            AIPredictionOut(
                id=p.id,
                model_version_id=p.model_version_id,
                bot_id=p.bot_id,
                signal_id=p.signal_id,
                ts=p.ts,
                probability=p.probability,
                threshold=p.threshold,
                passed=p.passed,
                realized_label=p.realized_label,
                realized_at=p.realized_at,
            )
            for p in rows
        ],
        stats=_compute_prediction_stats(recent_rows),
    )


@router.post("/predictions/resolve", response_model=PredictionResolveResponse)
async def resolve_predictions(
    _user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
    symbol: str = "BTC/USD",
) -> PredictionResolveResponse:
    resolved = await resolve_pending_predictions(db, exchange=settings.md_exchange, symbol=symbol)
    if resolved:
        await db.commit()
    return PredictionResolveResponse(resolved_count=resolved)


@router.get("/models", response_model=list[ModelVersionOut])
async def list_model_versions(
    _user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[ModelVersionOut]:
    rows = (
        await db.execute(
            select(ModelVersion)
            .where(ModelVersion.name == settings.ml_default_model_name)
            .order_by(desc(ModelVersion.version))
            .limit(limit)
        )
    ).scalars()
    return [_mv_out(mv) for mv in rows]


@router.get("/model-status", response_model=ModelStatusResponse)
async def get_model_status(
    user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
    symbol: str = "BTC/USD",
) -> ModelStatusResponse:
    model_name = settings.ml_default_model_name
    active_mv = (
        await db.execute(
            select(ModelVersion).where(
                ModelVersion.name == model_name,
                ModelVersion.status == ModelStatus.ACTIVE,
            )
        )
    ).scalar_one_or_none()
    latest_mv = (
        await db.execute(
            select(ModelVersion)
            .where(ModelVersion.name == model_name)
            .order_by(desc(ModelVersion.version))
            .limit(1)
        )
    ).scalar_one_or_none()

    loaded_active: LoadedModel | None = None
    warnings: list[str] = []
    if active_mv is not None:
        try:
            loaded_active = await asyncio.to_thread(load_model_version, active_mv)
        except Exception as exc:
            warnings.append(f"Active model artifact failed integrity check: {exc}")

        mv_spec = active_mv.label_spec or {}
        mv_interval = str(mv_spec.get("candle_interval", "1m"))
        mv_tp = Decimal(str(mv_spec.get("take_profit_pct", "0.30")))
        mv_sl = Decimal(str(mv_spec.get("stop_loss_pct", "0.20")))
        user_ai_bots = (
            await db.execute(
                select(
                    Bot.name,
                    BotConfig.candle_interval,
                    BotConfig.take_profit_pct,
                    BotConfig.stop_loss_pct,
                )
                .join(BotConfig, BotConfig.id == Bot.active_config_id)
                .where(
                    Bot.user_id == user.id,
                    BotConfig.use_ai_filter.is_(True),
                )
            )
        ).all()
        for b_name, b_int, b_tp, b_sl in user_ai_bots:
            if b_int != mv_interval:
                warnings.append(
                    f"Bot '{b_name}' uses {b_int} candles while active model v{active_mv.version} "
                    f"was trained on {mv_interval} candles; align timeframes before running."
                )
            elif abs(b_tp - mv_tp) > mv_tp * Decimal("0.25") or abs(b_sl - mv_sl) > mv_sl * Decimal(
                "0.25"
            ):
                warnings.append(
                    f"Bot '{b_name}' TP/SL ({b_tp}%/{b_sl}%) diverges >25% from active model "
                    f"v{active_mv.version} barrier labels ({mv_tp}%/{mv_sl}%)."
                )
    else:
        ai_bots = (
            (
                await db.execute(
                    select(Bot.name)
                    .join(BotConfig, BotConfig.id == Bot.active_config_id)
                    .where(
                        Bot.user_id == user.id,
                        BotConfig.use_ai_filter.is_(True),
                        Bot.status == BotStatus.RUNNING,
                    )
                )
            )
            .scalars()
            .all()
        )
        if ai_bots:
            warnings.append(
                f"No active calibrated model is promoted; running bot(s) {', '.join(ai_bots)} "
                "have use_ai_filter=true and will reject entries (fail-closed)."
            )
        else:
            warnings.append(
                "No active calibrated ML model is currently promoted; strategies run on "
                "technical + risk rules unless an admin trains and promotes a model."
            )

    switches = await ks.active_switches(db, user_id=user.id)
    if switches:
        warnings.append(
            f"Emergency kill switch active ({', '.join(s.scope.value for s in switches)})."
        )

    active_interval = (
        str((active_mv.label_spec or {}).get("candle_interval", "1m"))
        if active_mv is not None
        else "1m"
    )
    regime = await _compute_market_regime(
        db,
        exchange=settings.md_exchange,
        symbol=symbol,
        predictor=loaded_active,
        candle_interval=active_interval if active_interval in {"1m", "5m"} else "1m",
    )
    if regime.volatility_regime == "high":
        warnings.append(
            "Market volatility is elevated; spread and slippage gates may reject entries."
        )

    recent_preds = list(
        (
            await db.execute(
                select(AIPrediction)
                .join(Bot, Bot.id == AIPrediction.bot_id)
                .where(Bot.user_id == user.id)
                .order_by(AIPrediction.ts.desc())
                .limit(200)
            )
        ).scalars()
    )
    stats = _compute_prediction_stats(recent_preds)

    return ModelStatusResponse(
        role_note=(
            "Decision-support filter only: the ML model estimates P(take-profit before stop-loss "
            "within horizon) and can veto low-confidence signals, never size or force orders."
        ),
        active_model=_mv_out(active_mv) if active_mv is not None else None,
        latest_version=_mv_out(latest_mv) if latest_mv is not None else None,
        market_regime=regime,
        recent_prediction_stats=stats,
        risk_warnings=warnings,
    )


@router.post("/retrain", status_code=status.HTTP_202_ACCEPTED, response_model=RetrainJobOut)
async def retrain_model(
    body: RetrainRequest,
    admin: AdminUser,
    db: DbSession,
    limiter: Limiter,
    settings: SettingsDep,
    ctx: ReqCtx,
    wait: bool = False,
) -> RetrainJobOut:
    await enforce_limit(limiter, AI_RETRAIN_USER, str(admin.id))
    now = datetime.now(UTC)
    end = body.data_end or now
    start = body.data_start or (end - timedelta(days=body.lookback_days))
    if end <= start:
        raise ApiError(422, "invalid_range", "data_end must be after data_start")

    payload = {
        "symbol": body.symbol,
        "candle_interval": body.candle_interval,
        "data_start": start.isoformat(),
        "data_end": end.isoformat(),
        "algorithm": body.algorithm,
        "calibration": body.calibration,
        "take_profit_pct": plain(body.take_profit_pct),
        "stop_loss_pct": plain(body.stop_loss_pct),
        "horizon_bars": body.horizon_bars,
        "assumed_spread_bps": plain(body.assumed_spread_bps),
        "slippage_bps": plain(body.slippage_bps),
        "maker_fee_rate": plain(body.maker_fee_rate),
        "taker_fee_rate": plain(body.taker_fee_rate),
        "entry_liquidity": body.entry_liquidity,
        "candidate_only": body.candidate_only,
        "confidence_threshold": plain(body.confidence_threshold),
        "auto_promote": body.auto_promote,
        "force_promote": body.force_promote,
    }
    job = await enqueue_retrain_job(
        db,
        admin_id=admin.id,
        ip_address=ctx.ip,
        payload=payload,
        settings=settings,
    )
    if wait:
        processed = await process_retrain_job(db, job.id, settings=settings)
        if processed is not None:
            job = processed
        if job.status is RunStatus.FAILED:
            raise ApiError(422, "training_failed", job.error or "Model training failed")
    return await _job_out(db, job)


@router.get("/jobs/{job_id}", response_model=RetrainJobOut)
async def get_retrain_job(
    job_id: uuid.UUID,
    _admin: AdminUser,
    db: DbSession,
) -> RetrainJobOut:
    job = await db.get(BackgroundJob, job_id)
    if job is None:
        raise ApiError(404, "not_found", "Training job not found")
    return await _job_out(db, job)


async def _job_out(db: DbSession, job: BackgroundJob) -> RetrainJobOut:
    mv_out: ModelVersionOut | None = None
    if job.model_version_id is not None:
        mv = await db.get(ModelVersion, job.model_version_id)
        if mv is not None:
            mv_out = _mv_out(mv)
    return RetrainJobOut(
        job_id=job.id,
        status=job.status,
        error=job.error,
        model_version=mv_out,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


def _mv_out(mv: ModelVersion) -> ModelVersionOut:
    return ModelVersionOut(
        id=mv.id,
        name=mv.name,
        version=mv.version,
        algorithm=mv.algorithm,
        calibration=mv.calibration,
        status=mv.status,
        feature_set_hash=mv.feature_set_hash,
        feature_names=[str(x) for x in mv.feature_names],
        label_spec=mv.label_spec,
        hyperparams=mv.hyperparams,
        train_start=mv.train_start,
        train_end=mv.train_end,
        val_start=mv.val_start,
        val_end=mv.val_end,
        test_start=mv.test_start,
        test_end=mv.test_end,
        metrics=mv.metrics,
        artifact_sha256=mv.artifact_sha256,
        promoted_at=mv.promoted_at,
        notes=mv.notes,
        created_at=mv.created_at,
    )


def _compute_prediction_stats(rows: list[AIPrediction]) -> PredictionStatsOut:
    total = len(rows)
    if total == 0:
        return PredictionStatsOut(
            total_predictions=0,
            realized_count=0,
            recent_accuracy=None,
            passed_precision=None,
            empirical_win_rate=None,
            brier_score=None,
            mean_probability=None,
        )
    mean_prob = sum(float(r.probability) for r in rows) / total
    realized = [r for r in rows if r.realized_label is not None]
    m = len(realized)
    if m == 0:
        return PredictionStatsOut(
            total_predictions=total,
            realized_count=0,
            recent_accuracy=None,
            passed_precision=None,
            empirical_win_rate=None,
            brier_score=None,
            mean_probability=round(mean_prob, 6),
        )
    correct = sum(1 for r in realized if (1 if r.passed else 0) == int(r.realized_label or 0))
    passed_realized = [r for r in realized if r.passed]
    passed_prec = (
        sum(int(r.realized_label or 0) for r in passed_realized) / len(passed_realized)
        if passed_realized
        else None
    )
    emp_win = sum(int(r.realized_label or 0) for r in realized) / m
    brier = sum((float(r.probability) - float(r.realized_label or 0)) ** 2 for r in realized) / m
    return PredictionStatsOut(
        total_predictions=total,
        realized_count=m,
        recent_accuracy=round(correct / m, 6),
        passed_precision=round(passed_prec, 6) if passed_prec is not None else None,
        empirical_win_rate=round(emp_win, 6),
        brier_score=round(brier, 6),
        mean_probability=round(mean_prob, 6),
    )


async def _compute_market_regime(
    db: DbSession,
    *,
    exchange: str,
    symbol: str,
    predictor: LoadedModel | None,
    candle_interval: str = "1m",
) -> MarketRegimeOut:
    # Load latest stored candles matching the active model's timeframe (falling back to 1m).
    now = datetime.now(UTC)
    lookback = timedelta(hours=24 if candle_interval == "5m" else 6)
    candles = await store.load_candles(
        db, exchange, symbol, candle_interval, now - lookback, now + timedelta(minutes=5)
    )
    used_interval = candle_interval
    if len(candles) < 65 and candle_interval != "1m":
        candles = await store.load_candles(
            db, exchange, symbol, "1m", now - timedelta(hours=6), now + timedelta(minutes=1)
        )
        used_interval = "1m"
    if len(candles) < 65:
        return MarketRegimeOut(
            symbol=symbol,
            data_available=False,
            trend="unknown",
            volatility_regime="unknown",
            atr_pct=None,
            realized_vol_1h=None,
            rsi_14=None,
            latest_model_confidence=None,
            as_of=candles[-1].close_time if candles else None,
        )

    recent = candles[-180:]
    extractor = OnlineFeatureExtractor(symbol=symbol)
    last_vec: tuple[float, ...] | None = None
    for c in recent:
        last_vec = extractor.step(c)

    eng = extractor.engine
    last_close = float(recent[-1].close)
    ema_f = eng._ema_fast.value
    ema_s = eng._ema_slow.value
    atr_v = eng._atr.value
    rsi_v = eng._rsi.value

    atr_pct = (atr_v / last_close * 100.0) if (atr_v is not None and last_close > 0) else None
    trend: Literal["uptrend", "downtrend", "range", "unknown"] = "unknown"
    if ema_f is not None and ema_s is not None and last_close > 0:
        diff_pct = (ema_f - ema_s) / last_close * 100.0
        if diff_pct > 0.03:
            trend = "uptrend"
        elif diff_pct < -0.03:
            trend = "downtrend"
        else:
            trend = "range"

    vol_regime: Literal["low", "normal", "high", "unknown"] = "unknown"
    if atr_pct is not None:
        if atr_pct < 0.04:
            vol_regime = "low"
        elif atr_pct > 0.25:
            vol_regime = "high"
        else:
            vol_regime = "normal"

    closes = [float(c.close) for c in recent[-61:]]
    rv_series = realized_volatility(closes, window=60)
    rv_bar = rv_series[-1] if rv_series else None
    rv = rv_bar * math.sqrt(365 * 24 * 60) if rv_bar is not None else None
    if rv is not None and not math.isfinite(rv):
        rv = None

    conf: Decimal | None = None
    if predictor is not None and last_vec is not None and used_interval == candle_interval:
        conf = predictor.predict_proba(last_vec)

    return MarketRegimeOut(
        symbol=symbol,
        data_available=True,
        trend=trend,
        volatility_regime=vol_regime,
        atr_pct=round(atr_pct, 6) if atr_pct is not None else None,
        realized_vol_1h=round(rv, 6) if rv is not None else None,
        rsi_14=round(rsi_v, 4) if rsi_v is not None else None,
        latest_model_confidence=conf,
        as_of=recent[-1].close_time,
    )
