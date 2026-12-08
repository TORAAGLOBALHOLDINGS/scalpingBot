"""AI Trading Studio tenant-isolated ORM models:
projects, datasets, feature sets, custom/visual strategies, ML/HPO experiments,
immutable model registry versions, deployments, drift/latency monitoring alerts,
and grounded GenAI sessions.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, Timestamps, UUIDPk, str_enum
from scalper.domain.enums import (
    DeploymentStatus,
    ModelApprovalStatus,
    ModelLifecycleStage,
    RunStatus,
    StrategyCreationMethod,
    StudioValidationStatus,
    TradingMode,
)


class StudioProject(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_projects"
    __table_args__ = (
        UniqueConstraint("user_id", "name"),
        Index("ix_studio_projects_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default="coinbase")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, default="BTC/USD")
    candle_interval: Mapped[str] = mapped_column(String(8), nullable=False, default="1m")
    default_dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "studio_datasets.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_studio_projects_default_dataset",
        )
    )
    default_feature_set_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "studio_feature_sets.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_studio_projects_default_feature_set",
        )
    )
    target_spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    model_type: Mapped[str] = mapped_column(String(32), nullable=False, default="xgboost")
    training_config: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    tags: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class StudioDataset(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_datasets"
    __table_args__ = (
        UniqueConstraint("user_id", "name", "version"),
        Index("ix_studio_datasets_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default="coinbase")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    candle_interval: Mapped[str] = mapped_column(String(8), nullable=False)
    data_start: Mapped[datetime] = mapped_column(nullable=False)
    data_end: Mapped[datetime] = mapped_column(nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missing_bars_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gap_summary: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    quality_report: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class StudioFeatureSet(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_feature_sets"
    __table_args__ = (
        UniqueConstraint("user_id", "name", "version"),
        Index("ix_studio_feature_sets_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    builtin_features: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    custom_transforms: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    feature_names: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    feature_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    leakage_check_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    leakage_report: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class StudioStrategy(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_strategies"
    __table_args__ = (
        UniqueConstraint("user_id", "code", "version"),
        Index("ix_studio_strategies_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="SET NULL")
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    creation_method: Mapped[StrategyCreationMethod] = mapped_column(
        str_enum(StrategyCreationMethod, "strategy_creation_method"), nullable=False
    )
    supported_instruments: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    graph_spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    python_code: Mapped[str | None] = mapped_column(Text)
    params_schema: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    default_params: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    risk_params: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    validation_status: Mapped[StudioValidationStatus] = mapped_column(
        str_enum(StudioValidationStatus, "studio_validation_status"),
        default=StudioValidationStatus.DRAFT,
        nullable=False,
    )
    validation_report: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    test_results: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    code_sha256: Mapped[str] = mapped_column(String(64), nullable=False)


class StudioExperiment(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_experiments"
    __table_args__ = (
        Index("ix_studio_experiments_user_created", "user_id", "created_at"),
        Index("ix_studio_experiments_project_created", "project_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="CASCADE"), nullable=False
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio_datasets.id", ondelete="RESTRICT"), nullable=False
    )
    feature_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio_feature_sets.id", ondelete="RESTRICT"), nullable=False
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("background_jobs.id", ondelete="SET NULL")
    )
    experiment_group: Mapped[str] = mapped_column(String(120), nullable=False, default="default")
    run_name: Mapped[str] = mapped_column(String(120), nullable=False)
    run_type: Mapped[str] = mapped_column(String(32), nullable=False, default="training")
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False, default="classification")
    target_spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    hyperparams: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    training_config: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    hpo_spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    hpo_trials: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    split_spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"), default=RunStatus.PENDING, nullable=False
    )
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    train_metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    val_metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    test_metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    trading_metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    walk_forward_report: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    feature_importances: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    artifact_uri: Mapped[str | None] = mapped_column(Text)
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    code_version: Mapped[str] = mapped_column(String(64), nullable=False, default="v0.4.0")
    logs: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    resource_usage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class StudioRegisteredModel(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_registered_models"
    __table_args__ = (
        UniqueConstraint("user_id", "name", "version"),
        Index("ix_studio_reg_models_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="SET NULL")
    )
    experiment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_experiments.id", ondelete="SET NULL")
    )
    core_model_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("model_versions.id", ondelete="SET NULL")
    )
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_datasets.id", ondelete="SET NULL")
    )
    feature_set_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_feature_sets.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False, default="classification")
    dataset_version_label: Mapped[str] = mapped_column(String(160), nullable=False)
    feature_config: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    training_params: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    evaluation_metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    trading_metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    artifact_uri: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    code_version: Mapped[str] = mapped_column(String(64), nullable=False, default="v0.4.0")
    trained_at: Mapped[datetime] = mapped_column(nullable=False)
    lifecycle_stage: Mapped[ModelLifecycleStage] = mapped_column(
        str_enum(ModelLifecycleStage, "model_lifecycle_stage"),
        default=ModelLifecycleStage.REGISTERED,
        nullable=False,
    )
    approval_status: Mapped[ModelApprovalStatus] = mapped_column(
        str_enum(ModelApprovalStatus, "model_approval_status"),
        default=ModelApprovalStatus.PENDING,
        nullable=False,
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    approved_at: Mapped[datetime | None]
    approval_notes: Mapped[str | None] = mapped_column(Text)
    supported_instruments: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    supported_strategies: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    immutable_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class StudioDeployment(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_deployments"
    __table_args__ = (Index("ix_studio_deployments_user_created", "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="SET NULL")
    )
    registered_model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio_registered_models.id", ondelete="RESTRICT"), nullable=False
    )
    previous_registered_model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_registered_models.id", ondelete="SET NULL")
    )
    studio_strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_strategies.id", ondelete="RESTRICT")
    )
    builtin_strategy_code: Mapped[str | None] = mapped_column(String(64))
    bot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bots.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default="coinbase")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    mode: Mapped[TradingMode] = mapped_column(
        str_enum(TradingMode, "trading_mode"), default=TradingMode.PAPER, nullable=False
    )
    status: Mapped[DeploymentStatus] = mapped_column(
        str_enum(DeploymentStatus, "deployment_status"),
        default=DeploymentStatus.PENDING_VALIDATION,
        nullable=False,
    )
    inference_frequency: Mapped[str] = mapped_column(String(16), nullable=False, default="1m")
    capital_allocation_quote: Mapped[Decimal] = mapped_column(nullable=False)
    risk_parameters: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    precheck_report: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    live_approved_at: Mapped[datetime | None]
    deployed_at: Mapped[datetime | None]
    stopped_at: Mapped[datetime | None]
    logs: Mapped[list[Any]] = mapped_column(default=list, nullable=False)


class StudioMonitoringAlertConfig(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_monitoring_alerts"
    __table_args__ = (UniqueConstraint("deployment_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio_deployments.id", ondelete="CASCADE"), nullable=False
    )
    max_feature_psi: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("0.25"))
    max_prediction_psi: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("0.25"))
    min_confidence_mean: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("0.25"))
    max_latency_ms: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("250.0"))
    max_error_rate: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("0.05"))
    auto_suspend_on_breach: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active_breaches: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    latest_snapshot: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    last_evaluated_at: Mapped[datetime | None]


class StudioGenAIConversation(UUIDPk, Timestamps, Base):
    __tablename__ = "studio_genai_conversations"
    __table_args__ = (Index("ix_studio_genai_user_created", "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    capability: Mapped[str] = mapped_column(
        String(48), nullable=False, default="research_assistance"
    )
    messages: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
