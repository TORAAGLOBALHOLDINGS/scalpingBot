"""Options AI/ML Research & Grounded GenAI orchestration service (§10).

Enforces strict separation from scalping ML Studio and zero direct order-execution authority."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.domain.enums import OptionsTradingMode
from scalper.options.marketdata.bar_store import load_underlying_bars, merge_bar_series
from scalper.options.marketdata.quotes import (
    OptionsQuoteCache,
    UnderlyingBar,
    get_options_quote_cache,
)
from scalper.options.marketdata.scanner import compute_underlying_scan
from scalper.options.persistence.models import (
    OptionsMlExperiment,
    OptionsMlModel,
    OptionsModelDeployment,
    OptionsPosition,
    OptionsRiskEvent,
    OptionsSignal,
    OptionsStrategy,
    OptionsTrade,
)
from scalper.options.research.genai import (
    GenAiGroundedResponse,
    generate_grounded_options_insight,
)
from scalper.options.research.ml import (
    AVAILABLE_OPTIONS_FEATURES,
    MODEL_DISCLAIMER,
    SUPPORTED_ALGORITHMS,
    SUPPORTED_TASKS,
    build_options_feature_dataset,
    train_and_evaluate_options_experiment,
)
from scalper.options.research.monitoring import (
    OptionsMlHealthReport,
    evaluate_options_model_health,
)
from scalper.options.services.config import OptionsConfigService, normalize_symbols


@dataclass(frozen=True, slots=True)
class ChallengerCandidateSummary:
    algorithm: str
    experiment_id: str
    oos_accuracy: float
    oos_brier: float
    validated: bool


@dataclass(frozen=True, slots=True)
class ChampionChallengerRetrainResult:
    evaluated_at: datetime
    task_type: str
    underlyings: list[str]
    sample_count: int
    champion_model_id: str | None
    champion_model_name: str | None
    champion_oos_brier: float | None
    champion_fallback_active: bool
    winner_algorithm: str
    winner_model_id: str
    winner_model_name: str
    winner_model_version: int
    winner_oos_brier: float
    winner_oos_accuracy: float
    winner_validated: bool
    promoted_to_paper: bool
    promotion_reason: str
    candidates: list[ChallengerCandidateSummary]


class OptionsResearchService:
    def __init__(
        self,
        db: AsyncSession,
        config: OptionsConfigService,
        *,
        quote_cache: OptionsQuoteCache | None = None,
        server_live_enabled: bool = False,
        ip: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.cache = quote_cache or get_options_quote_cache()
        self.server_live_enabled = server_live_enabled
        self.ip = ip
        self.request_id = request_id

    async def create_and_train_experiment(
        self,
        user: User,
        *,
        name: str,
        task_type: str,
        algorithm: str,
        underlyings: list[str] | None = None,
        features: list[str] | None = None,
        hyperparameters: dict[str, Any] | None = None,
        cv_splits: int = 4,
        purge_bars: int = 3,
        horizon_bars: int = 3,
        register_model: bool = True,
        override_bars: dict[str, Sequence[UnderlyingBar]] | None = None,
    ) -> tuple[OptionsMlExperiment, OptionsMlModel | None]:
        if task_type not in SUPPORTED_TASKS:
            raise AppError(
                422,
                "invalid_task_type",
                f"Unsupported task_type '{task_type}'. Supported: {sorted(SUPPORTED_TASKS)}",
            )
        if algorithm not in SUPPORTED_ALGORITHMS:
            raise AppError(
                422,
                "invalid_algorithm",
                f"Unsupported algorithm '{algorithm}'. Supported: {sorted(SUPPORTED_ALGORITHMS)}",
            )

        prof = await self.config.get_default_profile(user)
        syms = normalize_symbols(underlyings or list(prof.allowed_underlyings)[:4])
        req_feats = [
            f
            for f in (features or list(AVAILABLE_OPTIONS_FEATURES))
            if f in AVAILABLE_OPTIONS_FEATURES
        ]
        if len(req_feats) < 2:
            raise AppError(
                422, "insufficient_features", "Select at least 2 valid options features."
            )

        bars_map: dict[str, Sequence[UnderlyingBar]] = {}
        if override_bars is not None:
            bars_map = dict(override_bars)
        else:
            persisted = await load_underlying_bars(
                self.db,
                syms,
                timeframe="5m",
                start_dt=datetime.now(UTC) - timedelta(days=21),
            )
            for s in syms:
                bars_map[s] = merge_bar_series(persisted.get(s, ()), self.cache.get_bars(s, "5m"))

        x, y, used_feats = build_options_feature_dataset(
            bars_map,
            req_feats,
            task_type=task_type,
            horizon_bars=horizon_bars,
        )
        if len(x) < max(30, (cv_splits + 1) * 6):
            raise AppError(
                409,
                "insufficient_historical_bars",
                f"Need at least {max(30, (cv_splits + 1) * 6)} intraday 5m samples across {syms} "
                f"(found {len(x)}). Refresh Market Scanner to stream DXLink 5m history first.",
            )

        eff_purge = max(purge_bars, horizon_bars)
        trained = train_and_evaluate_options_experiment(
            x,
            y,
            used_feats,
            algorithm=algorithm,
            hyperparameters=dict(hyperparameters or {}),
            cv_splits=cv_splits,
            purge_bars=eff_purge,
        )

        exp = OptionsMlExperiment(
            user_id=user.id,
            name=name.strip()[:120],
            task_type=task_type,
            algorithm=algorithm,
            underlyings=syms,
            features=used_feats,
            hyperparameters=dict(hyperparameters or {}),
            cv_splits=cv_splits,
            purge_bars=eff_purge,
            status="completed",
            metrics_in_sample=trained.in_sample_metrics,
            metrics_out_of_sample=trained.out_of_sample_metrics,
            notes=MODEL_DISCLAIMER,
        )
        self.db.add(exp)
        await self.db.flush()

        model_row: OptionsMlModel | None = None
        if register_model:
            existing_v = (
                await self.db.execute(
                    select(func.coalesce(func.max(OptionsMlModel.version), 0)).where(
                        OptionsMlModel.user_id == user.id,
                        OptionsMlModel.name == exp.name,
                    )
                )
            ).scalar_one()
            model_row = OptionsMlModel(
                user_id=user.id,
                experiment_id=exp.id,
                name=exp.name,
                version=int(existing_v) + 1,
                task_type=task_type,
                algorithm=algorithm,
                features=used_feats,
                artifact_json=trained.artifact_json,
                oos_accuracy=trained.oos_accuracy,
                oos_brier=trained.oos_brier,
                validated=trained.validated,
                disclaimer=MODEL_DISCLAIMER,
            )
            self.db.add(model_row)

        record_audit(
            self.db,
            action="options.ml.train",
            user_id=user.id,
            entity_type="options_ml_experiment",
            entity_id=exp.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={
                "task_type": task_type,
                "algorithm": algorithm,
                "validated": trained.validated,
            },
        )
        await self.db.commit()
        await self.db.refresh(exp)
        if model_row is not None:
            await self.db.refresh(model_row)
        return exp, model_row

    async def run_champion_challenger_retrain(
        self,
        user: User,
        *,
        name: str = "RTH Multi-Symbol Breakout Scorer",
        task_type: str = "breakout_probability",
        algorithms: list[str] | None = None,
        underlyings: list[str] | None = None,
        features: list[str] | None = None,
        cv_splits: int = 4,
        purge_bars: int = 3,
        horizon_bars: int = 3,
        min_brier_improvement: float = 0.002,
        auto_deploy_paper: bool = True,
        skip_if_unchanged: bool = False,
        override_bars: dict[str, Sequence[UnderlyingBar]] | None = None,
        now: datetime | None = None,
    ) -> ChampionChallengerRetrainResult:
        """Evaluate multiple ML challengers on pure-RTH 5m bars using purged walk-forward CV and
        promote strictly validated OOS winners (or drift-recovery models) to PAPER mode ONLY."""
        if task_type not in SUPPORTED_TASKS:
            raise AppError(
                422,
                "invalid_task_type",
                f"Unsupported task_type '{task_type}'. Supported: {sorted(SUPPORTED_TASKS)}",
            )
        cand_algos = [
            a
            for a in (algorithms or ["logistic_regression", "random_forest", "lightgbm"])
            if a in SUPPORTED_ALGORITHMS
        ]
        if not cand_algos:
            raise AppError(
                422,
                "invalid_algorithm",
                f"Provide at least one supported algorithm from {sorted(SUPPORTED_ALGORITHMS)}.",
            )

        ts = now or datetime.now(UTC)
        prof = await self.config.get_default_profile(user)
        watchlist = await self.config.get_watchlist(user)
        default_syms = list(watchlist) if watchlist else list(prof.allowed_underlyings)[:4]
        syms = normalize_symbols(underlyings or default_syms)
        req_feats = [
            f
            for f in (features or list(AVAILABLE_OPTIONS_FEATURES))
            if f in AVAILABLE_OPTIONS_FEATURES
        ]
        if len(req_feats) < 2:
            raise AppError(
                422, "insufficient_features", "Select at least 2 valid options features."
            )

        bars_map: dict[str, Sequence[UnderlyingBar]] = {}
        if override_bars is not None:
            bars_map = dict(override_bars)
        else:
            persisted = await load_underlying_bars(
                self.db,
                syms,
                timeframe="5m",
                start_dt=ts - timedelta(days=21),
            )
            for s in syms:
                bars_map[s] = merge_bar_series(persisted.get(s, ()), self.cache.get_bars(s, "5m"))

        x, y, used_feats = build_options_feature_dataset(
            bars_map,
            req_feats,
            task_type=task_type,
            horizon_bars=horizon_bars,
        )
        min_samples = max(30, (cv_splits + 1) * 6)
        if len(x) < min_samples:
            raise AppError(
                409,
                "insufficient_historical_bars",
                f"Need at least {min_samples} intraday 5m samples across {syms} (found {len(x)}).",
            )

        fp_payload = {
            "task_type": task_type,
            "symbols": syms,
            "features": list(used_feats),
            "sample_count": len(x),
            "horizon_bars": horizon_bars,
            "cv_splits": cv_splits,
            "purge_bars": max(purge_bars, horizon_bars),
            "latest_bar_ts": {s: bars_map[s][-1].ts.isoformat() for s in syms if bars_map.get(s)},
        }
        dataset_fp = hashlib.sha256(
            json.dumps(fp_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:32]

        # Inspect active PAPER incumbent champion & its live PSI/Brier drift status
        active_paper_row = (
            await self.db.execute(
                select(OptionsModelDeployment, OptionsMlModel)
                .join(OptionsMlModel, OptionsModelDeployment.model_id == OptionsMlModel.id)
                .where(
                    OptionsModelDeployment.user_id == user.id,
                    OptionsModelDeployment.target_environment == OptionsTradingMode.PAPER.value,
                    OptionsModelDeployment.active.is_(True),
                )
                .order_by(OptionsModelDeployment.deployed_at.desc())
                .limit(1)
            )
        ).first()
        champ_model: OptionsMlModel | None = active_paper_row[1] if active_paper_row else None
        champ_fp = (
            str((champ_model.artifact_json or {}).get("dataset_fingerprint") or "")
            if champ_model is not None
            else ""
        )
        dataset_unchanged = bool(champ_model is not None and champ_fp and champ_fp == dataset_fp)
        champ_fallback = False
        if champ_model is not None:
            health_reps = await self.evaluate_models_health(user, override_bars=bars_map, now=ts)
            for hr in health_reps:
                if hr.model_id == str(champ_model.id):
                    champ_fallback = bool(hr.fallback_to_rules_only)
                    break

        if skip_if_unchanged and champ_model is not None and dataset_unchanged:
            champ_brier_val = round(float(champ_model.oos_brier), 4)
            return ChampionChallengerRetrainResult(
                evaluated_at=ts,
                task_type=task_type,
                underlyings=syms,
                sample_count=len(x),
                champion_model_id=str(champ_model.id),
                champion_model_name=f"{champ_model.name} v{champ_model.version}",
                champion_oos_brier=champ_brier_val,
                champion_fallback_active=champ_fallback,
                winner_algorithm=champ_model.algorithm,
                winner_model_id=str(champ_model.id),
                winner_model_name=champ_model.name,
                winner_model_version=champ_model.version,
                winner_oos_brier=champ_brier_val,
                winner_oos_accuracy=round(float(champ_model.oos_accuracy), 4),
                winner_validated=bool(champ_model.validated),
                promoted_to_paper=False,
                promotion_reason="retained_incumbent_champion(unchanged_rth_bars)",
                candidates=[],
            )

        eff_purge = max(purge_bars, horizon_bars)
        clean_name = name.strip()[:120] or "RTH Multi-Symbol Breakout Scorer"
        evaluated: list[tuple[str, OptionsMlExperiment, Any]] = []
        cand_summaries: list[ChallengerCandidateSummary] = []

        for algo in cand_algos:
            trained = train_and_evaluate_options_experiment(
                x,
                y,
                used_feats,
                algorithm=algo,
                hyperparameters={},
                cv_splits=cv_splits,
                purge_bars=eff_purge,
            )
            exp = OptionsMlExperiment(
                user_id=user.id,
                name=f"{clean_name} [{algo}]"[:120],
                task_type=task_type,
                algorithm=algo,
                underlyings=syms,
                features=used_feats,
                hyperparameters={},
                cv_splits=cv_splits,
                purge_bars=eff_purge,
                status="completed",
                metrics_in_sample=trained.in_sample_metrics,
                metrics_out_of_sample=trained.out_of_sample_metrics,
                notes=MODEL_DISCLAIMER,
            )
            self.db.add(exp)
            await self.db.flush()
            evaluated.append((algo, exp, trained))
            cand_summaries.append(
                ChallengerCandidateSummary(
                    algorithm=algo,
                    experiment_id=str(exp.id),
                    oos_accuracy=round(float(trained.oos_accuracy), 4),
                    oos_brier=round(float(trained.oos_brier), 4),
                    validated=bool(trained.validated),
                )
            )

        evaluated.sort(
            key=lambda item: (
                not bool(item[2].validated),
                float(item[2].oos_brier),
                -float(item[2].oos_accuracy),
            )
        )
        win_algo, win_exp, win_trained = evaluated[0]

        existing_v = (
            await self.db.execute(
                select(func.coalesce(func.max(OptionsMlModel.version), 0)).where(
                    OptionsMlModel.user_id == user.id,
                    OptionsMlModel.name == clean_name,
                )
            )
        ).scalar_one()
        winner_artifact = dict(win_trained.artifact_json or {})
        winner_artifact["dataset_fingerprint"] = dataset_fp
        winner_model = OptionsMlModel(
            user_id=user.id,
            experiment_id=win_exp.id,
            name=clean_name,
            version=int(existing_v) + 1,
            task_type=task_type,
            algorithm=win_algo,
            features=used_feats,
            artifact_json=winner_artifact,
            oos_accuracy=win_trained.oos_accuracy,
            oos_brier=win_trained.oos_brier,
            validated=win_trained.validated,
            disclaimer=MODEL_DISCLAIMER,
        )
        self.db.add(winner_model)
        await self.db.flush()

        win_brier = float(win_trained.oos_brier)
        champ_brier = float(champ_model.oos_brier) if champ_model is not None else None
        promoted = False
        reason = "auto_deploy_disabled"
        if not win_trained.validated:
            reason = "challenger_failed_oos_validation_gate"
        elif auto_deploy_paper:
            if champ_model is None:
                promoted = True
                reason = "promoted_initial_paper_champion"
            elif champ_fallback and not dataset_unchanged:
                promoted = True
                reason = "promoted_drift_self_heal_paper"
            elif champ_brier is not None and win_brier <= (champ_brier - min_brier_improvement):
                promoted = True
                reason = (
                    f"promoted_oos_brier_improved({win_brier:.4f}"
                    f"<={champ_brier:.4f}-{min_brier_improvement:.4f})"
                )
            else:
                reason = (
                    f"retained_incumbent_champion(challenger_brier={win_brier:.4f}"
                    f">={champ_brier:.4f}-{min_brier_improvement:.4f})"
                )

        record_audit(
            self.db,
            action="options.ml.champion_challenger_retrain",
            user_id=user.id,
            entity_type="options_ml_model",
            entity_id=winner_model.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={
                "winner_algorithm": win_algo,
                "winner_version": winner_model.version,
                "winner_oos_brier": round(win_brier, 4),
                "champion_oos_brier": round(champ_brier, 4) if champ_brier is not None else None,
                "promoted_to_paper": promoted,
                "promotion_reason": reason,
            },
        )
        await self.db.commit()
        await self.db.refresh(winner_model)

        if promoted:
            # Strictly PAPER mode ONLY — LIVE promotion requires explicit manual approval (§10)
            await self.deploy_model(
                user,
                winner_model.id,
                target_environment=OptionsTradingMode.PAPER,
                approval_note=f"Auto-promoted to PAPER via Champion/Challenger ({reason})"[:250],
            )

        cand_summaries.sort(key=lambda c: (not c.validated, c.oos_brier, -c.oos_accuracy))
        return ChampionChallengerRetrainResult(
            evaluated_at=ts,
            task_type=task_type,
            underlyings=syms,
            sample_count=len(x),
            champion_model_id=str(champ_model.id) if champ_model is not None else None,
            champion_model_name=(
                f"{champ_model.name} v{champ_model.version}" if champ_model is not None else None
            ),
            champion_oos_brier=round(champ_brier, 4) if champ_brier is not None else None,
            champion_fallback_active=champ_fallback,
            winner_algorithm=win_algo,
            winner_model_id=str(winner_model.id),
            winner_model_name=winner_model.name,
            winner_model_version=winner_model.version,
            winner_oos_brier=round(win_brier, 4),
            winner_oos_accuracy=round(float(winner_model.oos_accuracy), 4),
            winner_validated=bool(winner_model.validated),
            promoted_to_paper=promoted,
            promotion_reason=reason,
            candidates=cand_summaries,
        )

    async def list_experiments(self, user: User, *, limit: int = 50) -> list[OptionsMlExperiment]:
        return list(
            (
                await self.db.execute(
                    select(OptionsMlExperiment)
                    .where(OptionsMlExperiment.user_id == user.id)
                    .order_by(OptionsMlExperiment.created_at.desc())
                    .limit(min(100, max(1, limit)))
                )
            ).scalars()
        )

    async def list_models(self, user: User, *, limit: int = 50) -> list[OptionsMlModel]:
        return list(
            (
                await self.db.execute(
                    select(OptionsMlModel)
                    .where(OptionsMlModel.user_id == user.id)
                    .order_by(OptionsMlModel.created_at.desc())
                    .limit(min(100, max(1, limit)))
                )
            ).scalars()
        )

    async def deploy_model(
        self,
        user: User,
        model_id: uuid.UUID,
        *,
        target_environment: OptionsTradingMode,
        confirmed_live_approval: bool = False,
        approval_note: str | None = None,
    ) -> OptionsModelDeployment:
        model = await self.db.get(OptionsMlModel, model_id)
        if model is None or model.user_id != user.id:
            raise AppError(404, "model_not_found", "Options ML model not found.")

        if target_environment is OptionsTradingMode.LIVE:
            if not model.validated:
                raise AppError(
                    409,
                    "unvalidated_model_live_blocked",
                    "Only out-of-sample validated Options ML models can be promoted to live.",
                )
            if not confirmed_live_approval or not (approval_note and approval_note.strip()):
                raise AppError(
                    400,
                    "live_model_approval_required",
                    "Promoting an Options ML model to live requires explicit approval "
                    "confirmation and an approval note.",
                )
            if not self.server_live_enabled:
                raise AppError(
                    409,
                    "server_live_disabled",
                    "Server flag SCALPER_OPTIONS_LIVE_TRADING_ENABLED is disabled.",
                )

        now = datetime.now(UTC)
        # Deactivate prior active deployment for the same target environment & task_type
        prior = list(
            (
                await self.db.execute(
                    select(OptionsModelDeployment).where(
                        OptionsModelDeployment.user_id == user.id,
                        OptionsModelDeployment.target_environment == target_environment,
                        OptionsModelDeployment.active.is_(True),
                    )
                )
            ).scalars()
        )
        for p in prior:
            p.active = False
            p.deactivated_at = now

        dep = OptionsModelDeployment(
            user_id=user.id,
            model_id=model.id,
            target_environment=target_environment,
            active=True,
            approved_by=user.id if target_environment is OptionsTradingMode.LIVE else None,
            approval_note=approval_note.strip()[:255]
            if approval_note
            else "Paper research deployment",
            deployed_at=now,
        )
        self.db.add(dep)
        record_audit(
            self.db,
            action="options.ml.deploy",
            user_id=user.id,
            entity_type="options_model_deployment",
            entity_id=dep.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={"model_id": str(model.id), "target": target_environment.value},
        )
        await self.db.commit()
        await self.db.refresh(dep)
        return dep

    async def list_deployments(self, user: User) -> list[OptionsModelDeployment]:
        return list(
            (
                await self.db.execute(
                    select(OptionsModelDeployment)
                    .where(OptionsModelDeployment.user_id == user.id)
                    .order_by(OptionsModelDeployment.deployed_at.desc())
                    .limit(100)
                )
            ).scalars()
        )

    async def query_genai(
        self, user: User, *, report_type: str, prompt: str
    ) -> GenAiGroundedResponse:
        prof = await self.config.get_default_profile(user)
        watchlist = await self.config.get_watchlist(user)
        trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade)
                    .where(OptionsTrade.user_id == user.id)
                    .order_by(OptionsTrade.closed_at.desc())
                    .limit(100)
                )
            ).scalars()
        )
        risk_events = list(
            (
                await self.db.execute(
                    select(OptionsRiskEvent)
                    .where(OptionsRiskEvent.user_id == user.id)
                    .order_by(OptionsRiskEvent.created_at.desc())
                    .limit(50)
                )
            ).scalars()
        )
        strategies = list(
            (
                await self.db.execute(
                    select(OptionsStrategy).where(OptionsStrategy.user_id == user.id)
                )
            ).scalars()
        )

        scanner_snap: list[dict[str, Any]] = []
        for sym in watchlist[:8]:
            row = compute_underlying_scan(
                sym, self.cache.get_underlying_quote(sym), self.cache.get_bars(sym, "5m")
            )
            if row.underlying_price is not None:
                scanner_snap.append(
                    {
                        "symbol": row.symbol,
                        "price": f"${row.underlying_price:.2f}",
                        "vwap": f"${row.vwap:.2f}" if row.vwap else None,
                        "direction": row.market_direction,
                        "regime": row.market_regime,
                        "breakout_signal": row.breakout_signal,
                    }
                )

        return generate_grounded_options_insight(
            report_type=report_type,
            prompt=prompt,
            profile=prof,
            trades=trades,
            risk_events=risk_events,
            strategies=strategies,
            scanner_snapshot=scanner_snap,
        )

    async def evaluate_models_health(
        self,
        user: User,
        *,
        override_bars: dict[str, Sequence[UnderlyingBar]] | None = None,
        now: datetime | None = None,
    ) -> list[OptionsMlHealthReport]:
        prof = await self.config.get_default_profile(user)
        watchlist = await self.config.get_watchlist(user)
        syms = normalize_symbols(list(watchlist) + list(prof.allowed_underlyings)[:4])

        bars_map: dict[str, Sequence[UnderlyingBar]] = {}
        if override_bars is not None:
            bars_map = dict(override_bars)
        else:
            ref_now = now or datetime.now(UTC)
            persisted = await load_underlying_bars(
                self.db,
                syms,
                timeframe="5m",
                start_dt=ref_now - timedelta(days=21),
            )
            for s in syms:
                merged = merge_bar_series(persisted.get(s, ()), self.cache.get_bars(s, "5m"))
                if merged:
                    bars_map[s] = merged

        active_deps = list(
            (
                await self.db.execute(
                    select(OptionsModelDeployment, OptionsMlModel)
                    .join(OptionsMlModel, OptionsModelDeployment.model_id == OptionsMlModel.id)
                    .where(
                        OptionsModelDeployment.user_id == user.id,
                        OptionsModelDeployment.active.is_(True),
                    )
                    .order_by(OptionsModelDeployment.deployed_at.desc())
                )
            ).all()
        )

        targets: list[tuple[OptionsMlModel, str, bool]] = [
            (
                m,
                (
                    dep.target_environment.value
                    if hasattr(dep.target_environment, "value")
                    else str(dep.target_environment)
                ),
                bool(dep.active),
            )
            for dep, m in active_deps
        ]
        if not targets:
            latest_models = await self.list_models(user, limit=5)
            targets = [(m, OptionsTradingMode.PAPER.value, False) for m in latest_models]

        reports: list[OptionsMlHealthReport] = []
        for model, env_str, is_active in targets:
            outcomes = await collect_realized_ml_signal_outcomes(
                self.db, user_id=user.id, model_id=model.id
            )
            reports.append(
                evaluate_options_model_health(
                    model_id=str(model.id),
                    model_name=model.name,
                    model_version=model.version,
                    task_type=model.task_type,
                    oos_brier_baseline=float(model.oos_brier),
                    artifact_json=dict(model.artifact_json or {}),
                    bars_by_symbol=bars_map,
                    target_environment=env_str,
                    active=is_active,
                    recent_signal_outcomes=outcomes,
                    now=now,
                )
            )
        return reports


async def collect_realized_ml_signal_outcomes(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    model_id: uuid.UUID,
    limit: int = 60,
) -> list[tuple[float, int]]:
    """Join acted ``OptionsSignal`` rows scored by ``model_id`` to closed ``OptionsTrade`` rows."""
    rows = (
        await db.execute(
            select(OptionsSignal.rationale, OptionsTrade.net_pnl)
            .join(OptionsPosition, OptionsPosition.entry_order_id == OptionsSignal.acted_order_id)
            .join(OptionsTrade, OptionsTrade.position_id == OptionsPosition.id)
            .where(
                OptionsSignal.user_id == user_id,
                OptionsSignal.acted_order_id.is_not(None),
            )
            .order_by(OptionsTrade.closed_at.desc())
            .limit(max(10, limit * 2))
        )
    ).all()

    target_mid = str(model_id)
    paired: list[tuple[float, int]] = []
    for rat, net_pnl in rows:
        if not isinstance(rat, dict):
            continue
        if str(rat.get("deployed_model_id") or "") != target_mid:
            continue
        raw_score = rat.get("ml_score")
        if raw_score is None:
            continue
        try:
            score_f = float(raw_score)
        except (TypeError, ValueError):
            continue
        label = 1 if net_pnl > 0 else 0
        paired.append((score_f, label))
        if len(paired) >= limit:
            break
    return paired
