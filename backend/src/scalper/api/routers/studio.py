"""AI Trading Studio Unified REST API (``/api/studio``).

Covers all 10 Studio workbench modules with strict per-user tenant isolation:
1. ``/overview``     — Studio telemetry, capability matrix, and active job counts
2. ``/projects``     — ML & research project CRUD
3. ``/datasets``     — Market availability, gap check, dataset versioning, preview & export
4. ``/features``     — Feature catalog, versioned sets, distributions, correlations & leakage check
5. ``/strategies``   — Visual DAG & isolated Python Strategy Lab (validate, test, backtest)
6. ``/experiments``  — Async training & chronological HPO jobs, cancellation, logs & comparison
7. ``/models``       — Immutable Model Registry, SHA-256 verification, lifecycle & approval workflow
8. ``/genai``        — Grounded GenAI Studio assistant with tenant-scoped tools & guardrails
9. ``/deployments``  — Pre-deployment validation, Paper / Sandbox / Live deployment & rollback
10. ``/monitoring``  — Latency, frequency, confidence, PSI drift, P&L & alert config
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from scalper.api.deps import CurrentUser, DbSession, ReqCtx, SettingsDep
from scalper.api.errors import ApiError
from scalper.backtest.service import notify_worker_queue
from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.money import plain
from scalper.db.models import (
    BackgroundJob,
    StudioDataset,
    StudioDeployment,
    StudioExperiment,
    StudioFeatureSet,
    StudioGenAIConversation,
    StudioMonitoringAlertConfig,
    StudioProject,
    StudioRegisteredModel,
    StudioStrategy,
)
from scalper.domain.enums import (
    ModelLifecycleStage,
    RunStatus,
    StrategyCreationMethod,
    StudioValidationStatus,
    TradingMode,
)
from scalper.instruments.registry import get_instrument_registry
from scalper.studio.algorithms import (
    HAS_LIGHTGBM,
    HAS_MLFLOW,
    HAS_OPTUNA,
    HAS_TORCH,
    SUPPORTED_MODEL_TYPES,
    list_algorithm_capabilities,
)
from scalper.studio.datasets import (
    create_versioned_dataset,
    export_candles_payload,
    inspect_market_availability,
    load_dataset_candles,
)
from scalper.studio.deployments import (
    control_studio_deployment,
    create_studio_deployment,
    evaluate_predeployment_checks,
    rollback_studio_deployment,
)
from scalper.studio.experiments import (
    JOB_TYPE_STUDIO_EXPERIMENT,
    compare_experiments,
    process_studio_experiment_on_session,
)
from scalper.studio.feature_engineering import (
    DEFAULT_STUDIO_FEATURES,
    FEATURE_CATALOG,
    build_studio_feature_matrix,
    compute_feature_set_hash,
    summarize_feature_matrix,
    verify_no_future_leakage,
)
from scalper.studio.genai import SUPPORTED_GENAI_CAPABILITIES, run_genai_studio_turn
from scalper.studio.hpo import DEFAULT_SEARCH_SPACES
from scalper.studio.model_registry import (
    register_model_from_experiment,
    transition_model_lifecycle,
)
from scalper.studio.monitoring import evaluate_deployment_monitoring
from scalper.studio.sandbox import (
    compute_code_sha256,
    execute_sandboxed_strategy,
    run_sandboxed_unit_tests,
    verify_python_ast,
)
from scalper.studio.visual_strategy import (
    build_causal_bar_dicts,
    compile_visual_graph_to_python,
    default_visual_graph,
    evaluate_visual_graph_signals,
    simulate_signals_backtest,
    validate_visual_graph,
)

router = APIRouter(prefix="/api/studio", tags=["studio"])


def _raise_api_error(exc: AppError) -> ApiError:
    return ApiError(exc.status_code, exc.code, exc.message)


# --------------------------------------------------------------------------- Schemas
class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    exchange: str = Field(default="coinbase", min_length=2, max_length=32)
    symbol: str = Field(default="BTC/USD", min_length=3, max_length=32)
    candle_interval: Literal["1m", "5m", "15m", "1h"] = "1m"
    model_type: str = Field(default="xgboost")
    target_spec: dict[str, Any] = Field(default_factory=dict)
    training_config: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class DatasetCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    project_id: uuid.UUID | None = None
    exchange: str = Field(default="coinbase", min_length=2, max_length=32)
    symbol: str = Field(default="BTC/USD", min_length=3, max_length=32)
    candle_interval: Literal["1m", "5m", "15m", "1h"] = "1m"
    data_start: datetime
    data_end: datetime
    spec: dict[str, Any] = Field(default_factory=dict)


class CustomTransformSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=64, pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    code: str = Field(min_length=10, max_length=16000)


class FeatureSetCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    project_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    builtin_features: list[str] = Field(default_factory=lambda: list(DEFAULT_STUDIO_FEATURES))
    custom_transforms: list[CustomTransformSpec] = Field(default_factory=list)


class StrategyValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    creation_method: StrategyCreationMethod = StrategyCreationMethod.VISUAL
    graph_spec: dict[str, Any] = Field(default_factory=dict)
    python_code: str | None = None
    default_params: dict[str, Any] = Field(default_factory=dict)


class StrategyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    project_id: uuid.UUID | None = None
    creation_method: StrategyCreationMethod = StrategyCreationMethod.VISUAL
    supported_instruments: list[str] = Field(default_factory=lambda: ["BTC/USD"])
    graph_spec: dict[str, Any] = Field(default_factory=dict)
    python_code: str | None = None
    params_schema: dict[str, Any] = Field(default_factory=dict)
    default_params: dict[str, Any] = Field(default_factory=dict)
    risk_params: dict[str, Any] = Field(default_factory=dict)


class StrategyBacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    params: dict[str, Any] = Field(default_factory=dict)
    initial_equity: Decimal = Field(default=Decimal("10000"), gt=10)
    capital_pct: Decimal = Field(default=Decimal("10"), gt=0, le=100)
    fee_rate: Decimal = Field(default=Decimal("0.0005"), ge=0, le=Decimal("0.05"))
    slippage_bps: Decimal = Field(default=Decimal("2"), ge=0, le=200)


class ExperimentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: uuid.UUID
    dataset_id: uuid.UUID
    feature_set_id: uuid.UUID
    experiment_group: str = Field(default="default", min_length=1, max_length=120)
    run_name: str = Field(min_length=2, max_length=120)
    run_type: Literal["training", "hpo"] = "training"
    model_type: Literal["logreg", "random_forest", "xgboost", "lightgbm", "pytorch_mlp"] = "xgboost"
    task_type: Literal["classification", "regression"] = "classification"
    target_spec: dict[str, Any] = Field(default_factory=dict)
    hyperparams: dict[str, Any] = Field(default_factory=dict)
    training_config: dict[str, Any] = Field(default_factory=dict)
    hpo_spec: dict[str, Any] = Field(default_factory=dict)


class ExperimentCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)


class ModelRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_id: uuid.UUID
    name: str = Field(min_length=2, max_length=120)
    supported_instruments: list[str] = Field(default_factory=list)
    supported_strategies: list[str] = Field(default_factory=list)


class ModelLifecycleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_stage: ModelLifecycleStage
    notes: str | None = Field(default=None, max_length=1000)


class GenAIChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: str = Field(default="research_assistance")
    prompt: str = Field(min_length=2, max_length=8000)
    project_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None


class DeploymentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    registered_model_id: uuid.UUID
    studio_strategy_id: uuid.UUID | None = None
    builtin_strategy_code: str | None = "ema_scalper"
    project_id: uuid.UUID | None = None
    exchange: str = Field(default="coinbase", min_length=2, max_length=32)
    symbol: str = Field(default="BTC/USD", min_length=3, max_length=32)
    mode: TradingMode = TradingMode.PAPER
    inference_frequency: Literal["1m", "5m", "on_signal"] = "1m"
    capital_allocation_quote: Decimal = Field(default=Decimal("1000"), gt=10)
    risk_parameters: dict[str, Any] = Field(default_factory=dict)
    exchange_account_id: uuid.UUID | None = None
    confirmation_phrase: str | None = None
    acknowledge_loss_risk: bool = False


class DeploymentControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["stop", "pause", "restart"]
    reason: str | None = Field(default=None, max_length=300)


class DeploymentRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_registered_model_id: uuid.UUID | None = None
    reason: str | None = Field(default=None, max_length=300)


class AlertThresholdUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_feature_psi: float = Field(default=0.25, ge=0.05, le=2.0)
    max_prediction_psi: float = Field(default=0.25, ge=0.05, le=2.0)
    min_confidence_mean: float = Field(default=0.45, ge=0.0, le=0.99)
    max_latency_ms: float = Field(default=250.0, ge=5.0, le=10000.0)
    max_error_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    auto_suspend_on_breach: bool = False


# --------------------------------------------------------------------------- Serializers
def _project_out(p: StudioProject) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "name": p.name,
        "description": p.description,
        "exchange": p.exchange,
        "symbol": p.symbol,
        "candle_interval": p.candle_interval,
        "default_dataset_id": str(p.default_dataset_id) if p.default_dataset_id else None,
        "default_feature_set_id": str(p.default_feature_set_id)
        if p.default_feature_set_id
        else None,
        "model_type": p.model_type,
        "target_spec": p.target_spec,
        "training_config": p.training_config,
        "tags": p.tags,
        "is_archived": p.is_archived,
        "created_at": p.created_at.isoformat(),
        "updated_at": p.updated_at.isoformat(),
    }


def _dataset_out(d: StudioDataset) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "project_id": str(d.project_id) if d.project_id else None,
        "name": d.name,
        "version": d.version,
        "exchange": d.exchange,
        "symbol": d.symbol,
        "candle_interval": d.candle_interval,
        "data_start": d.data_start.isoformat(),
        "data_end": d.data_end.isoformat(),
        "row_count": d.row_count,
        "missing_bars_count": d.missing_bars_count,
        "gap_summary": d.gap_summary,
        "quality_report": d.quality_report,
        "content_sha256": d.content_sha256,
        "spec": d.spec,
        "created_at": d.created_at.isoformat(),
    }


def _feature_set_out(f: StudioFeatureSet) -> dict[str, Any]:
    return {
        "id": str(f.id),
        "project_id": str(f.project_id) if f.project_id else None,
        "name": f.name,
        "version": f.version,
        "builtin_features": f.builtin_features,
        "custom_transforms": f.custom_transforms,
        "feature_names": f.feature_names,
        "feature_hash": f.feature_hash,
        "leakage_check_passed": f.leakage_check_passed,
        "leakage_report": f.leakage_report,
        "created_at": f.created_at.isoformat(),
    }


def _strategy_out(s: StudioStrategy) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "project_id": str(s.project_id) if s.project_id else None,
        "code": s.code,
        "version": s.version,
        "name": s.name,
        "description": s.description,
        "creation_method": s.creation_method.value,
        "supported_instruments": s.supported_instruments,
        "graph_spec": s.graph_spec,
        "python_code": s.python_code,
        "params_schema": s.params_schema,
        "default_params": s.default_params,
        "risk_params": s.risk_params,
        "validation_status": s.validation_status.value,
        "validation_report": s.validation_report,
        "test_results": s.test_results,
        "code_sha256": s.code_sha256,
        "created_at": s.created_at.isoformat(),
        "updated_at": s.updated_at.isoformat(),
    }


def _experiment_out(e: StudioExperiment) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "project_id": str(e.project_id),
        "dataset_id": str(e.dataset_id),
        "feature_set_id": str(e.feature_set_id),
        "job_id": str(e.job_id) if e.job_id else None,
        "experiment_group": e.experiment_group,
        "run_name": e.run_name,
        "run_type": e.run_type,
        "model_type": e.model_type,
        "task_type": e.task_type,
        "target_spec": e.target_spec,
        "hyperparams": e.hyperparams,
        "training_config": e.training_config,
        "hpo_spec": e.hpo_spec,
        "hpo_trials": e.hpo_trials,
        "split_spec": e.split_spec,
        "status": e.status.value,
        "progress_pct": e.progress,
        "cancel_requested": e.cancel_requested,
        "train_metrics": e.train_metrics,
        "val_metrics": e.val_metrics,
        "test_metrics": e.test_metrics,
        "trading_metrics": e.trading_metrics,
        "walk_forward_report": e.walk_forward_report,
        "feature_importances": e.feature_importances,
        "artifact_sha256": e.artifact_sha256,
        "code_version": e.code_version,
        "logs": e.logs,
        "resource_usage": e.resource_usage,
        "error": e.error,
        "started_at": e.started_at.isoformat() if e.started_at else None,
        "finished_at": e.finished_at.isoformat() if e.finished_at else None,
        "created_at": e.created_at.isoformat(),
    }


def _model_out(m: StudioRegisteredModel) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "project_id": str(m.project_id) if m.project_id else None,
        "experiment_id": str(m.experiment_id) if m.experiment_id else None,
        "core_model_version_id": str(m.core_model_version_id) if m.core_model_version_id else None,
        "dataset_id": str(m.dataset_id) if m.dataset_id else None,
        "feature_set_id": str(m.feature_set_id) if m.feature_set_id else None,
        "name": m.name,
        "version": m.version,
        "model_type": m.model_type,
        "task_type": m.task_type,
        "dataset_version_label": m.dataset_version_label,
        "feature_config": m.feature_config,
        "training_params": m.training_params,
        "evaluation_metrics": m.evaluation_metrics,
        "trading_metrics": m.trading_metrics,
        "artifact_sha256": m.artifact_sha256,
        "code_version": m.code_version,
        "trained_at": m.trained_at.isoformat(),
        "lifecycle_stage": m.lifecycle_stage.value,
        "approval_status": m.approval_status.value,
        "approved_at": m.approved_at.isoformat() if m.approved_at else None,
        "approval_notes": m.approval_notes,
        "supported_instruments": m.supported_instruments,
        "supported_strategies": m.supported_strategies,
        "immutable_hash": m.immutable_hash,
        "created_at": m.created_at.isoformat(),
    }


def _deployment_out(d: StudioDeployment) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "project_id": str(d.project_id) if d.project_id else None,
        "registered_model_id": str(d.registered_model_id),
        "previous_registered_model_id": str(d.previous_registered_model_id)
        if d.previous_registered_model_id
        else None,
        "studio_strategy_id": str(d.studio_strategy_id) if d.studio_strategy_id else None,
        "builtin_strategy_code": d.builtin_strategy_code,
        "bot_id": str(d.bot_id) if d.bot_id else None,
        "name": d.name,
        "exchange": d.exchange,
        "symbol": d.symbol,
        "mode": d.mode.value,
        "status": d.status.value,
        "inference_frequency": d.inference_frequency,
        "capital_allocation_quote": plain(d.capital_allocation_quote),
        "risk_parameters": d.risk_parameters,
        "precheck_report": d.precheck_report,
        "live_approved_at": d.live_approved_at.isoformat() if d.live_approved_at else None,
        "deployed_at": d.deployed_at.isoformat() if d.deployed_at else None,
        "stopped_at": d.stopped_at.isoformat() if d.stopped_at else None,
        "logs": d.logs,
        "created_at": d.created_at.isoformat(),
    }


# ------------------------------------------------------------------ 1. Overview & Capabilities
@router.get("/overview")
async def get_studio_overview(
    user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for key, model_cls in (
        ("projects", StudioProject),
        ("datasets", StudioDataset),
        ("feature_sets", StudioFeatureSet),
        ("strategies", StudioStrategy),
        ("experiments", StudioExperiment),
        ("registered_models", StudioRegisteredModel),
        ("deployments", StudioDeployment),
    ):
        counts[key] = int(
            (
                await db.execute(
                    select(func.count()).select_from(model_cls).where(model_cls.user_id == user.id)
                )
            ).scalar_one()
            or 0
        )

    running_exps = int(
        (
            await db.execute(
                select(func.count())
                .select_from(StudioExperiment)
                .where(
                    StudioExperiment.user_id == user.id,
                    StudioExperiment.status.in_([RunStatus.PENDING, RunStatus.RUNNING]),
                )
            )
        ).scalar_one()
        or 0
    )

    instruments = [
        {
            "symbol": inst.symbol,
            "exchange": inst.exchange,
            "asset_class": inst.asset_class.value,
            "live_trading_approved": inst.live_trading_approved,
        }
        for inst in get_instrument_registry().list_instruments()
    ]

    return {
        "counts": counts,
        "active_jobs": running_exps,
        "capabilities": {
            "algorithms": list_algorithm_capabilities(),
            "default_hpo_spaces": DEFAULT_SEARCH_SPACES,
            "feature_catalog": FEATURE_CATALOG,
            "genai_capabilities": list(SUPPORTED_GENAI_CAPABILITIES),
            "default_visual_graph": default_visual_graph("BTC/USD"),
            "runtime_flags": {
                "optuna_installed": HAS_OPTUNA,
                "lightgbm_installed": HAS_LIGHTGBM,
                "pytorch_installed": HAS_TORCH,
                "mlflow_installed": HAS_MLFLOW,
                "mlflow_tracking_configured": bool(settings.mlflow_tracking_uri),
                "genai_provider": settings.genai_provider,
                "live_trading_enabled": settings.live_trading_enabled,
                "live_approved_symbols": settings.live_approved_symbols,
                "sandbox_timeout_s": settings.studio_sandbox_timeout_s,
                "sandbox_max_mem_mb": settings.studio_sandbox_max_mem_mb,
            },
        },
        "instruments": instruments,
    }


# --------------------------------------------------------------------------- 2. Projects
@router.get("/projects")
async def list_projects(user: CurrentUser, db: DbSession) -> list[dict[str, Any]]:
    rows = list(
        (
            await db.execute(
                select(StudioProject)
                .where(StudioProject.user_id == user.id)
                .order_by(StudioProject.created_at.desc())
            )
        ).scalars()
    )
    return [_project_out(r) for r in rows]


@router.post("/projects", status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    if body.model_type not in SUPPORTED_MODEL_TYPES:
        raise ApiError(
            422, "unsupported_model_type", f"Unsupported model_type '{body.model_type}'."
        )
    existing = (
        await db.execute(
            select(StudioProject.id).where(
                StudioProject.user_id == user.id,
                StudioProject.name == body.name.strip(),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(409, "project_exists", f"Project '{body.name.strip()}' already exists.")

    proj = StudioProject(
        user_id=user.id,
        name=body.name.strip(),
        description=body.description,
        exchange=body.exchange.lower(),
        symbol=body.symbol.upper(),
        candle_interval=body.candle_interval,
        model_type=body.model_type,
        target_spec=body.target_spec
        or {
            "label_mode": "triple_barrier",
            "take_profit_pct": "0.35",
            "stop_loss_pct": "0.22",
            "horizon_bars": 15,
        },
        training_config=body.training_config
        or {"train_frac": 0.60, "val_frac": 0.20, "probability_threshold": 0.55},
        tags=body.tags,
    )
    db.add(proj)
    await db.flush()
    record_audit(
        db,
        action="studio.project.created",
        user_id=user.id,
        ip_address=ctx.ip,
        entity_type="studio_project",
        entity_id=proj.id,
        details={"name": proj.name, "symbol": proj.symbol},
    )
    await db.commit()
    return _project_out(proj)


# --------------------------------------------------------------------------- 3. Datasets
@router.get("/datasets/availability")
async def get_market_availability(
    user: CurrentUser,
    db: DbSession,
    exchange: str = "coinbase",
    symbol: str = "BTC/USD",
    candle_interval: str = "1m",
    data_start: datetime | None = None,
    data_end: datetime | None = None,
) -> dict[str, Any]:
    _ = user
    return await inspect_market_availability(
        db,
        exchange=exchange.lower(),
        symbol=symbol.upper(),
        candle_interval=candle_interval,
        data_start=data_start,
        data_end=data_end,
    )


@router.get("/datasets")
async def list_datasets(
    user: CurrentUser,
    db: DbSession,
    project_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    stmt = select(StudioDataset).where(StudioDataset.user_id == user.id)
    if project_id is not None:
        stmt = stmt.where(StudioDataset.project_id == project_id)
    rows = list((await db.execute(stmt.order_by(StudioDataset.created_at.desc()))).scalars())
    return [_dataset_out(r) for r in rows]


@router.post("/datasets", status_code=status.HTTP_201_CREATED)
async def create_dataset(
    body: DatasetCreateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    if body.project_id is not None:
        proj = (
            await db.execute(
                select(StudioProject).where(
                    StudioProject.id == body.project_id, StudioProject.user_id == user.id
                )
            )
        ).scalar_one_or_none()
        if proj is None:
            raise ApiError(404, "project_not_found", "Project not found.")
    try:
        ds = await create_versioned_dataset(
            db,
            user_id=user.id,
            name=body.name,
            exchange=body.exchange.lower(),
            symbol=body.symbol.upper(),
            candle_interval=body.candle_interval,
            data_start=body.data_start,
            data_end=body.data_end,
            project_id=body.project_id,
            spec=body.spec,
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc

    record_audit(
        db,
        action="studio.dataset.created",
        user_id=user.id,
        ip_address=ctx.ip,
        entity_type="studio_dataset",
        entity_id=ds.id,
        details={"name": ds.name, "version": ds.version, "rows": ds.row_count},
    )
    await db.commit()
    return _dataset_out(ds)


@router.get("/datasets/{dataset_id}/preview")
async def preview_dataset(
    dataset_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    limit: Annotated[int, Query(ge=5, le=200)] = 40,
) -> dict[str, Any]:
    ds = (
        await db.execute(
            select(StudioDataset).where(
                StudioDataset.id == dataset_id, StudioDataset.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")
    candles = await load_dataset_candles(db, ds)
    tail = candles[-limit:]
    return {
        "dataset": _dataset_out(ds),
        "rows": [
            {
                "open_time": c.open_time.isoformat(),
                "close_time": c.close_time.isoformat(),
                "open": plain(c.open),
                "high": plain(c.high),
                "low": plain(c.low),
                "close": plain(c.close),
                "volume": plain(c.volume),
            }
            for c in tail
        ],
    }


@router.get("/datasets/{dataset_id}/export")
async def export_dataset(
    dataset_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    format: Literal["csv", "jsonl"] = "csv",
) -> Response:
    ds = (
        await db.execute(
            select(StudioDataset).where(
                StudioDataset.id == dataset_id, StudioDataset.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")
    candles = await load_dataset_candles(db, ds)
    payload, media = export_candles_payload(candles, fmt=format)
    ext = "jsonl" if format == "jsonl" else "csv"
    return Response(
        content=payload,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{ds.name}_v{ds.version}.{ext}"'},
    )


# --------------------------------------------------------------------------- 4. Feature Engineering
@router.get("/features")
async def list_feature_sets(
    user: CurrentUser,
    db: DbSession,
    project_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    stmt = select(StudioFeatureSet).where(StudioFeatureSet.user_id == user.id)
    if project_id is not None:
        stmt = stmt.where(StudioFeatureSet.project_id == project_id)
    rows = list((await db.execute(stmt.order_by(StudioFeatureSet.created_at.desc()))).scalars())
    return [_feature_set_out(r) for r in rows]


@router.post("/features", status_code=status.HTTP_201_CREATED)
async def create_feature_set(
    body: FeatureSetCreateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    custom_dicts = [{"name": t.name, "code": t.code} for t in body.custom_transforms]
    for item in custom_dicts:
        ast_rep = verify_python_ast(item["code"], mode="feature")
        if not ast_rep.valid:
            raise ApiError(
                422,
                "custom_feature_invalid",
                (
                    f"Custom feature '{item['name']}' failed AST security check: "
                    f"{'; '.join(ast_rep.errors)}"
                ),
            )

    candles = []
    symbol = "BTC/USD"
    if body.dataset_id is not None:
        ds = (
            await db.execute(
                select(StudioDataset).where(
                    StudioDataset.id == body.dataset_id, StudioDataset.user_id == user.id
                )
            )
        ).scalar_one_or_none()
        if ds is None:
            raise ApiError(404, "dataset_not_found", "Dataset not found.")
        candles = await load_dataset_candles(db, ds)
        symbol = ds.symbol

    leak_report = await verify_no_future_leakage(
        candles,
        symbol=symbol,
        builtin_features=body.builtin_features,
        custom_transforms=custom_dicts,
    )
    if not leak_report.get("passed", False):
        raise ApiError(
            422,
            "future_leakage_detected",
            f"Feature set failed anti-leakage check: {leak_report}",
        )

    f_names = list(body.builtin_features) + [c["name"] for c in custom_dicts]
    f_hash = compute_feature_set_hash(body.builtin_features, custom_dicts)

    max_ver = (
        await db.execute(
            select(func.max(StudioFeatureSet.version)).where(
                StudioFeatureSet.user_id == user.id,
                StudioFeatureSet.name == body.name.strip(),
            )
        )
    ).scalar_one()

    fs = StudioFeatureSet(
        user_id=user.id,
        project_id=body.project_id,
        name=body.name.strip(),
        version=int(max_ver or 0) + 1,
        builtin_features=list(body.builtin_features),
        custom_transforms=custom_dicts,
        feature_names=f_names,
        feature_hash=f_hash,
        leakage_check_passed=bool(leak_report["passed"]),
        leakage_report=leak_report,
    )
    db.add(fs)
    await db.flush()
    record_audit(
        db,
        action="studio.feature_set.created",
        user_id=user.id,
        ip_address=ctx.ip,
        entity_type="studio_feature_set",
        entity_id=fs.id,
        details={"name": fs.name, "version": fs.version, "feature_count": len(f_names)},
    )
    await db.commit()
    return _feature_set_out(fs)


@router.get("/features/{feature_set_id}/inspect")
async def inspect_feature_set_on_dataset(
    feature_set_id: uuid.UUID,
    dataset_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
) -> dict[str, Any]:
    fs = (
        await db.execute(
            select(StudioFeatureSet).where(
                StudioFeatureSet.id == feature_set_id, StudioFeatureSet.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if fs is None:
        raise ApiError(404, "feature_set_not_found", "Feature set not found.")
    ds = (
        await db.execute(
            select(StudioDataset).where(
                StudioDataset.id == dataset_id, StudioDataset.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")

    candles = await load_dataset_candles(db, ds)
    try:
        X, f_names, bar_idxs, _ = await build_studio_feature_matrix(
            candles,
            symbol=ds.symbol,
            builtin_features=[str(x) for x in fs.builtin_features],
            custom_transforms=list(fs.custom_transforms),
            timeout_s=settings.studio_sandbox_timeout_s,
        )
    except ValueError as exc:
        raise ApiError(422, "feature_extraction_failed", str(exc)) from exc

    ts_strs = [candles[b].close_time.isoformat() for b in bar_idxs]
    summary = summarize_feature_matrix(X, f_names, ts_strs)
    return {
        "feature_set": _feature_set_out(fs),
        "dataset": _dataset_out(ds),
        "analysis": summary,
    }


# --------------------------------------------------------------------------- 5. Strategy Lab
@router.get("/strategies")
async def list_studio_strategies(
    user: CurrentUser,
    db: DbSession,
    project_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    stmt = select(StudioStrategy).where(StudioStrategy.user_id == user.id)
    if project_id is not None:
        stmt = stmt.where(StudioStrategy.project_id == project_id)
    rows = list((await db.execute(stmt.order_by(StudioStrategy.created_at.desc()))).scalars())
    return [_strategy_out(r) for r in rows]


@router.post("/strategies/validate")
async def validate_studio_strategy_draft(
    body: StrategyValidateRequest,
    user: CurrentUser,
    settings: SettingsDep,
) -> dict[str, Any]:
    _ = user
    if body.creation_method == StrategyCreationMethod.VISUAL:
        rep = validate_visual_graph(body.graph_spec)
        compiled_py = compile_visual_graph_to_python(body.graph_spec) if rep.valid else None
        return {
            "valid": rep.valid,
            "report": rep.to_json(),
            "compiled_python_preview": compiled_py,
        }

    py_code = body.python_code or ""
    unit_res = await run_sandboxed_unit_tests(
        py_code,
        params=body.default_params,
        timeout_s=settings.studio_sandbox_timeout_s,
    )
    return {
        "valid": bool(unit_res.get("ok") and unit_res.get("passed")),
        "report": unit_res.get("validation"),
        "unit_tests": unit_res.get("tests") or [],
        "error": unit_res.get("error"),
    }


@router.post("/strategies", status_code=status.HTTP_201_CREATED)
async def save_studio_strategy_version(
    body: StrategyCreateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
    settings: SettingsDep,
) -> dict[str, Any]:
    if body.creation_method == StrategyCreationMethod.VISUAL:
        v_rep = validate_visual_graph(body.graph_spec)
        val_status = (
            StudioValidationStatus.VALIDATED if v_rep.valid else StudioValidationStatus.INVALID
        )
        val_json = v_rep.to_json()
        test_json: dict[str, Any] = {}
        py_code = body.python_code or (
            compile_visual_graph_to_python(body.graph_spec) if v_rep.valid else None
        )
        code_sha = v_rep.graph_sha256
    else:
        py_code = body.python_code or ""
        if not py_code.strip() and body.graph_spec:
            py_code = compile_visual_graph_to_python(body.graph_spec)
        unit_res = await run_sandboxed_unit_tests(
            py_code,
            params=body.default_params,
            timeout_s=settings.studio_sandbox_timeout_s,
        )
        ast_json = unit_res.get("validation") or {}
        if unit_res.get("ok") and unit_res.get("passed"):
            val_status = StudioValidationStatus.TESTED
        elif ast_json.get("valid"):
            val_status = StudioValidationStatus.VALIDATED
        else:
            val_status = StudioValidationStatus.INVALID
        val_json = ast_json
        test_json = {
            "passed": bool(unit_res.get("passed")),
            "tests": unit_res.get("tests") or [],
            "error": unit_res.get("error"),
        }
        code_sha = compute_code_sha256(py_code)

    if val_status == StudioValidationStatus.INVALID:
        errs = val_json.get("errors") or [test_json.get("error") or "Strategy validation failed"]
        raise ApiError(422, "strategy_validation_failed", "; ".join(str(e) for e in errs))

    max_ver = (
        await db.execute(
            select(func.max(StudioStrategy.version)).where(
                StudioStrategy.user_id == user.id,
                StudioStrategy.code == body.code,
            )
        )
    ).scalar_one()

    strat = StudioStrategy(
        user_id=user.id,
        project_id=body.project_id,
        code=body.code,
        version=int(max_ver or 0) + 1,
        name=body.name.strip(),
        description=body.description,
        creation_method=body.creation_method,
        supported_instruments=[s.upper() for s in body.supported_instruments] or ["BTC/USD"],
        graph_spec=body.graph_spec,
        python_code=py_code,
        params_schema=body.params_schema,
        default_params=body.default_params,
        risk_params=body.risk_params,
        validation_status=val_status,
        validation_report=val_json,
        test_results=test_json,
        code_sha256=code_sha,
    )
    db.add(strat)
    await db.flush()
    record_audit(
        db,
        action="studio.strategy.saved",
        user_id=user.id,
        ip_address=ctx.ip,
        entity_type="studio_strategy",
        entity_id=strat.id,
        details={
            "code": strat.code,
            "version": strat.version,
            "method": strat.creation_method.value,
            "status": strat.validation_status.value,
        },
    )
    await db.commit()
    return _strategy_out(strat)


@router.post("/strategies/{strategy_id}/test")
async def run_strategy_unit_tests_endpoint(
    strategy_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
) -> dict[str, Any]:
    strat = (
        await db.execute(
            select(StudioStrategy).where(
                StudioStrategy.id == strategy_id, StudioStrategy.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if strat is None:
        raise ApiError(404, "strategy_not_found", "Strategy version not found.")

    py_code = strat.python_code or compile_visual_graph_to_python(strat.graph_spec)
    res = await run_sandboxed_unit_tests(
        py_code,
        params=strat.default_params,
        timeout_s=settings.studio_sandbox_timeout_s,
    )
    strat.test_results = {
        "passed": bool(res.get("passed")),
        "tests": res.get("tests") or [],
        "error": res.get("error"),
    }
    if res.get("ok") and res.get("passed"):
        strat.validation_status = StudioValidationStatus.TESTED
    await db.commit()
    return {"strategy": _strategy_out(strat), "test_run": strat.test_results}


@router.post("/strategies/{strategy_id}/backtest")
async def backtest_studio_strategy(
    strategy_id: uuid.UUID,
    body: StrategyBacktestRequest,
    user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
) -> dict[str, Any]:
    strat = (
        await db.execute(
            select(StudioStrategy).where(
                StudioStrategy.id == strategy_id, StudioStrategy.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if strat is None:
        raise ApiError(404, "strategy_not_found", "Strategy version not found.")
    ds = (
        await db.execute(
            select(StudioDataset).where(
                StudioDataset.id == body.dataset_id, StudioDataset.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")

    candles = await load_dataset_candles(db, ds)
    merged_params = {**(strat.default_params or {}), **(body.params or {})}

    if strat.creation_method == StrategyCreationMethod.VISUAL and strat.graph_spec.get("nodes"):
        signals, risk_cfg = evaluate_visual_graph_signals(strat.graph_spec, candles)
        sl_def = Decimal(str(risk_cfg["stop_loss_pct"]))
        tp_def = Decimal(str(risk_cfg["take_profit_pct"]))
    else:
        py_code = strat.python_code or ""
        bars = build_causal_bar_dicts(candles)
        sb_res = await execute_sandboxed_strategy(
            py_code,
            bars,
            params=merged_params,
            timeout_s=max(settings.studio_sandbox_timeout_s, 12.0),
        )
        if not sb_res.get("ok"):
            raise ApiError(422, "sandbox_backtest_failed", str(sb_res.get("error")))
        signals = sb_res.get("signals") or []
        sl_def = Decimal(str((strat.risk_params or {}).get("stop_loss_pct", "0.25")))
        tp_def = Decimal(str((strat.risk_params or {}).get("take_profit_pct", "0.45")))

    bt_report = simulate_signals_backtest(
        candles,
        signals,
        initial_equity=body.initial_equity,
        capital_pct=body.capital_pct,
        default_sl_pct=sl_def,
        default_tp_pct=tp_def,
        fee_rate=body.fee_rate,
        slippage_bps=body.slippage_bps,
    )
    return {
        "strategy_id": str(strat.id),
        "strategy_name": f"{strat.name} v{strat.version}",
        "dataset_id": str(ds.id),
        "symbol": ds.symbol,
        "candle_interval": ds.candle_interval,
        **bt_report,
    }


# ------------------------------------------------------------------ 6. ML Studio & Experiments
@router.get("/experiments")
async def list_experiments(
    user: CurrentUser,
    db: DbSession,
    project_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    stmt = select(StudioExperiment).where(StudioExperiment.user_id == user.id)
    if project_id is not None:
        stmt = stmt.where(StudioExperiment.project_id == project_id)
    rows = list((await db.execute(stmt.order_by(StudioExperiment.created_at.desc()))).scalars())
    return [_experiment_out(r) for r in rows]


@router.get("/experiments/{experiment_id}")
async def get_experiment_detail(
    experiment_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    exp = (
        await db.execute(
            select(StudioExperiment).where(
                StudioExperiment.id == experiment_id, StudioExperiment.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if exp is None:
        raise ApiError(404, "experiment_not_found", "Experiment not found.")
    return _experiment_out(exp)


@router.post("/experiments", status_code=status.HTTP_202_ACCEPTED)
async def start_experiment_job(
    body: ExperimentCreateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
    settings: SettingsDep,
    wait: bool = Query(default=False),
) -> dict[str, Any]:
    proj = (
        await db.execute(
            select(StudioProject).where(
                StudioProject.id == body.project_id, StudioProject.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if proj is None:
        raise ApiError(404, "project_not_found", "Project not found.")

    ds = (
        await db.execute(
            select(StudioDataset).where(
                StudioDataset.id == body.dataset_id, StudioDataset.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")

    fs = (
        await db.execute(
            select(StudioFeatureSet).where(
                StudioFeatureSet.id == body.feature_set_id, StudioFeatureSet.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if fs is None:
        raise ApiError(404, "feature_set_not_found", "Feature set not found.")

    exp = StudioExperiment(
        user_id=user.id,
        project_id=proj.id,
        dataset_id=ds.id,
        feature_set_id=fs.id,
        experiment_group=body.experiment_group.strip(),
        run_name=body.run_name.strip(),
        run_type=body.run_type,
        model_type=body.model_type,
        task_type=body.task_type,
        target_spec=body.target_spec or proj.target_spec,
        hyperparams=body.hyperparams,
        training_config=body.training_config or proj.training_config,
        hpo_spec=body.hpo_spec,
        status=RunStatus.PENDING,
        progress=0,
        code_version="v0.3.0",
        logs=[],
    )
    db.add(exp)
    await db.flush()

    job = BackgroundJob(
        user_id=user.id,
        job_type=JOB_TYPE_STUDIO_EXPERIMENT,
        status=RunStatus.PENDING,
        payload={"experiment_id": str(exp.id), "run_type": body.run_type},
    )
    db.add(job)
    await db.flush()
    exp.job_id = job.id

    record_audit(
        db,
        action="studio.experiment.queued",
        user_id=user.id,
        ip_address=ctx.ip,
        entity_type="studio_experiment",
        entity_id=exp.id,
        details={"run_name": exp.run_name, "run_type": exp.run_type, "model_type": exp.model_type},
    )

    if wait:
        await process_studio_experiment_on_session(db, exp.id, settings)
        await db.commit()
        await db.refresh(exp)
        return _experiment_out(exp)

    await db.commit()
    await notify_worker_queue(JOB_TYPE_STUDIO_EXPERIMENT, job.id)
    return _experiment_out(exp)


@router.post("/experiments/{experiment_id}/cancel")
async def cancel_experiment_job(
    experiment_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    exp = (
        await db.execute(
            select(StudioExperiment).where(
                StudioExperiment.id == experiment_id, StudioExperiment.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if exp is None:
        raise ApiError(404, "experiment_not_found", "Experiment not found.")

    if exp.status in {RunStatus.PENDING, RunStatus.RUNNING}:
        exp.cancel_requested = True
        if exp.status == RunStatus.PENDING:
            exp.status = RunStatus.CANCELED
            if exp.job_id:
                job = await db.get(BackgroundJob, exp.job_id)
                if job is not None and job.status == RunStatus.PENDING:
                    job.status = RunStatus.CANCELED
        record_audit(
            db,
            action="studio.experiment.cancel_requested",
            user_id=user.id,
            ip_address=ctx.ip,
            entity_type="studio_experiment",
            entity_id=exp.id,
        )
        await db.commit()
    return _experiment_out(exp)


@router.post("/experiments/compare")
async def compare_experiment_runs(
    body: ExperimentCompareRequest,
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    return await compare_experiments(
        db,
        user_id=user.id,
        experiment_ids=body.experiment_ids,
    )


# --------------------------------------------------------------------------- 7. Model Registry
@router.get("/models")
async def list_registered_models(
    user: CurrentUser,
    db: DbSession,
    project_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    stmt = select(StudioRegisteredModel).where(StudioRegisteredModel.user_id == user.id)
    if project_id is not None:
        stmt = stmt.where(StudioRegisteredModel.project_id == project_id)
    rows = list(
        (await db.execute(stmt.order_by(StudioRegisteredModel.created_at.desc()))).scalars()
    )
    return [_model_out(r) for r in rows]


@router.post("/models/register", status_code=status.HTTP_201_CREATED)
async def register_studio_model(
    body: ModelRegisterRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    try:
        reg = await register_model_from_experiment(
            db,
            user_id=user.id,
            experiment_id=body.experiment_id,
            name=body.name,
            supported_instruments=body.supported_instruments or None,
            supported_strategies=body.supported_strategies or None,
            ip_address=ctx.ip,
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc
    await db.commit()
    return _model_out(reg)


@router.post("/models/{model_id}/lifecycle")
async def update_model_lifecycle(
    model_id: uuid.UUID,
    body: ModelLifecycleRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    try:
        updated = await transition_model_lifecycle(
            db,
            user_id=user.id,
            model_id=model_id,
            target_stage=body.target_stage,
            notes=body.notes,
            ip_address=ctx.ip,
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc
    await db.commit()
    return _model_out(updated)


# --------------------------------------------------------------------------- 8. GenAI Studio
@router.get("/genai/conversations")
async def list_genai_conversations(
    user: CurrentUser,
    db: DbSession,
) -> list[dict[str, Any]]:
    rows = list(
        (
            await db.execute(
                select(StudioGenAIConversation)
                .where(StudioGenAIConversation.user_id == user.id)
                .order_by(StudioGenAIConversation.updated_at.desc())
                .limit(25)
            )
        ).scalars()
    )
    return [
        {
            "id": str(r.id),
            "project_id": str(r.project_id) if r.project_id else None,
            "title": r.title,
            "capability": r.capability,
            "messages": r.messages,
            "updated_at": r.updated_at.isoformat(),
        }
        for r in rows
    ]


@router.post("/genai/chat")
async def genai_studio_chat(
    body: GenAIChatRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
    settings: SettingsDep,
) -> dict[str, Any]:
    conv, turn = await run_genai_studio_turn(
        db,
        user_id=user.id,
        capability=body.capability,
        prompt=body.prompt,
        settings=settings,
        project_id=body.project_id,
        conversation_id=body.conversation_id,
        ip_address=ctx.ip,
    )
    await db.commit()
    return {
        "conversation_id": str(conv.id),
        "capability": conv.capability,
        **turn,
    }


# --------------------------------------------------------------------------- 9. Deployment Center
@router.get("/deployments")
async def list_studio_deployments(
    user: CurrentUser,
    db: DbSession,
) -> list[dict[str, Any]]:
    rows = list(
        (
            await db.execute(
                select(StudioDeployment)
                .where(StudioDeployment.user_id == user.id)
                .order_by(StudioDeployment.created_at.desc())
            )
        ).scalars()
    )
    return [_deployment_out(r) for r in rows]


@router.post("/deployments/precheck")
async def precheck_studio_deployment(
    body: DeploymentCreateRequest,
    user: CurrentUser,
    db: DbSession,
    settings: SettingsDep,
) -> dict[str, Any]:
    passed, checks, _, _ = await evaluate_predeployment_checks(
        db,
        user_id=user.id,
        registered_model_id=body.registered_model_id,
        studio_strategy_id=body.studio_strategy_id,
        builtin_strategy_code=body.builtin_strategy_code,
        exchange=body.exchange.lower(),
        symbol=body.symbol.upper(),
        mode=body.mode,
        capital_allocation_quote=body.capital_allocation_quote,
        risk_parameters=body.risk_parameters,
        exchange_account_id=body.exchange_account_id,
        confirmation_phrase=body.confirmation_phrase,
        acknowledge_loss_risk=body.acknowledge_loss_risk,
        settings=settings,
    )
    return {"passed": passed, "checks": checks}


@router.post("/deployments", status_code=status.HTTP_201_CREATED)
async def deploy_studio_model_and_strategy(
    body: DeploymentCreateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
    settings: SettingsDep,
) -> dict[str, Any]:
    try:
        dep = await create_studio_deployment(
            db,
            user_id=user.id,
            name=body.name,
            registered_model_id=body.registered_model_id,
            studio_strategy_id=body.studio_strategy_id,
            builtin_strategy_code=body.builtin_strategy_code,
            project_id=body.project_id,
            exchange=body.exchange.lower(),
            symbol=body.symbol.upper(),
            mode=body.mode,
            inference_frequency=body.inference_frequency,
            capital_allocation_quote=body.capital_allocation_quote,
            risk_parameters=body.risk_parameters,
            exchange_account_id=body.exchange_account_id,
            confirmation_phrase=body.confirmation_phrase,
            acknowledge_loss_risk=body.acknowledge_loss_risk,
            settings=settings,
            ip_address=ctx.ip,
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc
    await db.commit()
    return _deployment_out(dep)


@router.post("/deployments/{deployment_id}/control")
async def control_deployment_endpoint(
    deployment_id: uuid.UUID,
    body: DeploymentControlRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    try:
        dep = await control_studio_deployment(
            db,
            user_id=user.id,
            deployment_id=deployment_id,
            action=body.action,
            reason=body.reason,
            ip_address=ctx.ip,
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc
    await db.commit()
    return _deployment_out(dep)


@router.post("/deployments/{deployment_id}/rollback")
async def rollback_deployment_endpoint(
    deployment_id: uuid.UUID,
    body: DeploymentRollbackRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    try:
        dep = await rollback_studio_deployment(
            db,
            user_id=user.id,
            deployment_id=deployment_id,
            target_registered_model_id=body.target_registered_model_id,
            reason=body.reason,
            ip_address=ctx.ip,
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc
    await db.commit()
    return _deployment_out(dep)


# --------------------------------------------------------------------------- 10. Model Monitoring
@router.get("/monitoring/{deployment_id}")
async def get_deployment_monitoring_snapshot(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
) -> dict[str, Any]:
    try:
        snap = await evaluate_deployment_monitoring(
            db, user_id=user.id, deployment_id=deployment_id
        )
    except AppError as exc:
        raise _raise_api_error(exc) from exc
    await db.commit()
    return snap


@router.put("/monitoring/{deployment_id}/alerts")
async def update_deployment_alert_thresholds(
    deployment_id: uuid.UUID,
    body: AlertThresholdUpdateRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> dict[str, Any]:
    dep = (
        await db.execute(
            select(StudioDeployment).where(
                StudioDeployment.id == deployment_id,
                StudioDeployment.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if dep is None:
        raise ApiError(404, "deployment_not_found", "Deployment not found.")

    cfg = (
        await db.execute(
            select(StudioMonitoringAlertConfig).where(
                StudioMonitoringAlertConfig.deployment_id == dep.id
            )
        )
    ).scalar_one_or_none()
    if cfg is None:
        cfg = StudioMonitoringAlertConfig(user_id=user.id, deployment_id=dep.id)
        db.add(cfg)

    cfg.max_feature_psi = Decimal(str(body.max_feature_psi))
    cfg.max_prediction_psi = Decimal(str(body.max_prediction_psi))
    cfg.min_confidence_mean = Decimal(str(body.min_confidence_mean))
    cfg.max_latency_ms = Decimal(str(body.max_latency_ms))
    cfg.max_error_rate = Decimal(str(body.max_error_rate))
    cfg.auto_suspend_on_breach = body.auto_suspend_on_breach
    await db.flush()

    record_audit(
        db,
        action="studio.monitoring.alerts_updated",
        user_id=user.id,
        ip_address=ctx.ip,
        entity_type="studio_deployment",
        entity_id=dep.id,
        details={
            "max_feature_psi": body.max_feature_psi,
            "auto_suspend_on_breach": body.auto_suspend_on_breach,
        },
    )
    snap = await evaluate_deployment_monitoring(db, user_id=user.id, deployment_id=dep.id)
    await db.commit()
    return snap
