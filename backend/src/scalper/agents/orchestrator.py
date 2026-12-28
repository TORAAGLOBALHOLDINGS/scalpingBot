"""Versioned 5-Agent Orchestrator with event-driven throttling, deduplication,
per-agent daily USD spend caps, and deterministic risk gating.

Supported Agent Types:
1. ``gold_day_trading``     — XAU/USD multi-timeframe day trading & scalping proposals
2. ``options_trading``      — Isolated Options contract evaluations (respects ContractSelector)
3. ``market_intelligence``  — Regime, session, volatility, and structural market commentary
4. ``strategy_evaluation``  — Evaluates deterministic strategy signals vs macro/HTF alignment
5. ``trade_review``         — Post-trade evaluation (advisory only; never auto-mutates live params)
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.agents.context_builder import ALL_GOLD_SETUPS, MarketContextBuilder
from scalper.agents.options_bridge import OptionsContextProvider, validate_options_proposal
from scalper.agents.risk_validator import AgentTradeRiskValidator
from scalper.ai_providers.base import (
    AIProvider,
    AIProviderBudgetExceededError,
    AIProviderError,
    ProviderCallResult,
    sanitize_provider_message,
)
from scalper.ai_providers.schemas import (
    MarketAnalysisOutput,
    MarketRegimeLabel,
    OptionsContext,
    OptionsDecisionOutput,
    TradeDecisionOutput,
    TradeReviewContext,
    TradeReviewOutput,
)
from scalper.ai_providers.service import AIProviderService
from scalper.core.audit import record_audit
from scalper.core.logging import get_logger
from scalper.db.models import Bot, Trade
from scalper.db.models.ai_agents import (
    AIAgent,
    AIAgentRun,
    AIAgentVersion,
    AITradeDecision,
    AITradeReview,
    AIUsageRecord,
)
from scalper.db.models.identity import User
from scalper.indicators.market_structure import SUPPORTED_GOLD_TIMEFRAMES
from scalper.marketdata.models import Candle
from scalper.options.domain.enums import OptionRight

log = get_logger("agents.orchestrator")

AGENT_TYPES: tuple[str, ...] = (
    "gold_day_trading",
    "options_trading",
    "market_intelligence",
    "strategy_evaluation",
    "trade_review",
)

OPERATING_MODES: tuple[str, ...] = (
    "analysis_only",
    "paper",
    "live",
)

TRIGGER_TYPES: tuple[str, ...] = (
    "manual",
    "candle_close",
    "strategy_signal",
    "breakout",
    "volatility_change",
    "regime_change",
    "economic_event",
    "position_review",
    "post_trade",
)

DEFAULT_SYSTEM_PROMPTS: dict[str, str] = {
    "gold_day_trading": (
        "You are the Spot Gold (XAU/USD) Intraday & Scalping Agent. Evaluate multi-timeframe "
        "market structure (BOS, CHoCH, liquidity sweeps, supply/demand zones), London/NY session "
        "liquidity, spread bps, and programmatic indicators (EMA 9/21/50, VWAP, RSI, MACD, ADX, "
        "ATR, Bollinger Bands). Propose BUY or SELL only when higher-timeframe bias, spread, and "
        "a minimum 1.5x reward-to-risk geometry align; otherwise output NO_TRADE."
    ),
    "options_trading": (
        "You are the Single-Leg Options Day Trading Agent. Evaluate ONLY the deterministically "
        "pre-filtered eligible_contracts list alongside underlying price action, Greeks, IV, "
        "DTE, bid-ask spread, and settled cash / buying power. Never invent contract IDs or "
        "override affordability rules; if eligible_contracts is empty or unfavorable, return "
        "NO_TRADE."
    ),
    "market_intelligence": (
        "You are the Institutional Market Intelligence Agent. Classify the 10-state market "
        "regime, key structural support/resistance pivots, volatility state, and session/macro "
        "risks strictly from supplied numerical data without fabricating economic events."
    ),
    "strategy_evaluation": (
        "You are the Quantitative Strategy Evaluation Agent. Assess how active deterministic "
        "strategy signals align or conflict with the current market regime, spread environment, "
        "and higher-timeframe structure, flagging false-breakout or chop hazards."
    ),
    "trade_review": (
        "You are the Post-Trade Review & Coaching Agent. Evaluate completed trade execution, "
        "entry validity, regime accuracy, stop/exit discipline, MFE/MAE, and slippage to produce "
        "actionable research observations without modifying live strategy parameters."
    ),
}


@dataclass(frozen=True, slots=True)
class AgentRunOutcome:
    run: AIAgentRun
    decision: AITradeDecision | None = None
    review: AITradeReview | None = None


class AgentThrottledError(RuntimeError):
    """Raised when an automated trigger fires inside the agent's configured cooldown window."""


class AgentOrchestrator:
    """Manages versioned ``AIAgent`` configurations and executes event-driven AI analyses."""

    def __init__(
        self,
        db: AsyncSession,
        provider_service: AIProviderService,
        *,
        live_trading_enabled: bool = False,
        options_live_trading_enabled: bool = False,
    ) -> None:
        self.db = db
        self.provider_service = provider_service
        self.context_builder = MarketContextBuilder(db)
        self.risk_validator = AgentTradeRiskValidator(db)
        self.live_trading_enabled = live_trading_enabled
        self.options_live_trading_enabled = options_live_trading_enabled
        # Injected by the API layer when an Options brokerage + ContractSelector is available.
        self.options_context_provider: OptionsContextProvider | None = None

    def _validate_provider_model_compatibility(self, provider: str, model: str) -> None:
        clean_prov = provider.lower().strip()
        clean_model = model.strip()
        if not clean_model:
            raise ValueError("model cannot be empty.")
        low_m = clean_model.lower()
        openai_prefixes = ("gpt-", "chatgpt-", "o1-", "o1_", "o3-", "o3_", "o4-", "o4_")
        if clean_prov == "gemini" and (
            low_m.startswith(openai_prefixes) or low_m in {"o1", "o3", "o4"}
        ):
            raise ValueError(
                f"Model {clean_model!r} is an OpenAI model and cannot be used with provider "
                "'gemini'. Select a Gemini model such as 'gemini-2.5-flash'."
            )
        if clean_prov == "openai" and low_m.startswith(("gemini-", "models/gemini-")):
            raise ValueError(
                f"Model {clean_model!r} is a Google Gemini model and cannot be used with provider "
                "'openai'. Select an OpenAI model such as 'gpt-4.1-mini'."
            )

    def _validate_agent_fields(
        self,
        *,
        agent_type: str,
        operating_mode: str,
        provider: str,
        model: str,
        analysis_frequency_seconds: int,
        max_daily_budget_usd: Decimal,
        live_confirmed: bool = False,
    ) -> None:
        if agent_type not in AGENT_TYPES:
            raise ValueError(f"Unsupported agent_type {agent_type!r}. Expected {AGENT_TYPES}")
        if operating_mode not in OPERATING_MODES:
            raise ValueError(
                f"Unsupported operating_mode {operating_mode!r}. Expected {OPERATING_MODES}"
            )
        self.provider_service._validate_provider_name(provider)
        self._validate_provider_model_compatibility(provider, model)
        if analysis_frequency_seconds < 15 or analysis_frequency_seconds > 86400:
            raise ValueError("analysis_frequency_seconds must be between 15 and 86400.")
        if max_daily_budget_usd < Decimal(0):
            raise ValueError("max_daily_budget_usd must be non-negative.")
        if operating_mode == "live":
            if not live_confirmed:
                raise ValueError(
                    "Live operating mode requires explicit user confirmation (live_confirmed=true)."
                )
            gate_open = (
                self.options_live_trading_enabled
                if agent_type == "options_trading"
                else self.live_trading_enabled
            )
            if not gate_open:
                flag_name = (
                    "SCALPER_OPTIONS_LIVE_TRADING_ENABLED"
                    if agent_type == "options_trading"
                    else "SCALPER_LIVE_TRADING_ENABLED"
                )
                raise ValueError(
                    f"Live operating mode is disabled on the server ({flag_name}=false). "
                    "Use 'analysis_only' or 'paper' mode."
                )

    def _snapshot_version(
        self,
        agent: AIAgent,
        *,
        change_note: str,
    ) -> AIAgentVersion:
        ver = AIAgentVersion(
            agent_id=agent.id,
            user_id=agent.user_id,
            version=agent.active_version,
            provider=agent.provider,
            model=agent.model,
            operating_mode=agent.operating_mode,
            system_prompt=agent.system_prompt,
            config_snapshot={
                "supported_instruments": list(agent.supported_instruments),
                "supported_timeframes": list(agent.supported_timeframes),
                "analysis_frequency_seconds": agent.analysis_frequency_seconds,
                "strategy_config": dict(agent.strategy_config),
                "risk_config": dict(agent.risk_config),
                "max_daily_budget_usd": str(agent.max_daily_budget_usd),
            },
            change_note=change_note[:256],
        )
        self.db.add(ver)
        return ver

    async def list_agents(self, user: User, *, agent_type: str | None = None) -> list[AIAgent]:
        stmt = select(AIAgent).where(AIAgent.user_id == user.id).order_by(AIAgent.created_at.asc())
        if agent_type:
            stmt = stmt.where(AIAgent.agent_type == agent_type)
        return list((await self.db.execute(stmt)).scalars())

    async def get_agent(self, user: User, agent_id: uuid.UUID) -> AIAgent:
        row = (
            await self.db.execute(
                select(AIAgent).where(AIAgent.id == agent_id, AIAgent.user_id == user.id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError("AI Trading Agent not found")
        return row

    async def create_agent(
        self,
        user: User,
        *,
        name: str,
        agent_type: str,
        provider: str,
        model: str,
        operating_mode: str = "analysis_only",
        description: str | None = None,
        system_prompt: str | None = None,
        supported_instruments: list[str] | None = None,
        supported_timeframes: list[str] | None = None,
        analysis_frequency_seconds: int = 300,
        strategy_config: dict[str, Any] | None = None,
        risk_config: dict[str, Any] | None = None,
        max_daily_budget_usd: Decimal = Decimal("2.00"),
        enabled: bool = False,
        live_confirmed: bool = False,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIAgent:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Agent name cannot be empty.")
        self._validate_agent_fields(
            agent_type=agent_type,
            operating_mode=operating_mode,
            provider=provider,
            model=model,
            analysis_frequency_seconds=analysis_frequency_seconds,
            max_daily_budget_usd=max_daily_budget_usd,
            live_confirmed=live_confirmed,
        )

        dup = (
            await self.db.execute(
                select(AIAgent.id).where(AIAgent.user_id == user.id, AIAgent.name == clean_name)
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise ValueError(f"An AI agent named {clean_name!r} already exists.")

        default_instruments = (
            ["SPY", "QQQ", "IWM", "GLD", "SLV"] if agent_type == "options_trading" else ["XAU/USD"]
        )
        default_tfs = ["5m", "15m", "1h"] if agent_type != "trade_review" else ["5m"]
        prompt = (
            system_prompt.strip()
            if system_prompt and system_prompt.strip()
            else DEFAULT_SYSTEM_PROMPTS[agent_type]
        )
        default_strat = (
            {"enabled_strategies": list(ALL_GOLD_SETUPS), "higher_timeframes": ["15m", "1h", "4h"]}
            if agent_type == "gold_day_trading"
            else {}
        )

        agent = AIAgent(
            user_id=user.id,
            name=clean_name,
            agent_type=agent_type,
            description=description.strip() if description else None,
            enabled=enabled,
            operating_mode=operating_mode,
            provider=provider.lower().strip(),
            model=model.strip(),
            system_prompt=prompt,
            supported_instruments=[
                s.strip().upper() for s in (supported_instruments or default_instruments)
            ],
            supported_timeframes=[
                tf
                for tf in (supported_timeframes or default_tfs)
                if tf in SUPPORTED_GOLD_TIMEFRAMES
            ]
            or ["5m"],
            analysis_frequency_seconds=analysis_frequency_seconds,
            strategy_config=dict(strategy_config if strategy_config is not None else default_strat),
            risk_config=dict(risk_config or {}),
            max_daily_budget_usd=max_daily_budget_usd,
            active_version=1,
            performance_summary={"runs": 0, "proposals": 0, "risk_approved": 0},
        )
        self.db.add(agent)
        await self.db.flush()
        self._snapshot_version(agent, change_note="initial creation")
        record_audit(
            self.db,
            action="ai_agent_created",
            user_id=user.id,
            entity_type="ai_agent",
            entity_id=agent.id,
            ip_address=ip_address,
            request_id=request_id,
            details={
                "name": agent.name,
                "agent_type": agent.agent_type,
                "operating_mode": agent.operating_mode,
                "provider": agent.provider,
                "model": agent.model,
            },
        )
        await self.db.flush()
        return agent

    async def update_agent(
        self,
        user: User,
        agent_id: uuid.UUID,
        updates: dict[str, Any],
        *,
        change_note: str = "configuration updated",
        live_confirmed: bool = False,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIAgent:
        agent = await self.get_agent(user, agent_id)
        new_mode = str(updates.get("operating_mode") or agent.operating_mode)
        new_prov = str(updates.get("provider") or agent.provider).lower().strip()
        new_model = (
            str(updates["model"]).strip()
            if "model" in updates and updates["model"] is not None
            else agent.model
        )
        raw_freq = updates.get("analysis_frequency_seconds")
        new_freq = int(raw_freq) if raw_freq is not None else agent.analysis_frequency_seconds
        new_budget = (
            Decimal(str(updates["max_daily_budget_usd"]))
            if updates.get("max_daily_budget_usd") is not None
            else agent.max_daily_budget_usd
        )

        # Never automatically promote to live without explicit confirmation.
        effective_live_confirm = live_confirmed or (
            agent.operating_mode == "live" and new_mode == "live"
        )
        self._validate_agent_fields(
            agent_type=agent.agent_type,
            operating_mode=new_mode,
            provider=new_prov,
            model=new_model,
            analysis_frequency_seconds=new_freq,
            max_daily_budget_usd=new_budget,
            live_confirmed=effective_live_confirm,
        )

        if "name" in updates and updates["name"] is not None:
            nm = str(updates["name"]).strip()
            if not nm:
                raise ValueError("Agent name cannot be empty.")
            if nm != agent.name:
                dup = (
                    await self.db.execute(
                        select(AIAgent.id).where(AIAgent.user_id == user.id, AIAgent.name == nm)
                    )
                ).scalar_one_or_none()
                if dup is not None:
                    raise ValueError(f"An AI agent named {nm!r} already exists.")
                agent.name = nm
        if "description" in updates:
            agent.description = (
                str(updates["description"]).strip() if updates["description"] else None
            )
        if "operating_mode" in updates and updates["operating_mode"] is not None:
            agent.operating_mode = new_mode
        if "provider" in updates and updates["provider"] is not None:
            agent.provider = new_prov
        if "model" in updates and updates["model"] is not None:
            m = str(updates["model"]).strip()
            if not m:
                raise ValueError("model cannot be empty.")
            agent.model = m
        if "system_prompt" in updates and updates["system_prompt"] is not None:
            sp = str(updates["system_prompt"]).strip()
            if not sp:
                raise ValueError("system_prompt cannot be empty.")
            agent.system_prompt = sp
        if "supported_instruments" in updates and updates["supported_instruments"] is not None:
            agent.supported_instruments = [
                str(s).strip().upper() for s in updates["supported_instruments"] if str(s).strip()
            ]
        if "supported_timeframes" in updates and updates["supported_timeframes"] is not None:
            valid_tfs = [
                str(tf)
                for tf in updates["supported_timeframes"]
                if str(tf) in SUPPORTED_GOLD_TIMEFRAMES
            ]
            if not valid_tfs:
                raise ValueError(
                    f"Select at least one valid timeframe in {SUPPORTED_GOLD_TIMEFRAMES}"
                )
            agent.supported_timeframes = valid_tfs
        agent.analysis_frequency_seconds = new_freq
        agent.max_daily_budget_usd = new_budget
        if "strategy_config" in updates and updates["strategy_config"] is not None:
            agent.strategy_config = dict(updates["strategy_config"])
        if "risk_config" in updates and updates["risk_config"] is not None:
            agent.risk_config = dict(updates["risk_config"])
        if "enabled" in updates and updates["enabled"] is not None:
            agent.enabled = bool(updates["enabled"])

        agent.active_version += 1
        self._snapshot_version(agent, change_note=change_note)
        record_audit(
            self.db,
            action="ai_agent_updated",
            user_id=user.id,
            entity_type="ai_agent",
            entity_id=agent.id,
            ip_address=ip_address,
            request_id=request_id,
            details={
                "version": agent.active_version,
                "operating_mode": agent.operating_mode,
                "provider": agent.provider,
                "model": agent.model,
            },
        )
        await self.db.flush()
        return agent

    async def duplicate_agent(
        self,
        user: User,
        agent_id: uuid.UUID,
        *,
        new_name: str | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIAgent:
        src = await self.get_agent(user, agent_id)
        base_name = new_name.strip() if new_name and new_name.strip() else f"{src.name} (Copy)"
        # Duplicated agents ALWAYS start disabled and never inherit live mode automatically.
        safe_mode = "paper" if src.operating_mode == "live" else src.operating_mode
        return await self.create_agent(
            user,
            name=base_name,
            agent_type=src.agent_type,
            provider=src.provider,
            model=src.model,
            operating_mode=safe_mode,
            description=src.description,
            system_prompt=src.system_prompt,
            supported_instruments=[str(x) for x in src.supported_instruments],
            supported_timeframes=[str(x) for x in src.supported_timeframes],
            analysis_frequency_seconds=src.analysis_frequency_seconds,
            strategy_config=dict(src.strategy_config),
            risk_config=dict(src.risk_config),
            max_daily_budget_usd=src.max_daily_budget_usd,
            enabled=False,
            ip_address=ip_address,
            request_id=request_id,
        )

    async def set_enabled(
        self,
        user: User,
        agent_id: uuid.UUID,
        *,
        enabled: bool,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIAgent:
        agent = await self.get_agent(user, agent_id)
        if enabled and agent.operating_mode == "live":
            gate_open = (
                self.options_live_trading_enabled
                if agent.agent_type == "options_trading"
                else self.live_trading_enabled
            )
            if not gate_open:
                raise ValueError(
                    "Cannot enable a live-mode agent while server live-trading gate is false."
                )
        agent.enabled = enabled
        record_audit(
            self.db,
            action="ai_agent_enabled" if enabled else "ai_agent_disabled",
            user_id=user.id,
            entity_type="ai_agent",
            entity_id=agent.id,
            ip_address=ip_address,
            request_id=request_id,
            details={"enabled": enabled, "operating_mode": agent.operating_mode},
        )
        await self.db.flush()
        return agent

    async def delete_agent(
        self,
        user: User,
        agent_id: uuid.UUID,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> None:
        agent = await self.get_agent(user, agent_id)
        name = agent.name
        await self.db.delete(agent)
        record_audit(
            self.db,
            action="ai_agent_deleted",
            user_id=user.id,
            entity_type="ai_agent",
            entity_id=agent_id,
            ip_address=ip_address,
            request_id=request_id,
            details={"name": name},
        )
        await self.db.flush()

    async def list_agent_runs(
        self, user: User, agent_id: uuid.UUID, *, limit: int = 30
    ) -> list[AIAgentRun]:
        await self.get_agent(user, agent_id)
        return list(
            (
                await self.db.execute(
                    select(AIAgentRun)
                    .where(AIAgentRun.agent_id == agent_id, AIAgentRun.user_id == user.id)
                    .order_by(desc(AIAgentRun.created_at))
                    .limit(limit)
                )
            ).scalars()
        )

    async def list_agent_versions(self, user: User, agent_id: uuid.UUID) -> list[AIAgentVersion]:
        await self.get_agent(user, agent_id)
        return list(
            (
                await self.db.execute(
                    select(AIAgentVersion)
                    .where(
                        AIAgentVersion.agent_id == agent_id,
                        AIAgentVersion.user_id == user.id,
                    )
                    .order_by(desc(AIAgentVersion.version))
                )
            ).scalars()
        )

    async def _enforce_agent_budget_and_cooldown(
        self,
        user: User,
        agent: AIAgent,
        *,
        trigger_type: str,
        now: datetime,
    ) -> None:
        if trigger_type != "manual" and not agent.enabled:
            raise ValueError(
                f"Agent {agent.name!r} is disabled for automated trigger {trigger_type!r}."
            )

        if (
            trigger_type != "manual"
            and agent.last_run_at is not None
            and (now - agent.last_run_at.astimezone(UTC)).total_seconds()
            < agent.analysis_frequency_seconds
        ):
            raise AgentThrottledError(
                f"Agent {agent.name!r} ran recently; cooldown={agent.analysis_frequency_seconds}s."
            )

        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        spent_today = Decimal(
            str(
                (
                    await self.db.execute(
                        select(
                            func.coalesce(func.sum(AIUsageRecord.estimated_cost_usd), Decimal(0))
                        ).where(
                            AIUsageRecord.user_id == user.id,
                            AIUsageRecord.agent_id == agent.id,
                            AIUsageRecord.created_at >= day_start,
                        )
                    )
                ).scalar_one()
            )
        )
        if spent_today >= agent.max_daily_budget_usd:
            raise AIProviderBudgetExceededError(
                f"Agent {agent.name!r} reached its daily AI budget "
                f"(${agent.max_daily_budget_usd:.2f}; spent ${spent_today:.4f} today UTC).",
                provider=agent.provider,
            )

    async def run_agent_analysis(
        self,
        user: User,
        agent_id: uuid.UUID,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        trigger_type: str = "manual",
        candles_override: Sequence[Candle] | None = None,
        options_context_override: OptionsContext | None = None,
        desired_right: OptionRight | None = None,
        trade_review_override: TradeReviewContext | None = None,
        scheduled_events: Sequence[dict[str, Any]] | None = None,
        now: datetime | None = None,
    ) -> AgentRunOutcome:
        """Execute one event-driven or manual run for any of the 5 specialized agent types."""
        if trigger_type not in TRIGGER_TYPES:
            raise ValueError(f"Unsupported trigger_type {trigger_type!r}")
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        agent = await self.get_agent(user, agent_id)
        await self._enforce_agent_budget_and_cooldown(
            user, agent, trigger_type=trigger_type, now=ref_now
        )

        chosen_symbol = (
            symbol.strip().upper()
            if symbol and symbol.strip()
            else (
                str(agent.supported_instruments[0])
                if agent.supported_instruments
                else ("SPY" if agent.agent_type == "options_trading" else "XAU/USD")
            )
        )
        if chosen_symbol == "XAUUSD":
            chosen_symbol = "XAU/USD"
        chosen_tf = (
            timeframe
            if timeframe
            else (str(agent.supported_timeframes[0]) if agent.supported_timeframes else "5m")
        )

        if agent.agent_type == "gold_day_trading":
            return await self._run_gold_or_spot_agent(
                user,
                agent,
                symbol=chosen_symbol,
                timeframe=chosen_tf,
                trigger_type=trigger_type,
                candles_override=candles_override,
                scheduled_events=scheduled_events,
                now=ref_now,
            )
        if agent.agent_type in {"market_intelligence", "strategy_evaluation"}:
            return await self._run_market_or_strategy_agent(
                user,
                agent,
                symbol=chosen_symbol,
                timeframe=chosen_tf,
                trigger_type=trigger_type,
                candles_override=candles_override,
                scheduled_events=scheduled_events,
                now=ref_now,
            )
        if agent.agent_type == "options_trading":
            return await self._run_options_agent(
                user,
                agent,
                underlying=chosen_symbol,
                trigger_type=trigger_type,
                options_context_override=options_context_override,
                desired_right=desired_right,
                now=ref_now,
            )
        if agent.agent_type == "trade_review":
            return await self._run_trade_review_agent(
                user,
                agent,
                symbol=chosen_symbol,
                trigger_type=trigger_type,
                review_context_override=trade_review_override,
                now=ref_now,
            )
        raise ValueError(f"Unsupported agent_type {agent.agent_type!r}")

    async def _run_gold_or_spot_agent(
        self,
        user: User,
        agent: AIAgent,
        *,
        symbol: str,
        timeframe: str,
        trigger_type: str,
        candles_override: Sequence[Candle] | None,
        scheduled_events: Sequence[dict[str, Any]] | None,
        now: datetime,
    ) -> AgentRunOutcome:
        profile = self.risk_validator.build_effective_profile(user, agent.risk_config)
        enabled_setups = [
            str(s) for s in agent.strategy_config.get("enabled_strategies", ALL_GOLD_SETUPS)
        ]
        htfs = [str(x) for x in agent.strategy_config.get("higher_timeframes", ["15m", "1h", "4h"])]

        trade_ctx = await self.context_builder.build_trade_context(
            user,
            agent_identifier=str(agent.id),
            symbol=symbol,
            timeframe=timeframe,
            higher_timeframes=htfs,
            enabled_strategies=enabled_setups,
            risk_limits=profile.model_dump(mode="json"),
            operating_mode=agent.operating_mode,
            candles_override=candles_override,
            scheduled_events=scheduled_events,
            now=now,
        )

        async def _runner(
            prov: AIProvider, model: str, temp: float, max_tok: int
        ) -> ProviderCallResult[TradeDecisionOutput]:
            return await prov.evaluate_trade(
                trade_ctx,
                model=model,
                temperature=temp,
                max_output_tokens=max_tok,
                system_prompt=agent.system_prompt,
            )

        context_digest = {
            "spot_price": str(trade_ctx.market.spot_price),
            "spread_bps": str(trade_ctx.market.spread_bps),
            "session": trade_ctx.market.session,
            "market_regime": trade_ctx.market.market_structure.get("market_regime"),
            "triggered_setups": [
                s["strategy"] for s in trade_ctx.strategy_signals if s.get("triggered")
            ],
        }

        try:
            call_res = await self.provider_service.execute_with_policy(
                user,
                operation="agent_evaluate_trade",
                runner=_runner,
                preferred_provider=agent.provider,
                preferred_model=agent.model,
                agent_id=agent.id,
            )
        except AIProviderError as exc:
            # Provider failure MUST NEVER synthesize a trading signal.
            failed_run = AIAgentRun(
                agent_id=agent.id,
                user_id=user.id,
                agent_version=agent.active_version,
                trigger_type=trigger_type,
                symbol=symbol,
                timeframe=timeframe,
                provider=agent.provider,
                model=agent.model,
                status="failed",
                context_summary=context_digest,
                output_payload={},
                error_message=sanitize_provider_message(str(exc)),
            )
            self.db.add(failed_run)
            await self.db.flush()
            raise

        out = call_res.output
        ltf_candles = (
            list(candles_override)
            if candles_override is not None
            else await self.context_builder.load_candles_for_timeframe(
                symbol=symbol, timeframe=timeframe, limit=5, as_of=now
            )
        )
        quote = await self.context_builder.load_latest_quote(
            symbol=symbol,
            latest_candle=ltf_candles[-1] if ltf_candles else None,
            now=now,
        )
        assessment = await self.risk_validator.validate_spot_or_gold_decision(
            user,
            out,
            quote=quote,
            profile=profile,
            operating_mode=agent.operating_mode,
            economic_context=trade_ctx.market.economic_context,
            now=now,
        )

        run_row = AIAgentRun(
            agent_id=agent.id,
            user_id=user.id,
            agent_version=agent.active_version,
            trigger_type=trigger_type,
            symbol=symbol,
            timeframe=timeframe,
            provider=call_res.provider,
            model=call_res.model,
            status="succeeded",
            context_summary=context_digest,
            output_payload=out.model_dump(mode="json"),
            prompt_tokens=call_res.usage.prompt_tokens,
            completion_tokens=call_res.usage.completion_tokens,
            estimated_cost_usd=call_res.usage.estimated_cost_usd,
            latency_ms=call_res.usage.latency_ms,
        )
        self.db.add(run_row)
        await self.db.flush()

        if not assessment.actionable:
            approval_status = "non_actionable"
            rej_reason = None
        elif not assessment.approved:
            approval_status = "risk_rejected"
            rej_reason = "; ".join(assessment.rejection_reasons)[:512]
        elif agent.operating_mode == "analysis_only":
            approval_status = "analysis_only"
            rej_reason = None
        else:
            approval_status = "pending"
            rej_reason = None

        domain = "gold" if symbol == "XAU/USD" else "spot"
        dec_row = AITradeDecision(
            user_id=user.id,
            agent_id=agent.id,
            run_id=run_row.id,
            domain=domain,
            operating_mode=agent.operating_mode,
            symbol=symbol,
            contract_identifier=None,
            timeframe=timeframe,
            market_regime=out.market_regime.value,
            decision=out.decision.value,
            strategy_name=out.strategy,
            confidence_raw=Decimal(str(round(out.confidence, 4))),
            entry_price=out.entry.price if out.entry is not None else None,
            stop_loss=out.stop_loss,
            take_profit=out.take_profit,
            quantity=assessment.position_size if assessment.position_size > 0 else None,
            risk_reward_ratio=assessment.actual_risk_reward_ratio or out.risk_reward_ratio,
            reasoning=list(out.reasoning),
            risk_flags=list(out.risk_flags),
            decision_payload=out.model_dump(mode="json"),
            risk_assessment=assessment.model_dump(mode="json"),
            risk_approved=assessment.approved,
            approval_status=approval_status,
            expires_at=out.expires_at(),
            rejection_reason=rej_reason,
        )
        self.db.add(dec_row)

        agent.last_run_at = now
        perf = dict(agent.performance_summary or {})
        perf["runs"] = int(perf.get("runs", 0)) + 1
        if assessment.actionable:
            perf["proposals"] = int(perf.get("proposals", 0)) + 1
        if assessment.approved:
            perf["risk_approved"] = int(perf.get("risk_approved", 0)) + 1
        agent.performance_summary = perf
        await self.db.flush()

        return AgentRunOutcome(run=run_row, decision=dec_row)

    async def _run_market_or_strategy_agent(
        self,
        user: User,
        agent: AIAgent,
        *,
        symbol: str,
        timeframe: str,
        trigger_type: str,
        candles_override: Sequence[Candle] | None,
        scheduled_events: Sequence[dict[str, Any]] | None,
        now: datetime,
    ) -> AgentRunOutcome:
        mkt_ctx = await self.context_builder.build_market_context(
            symbol=symbol,
            timeframe=timeframe,
            candles_override=candles_override,
            scheduled_events=scheduled_events,
            now=now,
        )

        async def _runner(
            prov: AIProvider, model: str, temp: float, max_tok: int
        ) -> ProviderCallResult[MarketAnalysisOutput]:
            return await prov.analyze_market(
                mkt_ctx,
                model=model,
                temperature=temp,
                max_output_tokens=max_tok,
                system_prompt=agent.system_prompt,
            )

        context_digest = {
            "spot_price": str(mkt_ctx.spot_price),
            "session": mkt_ctx.session,
            "programmatic_regime": mkt_ctx.market_structure.get("market_regime"),
        }

        try:
            call_res = await self.provider_service.execute_with_policy(
                user,
                operation=f"agent_{agent.agent_type}",
                runner=_runner,
                preferred_provider=agent.provider,
                preferred_model=agent.model,
                agent_id=agent.id,
            )
        except AIProviderError as exc:
            failed_run = AIAgentRun(
                agent_id=agent.id,
                user_id=user.id,
                agent_version=agent.active_version,
                trigger_type=trigger_type,
                symbol=symbol,
                timeframe=timeframe,
                provider=agent.provider,
                model=agent.model,
                status="failed",
                context_summary=context_digest,
                output_payload={},
                error_message=sanitize_provider_message(str(exc)),
            )
            self.db.add(failed_run)
            await self.db.flush()
            raise

        run_row = AIAgentRun(
            agent_id=agent.id,
            user_id=user.id,
            agent_version=agent.active_version,
            trigger_type=trigger_type,
            symbol=symbol,
            timeframe=timeframe,
            provider=call_res.provider,
            model=call_res.model,
            status="succeeded",
            context_summary=context_digest,
            output_payload=call_res.output.model_dump(mode="json"),
            prompt_tokens=call_res.usage.prompt_tokens,
            completion_tokens=call_res.usage.completion_tokens,
            estimated_cost_usd=call_res.usage.estimated_cost_usd,
            latency_ms=call_res.usage.latency_ms,
        )
        self.db.add(run_row)
        agent.last_run_at = now
        perf = dict(agent.performance_summary or {})
        perf["runs"] = int(perf.get("runs", 0)) + 1
        agent.performance_summary = perf
        await self.db.flush()
        return AgentRunOutcome(run=run_row)

    async def _run_options_agent(
        self,
        user: User,
        agent: AIAgent,
        *,
        underlying: str,
        trigger_type: str,
        options_context_override: OptionsContext | None,
        desired_right: OptionRight | None = None,
        now: datetime,
    ) -> AgentRunOutcome:
        selection_summary: dict[str, Any] = {}
        limits: dict[str, Any]
        if options_context_override is not None:
            ctx = options_context_override
            limits = dict(ctx.risk_limits)
        elif self.options_context_provider is not None:
            bundle = await self.options_context_provider(
                user, str(agent.id), underlying, desired_right
            )
            ctx = bundle.context
            limits = dict(bundle.limits)
            selection_summary = dict(bundle.selection_summary)
        else:
            raise ValueError(
                "Options agent runs require a connected Options brokerage and the deterministic "
                "ContractSelector context provider."
            )

        context_digest: dict[str, Any] = {
            "underlying": ctx.underlying,
            "underlying_price": str(ctx.underlying_price),
            "eligible_contracts": len(ctx.eligible_contracts),
            "buying_power_usd": str(ctx.available_buying_power_usd),
            "selection": selection_summary,
        }

        # Deterministic small-account safety rule: if zero contracts satisfy ContractSelector
        # & affordability constraints, return NO_TRADE without forcing an invalid contract.
        if not ctx.eligible_contracts:
            no_trade = OptionsDecisionOutput(
                agent_id=str(agent.id),
                underlying=underlying,
                timestamp=now,
                market_regime=MarketRegimeLabel.NO_TRADE_CONDITION,
                decision="NO_TRADE",
                confidence=0.0,
                strategy="contract_selector_gate",
                reasoning=[
                    "Zero option contracts satisfied deterministic affordability, liquidity, "
                    "spread, DTE, and buying-power constraints; returning NO_TRADE."
                ],
                risk_flags=["no_eligible_contracts"],
            )
            run_row = AIAgentRun(
                agent_id=agent.id,
                user_id=user.id,
                agent_version=agent.active_version,
                trigger_type=trigger_type,
                symbol=underlying,
                timeframe="5m",
                provider=agent.provider,
                model=agent.model,
                status="succeeded",
                context_summary=context_digest,
                output_payload=no_trade.model_dump(mode="json"),
            )
            self.db.add(run_row)
            await self.db.flush()
            dec_row = AITradeDecision(
                user_id=user.id,
                agent_id=agent.id,
                run_id=run_row.id,
                domain="options",
                operating_mode=agent.operating_mode,
                symbol=underlying,
                timeframe="5m",
                market_regime=no_trade.market_regime.value,
                decision=no_trade.decision,
                strategy_name=no_trade.strategy,
                confidence_raw=Decimal(0),
                reasoning=list(no_trade.reasoning),
                risk_flags=list(no_trade.risk_flags),
                decision_payload=no_trade.model_dump(mode="json"),
                risk_assessment={
                    "approved": False,
                    "actionable": False,
                    "rejection_reasons": ["no_eligible_contracts"],
                    "selection": selection_summary,
                },
                risk_approved=False,
                approval_status="non_actionable",
                expires_at=no_trade.expires_at(),
            )
            self.db.add(dec_row)
            agent.last_run_at = now
            perf = dict(agent.performance_summary or {})
            perf["runs"] = int(perf.get("runs", 0)) + 1
            agent.performance_summary = perf
            await self.db.flush()
            return AgentRunOutcome(run=run_row, decision=dec_row)

        async def _runner(
            prov: AIProvider, model: str, temp: float, max_tok: int
        ) -> ProviderCallResult[OptionsDecisionOutput]:
            return await prov.analyze_options(
                ctx,
                model=model,
                temperature=temp,
                max_output_tokens=max_tok,
                system_prompt=agent.system_prompt,
            )

        try:
            call_res = await self.provider_service.execute_with_policy(
                user,
                operation="agent_analyze_options",
                runner=_runner,
                preferred_provider=agent.provider,
                preferred_model=agent.model,
                agent_id=agent.id,
            )
        except AIProviderError as exc:
            # Provider failure MUST NEVER synthesize an options trading signal.
            self.db.add(
                AIAgentRun(
                    agent_id=agent.id,
                    user_id=user.id,
                    agent_version=agent.active_version,
                    trigger_type=trigger_type,
                    symbol=underlying,
                    timeframe="5m",
                    provider=agent.provider,
                    model=agent.model,
                    status="failed",
                    context_summary=context_digest,
                    output_payload={},
                    error_message=sanitize_provider_message(str(exc)),
                )
            )
            await self.db.flush()
            raise

        out = call_res.output
        validation = validate_options_proposal(out, context=ctx, limits=limits)

        if not validation.actionable:
            app_status = "non_actionable"
        elif not validation.approved:
            app_status = "risk_rejected"
        elif agent.operating_mode == "analysis_only":
            app_status = "analysis_only"
        else:
            app_status = "pending"

        run_row = AIAgentRun(
            agent_id=agent.id,
            user_id=user.id,
            agent_version=agent.active_version,
            trigger_type=trigger_type,
            symbol=underlying,
            timeframe="5m",
            provider=call_res.provider,
            model=call_res.model,
            status="succeeded",
            context_summary=context_digest,
            output_payload=out.model_dump(mode="json"),
            prompt_tokens=call_res.usage.prompt_tokens,
            completion_tokens=call_res.usage.completion_tokens,
            estimated_cost_usd=call_res.usage.estimated_cost_usd,
            latency_ms=call_res.usage.latency_ms,
        )
        self.db.add(run_row)
        await self.db.flush()

        stop_pct = out.exit_conditions.stop_loss_percent if out.exit_conditions else None
        tp_pct = out.exit_conditions.profit_target_percent if out.exit_conditions else None
        entry_px = validation.limit_price
        assessment_json = validation.to_json()
        assessment_json["selection"] = selection_summary
        assessment_json["calculated_risk_usd"] = str(validation.max_possible_loss_usd)
        assessment_json["position_size"] = validation.quantity

        dec_row = AITradeDecision(
            user_id=user.id,
            agent_id=agent.id,
            run_id=run_row.id,
            domain="options",
            operating_mode=agent.operating_mode,
            symbol=underlying,
            contract_identifier=out.contract_id,
            timeframe="5m",
            market_regime=out.market_regime.value,
            decision=out.decision,
            strategy_name=out.strategy,
            confidence_raw=Decimal(str(round(out.confidence, 4))),
            entry_price=entry_px,
            stop_loss=(
                (entry_px * (Decimal(1) - stop_pct / Decimal(100))).quantize(Decimal("0.01"))
                if entry_px is not None and stop_pct is not None
                else None
            ),
            take_profit=(
                (entry_px * (Decimal(1) + tp_pct / Decimal(100))).quantize(Decimal("0.01"))
                if entry_px is not None and tp_pct is not None
                else None
            ),
            quantity=Decimal(validation.quantity) if validation.quantity > 0 else None,
            reasoning=list(out.reasoning),
            risk_flags=list(out.risk_flags),
            decision_payload=out.model_dump(mode="json"),
            risk_assessment=assessment_json,
            risk_approved=validation.approved,
            approval_status=app_status,
            expires_at=out.expires_at(),
            rejection_reason=(
                "; ".join(validation.rejection_reasons)[:512]
                if validation.rejection_reasons and validation.actionable
                else None
            ),
        )
        self.db.add(dec_row)
        agent.last_run_at = now
        perf = dict(agent.performance_summary or {})
        perf["runs"] = int(perf.get("runs", 0)) + 1
        if validation.actionable:
            perf["proposals"] = int(perf.get("proposals", 0)) + 1
        if validation.approved:
            perf["risk_approved"] = int(perf.get("risk_approved", 0)) + 1
        agent.performance_summary = perf
        await self.db.flush()
        return AgentRunOutcome(run=run_row, decision=dec_row)

    async def _run_trade_review_agent(
        self,
        user: User,
        agent: AIAgent,
        *,
        symbol: str,
        trigger_type: str,
        review_context_override: TradeReviewContext | None,
        now: datetime,
    ) -> AgentRunOutcome:
        rev_ctx = review_context_override
        if rev_ctx is None:
            latest_trade = (
                await self.db.execute(
                    select(Trade)
                    .join(Bot, Bot.id == Trade.bot_id)
                    .where(Bot.user_id == user.id, Trade.symbol == symbol)
                    .order_by(desc(Trade.exit_time))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_trade is None:
                raise LookupError(f"No completed trade found for {symbol} to review.")
            rev_ctx = self.context_builder.build_trade_review_context_from_trade(latest_trade)

        async def _runner(
            prov: AIProvider, model: str, temp: float, max_tok: int
        ) -> ProviderCallResult[TradeReviewOutput]:
            return await prov.review_trade(
                rev_ctx,
                model=model,
                temperature=temp,
                max_output_tokens=max_tok,
                system_prompt=agent.system_prompt,
            )

        call_res = await self.provider_service.execute_with_policy(
            user,
            operation="agent_review_trade",
            runner=_runner,
            preferred_provider=agent.provider,
            preferred_model=agent.model,
            agent_id=agent.id,
        )
        out = call_res.output
        run_row = AIAgentRun(
            agent_id=agent.id,
            user_id=user.id,
            agent_version=agent.active_version,
            trigger_type=trigger_type,
            symbol=rev_ctx.symbol,
            timeframe="5m",
            provider=call_res.provider,
            model=call_res.model,
            status="succeeded",
            context_summary={"trade_id": rev_ctx.trade_id, "net_pnl_usd": str(rev_ctx.net_pnl_usd)},
            output_payload=out.model_dump(mode="json"),
            prompt_tokens=call_res.usage.prompt_tokens,
            completion_tokens=call_res.usage.completion_tokens,
            estimated_cost_usd=call_res.usage.estimated_cost_usd,
            latency_ms=call_res.usage.latency_ms,
        )
        self.db.add(run_row)

        existing_rev = (
            await self.db.execute(
                select(AITradeReview).where(
                    AITradeReview.user_id == user.id,
                    AITradeReview.domain == rev_ctx.domain,
                    AITradeReview.trade_ref_id == rev_ctx.trade_id,
                )
            )
        ).scalar_one_or_none()
        if existing_rev is None:
            rev_row = AITradeReview(
                user_id=user.id,
                agent_id=agent.id,
                domain=rev_ctx.domain,
                trade_ref_id=rev_ctx.trade_id,
                symbol=rev_ctx.symbol,
                provider=call_res.provider,
                model=call_res.model,
                entry_valid=out.entry_valid,
                strategy_followed=out.strategy_followed,
                regime_accurate=out.regime_accurate,
                stop_appropriate=out.stop_appropriate,
                exit_appropriate=out.exit_appropriate,
                ai_value_added=out.ai_value_added,
                mfe_quote=rev_ctx.mfe_usd,
                mae_quote=rev_ctx.mae_usd,
                slippage_bps=rev_ctx.slippage_bps,
                summary=out.summary,
                observations=list(out.improvement_observations),
                review_payload=out.model_dump(mode="json"),
            )
            self.db.add(rev_row)
        else:
            existing_rev.summary = out.summary
            existing_rev.observations = list(out.improvement_observations)
            existing_rev.review_payload = out.model_dump(mode="json")
            rev_row = existing_rev

        agent.last_run_at = now
        await self.db.flush()
        return AgentRunOutcome(run=run_row, review=rev_row)
