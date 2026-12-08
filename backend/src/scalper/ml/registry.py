"""Database model registry & SHA-256 verified artifact persistence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.db.models import ModelVersion
from scalper.domain.enums import ModelStatus
from scalper.ml.bundle import (
    LoadedModel,
    ModelIntegrityError,
    deserialize_bundle,
    serialize_bundle,
)
from scalper.ml.training import TrainingOutput

_REGISTRY_LOCK = asyncio.Lock()
_MODEL_CACHE_MAX = 16
_MODEL_CACHE: OrderedDict[tuple[uuid.UUID, str], LoadedModel] = OrderedDict()


def _advisory_lock_key(name: str) -> int:
    digest = hashlib.sha256(f"scalper:model_registry:{name}".encode()).digest()[:8]
    return int.from_bytes(digest, "big", signed=True)


def _cache_put(key: tuple[uuid.UUID, str], model: LoadedModel) -> None:
    _MODEL_CACHE[key] = model
    _MODEL_CACHE.move_to_end(key)
    while len(_MODEL_CACHE) > _MODEL_CACHE_MAX:
        _MODEL_CACHE.popitem(last=False)


def clear_model_cache() -> None:
    _MODEL_CACHE.clear()


def _write_artifact_sync(artifacts_dir: str | Path, filename: str, raw_bytes: bytes) -> str:
    out_dir = Path(artifacts_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    final_path = out_dir / filename
    tmp_path = out_dir / f".{filename}.tmp.{os.getpid()}"
    tmp_path.write_bytes(raw_bytes)
    os.replace(tmp_path, final_path)
    return str(final_path)


async def register_trained_model(
    db: AsyncSession,
    output: TrainingOutput,
    *,
    artifacts_dir: str | Path,
    force_promote: bool = False,
) -> tuple[ModelVersion, LoadedModel]:
    """Persist artifact atomically on disk and insert a versioned ``ModelVersion`` row."""
    async with _REGISTRY_LOCK:
        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await db.execute(
                select(func.pg_advisory_xact_lock(_advisory_lock_key(output.cfg.model_name)))
            )

        max_ver = (
            await db.execute(
                select(func.max(ModelVersion.version)).where(
                    ModelVersion.name == output.cfg.model_name
                )
            )
        ).scalar_one()
        next_version = (max_ver or 0) + 1

        raw_bytes = output.bundle_bytes
        sha256 = output.bundle_sha256
        if output.model.version != next_version:
            doc = json.loads(raw_bytes.decode("utf-8"))
            raw_bytes, sha256 = serialize_bundle(
                name=output.cfg.model_name,
                version=next_version,
                algorithm=output.cfg.algorithm,
                feature_names=doc["feature_names"],
                feature_set_hash=doc["feature_set_hash"],
                calibrator=output.model.calibrator,
                model_payload=doc["model"],
            )

        filename = f"{output.cfg.model_name}_v{next_version}_{sha256[:12]}.json"
        final_uri = await asyncio.to_thread(
            _write_artifact_sync, artifacts_dir, filename, raw_bytes
        )

        promote = force_promote or (output.cfg.auto_promote and output.promotion.passed)
        now = datetime.now(UTC)

        if promote:
            # Retire existing active model first so uq_model_versions_one_active holds.
            await db.execute(
                update(ModelVersion)
                .where(
                    ModelVersion.name == output.cfg.model_name,
                    ModelVersion.status == ModelStatus.ACTIVE,
                )
                .values(status=ModelStatus.RETIRED)
            )
            await db.flush()
            status = ModelStatus.ACTIVE
        elif output.cfg.auto_promote and not output.promotion.passed:
            status = ModelStatus.REJECTED
        else:
            status = ModelStatus.CANDIDATE

        mv = ModelVersion(
            name=output.cfg.model_name,
            version=next_version,
            algorithm=output.cfg.algorithm,
            feature_set_hash=output.model.feature_set_hash,
            feature_names=list(output.model.feature_names),
            label_spec=output.cfg.label_spec.to_json(),
            hyperparams=output.cfg.hyperparams_json(),
            train_start=output.split.train_start,
            train_end=output.split.train_end,
            val_start=output.split.val_start,
            val_end=output.split.val_end,
            test_start=output.split.test_start,
            test_end=output.split.test_end,
            metrics=output.metrics_json(),
            calibration=output.applied_calibration,
            artifact_uri=final_uri,
            artifact_sha256=sha256,
            status=status,
            promoted_at=now if promote else None,
            notes="; ".join(output.promotion.reasons),
        )
        db.add(mv)
        await db.commit()
        await db.refresh(mv)

        loaded = deserialize_bundle(raw_bytes, expected_sha256=sha256, model_version_id=mv.id)
        _cache_put((mv.id, sha256), loaded)
        return mv, loaded


async def load_active_model(
    db: AsyncSession, name: str = "btc_scalper_meta"
) -> tuple[ModelVersion, LoadedModel] | None:
    mv = (
        await db.execute(
            select(ModelVersion).where(
                ModelVersion.name == name, ModelVersion.status == ModelStatus.ACTIVE
            )
        )
    ).scalar_one_or_none()
    if mv is None:
        return None
    loaded = await asyncio.to_thread(load_model_version, mv)
    return mv, loaded


def load_model_version(mv: ModelVersion) -> LoadedModel:
    path = Path(mv.artifact_uri)
    cache_key = (mv.id, mv.artifact_sha256)
    if not path.is_file():
        _MODEL_CACHE.pop(cache_key, None)
        raise ModelIntegrityError(f"model artifact file missing: {mv.artifact_uri}")
    cached = _MODEL_CACHE.get(cache_key)
    if cached is not None:
        _MODEL_CACHE.move_to_end(cache_key)
        return cached
    raw = path.read_bytes()
    loaded = deserialize_bundle(raw, expected_sha256=mv.artifact_sha256, model_version_id=mv.id)
    _cache_put(cache_key, loaded)
    return loaded
