"""Deployment Center — Pre-Deployment Validation, Paper / Sandbox / Live Gated Rollout,
Lifecycle Control (Stop / Pause / Restart), and Atomic Model Rollback.

Safety invariants:
1. No deployment starts if any pre-deployment check (artifact SHA-256, model lifecycle stage,
   strategy validation, instrument compatibility, risk bounds, exchange account, or live
   approval gate) fails.
2. Live deployment requires ``StudioRegisteredModel.approval_status == APPROVED``,
   ``settings.live_trading_enabled == True``, symbol in ``settings.live_approved_symbols``,
   exact ``LIVE_CONFIRMATION_PHRASE``, and ``acknowledge_loss_risk == True``.
3. Model suspension or rollback NEVER disables independent ``RiskEngine`` or ``KillSwitch`` gates.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.config import Settings
from scalper.core.errors import AppError
from scalper.core.money import plain
from scalper.db.models import (
    Bot,
    BotConfig,
    ExchangeAccount,
    PaperSession,
    Strategy,
    StudioDataset,
    StudioDeployment,
    StudioMonitoringAlertConfig,
    StudioRegisteredModel,
    StudioStrategy,
)
from scalper.domain.enums import (
    BotStatus,
    DeploymentStatus,
    ExchangeAccountStatus,
    InstrumentTradingStatus,
    ModelApprovalStatus,
    ModelLifecycleStage,
    RunStatus,
    StudioValidationStatus,
    TradingMode,
)
from scalper.execution.preflight import LIVE_CONFIRMATION_PHRASE
from scalper.instruments.registry import get_instrument_registry
from scalper.strategies.registry import get_strategy
from scalper.studio.model_registry import verify_artifact_file_sha256


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _recommended_model_confidence(model: StudioRegisteredModel) -> Decimal | None:
    hp = ((model.training_params or {}).get("hyperparams")) or {}
    rec = hp.get("recommended_threshold")
    if isinstance(rec, (int, float)) and 0.10 <= float(rec) <= 0.95:
        return Decimal(str(round(min(0.95, max(0.15, float(rec))), 4)))
    return None


async def _resolve_model_candle_interval(
    db: AsyncSession, model: StudioRegisteredModel
) -> str | None:
    """Resolve the model's training candle interval ('1m' or '5m') to prevent train-serve skew."""
    if model.dataset_id is not None:
        ds = await db.get(StudioDataset, model.dataset_id)
        if ds is not None and ds.candle_interval in {"1m", "5m"}:
            return ds.candle_interval
    label = (model.dataset_version_label or "").lower()
    if "_5m_" in label or label.startswith("5m_") or ":5m" in label:
        return "5m"
    if "_1m_" in label or label.startswith("1m_") or ":1m" in label:
        return "1m"
    return None


def _default_monitoring_confidence_floor(model: StudioRegisteredModel) -> Decimal:
    hp_dict = ((model.training_params or {}).get("hyperparams")) or {}
    mon_base = hp_dict.get("monitoring_baseline") or {}
    val_conf_raw = mon_base.get("val_confidence_mean")
    if isinstance(val_conf_raw, (int, float)) and float(val_conf_raw) > 0:
        cal_floor = min(0.45, max(0.15, round(float(val_conf_raw) * 0.70, 4)))
        return Decimal(str(cal_floor))
    return Decimal("0.20")


async def evaluate_predeployment_checks(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    registered_model_id: uuid.UUID,
    studio_strategy_id: uuid.UUID | None,
    builtin_strategy_code: str | None,
    exchange: str,
    symbol: str,
    mode: TradingMode,
    capital_allocation_quote: Decimal,
    risk_parameters: dict[str, Any],
    exchange_account_id: uuid.UUID | None,
    confirmation_phrase: str | None,
    acknowledge_loss_risk: bool,
    settings: Settings,
) -> tuple[bool, list[dict[str, Any]], StudioRegisteredModel | None, StudioStrategy | None]:
    checks: list[dict[str, Any]] = []

    # 1. Registered Model & Artifact SHA-256 Integrity
    model = (
        await db.execute(
            select(StudioRegisteredModel).where(
                StudioRegisteredModel.id == registered_model_id,
                StudioRegisteredModel.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if model is None:
        checks.append(
            {
                "name": "model_exists",
                "passed": False,
                "detail": "Registered model version not found for current user.",
            }
        )
        return False, checks, None, None

    sha_ok = verify_artifact_file_sha256(model.artifact_uri, model.artifact_sha256)
    checks.append(
        {
            "name": "artifact_integrity",
            "passed": sha_ok,
            "detail": f"Artifact SHA-256 ({model.artifact_sha256[:12]}) verified on disk."
            if sha_ok
            else "Artifact file missing or SHA-256 mismatch.",
        }
    )

    # 2. Model Lifecycle & Approval Status
    if mode == TradingMode.LIVE:
        stage_ok = (
            model.lifecycle_stage in {ModelLifecycleStage.APPROVED, ModelLifecycleStage.DEPLOYED}
            and model.approval_status == ModelApprovalStatus.APPROVED
        )
        checks.append(
            {
                "name": "model_approval_gate",
                "passed": stage_ok,
                "detail": (
                    f"Model stage='{model.lifecycle_stage.value}', "
                    f"approval='{model.approval_status.value}'."
                )
                if stage_ok
                else "Live deployment requires an explicitly APPROVED model version.",
            }
        )
    else:
        stage_ok = model.lifecycle_stage in {
            ModelLifecycleStage.REGISTERED,
            ModelLifecycleStage.APPROVED,
            ModelLifecycleStage.DEPLOYED,
        }
        checks.append(
            {
                "name": "model_lifecycle_ready",
                "passed": stage_ok,
                "detail": (
                    f"Model stage '{model.lifecycle_stage.value}' eligible "
                    f"for {mode.value} deployment."
                )
                if stage_ok
                else (
                    f"Model stage '{model.lifecycle_stage.value}' cannot be deployed "
                    "(archived or unindexed)."
                ),
            }
        )

    # 3. Instrument Registry & Compatibility
    inst = get_instrument_registry().get_by_symbol(symbol, exchange=exchange)
    inst_ok = inst is not None and inst.trading_status not in {
        InstrumentTradingStatus.OFFLINE,
        InstrumentTradingStatus.HALTED,
    }
    if inst_ok and model.supported_instruments:
        allowed_syms = {str(s).upper() for s in model.supported_instruments}
        if symbol.upper() not in allowed_syms:
            inst_ok = False
    checks.append(
        {
            "name": "instrument_compatible",
            "passed": inst_ok,
            "detail": f"Instrument {exchange}:{symbol} active and compatible with model."
            if inst_ok
            else (
                f"Instrument {exchange}:{symbol} is unavailable or not listed "
                "in model.supported_instruments."
            ),
        }
    )

    # 4. Strategy Validation & Instrument Compatibility
    studio_strat: StudioStrategy | None = None
    strat_ok = False
    strat_detail = ""
    if studio_strategy_id is not None:
        studio_strat = (
            await db.execute(
                select(StudioStrategy).where(
                    StudioStrategy.id == studio_strategy_id,
                    StudioStrategy.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if studio_strat is None:
            strat_detail = "Studio strategy version not found."
        elif studio_strat.validation_status not in {
            StudioValidationStatus.VALIDATED,
            StudioValidationStatus.TESTED,
        }:
            strat_detail = (
                f"Studio strategy '{studio_strat.name}' status is "
                f"'{studio_strat.validation_status.value}'; "
                "validate or run unit tests before deploying."
            )
        elif studio_strat.supported_instruments and symbol.upper() not in {
            str(s).upper() for s in studio_strat.supported_instruments
        }:
            strat_detail = f"Studio strategy does not declare support for {symbol}."
        else:
            strat_ok = True
            strat_detail = (
                f"Studio strategy '{studio_strat.name}' v{studio_strat.version} validated."
            )
    else:
        b_code = builtin_strategy_code or "ema_scalper"
        try:
            spec = get_strategy(b_code)
            if inst is not None and not spec.is_compatible(inst):
                strat_detail = f"Built-in strategy '{b_code}' is incompatible with {symbol}."
            else:
                strat_ok = True
                strat_detail = f"Built-in strategy '{b_code}' compatible with {symbol}."
        except KeyError:
            strat_detail = f"Unknown built-in strategy '{b_code}'."

    checks.append({"name": "strategy_validated", "passed": strat_ok, "detail": strat_detail})

    # 5. Risk Bounds Check
    sl = float(risk_parameters.get("stop_loss_pct", 0.25))
    tp = float(risk_parameters.get("take_profit_pct", 0.45))
    daily_loss = float(risk_parameters.get("max_daily_loss_quote", 100.0))
    dd_pct = float(risk_parameters.get("max_drawdown_pct", 10.0))
    risk_ok = (
        capital_allocation_quote > Decimal("10")
        and 0.02 <= sl <= 25.0
        and 0.05 <= tp <= 40.0
        and daily_loss > 0
        and 0.5 <= dd_pct <= 50.0
    )
    checks.append(
        {
            "name": "risk_controls_valid",
            "passed": risk_ok,
            "detail": (
                f"Independent risk limits verified "
                f"(SL={sl}%, TP={tp}%, max_daily_loss={daily_loss})."
            )
            if risk_ok
            else "Invalid capital allocation or risk parameter bounds.",
        }
    )

    # 6. Exchange Account Check (required for Sandbox & Live)
    if mode in {TradingMode.SANDBOX, TradingMode.LIVE}:
        acct: ExchangeAccount | None = None
        if exchange_account_id is not None:
            acct = (
                await db.execute(
                    select(ExchangeAccount).where(
                        ExchangeAccount.id == exchange_account_id,
                        ExchangeAccount.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
        acct_ok = acct is not None and acct.status == ExchangeAccountStatus.ACTIVE
        checks.append(
            {
                "name": "exchange_account_active",
                "passed": acct_ok,
                "detail": "Validated exchange account bound."
                if acct_ok
                else (
                    f"{mode.value.upper()} deployment requires an ACTIVE "
                    "connected exchange account."
                ),
            }
        )

    # 7. Live Trading Hard Gates
    if mode == TradingMode.LIVE:
        approved_syms = {s.upper() for s in settings.live_approved_symbols}
        inst_live_ok = (
            inst is not None and inst.live_trading_approved and symbol.upper() in approved_syms
        )
        checks.append(
            {
                "name": "instrument_live_approved",
                "passed": inst_live_ok,
                "detail": f"{symbol} approved for live execution."
                if inst_live_ok
                else (
                    f"{symbol} is not yet approved for live trading "
                    "(SCALPER_LIVE_APPROVED_SYMBOLS)."
                ),
            }
        )
        checks.append(
            {
                "name": "global_live_flag",
                "passed": bool(settings.live_trading_enabled),
                "detail": "Global SCALPER_LIVE_TRADING_ENABLED is active."
                if settings.live_trading_enabled
                else "Global SCALPER_LIVE_TRADING_ENABLED is false (live trading locked off).",
            }
        )
        phrase_ok = (
            acknowledge_loss_risk
            and (confirmation_phrase or "").strip() == LIVE_CONFIRMATION_PHRASE
        )
        checks.append(
            {
                "name": "explicit_live_confirmation",
                "passed": phrase_ok,
                "detail": "Explicit user live risk confirmation recorded."
                if phrase_ok
                else (
                    "Requires acknowledge_loss_risk=true and exact phrase "
                    f"'{LIVE_CONFIRMATION_PHRASE}'."
                ),
            }
        )

    all_ok = all(bool(c["passed"]) for c in checks)
    return all_ok, checks, model, studio_strat


async def create_studio_deployment(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    name: str,
    registered_model_id: uuid.UUID,
    studio_strategy_id: uuid.UUID | None,
    builtin_strategy_code: str | None,
    project_id: uuid.UUID | None,
    exchange: str,
    symbol: str,
    mode: TradingMode,
    inference_frequency: str,
    capital_allocation_quote: Decimal,
    risk_parameters: dict[str, Any],
    exchange_account_id: uuid.UUID | None,
    confirmation_phrase: str | None,
    acknowledge_loss_risk: bool,
    settings: Settings,
    ip_address: str | None = None,
) -> StudioDeployment:
    passed, checks, model, studio_strat = await evaluate_predeployment_checks(
        db,
        user_id=user_id,
        registered_model_id=registered_model_id,
        studio_strategy_id=studio_strategy_id,
        builtin_strategy_code=builtin_strategy_code,
        exchange=exchange,
        symbol=symbol,
        mode=mode,
        capital_allocation_quote=capital_allocation_quote,
        risk_parameters=risk_parameters,
        exchange_account_id=exchange_account_id,
        confirmation_phrase=confirmation_phrase,
        acknowledge_loss_risk=acknowledge_loss_risk,
        settings=settings,
    )
    if not passed or model is None:
        failed_names = [c["name"] for c in checks if not c["passed"]]
        failed_details = "; ".join(c["detail"] for c in checks if not c["passed"])
        if "global_live_flag" in failed_names or "instrument_live_approved" in failed_names:
            raise AppError(403, "live_deployment_blocked", failed_details)
        raise AppError(422, "predeployment_validation_failed", failed_details)

    now = datetime.now(UTC)

    # Resolve underlying DB Strategy row for the linked execution Bot
    eff_code = builtin_strategy_code or "ema_scalper"
    strat_row = (
        await db.execute(select(Strategy).where(Strategy.code == eff_code).limit(1))
    ).scalar_one_or_none()
    if strat_row is None:
        strat_row = (await db.execute(select(Strategy).limit(1))).scalar_one()

    bot = Bot(
        user_id=user_id,
        exchange_account_id=exchange_account_id if mode != TradingMode.PAPER else None,
        strategy_id=strat_row.id,
        name=f"[Studio] {name.strip()}"[:100],
        exchange=exchange,
        symbol=symbol,
        mode=mode,
        status=BotStatus.RUNNING,
        started_at=now,
        live_confirmed_at=now if mode == TradingMode.LIVE else None,
        live_confirmed_ip=ip_address if mode == TradingMode.LIVE else None,
    )
    db.add(bot)
    await db.flush()

    sl_dec = Decimal(str(risk_parameters.get("stop_loss_pct", "0.25")))
    tp_dec = Decimal(str(risk_parameters.get("take_profit_pct", "0.45")))
    cap_pct = Decimal(str(risk_parameters.get("capital_per_trade_pct", "10")))
    daily_loss_dec = Decimal(str(risk_parameters.get("max_daily_loss_quote", "100")))
    dd_dec = Decimal(str(risk_parameters.get("max_drawdown_pct", "10")))
    spread_dec = Decimal(str(risk_parameters.get("max_spread_bps", "6")))
    slip_dec = Decimal(str(risk_parameters.get("max_slippage_bps", "5")))
    if "min_ai_confidence" in risk_parameters and risk_parameters["min_ai_confidence"] is not None:
        min_conf = Decimal(str(risk_parameters["min_ai_confidence"]))
    else:
        min_conf = _recommended_model_confidence(model) or Decimal("0.55")

    model_interval = await _resolve_model_candle_interval(db, model)
    req_interval = inference_frequency if inference_frequency in {"1m", "5m"} else "1m"
    eff_interval = model_interval or req_interval

    spec = get_strategy(eff_code)
    valid_param_keys = set(spec.params_schema().get("properties", {}).keys())
    merged_strategy_params: dict[str, Any] = {}
    if "entry_liquidity" in valid_param_keys:
        merged_strategy_params["entry_liquidity"] = "maker"
    if studio_strat is not None and isinstance(studio_strat.default_params, dict):
        for k, v in studio_strat.default_params.items():
            if k in valid_param_keys:
                merged_strategy_params[k] = v
    merged_strategy_params.update(
        {
            "studio_registered_model_id": str(model.id),
            "studio_strategy_id": str(studio_strat.id) if studio_strat else None,
            "inference_frequency": eff_interval,
        }
    )

    cfg = BotConfig(
        bot_id=bot.id,
        version=1,
        candle_interval=eff_interval,
        capital_per_trade_pct=cap_pct,
        max_position_quote=capital_allocation_quote,
        take_profit_pct=tp_dec,
        stop_loss_pct=sl_dec,
        max_daily_loss_quote=daily_loss_dec,
        max_drawdown_pct=dd_dec,
        max_spread_bps=spread_dec,
        max_slippage_bps=slip_dec,
        min_ai_confidence=min_conf,
        max_trades_per_day=int(risk_parameters.get("max_trades_per_day", 25)),
        strategy_params=merged_strategy_params,
    )
    db.add(cfg)
    await db.flush()
    bot.active_config_id = cfg.id

    if mode == TradingMode.PAPER:
        inst = get_instrument_registry().get_by_symbol(symbol, exchange=exchange)
        base_ccy = inst.base_currency if inst else symbol.split("/")[0]
        quote_ccy = inst.quote_currency if inst else "USD"
        init_bal = {quote_ccy: plain(capital_allocation_quote * Decimal("2")), base_ccy: "0"}
        ps = PaperSession(
            bot_id=bot.id,
            status=RunStatus.RUNNING,
            started_at=now,
            starting_balances=init_bal,
            balances=dict(init_bal),
            fee_model={"maker_rate": "0.0000", "taker_rate": "0.0005"},
            slippage_model={"bps": plain(slip_dec)},
            hypothetical=True,
        )
        db.add(ps)

    if model.lifecycle_stage == ModelLifecycleStage.APPROVED:
        model.lifecycle_stage = ModelLifecycleStage.DEPLOYED

    dep = StudioDeployment(
        user_id=user_id,
        project_id=project_id or model.project_id,
        registered_model_id=model.id,
        previous_registered_model_id=None,
        studio_strategy_id=studio_strat.id if studio_strat else None,
        builtin_strategy_code=eff_code if studio_strat is None else None,
        bot_id=bot.id,
        name=name.strip(),
        exchange=exchange,
        symbol=symbol,
        mode=mode,
        status=DeploymentStatus.ACTIVE,
        inference_frequency=eff_interval,
        capital_allocation_quote=capital_allocation_quote,
        risk_parameters={
            "stop_loss_pct": plain(sl_dec),
            "take_profit_pct": plain(tp_dec),
            "capital_per_trade_pct": plain(cap_pct),
            "max_daily_loss_quote": plain(daily_loss_dec),
            "max_drawdown_pct": plain(dd_dec),
            "max_spread_bps": plain(spread_dec),
            "max_slippage_bps": plain(slip_dec),
            "min_ai_confidence": plain(min_conf),
        },
        precheck_report={"passed": True, "checks": checks, "checked_at": _now_iso()},
        live_approved_at=now if mode == TradingMode.LIVE else None,
        deployed_at=now,
        logs=[
            (
                f"[{_now_iso()}] Pre-deployment validation passed "
                f"({len(checks)}/{len(checks)} checks)."
            ),
            *(
                [
                    f"[{_now_iso()}] Auto-aligned inference_frequency from "
                    f"'{inference_frequency}' to '{eff_interval}' matching model training dataset."
                ]
                if inference_frequency != eff_interval
                else []
            ),
            (
                f"[{_now_iso()}] Deployed model {model.name} v{model.version} "
                f"({model.model_type}) to {mode.value.upper()} on {exchange}:{symbol} "
                f"({eff_interval})."
            ),
        ],
    )
    db.add(dep)
    await db.flush()

    default_min_conf = _default_monitoring_confidence_floor(model)

    alert_cfg = StudioMonitoringAlertConfig(
        user_id=user_id,
        deployment_id=dep.id,
        max_feature_psi=Decimal("0.25"),
        max_prediction_psi=Decimal("0.25"),
        min_confidence_mean=default_min_conf,
        max_latency_ms=Decimal("250.0"),
        max_error_rate=Decimal("0.05"),
        auto_suspend_on_breach=False,
        active_breaches=[],
        latest_snapshot={},
    )
    db.add(alert_cfg)
    await db.flush()

    record_audit(
        db,
        action="studio.deployment.created",
        user_id=user_id,
        ip_address=ip_address,
        entity_type="studio_deployment",
        entity_id=dep.id,
        details={
            "name": dep.name,
            "mode": dep.mode.value,
            "symbol": dep.symbol,
            "registered_model_id": str(model.id),
            "bot_id": str(bot.id),
        },
    )
    return dep


async def control_studio_deployment(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    deployment_id: uuid.UUID,
    action: str,
    reason: str | None = None,
    ip_address: str | None = None,
) -> StudioDeployment:
    dep = (
        await db.execute(
            select(StudioDeployment).where(
                StudioDeployment.id == deployment_id,
                StudioDeployment.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if dep is None:
        raise AppError(404, "deployment_not_found", "Deployment not found.")

    bot = await db.get(Bot, dep.bot_id) if dep.bot_id else None
    now = datetime.now(UTC)

    if action == "stop":
        dep.status = DeploymentStatus.STOPPED
        dep.stopped_at = now
        if bot is not None:
            bot.status = BotStatus.STOPPED
            bot.stopped_at = now
            bot.status_reason = reason or "Stopped from Studio Deployment Center"
    elif action == "pause":
        dep.status = DeploymentStatus.PAUSED
        if bot is not None:
            bot.status = BotStatus.STOPPED
            bot.status_reason = reason or "Suspended from Studio Monitoring"
    elif action == "restart":
        model = await db.get(StudioRegisteredModel, dep.registered_model_id)
        if model is None or not verify_artifact_file_sha256(
            model.artifact_uri, model.artifact_sha256
        ):
            raise AppError(
                422,
                "artifact_integrity_failed",
                "Cannot restart deployment: registered model artifact failed SHA-256 verification.",
            )
        dep.status = DeploymentStatus.ACTIVE
        dep.stopped_at = None
        if bot is not None:
            bot.status = BotStatus.RUNNING
            bot.started_at = now
            bot.status_reason = None
    else:
        raise AppError(422, "invalid_action", f"Unsupported deployment action '{action}'.")

    dep.logs = [
        *list(dep.logs),
        f"[{_now_iso()}] Action '{action}' executed" + (f" ({reason})" if reason else "."),
    ]
    await db.flush()

    record_audit(
        db,
        action=f"studio.deployment.{action}",
        user_id=user_id,
        ip_address=ip_address,
        entity_type="studio_deployment",
        entity_id=dep.id,
        details={"status": dep.status.value, "reason": reason},
    )
    return dep


async def rollback_studio_deployment(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    deployment_id: uuid.UUID,
    target_registered_model_id: uuid.UUID | None = None,
    reason: str | None = None,
    ip_address: str | None = None,
) -> StudioDeployment:
    dep = (
        await db.execute(
            select(StudioDeployment).where(
                StudioDeployment.id == deployment_id,
                StudioDeployment.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if dep is None:
        raise AppError(404, "deployment_not_found", "Deployment not found.")

    current_model = await db.get(StudioRegisteredModel, dep.registered_model_id)

    target: StudioRegisteredModel | None = None
    if target_registered_model_id is not None:
        target = (
            await db.execute(
                select(StudioRegisteredModel).where(
                    StudioRegisteredModel.id == target_registered_model_id,
                    StudioRegisteredModel.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
    elif dep.previous_registered_model_id is not None:
        target = await db.get(StudioRegisteredModel, dep.previous_registered_model_id)
    elif current_model is not None:
        target = (
            await db.execute(
                select(StudioRegisteredModel)
                .where(
                    StudioRegisteredModel.user_id == user_id,
                    StudioRegisteredModel.name == current_model.name,
                    StudioRegisteredModel.id != current_model.id,
                    StudioRegisteredModel.lifecycle_stage.in_(
                        [
                            ModelLifecycleStage.REGISTERED,
                            ModelLifecycleStage.APPROVED,
                            ModelLifecycleStage.DEPLOYED,
                        ]
                    ),
                )
                .order_by(StudioRegisteredModel.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    if target is None:
        raise AppError(
            422,
            "no_rollback_target",
            "No eligible prior model version available for rollback; "
            "specify target_registered_model_id.",
        )
    if target.id == dep.registered_model_id:
        raise AppError(
            422, "same_model_version", "Deployment is already running the target model version."
        )
    if dep.mode == TradingMode.LIVE and target.approval_status != ModelApprovalStatus.APPROVED:
        raise AppError(
            422,
            "rollback_model_not_approved",
            "Live deployment can only roll back to an APPROVED model version.",
        )
    if not verify_artifact_file_sha256(target.artifact_uri, target.artifact_sha256):
        raise AppError(
            422,
            "artifact_integrity_failed",
            "Target rollback model artifact failed SHA-256 verification.",
        )

    outgoing_id = dep.registered_model_id
    outgoing_label = (
        f"{current_model.name}:v{current_model.version}" if current_model else str(outgoing_id)
    )
    target_interval = await _resolve_model_candle_interval(db, target)
    dep.previous_registered_model_id = outgoing_id
    dep.registered_model_id = target.id
    dep.status = DeploymentStatus.ACTIVE
    if target_interval is not None:
        dep.inference_frequency = target_interval

    if dep.bot_id:
        bot = await db.get(Bot, dep.bot_id)
        if bot is not None:
            max_cfg_v = (
                await db.execute(
                    select(func.max(BotConfig.version)).where(BotConfig.bot_id == bot.id)
                )
            ).scalar_one()
            prev_cfg = (
                await db.get(BotConfig, bot.active_config_id) if bot.active_config_id else None
            )
            if prev_cfg is not None:
                eff_interval = target_interval or prev_cfg.candle_interval
                dep.inference_frequency = eff_interval
                target_conf = _recommended_model_confidence(target) or prev_cfg.min_ai_confidence
                new_cfg = BotConfig(
                    bot_id=bot.id,
                    version=int(max_cfg_v or 1) + 1,
                    candle_interval=eff_interval,
                    capital_per_trade_pct=prev_cfg.capital_per_trade_pct,
                    max_position_quote=prev_cfg.max_position_quote,
                    take_profit_pct=prev_cfg.take_profit_pct,
                    stop_loss_pct=prev_cfg.stop_loss_pct,
                    max_daily_loss_quote=prev_cfg.max_daily_loss_quote,
                    max_drawdown_pct=prev_cfg.max_drawdown_pct,
                    max_spread_bps=prev_cfg.max_spread_bps,
                    max_slippage_bps=prev_cfg.max_slippage_bps,
                    min_ai_confidence=target_conf,
                    max_trades_per_day=prev_cfg.max_trades_per_day,
                    strategy_params={
                        **dict(prev_cfg.strategy_params or {}),
                        "studio_registered_model_id": str(target.id),
                        "inference_frequency": eff_interval,
                    },
                )
                db.add(new_cfg)
                await db.flush()
                bot.active_config_id = new_cfg.id
                dep.risk_parameters = {
                    **dict(dep.risk_parameters or {}),
                    "min_ai_confidence": plain(target_conf),
                }

    alert_cfg = (
        await db.execute(
            select(StudioMonitoringAlertConfig).where(
                StudioMonitoringAlertConfig.deployment_id == dep.id
            )
        )
    ).scalar_one_or_none()
    if alert_cfg is not None:
        alert_cfg.min_confidence_mean = _default_monitoring_confidence_floor(target)
        alert_cfg.active_breaches = []

    dep.logs = [
        *list(dep.logs),
        f"[{_now_iso()}] Rolled back model from {outgoing_label} to {target.name}:v{target.version}"
        + (f" ({reason})" if reason else ".")
        + " Independent RiskEngine limits preserved unchanged.",
    ]
    await db.flush()

    record_audit(
        db,
        action="studio.deployment.rolled_back",
        user_id=user_id,
        ip_address=ip_address,
        entity_type="studio_deployment",
        entity_id=dep.id,
        details={
            "from_model_id": str(outgoing_id),
            "to_model_id": str(target.id),
            "to_version": target.version,
            "reason": reason,
        },
    )
    return dep
