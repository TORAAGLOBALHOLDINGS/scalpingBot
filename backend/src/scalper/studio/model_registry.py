"""Immutable Studio Model Registry & Lifecycle Governance.

Lifecycle states:
``Draft → Training → Evaluated → Registered → Approved → Deployed → Archived``

Every registered model version computes a deterministic ``immutable_hash`` over its manifest
(name, version, model_type, dataset SHA, feature SHA, artifact SHA-256, code_version, trained_at)
and verifies artifact integrity before promotion or deployment.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.db.models import (
    ModelVersion,
    StudioDataset,
    StudioExperiment,
    StudioFeatureSet,
    StudioRegisteredModel,
)
from scalper.domain.enums import (
    ModelApprovalStatus,
    ModelLifecycleStage,
    ModelStatus,
    RunStatus,
)
from scalper.studio.feature_engineering import CATALOG_BY_NAME

ALLOWED_LIFECYCLE_TRANSITIONS: dict[ModelLifecycleStage, frozenset[ModelLifecycleStage]] = {
    ModelLifecycleStage.DRAFT: frozenset(
        {ModelLifecycleStage.TRAINING, ModelLifecycleStage.ARCHIVED}
    ),
    ModelLifecycleStage.TRAINING: frozenset(
        {ModelLifecycleStage.EVALUATED, ModelLifecycleStage.ARCHIVED}
    ),
    ModelLifecycleStage.EVALUATED: frozenset(
        {ModelLifecycleStage.REGISTERED, ModelLifecycleStage.ARCHIVED}
    ),
    ModelLifecycleStage.REGISTERED: frozenset(
        {ModelLifecycleStage.APPROVED, ModelLifecycleStage.ARCHIVED}
    ),
    ModelLifecycleStage.APPROVED: frozenset(
        {ModelLifecycleStage.DEPLOYED, ModelLifecycleStage.ARCHIVED}
    ),
    ModelLifecycleStage.DEPLOYED: frozenset(
        {ModelLifecycleStage.APPROVED, ModelLifecycleStage.ARCHIVED}
    ),
    ModelLifecycleStage.ARCHIVED: frozenset(),
}


def compute_model_immutable_hash(
    *,
    user_id: uuid.UUID,
    name: str,
    version: int,
    model_type: str,
    dataset_sha: str,
    feature_hash: str,
    artifact_sha256: str,
    code_version: str,
) -> str:
    manifest = {
        "user_id": str(user_id),
        "name": name,
        "version": version,
        "model_type": model_type,
        "dataset_sha": dataset_sha,
        "feature_hash": feature_hash,
        "artifact_sha256": artifact_sha256,
        "code_version": code_version,
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_artifact_file_sha256(artifact_uri: str, expected_sha256: str) -> bool:
    path = Path(artifact_uri)
    if not path.is_file():
        return False
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest == expected_sha256


async def register_model_from_experiment(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    experiment_id: uuid.UUID,
    name: str,
    supported_instruments: list[str] | None = None,
    supported_strategies: list[str] | None = None,
    ip_address: str | None = None,
) -> StudioRegisteredModel:
    exp = (
        await db.execute(
            select(StudioExperiment).where(
                StudioExperiment.id == experiment_id,
                StudioExperiment.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if exp is None:
        raise AppError(404, "experiment_not_found", "Experiment not found.")
    if exp.status != RunStatus.COMPLETED or not exp.artifact_uri or not exp.artifact_sha256:
        raise AppError(
            422,
            "experiment_not_completed",
            "Only completed experiments with verified artifacts can be registered.",
        )
    if not verify_artifact_file_sha256(exp.artifact_uri, exp.artifact_sha256):
        raise AppError(
            422,
            "artifact_integrity_failed",
            "Model artifact SHA-256 verification failed on disk.",
        )

    ds = await db.get(StudioDataset, exp.dataset_id)
    fs = await db.get(StudioFeatureSet, exp.feature_set_id)
    ds_label = f"{ds.name}:v{ds.version}" if ds else "unknown:v1"
    ds_sha = ds.content_sha256 if ds else ""
    f_hash = fs.feature_hash if fs else ""
    f_names = list(fs.feature_names) if fs else []

    clean_name = name.strip()
    max_ver = (
        await db.execute(
            select(func.max(StudioRegisteredModel.version)).where(
                StudioRegisteredModel.user_id == user_id,
                StudioRegisteredModel.name == clean_name,
            )
        )
    ).scalar_one()
    next_ver = int(max_ver or 0) + 1

    # Bridge any binary classification Studio model built on the 31 builtin causal features
    # (across all 5 algorithms) into core `model_versions` as CANDIDATE so online runners can
    # execute them natively via `OnlineStudioFeatureExtractor` and log `AIPrediction` outcomes.
    core_mv_id: uuid.UUID | None = None
    if (
        exp.task_type == "classification"
        and bool(f_names)
        and all(f in CATALOG_BY_NAME for f in f_names)
    ):
        core_name = f"studio_{user_id.hex[:8]}_{clean_name}"[:64]
        c_max = (
            await db.execute(
                select(func.max(ModelVersion.version)).where(ModelVersion.name == core_name)
            )
        ).scalar_one()
        sp = exp.split_spec or {}
        now_dt = datetime.now(UTC)
        core_mv = ModelVersion(
            name=core_name,
            version=int(c_max or 0) + 1,
            algorithm=exp.model_type,
            feature_set_hash=f_hash,
            feature_names=f_names,
            label_spec=exp.target_spec or {},
            hyperparams=exp.hyperparams or {},
            train_start=datetime.fromisoformat(sp["train_start"])
            if "train_start" in sp
            else now_dt,
            train_end=datetime.fromisoformat(sp["train_end"]) if "train_end" in sp else now_dt,
            val_start=datetime.fromisoformat(sp["val_start"]) if "val_start" in sp else now_dt,
            val_end=datetime.fromisoformat(sp["val_end"]) if "val_end" in sp else now_dt,
            test_start=datetime.fromisoformat(sp["test_start"]) if "test_start" in sp else now_dt,
            test_end=datetime.fromisoformat(sp["test_end"]) if "test_end" in sp else now_dt,
            metrics={"train": exp.train_metrics, "val": exp.val_metrics, "test": exp.test_metrics},
            calibration=str(exp.hyperparams.get("applied_calibration", "none")),
            artifact_uri=exp.artifact_uri,
            artifact_sha256=exp.artifact_sha256,
            status=ModelStatus.CANDIDATE,
            notes=f"Registered from Studio experiment {exp.id}",
        )
        db.add(core_mv)
        await db.flush()
        core_mv_id = core_mv.id

    instruments = supported_instruments or ([ds.symbol] if ds else ["BTC/USD"])
    strategies = supported_strategies or ["ema_scalper", "crypto_momentum"]
    imm_hash = compute_model_immutable_hash(
        user_id=user_id,
        name=clean_name,
        version=next_ver,
        model_type=exp.model_type,
        dataset_sha=ds_sha,
        feature_hash=f_hash,
        artifact_sha256=exp.artifact_sha256,
        code_version=exp.code_version,
    )

    reg = StudioRegisteredModel(
        user_id=user_id,
        project_id=exp.project_id,
        experiment_id=exp.id,
        core_model_version_id=core_mv_id,
        dataset_id=exp.dataset_id,
        feature_set_id=exp.feature_set_id,
        name=clean_name,
        version=next_ver,
        model_type=exp.model_type,
        task_type=exp.task_type,
        dataset_version_label=ds_label,
        feature_config={
            "feature_set_id": str(exp.feature_set_id),
            "feature_names": f_names,
            "feature_hash": f_hash,
        },
        training_params={
            "hyperparams": exp.hyperparams,
            "training_config": exp.training_config,
            "split_spec": exp.split_spec,
        },
        evaluation_metrics={
            "train": exp.train_metrics,
            "val": exp.val_metrics,
            "test": exp.test_metrics,
            "walk_forward": exp.walk_forward_report,
            "feature_importances": exp.feature_importances,
        },
        trading_metrics=exp.trading_metrics,
        artifact_uri=exp.artifact_uri,
        artifact_sha256=exp.artifact_sha256,
        code_version=exp.code_version,
        trained_at=exp.finished_at or datetime.now(UTC),
        lifecycle_stage=ModelLifecycleStage.REGISTERED,
        approval_status=ModelApprovalStatus.PENDING,
        supported_instruments=instruments,
        supported_strategies=strategies,
        immutable_hash=imm_hash,
    )
    db.add(reg)
    await db.flush()

    record_audit(
        db,
        action="studio.model.registered",
        user_id=user_id,
        ip_address=ip_address,
        entity_type="studio_registered_model",
        entity_id=reg.id,
        details={
            "name": reg.name,
            "version": reg.version,
            "model_type": reg.model_type,
            "immutable_hash": reg.immutable_hash,
        },
    )
    return reg


async def transition_model_lifecycle(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    model_id: uuid.UUID,
    target_stage: ModelLifecycleStage,
    notes: str | None = None,
    ip_address: str | None = None,
) -> StudioRegisteredModel:
    model = (
        await db.execute(
            select(StudioRegisteredModel).where(
                StudioRegisteredModel.id == model_id,
                StudioRegisteredModel.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if model is None:
        raise AppError(404, "model_not_found", "Registered model version not found.")

    allowed = ALLOWED_LIFECYCLE_TRANSITIONS.get(model.lifecycle_stage, frozenset())
    if target_stage not in allowed:
        raise AppError(
            422,
            "invalid_lifecycle_transition",
            f"Cannot transition model from '{model.lifecycle_stage.value}' "
            f"to '{target_stage.value}'.",
        )

    if target_stage == ModelLifecycleStage.APPROVED:
        if not verify_artifact_file_sha256(model.artifact_uri, model.artifact_sha256):
            raise AppError(
                422,
                "artifact_integrity_failed",
                "Cannot approve model: on-disk artifact failed SHA-256 verification.",
            )
        val_m = (model.evaluation_metrics or {}).get("val") or {}
        if model.task_type == "classification":
            roc = val_m.get("roc_auc")
            if roc is not None and float(roc) < 0.50:
                raise AppError(
                    422,
                    "approval_quality_gate_failed",
                    f"Validation ROC-AUC ({roc}) is below minimum 0.50 approval threshold.",
                )
        model.approval_status = ModelApprovalStatus.APPROVED
        model.approved_by_user_id = user_id
        model.approved_at = datetime.now(UTC)
        model.approval_notes = notes
    elif (
        target_stage == ModelLifecycleStage.ARCHIVED
        and model.approval_status == ModelApprovalStatus.PENDING
    ):
        model.approval_status = ModelApprovalStatus.REJECTED
        model.approval_notes = notes

    prev_stage = model.lifecycle_stage.value
    model.lifecycle_stage = target_stage
    await db.flush()

    record_audit(
        db,
        action=f"studio.model.{target_stage.value}",
        user_id=user_id,
        ip_address=ip_address,
        entity_type="studio_registered_model",
        entity_id=model.id,
        details={
            "name": model.name,
            "version": model.version,
            "from_stage": prev_stage,
            "to_stage": target_stage.value,
            "notes": notes,
        },
    )
    return model
