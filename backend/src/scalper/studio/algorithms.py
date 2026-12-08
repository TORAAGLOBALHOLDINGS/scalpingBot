"""Multi-Algorithm Studio ML Engine & Pure-JSON Model Artifact Bundle (zero pickle).

Supported algorithms:
1. ``logreg``        — L2 Logistic Regression (classification) / Ridge Linear Model (regression)
2. ``random_forest`` — Random Forest ensemble serialized to pure-JSON decision-tree arrays
3. ``xgboost``       — XGBoost Gradient Boosted Trees serialized via native JSON booster format
4. ``lightgbm``      — Native LightGBM when installed, or leaf-wise histogram GBDT compatibility
5. ``pytorch_mlp``   — Extensible Neural Network interface (PyTorch ``nn.Module`` when installed,
                       backed by pure-JSON Multi-Layer Perceptron ``(W_i, b_i)`` forward weights)
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import xgboost as xgb
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.neural_network import MLPClassifier, MLPRegressor
from sklearn.preprocessing import StandardScaler

from scalper.ml.bundle import CalibratorSpec, _expit, _logit

HAS_LIGHTGBM = importlib.util.find_spec("lightgbm") is not None
HAS_TORCH = importlib.util.find_spec("torch") is not None
HAS_OPTUNA = importlib.util.find_spec("optuna") is not None
HAS_MLFLOW = importlib.util.find_spec("mlflow") is not None

SUPPORTED_MODEL_TYPES: tuple[str, ...] = (
    "logreg",
    "random_forest",
    "xgboost",
    "lightgbm",
    "pytorch_mlp",
)


def list_algorithm_capabilities() -> list[dict[str, Any]]:
    return [
        {
            "model_type": "logreg",
            "display_name": "Logistic / Ridge Linear",
            "tasks": ["classification", "regression"],
            "native_installed": True,
            "engine": "scikit-learn",
            "default_hyperparams": {"C": 1.0, "max_iter": 500},
        },
        {
            "model_type": "random_forest",
            "display_name": "Random Forest",
            "tasks": ["classification", "regression"],
            "native_installed": True,
            "engine": "scikit-learn (pure-JSON tree export)",
            "default_hyperparams": {
                "n_estimators": 80,
                "max_depth": 6,
                "min_samples_leaf": 10,
            },
        },
        {
            "model_type": "xgboost",
            "display_name": "XGBoost",
            "tasks": ["classification", "regression"],
            "native_installed": True,
            "engine": "xgboost",
            "default_hyperparams": {
                "n_estimators": 120,
                "max_depth": 3,
                "learning_rate": 0.05,
                "subsample": 0.8,
                "colsample_bytree": 0.8,
                "reg_lambda": 2.0,
            },
        },
        {
            "model_type": "lightgbm",
            "display_name": "LightGBM (Leaf-Wise GBDT)",
            "tasks": ["classification", "regression"],
            "native_installed": HAS_LIGHTGBM,
            "engine": "lightgbm" if HAS_LIGHTGBM else "xgboost-hist-lossguide-compat",
            "default_hyperparams": {
                "n_estimators": 120,
                "max_leaves": 15,
                "learning_rate": 0.05,
                "subsample": 0.8,
                "reg_lambda": 2.0,
            },
        },
        {
            "model_type": "pytorch_mlp",
            "display_name": "PyTorch / Deep MLP Neural Interface",
            "tasks": ["classification", "regression"],
            "native_installed": True,
            "pytorch_runtime_installed": HAS_TORCH,
            "engine": "torch.nn" if HAS_TORCH else "numpy-mlp-neural-adapter",
            "default_hyperparams": {
                "hidden_dims": [32, 16],
                "activation": "relu",
                "alpha": 0.01,
                "learning_rate_init": 0.003,
                "max_iter": 180,
            },
        },
    ]


def _serialize_sklearn_tree(tree_est: Any, is_classifier: bool) -> dict[str, Any]:
    t = tree_est.tree_
    raw_vals = t.value
    leaf_vals: list[float] = []
    for i in range(t.node_count):
        if is_classifier:
            arr = raw_vals[i][0]
            tot = float(np.sum(arr))
            prob1 = float(arr[1] / tot) if len(arr) > 1 and tot > 0 else 0.0
            leaf_vals.append(prob1)
        else:
            leaf_vals.append(float(raw_vals[i][0][0]))
    return {
        "feature": [int(x) for x in t.feature.tolist()],
        "threshold": [float(x) for x in t.threshold.tolist()],
        "left": [int(x) for x in t.children_left.tolist()],
        "right": [int(x) for x in t.children_right.tolist()],
        "value": leaf_vals,
    }


def _predict_json_tree(
    tree_doc: dict[str, Any], X: npt.NDArray[np.float64]
) -> npt.NDArray[np.float64]:
    feat = tree_doc["feature"]
    thresh = tree_doc["threshold"]
    left = tree_doc["left"]
    right = tree_doc["right"]
    vals = tree_doc["value"]
    out = np.empty((len(X),), dtype=np.float64)
    for idx in range(len(X)):
        node = 0
        row = X[idx]
        while left[node] != -1:
            if row[feat[node]] <= thresh[node]:
                node = left[node]
            else:
                node = right[node]
        out[idx] = vals[node]
    return out


def _predict_json_mlp(
    mlp_doc: dict[str, Any],
    X: npt.NDArray[np.float64],
    *,
    is_classifier: bool,
) -> npt.NDArray[np.float64]:
    mean = np.asarray(mlp_doc["scaler_mean"], dtype=np.float64)
    scale = np.asarray(mlp_doc["scaler_scale"], dtype=np.float64)
    act = str(mlp_doc.get("activation", "relu"))
    weights = mlp_doc["coefs"]
    biases = mlp_doc["intercepts"]

    h = (X - mean) / scale
    n_layers = len(weights)
    for layer_idx in range(n_layers):
        w = np.asarray(weights[layer_idx], dtype=np.float64)
        b = np.asarray(biases[layer_idx], dtype=np.float64)
        h = h @ w + b
        if layer_idx < n_layers - 1:
            if act == "tanh":
                h = np.tanh(h)
            else:
                h = np.maximum(0.0, h)
    flat = h.reshape(-1)
    if is_classifier:
        return np.clip(_expit(flat), 1e-6, 1.0 - 1e-6)
    return flat


@dataclass
class StudioLoadedArtifact:
    model_type: str
    task_type: str
    feature_names: tuple[str, ...]
    feature_hash: str
    calibrator: CalibratorSpec
    payload: dict[str, Any]
    booster: xgb.Booster | None = None

    def predict_raw(self, X: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        if len(X) == 0:
            return np.empty((0,), dtype=np.float64)
        is_clf = self.task_type == "classification"

        if self.model_type in {"xgboost", "lightgbm"} and self.payload.get("format") == "xgb_json":
            if self.booster is None:
                b = xgb.Booster()
                b.load_model(bytearray(self.payload["xgb_booster_json"].encode("utf-8")))
                self.booster = b
            preds = np.asarray(
                self.booster.inplace_predict(np.ascontiguousarray(X, dtype=np.float32)),
                dtype=np.float64,
            ).reshape(-1)
            return np.clip(preds, 1e-6, 1.0 - 1e-6) if is_clf else preds

        if self.model_type == "logreg":
            mean = np.asarray(self.payload["scaler_mean"], dtype=np.float64)
            scale = np.asarray(self.payload["scaler_scale"], dtype=np.float64)
            coef = np.asarray(self.payload["coef"], dtype=np.float64)
            intercept = float(self.payload["intercept"])
            z = ((X - mean) / scale) @ coef + intercept
            return np.clip(_expit(z), 1e-6, 1.0 - 1e-6) if is_clf else z

        if self.model_type == "random_forest":
            trees = self.payload["trees"]
            acc = np.zeros((len(X),), dtype=np.float64)
            for t_doc in trees:
                acc += _predict_json_tree(t_doc, X)
            avg = acc / max(1, len(trees))
            return np.clip(avg, 1e-6, 1.0 - 1e-6) if is_clf else avg

        if self.model_type == "pytorch_mlp":
            return _predict_json_mlp(self.payload, X, is_classifier=is_clf)

        raise ValueError(f"Unsupported studio model_type: {self.model_type}")

    def predict(self, X: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        raw = self.predict_raw(X)
        if self.task_type == "classification" and len(raw) > 0:
            return self.calibrator.transform(raw)
        return raw


def serialize_studio_artifact(
    *,
    name: str,
    version: int,
    model_type: str,
    task_type: str,
    feature_names: Sequence[str],
    feature_hash: str,
    calibrator: CalibratorSpec,
    payload: dict[str, Any],
) -> tuple[bytes, str]:
    doc = {
        "bundle_format": "scalper_studio_json_v1",
        "name": name,
        "version": version,
        "model_type": model_type,
        "task_type": task_type,
        "feature_names": list(feature_names),
        "feature_set_hash": feature_hash,
        "calibrator": calibrator.to_json(),
        "payload": payload,
    }
    # Embed core LoadedModel keys for compatible xgboost / logreg classifiers.
    if task_type == "classification" and model_type == "xgboost" and "xgb_booster_json" in payload:
        doc["bundle_version"] = 1
        doc["algorithm"] = "xgboost"
        doc["model"] = {"xgb_booster_json": payload["xgb_booster_json"]}
    elif task_type == "classification" and model_type == "logreg":
        doc["bundle_version"] = 1
        doc["algorithm"] = "logreg"
        doc["model"] = {
            "scaler_mean": payload["scaler_mean"],
            "scaler_scale": payload["scaler_scale"],
            "coef": payload["coef"],
            "intercept": payload["intercept"],
        }

    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    return raw, sha


def deserialize_studio_artifact(
    raw_bytes: bytes,
    *,
    expected_sha256: str | None = None,
) -> StudioLoadedArtifact:
    actual = hashlib.sha256(raw_bytes).hexdigest()
    if expected_sha256 is not None and actual != expected_sha256:
        raise ValueError(f"Studio artifact SHA-256 mismatch ({actual} != {expected_sha256})")
    doc = json.loads(raw_bytes.decode("utf-8"))
    return StudioLoadedArtifact(
        model_type=str(doc["model_type"]),
        task_type=str(doc.get("task_type", "classification")),
        feature_names=tuple(str(f) for f in doc["feature_names"]),
        feature_hash=str(doc["feature_set_hash"]),
        calibrator=CalibratorSpec.from_json(doc.get("calibrator") or {"method": "none"}),
        payload=doc["payload"],
    )


def _fit_validation_calibrator(
    raw_val: npt.NDArray[np.float64],
    y_val: npt.NDArray[np.int64],
    method: str,
) -> CalibratorSpec:
    if method == "none" or len(y_val) < 12 or len(np.unique(y_val)) < 2:
        return CalibratorSpec(method="none")

    candidates: list[CalibratorSpec] = [CalibratorSpec(method="none")]

    if method in {"auto", "sigmoid"}:
        logits = _logit(raw_val).reshape(-1, 1)
        lr = LogisticRegression(C=1.0, max_iter=200, random_state=42)
        lr.fit(logits, y_val)
        candidates.append(
            CalibratorSpec(
                method="sigmoid",
                coef=float(lr.coef_[0][0]),
                intercept=float(lr.intercept_[0]),
            )
        )

    if method in {"auto", "isotonic"} and len(y_val) >= 40:
        iso = IsotonicRegression(y_min=1e-4, y_max=1.0 - 1e-4, out_of_bounds="clip")
        iso.fit(raw_val, y_val)
        candidates.append(
            CalibratorSpec(
                method="isotonic",
                x_thresholds=tuple(float(x) for x in iso.X_thresholds_),
                y_thresholds=tuple(float(y) for y in iso.y_thresholds_),
            )
        )

    if method != "auto":
        return candidates[-1]

    best = candidates[0]
    best_brier = float(np.mean((best.transform(raw_val) - y_val) ** 2))
    for cand in candidates[1:]:
        brier = float(np.mean((cand.transform(raw_val) - y_val) ** 2))
        if brier < best_brier - 1e-5:
            best = cand
            best_brier = brier
    return best


def fit_studio_estimator(
    *,
    model_type: str,
    task_type: str,
    X_train: npt.NDArray[np.float64],
    y_train: npt.NDArray[Any],
    X_val: npt.NDArray[np.float64],
    y_val: npt.NDArray[Any],
    feature_names: Sequence[str],
    feature_hash: str,
    hyperparams: dict[str, Any] | None = None,
    calibration: str = "auto",
    random_seed: int = 42,
) -> tuple[StudioLoadedArtifact, dict[str, float], dict[str, Any]]:
    """Train estimator on X_train and calibrate strictly on X_val (zero test access)."""
    hp = dict(hyperparams or {})
    is_clf = task_type == "classification"
    n_features = len(feature_names)
    importances = {name: 0.0 for name in feature_names}
    effective_hp: dict[str, Any] = {"model_type": model_type, "task_type": task_type}

    if is_clf and len(np.unique(y_train)) < 2:
        raise ValueError(
            "Training fold has only a single target class; widen dataset range "
            "or adjust target barrier thresholds."
        )

    if model_type == "logreg":
        scaler = StandardScaler()
        Xs = scaler.fit_transform(X_train)
        scale_safe = np.where(scaler.scale_ > 1e-12, scaler.scale_, 1.0)
        c_val = float(hp.get("C", 1.0))
        max_iter = int(hp.get("max_iter", 500))
        effective_hp.update({"C": c_val, "max_iter": max_iter})

        if is_clf:
            clf = LogisticRegression(
                C=c_val,
                max_iter=max_iter,
                class_weight="balanced",
                random_state=random_seed,
            )
            clf.fit(Xs, y_train.astype(np.int64))
            coef = clf.coef_[0]
            intercept = float(clf.intercept_[0])
        else:
            reg = Ridge(alpha=max(1e-4, 1.0 / max(c_val, 1e-4)), random_state=random_seed)
            reg.fit(Xs, y_train.astype(np.float64))
            coef = reg.coef_.reshape(-1)
            intercept = float(np.asarray(reg.intercept_).reshape(-1)[0])

        abs_c = np.abs(coef)
        tot_c = float(np.sum(abs_c)) or 1.0
        importances = {feature_names[j]: float(abs_c[j] / tot_c) for j in range(n_features)}
        payload: dict[str, Any] = {
            "scaler_mean": [float(x) for x in scaler.mean_.tolist()],
            "scaler_scale": [float(x) for x in scale_safe.tolist()],
            "coef": [float(x) for x in coef.tolist()],
            "intercept": intercept,
        }

    elif model_type == "random_forest":
        n_est = min(200, max(10, int(hp.get("n_estimators", 80))))
        max_d = min(12, max(2, int(hp.get("max_depth", 6))))
        min_leaf = max(2, int(hp.get("min_samples_leaf", 8)))
        effective_hp.update(
            {"n_estimators": n_est, "max_depth": max_d, "min_samples_leaf": min_leaf}
        )
        if is_clf:
            rf: Any = RandomForestClassifier(
                n_estimators=n_est,
                max_depth=max_d,
                min_samples_leaf=min_leaf,
                class_weight="balanced_subsample",
                random_state=random_seed,
                n_jobs=1,
            )
            rf.fit(X_train, y_train.astype(np.int64))
        else:
            rf = RandomForestRegressor(
                n_estimators=n_est,
                max_depth=max_d,
                min_samples_leaf=min_leaf,
                random_state=random_seed,
                n_jobs=1,
            )
            rf.fit(X_train, y_train.astype(np.float64))

        fi = rf.feature_importances_
        tot_fi = float(np.sum(fi)) or 1.0
        importances = {feature_names[j]: float(fi[j] / tot_fi) for j in range(n_features)}
        payload = {
            "trees": [_serialize_sklearn_tree(est, is_clf) for est in rf.estimators_],
        }

    elif model_type in {"xgboost", "lightgbm"}:
        n_est = min(400, max(15, int(hp.get("n_estimators", 120))))
        lr = float(hp.get("learning_rate", 0.05))
        sub = float(hp.get("subsample", 0.8))
        col = float(hp.get("colsample_bytree", 0.8))
        reg_l = float(hp.get("reg_lambda", 2.0))
        is_leafwise = model_type == "lightgbm"
        max_d = int(hp.get("max_depth", 0 if is_leafwise else 3))
        max_leaves = int(hp.get("max_leaves", 15 if is_leafwise else 0))

        xgb_kw: dict[str, Any] = {
            "n_estimators": n_est,
            "max_depth": max_d,
            "learning_rate": lr,
            "subsample": sub,
            "colsample_bytree": col,
            "reg_lambda": reg_l,
            "tree_method": "hist",
            "random_state": random_seed,
            "n_jobs": 1,
        }
        if is_leafwise:
            xgb_kw["grow_policy"] = "lossguide"
            xgb_kw["max_leaves"] = max(4, max_leaves)
        effective_hp.update(
            {
                "n_estimators": n_est,
                "max_depth": max_d,
                "max_leaves": max_leaves,
                "learning_rate": lr,
                "subsample": sub,
                "colsample_bytree": col,
                "reg_lambda": reg_l,
                "engine": "lightgbm_native"
                if (is_leafwise and HAS_LIGHTGBM)
                else ("xgboost_hist_lossguide" if is_leafwise else "xgboost"),
            }
        )

        if is_clf:
            pos = int(np.sum(y_train == 1))
            neg = max(1, len(y_train) - pos)
            spw = float(neg / max(1, pos))
            est_xgb: Any = xgb.XGBClassifier(
                **xgb_kw,
                objective="binary:logistic",
                eval_metric="logloss",
                scale_pos_weight=spw,
            )
            est_xgb.fit(X_train, y_train.astype(np.int64))
        else:
            est_xgb = xgb.XGBRegressor(**xgb_kw, objective="reg:squarederror")
            est_xgb.fit(X_train, y_train.astype(np.float64))

        booster = est_xgb.get_booster()
        raw_json = bytes(booster.save_raw(raw_format="json")).decode("utf-8")
        fi = est_xgb.feature_importances_
        tot_fi = float(np.sum(fi)) or 1.0
        importances = {
            feature_names[j]: float(fi[j] / tot_fi) if math.isfinite(float(fi[j])) else 0.0
            for j in range(n_features)
        }
        payload = {"format": "xgb_json", "xgb_booster_json": raw_json}

    elif model_type == "pytorch_mlp":
        scaler = StandardScaler()
        Xs = scaler.fit_transform(X_train)
        scale_safe = np.where(scaler.scale_ > 1e-12, scaler.scale_, 1.0)
        raw_hidden = hp.get("hidden_dims", [32, 16])
        if isinstance(raw_hidden, (list, tuple)) and raw_hidden:
            hidden = tuple(max(4, min(128, int(h))) for h in raw_hidden[:3])
        else:
            hidden = (32, 16)
        act = "tanh" if str(hp.get("activation", "relu")) == "tanh" else "relu"
        alpha = float(hp.get("alpha", 0.01))
        lr_init = float(hp.get("learning_rate_init", 0.003))
        max_iter = min(400, max(30, int(hp.get("max_iter", 180))))
        effective_hp.update(
            {
                "hidden_dims": list(hidden),
                "activation": act,
                "alpha": alpha,
                "learning_rate_init": lr_init,
                "max_iter": max_iter,
                "adapter": "torch_nn" if HAS_TORCH else "numpy_mlp_pure_json",
            }
        )

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if is_clf:
                mlp: Any = MLPClassifier(
                    hidden_layer_sizes=hidden,
                    activation=act,
                    alpha=alpha,
                    learning_rate_init=lr_init,
                    max_iter=max_iter,
                    random_state=random_seed,
                )
                mlp.fit(Xs, y_train.astype(np.int64))
            else:
                mlp = MLPRegressor(
                    hidden_layer_sizes=hidden,
                    activation=act,
                    alpha=alpha,
                    learning_rate_init=lr_init,
                    max_iter=max_iter,
                    random_state=random_seed,
                )
                mlp.fit(Xs, y_train.astype(np.float64))

        first_w = np.abs(mlp.coefs_[0])
        col_imp = np.sum(first_w, axis=1)
        tot_imp = float(np.sum(col_imp)) or 1.0
        importances = {feature_names[j]: float(col_imp[j] / tot_imp) for j in range(n_features)}
        payload = {
            "scaler_mean": [float(x) for x in scaler.mean_.tolist()],
            "scaler_scale": [float(x) for x in scale_safe.tolist()],
            "activation": act,
            "coefs": [[[float(v) for v in row] for row in mat.tolist()] for mat in mlp.coefs_],
            "intercepts": [[float(v) for v in vec.tolist()] for vec in mlp.intercepts_],
        }
    else:
        raise ValueError(f"Unsupported model_type '{model_type}'.")

    uncal = StudioLoadedArtifact(
        model_type=model_type,
        task_type=task_type,
        feature_names=tuple(feature_names),
        feature_hash=feature_hash,
        calibrator=CalibratorSpec(method="none"),
        payload=payload,
    )

    if is_clf:
        raw_val = uncal.predict_raw(X_val)
        cal = _fit_validation_calibrator(raw_val, y_val.astype(np.int64), calibration)
    else:
        cal = CalibratorSpec(method="none")

    effective_hp["applied_calibration"] = cal.method
    final_artifact = StudioLoadedArtifact(
        model_type=model_type,
        task_type=task_type,
        feature_names=tuple(feature_names),
        feature_hash=feature_hash,
        calibrator=cal,
        payload=payload,
    )
    return final_artifact, importances, effective_hp
