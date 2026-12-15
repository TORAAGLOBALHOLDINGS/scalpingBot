"""Options Strategy CRUD, immutable versioning, cloning, paper/live enablement gates, signal
evaluation, and per-strategy performance metrics (§5)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.defaults import DEFAULT_WATCHLIST
from scalper.options.domain.enums import (
    OptionsAccountStatus,
    OptionsStrategyKind,
    OptionsTradingMode,
)
from scalper.options.marketdata.quotes import OptionsQuoteCache, get_options_quote_cache
from scalper.options.persistence.models import (
    OptionsBrokerageAccount,
    OptionsSignal,
    OptionsStrategy,
    OptionsStrategyVersion,
    OptionsTrade,
)
from scalper.options.services.config import OptionsConfigService, normalize_symbols
from scalper.options.strategies.implementations import (
    DEFAULT_STRATEGY_TEMPLATES,
    evaluate_strategy_bars,
)

ALLOWED_TIMEFRAMES = frozenset({"1m", "5m", "15m"})


@dataclass(frozen=True, slots=True)
class StrategyPerformanceMetrics:
    signals_count: int
    trades_count: int
    win_rate: Decimal | None
    net_pnl: Decimal
    profit_factor: Decimal | None
    avg_return_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class StrategyView:
    strategy: OptionsStrategy
    active_version_row: OptionsStrategyVersion
    metrics: StrategyPerformanceMetrics


class OptionsStrategyService:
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

    async def ensure_builtin_strategies(self, user: User) -> None:
        count = (
            await self.db.execute(
                select(func.count())
                .select_from(OptionsStrategy)
                .where(OptionsStrategy.user_id == user.id)
            )
        ).scalar_one()
        if count > 0:
            return

        default_syms = list(DEFAULT_WATCHLIST)
        for tmpl in DEFAULT_STRATEGY_TEMPLATES:
            strat = OptionsStrategy(
                user_id=user.id,
                name=str(tmpl["name"]),
                strategy_kind=tmpl["strategy_kind"],
                description=str(tmpl["description"]),
                timeframe=str(tmpl["timeframe"]),
                enabled_paper=False,
                enabled_live=False,
                is_experimental=False,
                active_version=1,
                underlyings=default_syms,
                risk_overrides={},
            )
            self.db.add(strat)
            await self.db.flush()
            self.db.add(
                OptionsStrategyVersion(
                    user_id=user.id,
                    strategy_id=strat.id,
                    version=1,
                    parameters=dict(tmpl["parameters"]),
                    entry_rules=dict(tmpl["entry_rules"]),
                    exit_rules=dict(tmpl["exit_rules"]),
                    backtest_config={"min_dte": 14, "max_dte": 30, "slippage_bps": 25},
                    notes="Initial built-in v1 configuration",
                )
            )
        await self.db.commit()

    async def _get(self, user: User, strategy_id: uuid.UUID) -> OptionsStrategy:
        strat = await self.db.get(OptionsStrategy, strategy_id)
        if strat is None or strat.user_id != user.id:
            raise AppError(404, "strategy_not_found", "Options strategy not found.")
        return strat

    async def _active_version(self, strat: OptionsStrategy) -> OptionsStrategyVersion:
        ver = (
            await self.db.execute(
                select(OptionsStrategyVersion).where(
                    OptionsStrategyVersion.strategy_id == strat.id,
                    OptionsStrategyVersion.version == strat.active_version,
                )
            )
        ).scalar_one_or_none()
        if ver is None:
            raise AppError(500, "strategy_version_missing", "Active strategy version row missing.")
        return ver

    async def _metrics_for(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID
    ) -> StrategyPerformanceMetrics:
        sig_count = (
            await self.db.execute(
                select(func.count())
                .select_from(OptionsSignal)
                .where(
                    OptionsSignal.user_id == user_id,
                    OptionsSignal.strategy_id == strategy_id,
                )
            )
        ).scalar_one()
        trades = list(
            (
                await self.db.execute(
                    select(OptionsTrade).where(
                        OptionsTrade.user_id == user_id,
                        OptionsTrade.strategy_id == strategy_id,
                    )
                )
            ).scalars()
        )
        if not trades:
            return StrategyPerformanceMetrics(
                signals_count=sig_count,
                trades_count=0,
                win_rate=None,
                net_pnl=Decimal(0),
                profit_factor=None,
                avg_return_pct=None,
            )
        wins = sum(1 for t in trades if t.net_pnl > 0)
        win_rate = (Decimal(wins) / Decimal(len(trades))) * Decimal(100)
        net_pnl = sum((t.net_pnl for t in trades), Decimal(0))
        gross_win = sum((t.net_pnl for t in trades if t.net_pnl > 0), Decimal(0))
        gross_loss = abs(sum((t.net_pnl for t in trades if t.net_pnl < 0), Decimal(0)))
        pf = (gross_win / gross_loss) if gross_loss > 0 else None
        avg_ret = sum((t.return_pct for t in trades), Decimal(0)) / Decimal(len(trades))
        return StrategyPerformanceMetrics(
            signals_count=sig_count,
            trades_count=len(trades),
            win_rate=win_rate,
            net_pnl=net_pnl,
            profit_factor=pf,
            avg_return_pct=avg_ret,
        )

    async def list_strategies(self, user: User) -> list[StrategyView]:
        await self.ensure_builtin_strategies(user)
        rows = list(
            (
                await self.db.execute(
                    select(OptionsStrategy)
                    .where(OptionsStrategy.user_id == user.id)
                    .order_by(OptionsStrategy.created_at.asc())
                )
            ).scalars()
        )
        out: list[StrategyView] = []
        for s in rows:
            ver = await self._active_version(s)
            met = await self._metrics_for(user.id, s.id)
            out.append(StrategyView(strategy=s, active_version_row=ver, metrics=met))
        return out

    async def create_strategy(
        self,
        user: User,
        *,
        name: str,
        strategy_kind: OptionsStrategyKind,
        description: str = "",
        timeframe: str = "5m",
        underlyings: list[str] | None = None,
        parameters: dict[str, Any] | None = None,
        entry_rules: dict[str, Any] | None = None,
        exit_rules: dict[str, Any] | None = None,
        risk_overrides: dict[str, Any] | None = None,
        backtest_config: dict[str, Any] | None = None,
        is_experimental: bool = True,
    ) -> StrategyView:
        await self.ensure_builtin_strategies(user)
        clean_name = name.strip()
        if not clean_name:
            raise AppError(422, "invalid_strategy_name", "Strategy name is required.")
        if timeframe not in ALLOWED_TIMEFRAMES:
            raise AppError(
                422,
                "invalid_timeframe",
                f"Unsupported timeframe '{timeframe}'. Allowed: 1m, 5m, 15m.",
            )
        dup = (
            await self.db.execute(
                select(OptionsStrategy).where(
                    OptionsStrategy.user_id == user.id,
                    OptionsStrategy.name == clean_name,
                )
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise AppError(
                409, "duplicate_strategy_name", f"Strategy '{clean_name}' already exists."
            )

        syms = normalize_symbols(underlyings or list(DEFAULT_WATCHLIST))
        strat = OptionsStrategy(
            user_id=user.id,
            name=clean_name,
            strategy_kind=strategy_kind,
            description=description.strip()[:512],
            timeframe=timeframe,
            enabled_paper=False,
            enabled_live=False,
            is_experimental=is_experimental,
            active_version=1,
            underlyings=syms,
            risk_overrides=dict(risk_overrides or {}),
        )
        self.db.add(strat)
        await self.db.flush()

        ver = OptionsStrategyVersion(
            user_id=user.id,
            strategy_id=strat.id,
            version=1,
            parameters=dict(parameters or {}),
            entry_rules=dict(entry_rules or {}),
            exit_rules=dict(
                exit_rules
                or {
                    "profit_target_pct": "25",
                    "stop_threshold_pct": "30",
                    "use_underlying_invalidation": True,
                    "max_hold_minutes": 120,
                }
            ),
            backtest_config=dict(
                backtest_config or {"min_dte": 14, "max_dte": 30, "slippage_bps": 25}
            ),
            notes="Created v1",
        )
        self.db.add(ver)
        record_audit(
            self.db,
            action="options.strategy.create",
            user_id=user.id,
            entity_type="options_strategy",
            entity_id=strat.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={"name": clean_name, "kind": strategy_kind.value},
        )
        await self.db.commit()
        await self.db.refresh(strat)
        return StrategyView(
            strategy=strat,
            active_version_row=ver,
            metrics=await self._metrics_for(user.id, strat.id),
        )

    async def update_strategy(
        self,
        user: User,
        strategy_id: uuid.UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        timeframe: str | None = None,
        underlyings: list[str] | None = None,
        risk_overrides: dict[str, Any] | None = None,
        parameters: dict[str, Any] | None = None,
        entry_rules: dict[str, Any] | None = None,
        exit_rules: dict[str, Any] | None = None,
        backtest_config: dict[str, Any] | None = None,
        notes: str | None = None,
    ) -> StrategyView:
        strat = await self._get(user, strategy_id)
        cur_ver = await self._active_version(strat)

        if name is not None and name.strip() and name.strip() != strat.name:
            strat.name = name.strip()[:120]
        if description is not None:
            strat.description = description.strip()[:512]
        if timeframe is not None:
            if timeframe not in ALLOWED_TIMEFRAMES:
                raise AppError(422, "invalid_timeframe", "Allowed timeframes: 1m, 5m, 15m.")
            strat.timeframe = timeframe
        if underlyings is not None:
            strat.underlyings = normalize_symbols(underlyings)
        if risk_overrides is not None:
            strat.risk_overrides = dict(risk_overrides)

        new_ver_num = strat.active_version + 1
        new_ver = OptionsStrategyVersion(
            user_id=user.id,
            strategy_id=strat.id,
            version=new_ver_num,
            parameters=dict(parameters if parameters is not None else cur_ver.parameters),
            entry_rules=dict(entry_rules if entry_rules is not None else cur_ver.entry_rules),
            exit_rules=dict(exit_rules if exit_rules is not None else cur_ver.exit_rules),
            backtest_config=dict(
                backtest_config if backtest_config is not None else cur_ver.backtest_config
            ),
            notes=(notes or f"Updated to v{new_ver_num}")[:255],
        )
        self.db.add(new_ver)
        strat.active_version = new_ver_num
        await self.db.commit()
        await self.db.refresh(strat)
        return StrategyView(
            strategy=strat,
            active_version_row=new_ver,
            metrics=await self._metrics_for(user.id, strat.id),
        )

    async def clone_strategy(
        self, user: User, strategy_id: uuid.UUID, *, new_name: str | None = None
    ) -> StrategyView:
        src = await self._get(user, strategy_id)
        ver = await self._active_version(src)
        target_name = (new_name or f"{src.name} (Clone)").strip()[:120]
        return await self.create_strategy(
            user,
            name=target_name,
            strategy_kind=src.strategy_kind,
            description=src.description,
            timeframe=src.timeframe,
            underlyings=list(src.underlyings),
            parameters=dict(ver.parameters),
            entry_rules=dict(ver.entry_rules),
            exit_rules=dict(ver.exit_rules),
            risk_overrides=dict(src.risk_overrides),
            backtest_config=dict(ver.backtest_config),
            is_experimental=True,  # Clones always start experimental & disabled!
        )

    async def set_enabled(
        self,
        user: User,
        strategy_id: uuid.UUID,
        *,
        mode: OptionsTradingMode,
        enabled: bool,
        confirmed_live: bool = False,
    ) -> StrategyView:
        strat = await self._get(user, strategy_id)
        if mode is OptionsTradingMode.PAPER:
            strat.enabled_paper = enabled
        else:
            if enabled:
                if strat.is_experimental:
                    raise AppError(
                        409,
                        "experimental_strategy_live_blocked",
                        "Experimental options strategies cannot be deployed to live trading (§5). "
                        "Validate in Paper/Backtesting and promote from experimental first.",
                    )
                if not confirmed_live:
                    raise AppError(
                        400,
                        "live_confirmation_required",
                        "Explicit user confirmation is required to enable live strategy execution.",
                    )
                if not self.server_live_enabled:
                    raise AppError(
                        409,
                        "server_live_disabled",
                        "Server flag SCALPER_OPTIONS_LIVE_TRADING_ENABLED is disabled.",
                    )
                acct = (
                    await self.db.execute(
                        select(OptionsBrokerageAccount).where(
                            OptionsBrokerageAccount.user_id == user.id,
                            OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE,
                            OptionsBrokerageAccount.live_enabled.is_(True),
                        )
                    )
                ).scalar_one_or_none()
                if acct is None:
                    raise AppError(
                        409,
                        "no_live_brokerage_account",
                        "No live-authorized options brokerage account is active.",
                    )
            strat.enabled_live = enabled

        record_audit(
            self.db,
            action=f"options.strategy.{'enable' if enabled else 'disable'}",
            user_id=user.id,
            entity_type="options_strategy",
            entity_id=strat.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={"mode": mode.value, "enabled": enabled},
        )
        await self.db.commit()
        await self.db.refresh(strat)
        return StrategyView(
            strategy=strat,
            active_version_row=await self._active_version(strat),
            metrics=await self._metrics_for(user.id, strat.id),
        )

    async def promote_from_experimental(self, user: User, strategy_id: uuid.UUID) -> StrategyView:
        """Mark an experimental strategy validated (does NOT automatically enable live trading!)."""
        strat = await self._get(user, strategy_id)
        strat.is_experimental = False
        record_audit(
            self.db,
            action="options.strategy.promote_validated",
            user_id=user.id,
            entity_type="options_strategy",
            entity_id=strat.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={"enabled_live": strat.enabled_live},
        )
        await self.db.commit()
        await self.db.refresh(strat)
        return StrategyView(
            strategy=strat,
            active_version_row=await self._active_version(strat),
            metrics=await self._metrics_for(user.id, strat.id),
        )

    async def promote_tournament_variant_to_paper(
        self,
        user: User,
        strategy_id: uuid.UUID,
        *,
        variant_label: str,
        parameters: dict[str, Any],
        exit_rules: dict[str, Any],
        underlyings: list[str] | None = None,
    ) -> StrategyView:
        """Create a new immutable strategy version from a walk-forward tournament variant and
        enable it in PAPER mode only (`enabled_live` is NEVER auto-enabled, §5)."""
        strat = await self._get(user, strategy_id)
        cur_ver = await self._active_version(strat)
        if underlyings:
            strat.underlyings = normalize_symbols(underlyings)

        new_ver_num = strat.active_version + 1
        note = f"Promoted to PAPER from walk-forward tournament ({variant_label})"[:255]
        new_ver = OptionsStrategyVersion(
            user_id=user.id,
            strategy_id=strat.id,
            version=new_ver_num,
            parameters=dict(parameters),
            entry_rules=dict(cur_ver.entry_rules),
            exit_rules=dict(exit_rules),
            backtest_config=dict(cur_ver.backtest_config),
            notes=note,
        )
        self.db.add(new_ver)
        strat.active_version = new_ver_num
        strat.enabled_paper = True
        # Strict §5 invariant: never auto-deploy tournament promotions into live trading!
        if strat.is_experimental:
            strat.enabled_live = False

        record_audit(
            self.db,
            action="options.strategy.promote_paper_tournament",
            user_id=user.id,
            entity_type="options_strategy",
            entity_id=strat.id,
            ip_address=self.ip,
            request_id=self.request_id,
            details={
                "variant_label": variant_label,
                "new_version": new_ver_num,
                "enabled_paper": True,
                "enabled_live": strat.enabled_live,
            },
        )
        await self.db.commit()
        await self.db.refresh(strat)
        return StrategyView(
            strategy=strat,
            active_version_row=new_ver,
            metrics=await self._metrics_for(user.id, strat.id),
        )

    async def list_versions(
        self, user: User, strategy_id: uuid.UUID
    ) -> list[OptionsStrategyVersion]:
        strat = await self._get(user, strategy_id)
        return list(
            (
                await self.db.execute(
                    select(OptionsStrategyVersion)
                    .where(OptionsStrategyVersion.strategy_id == strat.id)
                    .order_by(OptionsStrategyVersion.version.desc())
                )
            ).scalars()
        )

    async def evaluate_strategy_now(
        self,
        user: User,
        strategy_id: uuid.UUID,
        *,
        persist_signals: bool = True,
    ) -> list[OptionsSignal]:
        strat = await self._get(user, strategy_id)
        ver = await self._active_version(strat)
        prof = await self.config.get_default_profile(user)
        emitted: list[OptionsSignal] = []

        for sym in strat.underlyings:
            bars = self.cache.get_bars(str(sym), strat.timeframe) or self.cache.get_bars(
                str(sym), "5m"
            )
            cand = evaluate_strategy_bars(
                strat.strategy_kind,
                str(sym),
                bars,
                ver.parameters,
                timezone=prof.timezone,
            )
            if cand is None:
                continue
            sig = OptionsSignal(
                user_id=user.id,
                strategy_id=strat.id,
                strategy_version=ver.version,
                underlying_symbol=cand.underlying_symbol,
                direction=cand.direction,
                occ_symbol=None,
                signal_quality=cand.signal_quality,
                underlying_price=cand.underlying_price,
                rationale={
                    **cand.rationale,
                    "indicators": cand.indicators,
                    "invalidation_price": (
                        str(cand.invalidation_price) if cand.invalidation_price else None
                    ),
                },
            )
            if persist_signals:
                self.db.add(sig)
            emitted.append(sig)

        if persist_signals and emitted:
            await self.db.commit()
            for s in emitted:
                await self.db.refresh(s)
        return emitted

    async def list_signals(self, user: User, *, limit: int = 50) -> list[OptionsSignal]:
        return list(
            (
                await self.db.execute(
                    select(OptionsSignal)
                    .where(OptionsSignal.user_id == user.id)
                    .order_by(OptionsSignal.created_at.desc())
                    .limit(min(200, max(1, limit)))
                )
            ).scalars()
        )

    async def summarize_signal_diagnostics(self, user: User, *, limit: int = 200) -> dict[str, Any]:
        sigs = list(
            (
                await self.db.execute(
                    select(OptionsSignal)
                    .where(OptionsSignal.user_id == user.id)
                    .order_by(OptionsSignal.created_at.desc())
                    .limit(min(500, max(1, limit)))
                )
            ).scalars()
        )
        outcomes: dict[str, int] = {}
        ml_statuses: dict[str, int] = {}
        rejection_reasons: dict[str, int] = {}
        by_underlying: dict[str, dict[str, int]] = {}

        for s in sigs:
            rat = s.rationale if isinstance(s.rationale, dict) else {}
            outcome = str(rat.get("outcome") or "manual_scan")
            outcomes[outcome] = outcomes.get(outcome, 0) + 1

            ml_st = str(rat.get("ml_status") or "not_deployed")
            ml_statuses[ml_st] = ml_statuses.get(ml_st, 0) + 1

            u_bucket = by_underlying.setdefault(s.underlying_symbol, {})
            u_bucket[outcome] = u_bucket.get(outcome, 0) + 1

            rej_map = rat.get("rejection_counts")
            if isinstance(rej_map, dict):
                for r_key, r_cnt in rej_map.items():
                    try:
                        cnt_i = int(r_cnt)
                    except (TypeError, ValueError):
                        cnt_i = 1
                    if cnt_i > 0:
                        k = str(r_key)
                        rejection_reasons[k] = rejection_reasons.get(k, 0) + cnt_i

            raw_reasons = rat.get("reasons")
            if isinstance(raw_reasons, list):
                for r_txt in raw_reasons:
                    k = str(r_txt).split(":")[0].strip()[:64]
                    if k:
                        rejection_reasons[k] = rejection_reasons.get(k, 0) + 1

            pf_block = rat.get("portfolio_block_reason")
            if pf_block:
                k = str(pf_block).split("(")[0].strip()[:64]
                if k:
                    rejection_reasons[k] = rejection_reasons.get(k, 0) + 1

        sorted_rejections = dict(
            sorted(rejection_reasons.items(), key=lambda kv: kv[1], reverse=True)[:12]
        )
        sorted_outcomes = dict(sorted(outcomes.items(), key=lambda kv: kv[1], reverse=True))
        return {
            "evaluated_signals": len(sigs),
            "outcomes": sorted_outcomes,
            "ml_statuses": ml_statuses,
            "top_rejection_reasons": sorted_rejections,
            "by_underlying": by_underlying,
        }
