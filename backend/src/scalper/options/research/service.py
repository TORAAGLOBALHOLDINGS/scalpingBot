"""Options AI/ML Research & Grounded GenAI orchestration service (§10).

Enforces strict separation from scalping ML Studio and zero direct order-execution authority."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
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
