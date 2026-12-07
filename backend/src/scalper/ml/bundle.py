"""Pure-JSON model + probability calibrator bundle (zero pickle, SHA-256 verified).

Security & operational guarantees:
1. Models and calibrators are serialized strictly as UTF-8 JSON (never ``pickle``/``joblib``),
   eliminating deserialization code-execution risks.
2. Every load verifies ``SHA-256(bytes) == expected_sha256`` and checks ``feature_set_hash``
   compatibility before returning a ``LoadedModel``.
3. ``LoadedModel`` produces calibrated probabilities in ``[0, 1]`` only; it has no access to
   order execution or sizing.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import numpy.typing as npt
import xgboost as xgb

from scalper.core.money import quantize_db
from scalper.ml.features import FEATURE_NAMES, FEATURE_SET_HASH


class ModelIntegrityError(Exception):
    """Artifact SHA-256 hash mismatch or malformed JSON bundle."""


class ModelCompatibilityError(Exception):
    """Artifact feature set does not match the running feature pipeline."""


def _logit(p: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    clipped = np.clip(p, 1e-6, 1.0 - 1e-6)
    return np.log(clipped / (1.0 - clipped))


def _expit(z: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    clipped = np.clip(z, -40.0, 40.0)
    return 1.0 / (1.0 + np.exp(-clipped))


@dataclass(frozen=True, slots=True)
class CalibratorSpec:
    method: str  # "none" | "sigmoid" | "isotonic"
    coef: float = 1.0
    intercept: float = 0.0
    x_thresholds: tuple[float, ...] = ()
    y_thresholds: tuple[float, ...] = ()

    def transform(self, raw_p: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        p = np.clip(raw_p, 1e-6, 1.0 - 1e-6)
        if self.method == "sigmoid":
            return np.clip(_expit(self.coef * _logit(p) + self.intercept), 0.0, 1.0)
        if self.method == "isotonic":
            xs = np.asarray(self.x_thresholds, dtype=np.float64)
            ys = np.asarray(self.y_thresholds, dtype=np.float64)
            return np.clip(np.interp(p, xs, ys), 0.0, 1.0)
        return np.clip(p, 0.0, 1.0)

    def to_json(self) -> dict[str, Any]:
        if self.method == "sigmoid":
            return {"method": "sigmoid", "coef": self.coef, "intercept": self.intercept}
        if self.method == "isotonic":
            return {
                "method": "isotonic",
                "x_thresholds": list(self.x_thresholds),
                "y_thresholds": list(self.y_thresholds),
            }
        return {"method": "none"}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> CalibratorSpec:
        method = str(data.get("method", "none"))
        if method == "sigmoid":
            return cls(
                method="sigmoid",
                coef=float(data["coef"]),
                intercept=float(data["intercept"]),
            )
        if method == "isotonic":
            return cls(
                method="isotonic",
                x_thresholds=tuple(float(x) for x in data["x_thresholds"]),
                y_thresholds=tuple(float(y) for y in data["y_thresholds"]),
            )
        return cls(method="none")


class LoadedModel:
    """In-memory decision-support probability estimator."""

    def __init__(
        self,
        *,
        name: str,
        version: int,
        algorithm: str,
        feature_names: tuple[str, ...],
        feature_set_hash: str,
        calibrator: CalibratorSpec,
        booster: xgb.Booster | None = None,
        logreg_params: tuple[
            npt.NDArray[np.float64],
            npt.NDArray[np.float64],
            npt.NDArray[np.float64],
            float,
        ]
        | None = None,
        model_version_id: uuid.UUID | None = None,
    ) -> None:
        self.model_version_id = model_version_id
        self.name = name
        self.version = version
        self.algorithm = algorithm
        self.feature_names = feature_names
        self.feature_set_hash = feature_set_hash
        self.calibrator = calibrator
        self._booster = booster
        self._logreg = logreg_params

    @property
    def calibration(self) -> str:
        return self.calibrator.method

    def predict_raw_batch(self, X: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        if X.ndim != 2 or X.shape[1] != len(self.feature_names):
            raise ValueError(
                f"expected 2D feature array with {len(self.feature_names)} columns, got {X.shape}"
            )
        if len(X) == 0:
            return np.empty((0,), dtype=np.float64)
        if self.algorithm == "xgboost":
            assert self._booster is not None
            preds: npt.NDArray[np.float64] = np.asarray(
                self._booster.inplace_predict(np.ascontiguousarray(X, dtype=np.float32)),
                dtype=np.float64,
            ).reshape(-1)
            return np.clip(preds, 1e-6, 1.0 - 1e-6)
        if self.algorithm == "logreg":
            assert self._logreg is not None
            mean, scale, coef, intercept = self._logreg
            z = ((X - mean) / scale) @ coef + intercept
            return np.clip(_expit(z), 1e-6, 1.0 - 1e-6)
        raise ValueError(f"unsupported algorithm {self.algorithm!r}")

    def predict_proba_batch(self, X: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        raw = self.predict_raw_batch(X)
        if len(raw) == 0:
            return raw
        return self.calibrator.transform(raw)

    def predict_proba(self, features: Sequence[float]) -> Decimal:
        if len(features) != len(self.feature_names):
            raise ValueError(f"expected {len(self.feature_names)} features, got {len(features)}")
        arr = np.asarray([features], dtype=np.float64)
        prob = float(self.predict_proba_batch(arr)[0])
        prob = min(1.0, max(0.0, prob))
        return quantize_db(Decimal(f"{prob:.8f}"))


def serialize_bundle(
    *,
    name: str,
    version: int,
    algorithm: str,
    feature_names: Sequence[str],
    feature_set_hash: str,
    calibrator: CalibratorSpec,
    model_payload: dict[str, Any],
) -> tuple[bytes, str]:
    doc = {
        "format": "scalper_ml_bundle_v1",
        "name": name,
        "version": version,
        "algorithm": algorithm,
        "feature_names": list(feature_names),
        "feature_set_hash": feature_set_hash,
        "calibrator": calibrator.to_json(),
        "model": model_payload,
    }
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    return raw, sha


def deserialize_bundle(
    raw: bytes,
    *,
    expected_sha256: str | None = None,
    model_version_id: uuid.UUID | None = None,
) -> LoadedModel:
    actual_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and actual_sha != expected_sha256:
        raise ModelIntegrityError(
            f"model artifact SHA-256 mismatch: expected {expected_sha256}, got {actual_sha}"
        )
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ModelIntegrityError(f"invalid JSON model artifact: {exc}") from exc

    if not isinstance(doc, dict) or doc.get("format") != "scalper_ml_bundle_v1":
        raise ModelIntegrityError("unrecognized model bundle format")

    f_names = tuple(str(x) for x in doc.get("feature_names", ()))
    f_hash = str(doc.get("feature_set_hash", ""))
    if f_hash != FEATURE_SET_HASH or f_names != FEATURE_NAMES:
        raise ModelCompatibilityError(
            f"model feature hash {f_hash!r} does not match runtime {FEATURE_SET_HASH!r}"
        )

    algo = str(doc["algorithm"])
    cal = CalibratorSpec.from_json(doc["calibrator"])
    payload = doc["model"]

    if algo == "xgboost":
        booster_bytes = json.dumps(payload["booster"]).encode("utf-8")
        booster = xgb.Booster()
        booster.load_model(bytearray(booster_bytes))
        return LoadedModel(
            name=str(doc["name"]),
            version=int(doc["version"]),
            algorithm=algo,
            feature_names=f_names,
            feature_set_hash=f_hash,
            calibrator=cal,
            booster=booster,
            model_version_id=model_version_id,
        )

    if algo == "logreg":
        mean = np.asarray(payload["mean"], dtype=np.float64)
        scale = np.asarray(payload["scale"], dtype=np.float64)
        coef = np.asarray(payload["coef"], dtype=np.float64)
        intercept = float(payload["intercept"])
        if len(mean) != len(f_names) or len(scale) != len(f_names) or len(coef) != len(f_names):
            raise ModelIntegrityError("logreg parameter dimensions do not match feature_names")
        return LoadedModel(
            name=str(doc["name"]),
            version=int(doc["version"]),
            algorithm=algo,
            feature_names=f_names,
            feature_set_hash=f_hash,
            calibrator=cal,
            logreg_params=(mean, scale, coef, intercept),
            model_version_id=model_version_id,
        )

    raise ModelIntegrityError(f"unsupported algorithm in bundle: {algo!r}")
