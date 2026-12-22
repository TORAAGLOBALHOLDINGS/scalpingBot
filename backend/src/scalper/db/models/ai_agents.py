"""Tenant-isolated ORM models for AI Provider Vault, Spend Governance, Versioned AI Agents,
Structured AI Trade Decisions (Approval Gateway), and Automated Post-Trade AI Reviews.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk


class AIProviderCredential(UUIDPk, Timestamps, Base):
    """Envelope-encrypted per-user LLM API credential (OpenAI, Google Gemini, etc.).

    Plaintext keys are sealed via ``KeyRing`` with a per-record 256-bit AES-256-GCM DEK
    and are never returned in API responses, written to logs, or injected into prompts.
    """

    __tablename__ = "ai_provider_credentials"
    __table_args__ = (
        UniqueConstraint("user_id", "provider"),
        Index("ix_ai_provider_credentials_user_provider", "user_id", "provider"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    api_key_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    data_key_wrapped: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    master_key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    key_hint: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_validation")
    selected_model: Mapped[str | None] = mapped_column(String(120))
    available_models: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    last_tested_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(512))
    revoked_at: Mapped[datetime | None]


class AIProviderSetting(UUIDPk, Timestamps, Base):
    """Per-user default provider/model, explicit fallback policy, RPM, and USD spend caps."""

    __tablename__ = "ai_provider_settings"
    __table_args__ = (
        UniqueConstraint("user_id"),
        CheckConstraint(
            "max_output_tokens > 0 AND request_timeout_seconds > 0 AND max_requests_per_minute > 0",
            name="positive_limits",
        ),
        CheckConstraint(
            "daily_budget_usd >= 0 AND monthly_budget_usd >= 0",
            name="nonneg_budgets",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    default_provider: Mapped[str] = mapped_column(String(32), nullable=False, default="openai")
    default_model: Mapped[str | None] = mapped_column(String(120))
    fallback_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fallback_provider: Mapped[str | None] = mapped_column(String(32))
    fallback_model: Mapped[str | None] = mapped_column(String(120))
    temperature: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("0.2"))
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    request_timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    max_requests_per_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    daily_budget_usd: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("5.00"))
    monthly_budget_usd: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("50.00"))
    default_analysis_frequency_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300
    )


class AIAgent(UUIDPk, Timestamps, Base):
    """Specialized versioned AI Trading Agent (Gold, Options, Market Intel, Strategy, Review)."""

    __tablename__ = "ai_agents"
    __table_args__ = (
        UniqueConstraint("user_id", "name"),
        Index("ix_ai_agents_user_type", "user_id", "agent_type"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(48), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    operating_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="analysis_only")
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="openai")
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    supported_instruments: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    supported_timeframes: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    analysis_frequency_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    strategy_config: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    risk_config: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    max_daily_budget_usd: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal("2.00"))
    active_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    performance_summary: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    last_run_at: Mapped[datetime | None]


class AIAgentVersion(UUIDPk, CreatedAt, Base):
    """Immutable configuration revision snapshot for an ``AIAgent``."""

    __tablename__ = "ai_agent_versions"
    __table_args__ = (
        UniqueConstraint("agent_id", "version"),
        Index("ix_ai_agent_versions_agent_created", "agent_id", "created_at"),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ai_agents.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    operating_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    change_note: Mapped[str | None] = mapped_column(String(256))


class AIAgentRun(UUIDPk, CreatedAt, Base):
    """Single event-driven or manual execution log of an ``AIAgent``."""

    __tablename__ = "ai_agent_runs"
    __table_args__ = (
        Index("ix_ai_agent_runs_agent_created", "agent_id", "created_at"),
        Index("ix_ai_agent_runs_user_created", "user_id", "created_at"),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ai_agents.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    agent_version: Mapped[int] = mapped_column(Integer, nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(48), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    context_summary: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    output_payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(String(512))


class AIUsageRecord(UUIDPk, CreatedAt, Base):
    """Immutable token & estimated USD expenditure ledger per LLM call."""

    __tablename__ = "ai_usage_records"
    __table_args__ = (
        CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND total_tokens >= 0 "
            "AND estimated_cost_usd >= 0",
            name="nonneg_usage",
        ),
        Index("ix_ai_usage_records_user_created", "user_id", "created_at"),
        Index(
            "ix_ai_usage_records_user_provider_created",
            "user_id",
            "provider",
            "created_at",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_agents.id", ondelete="SET NULL")
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    used_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(64))


class AITradeDecision(UUIDPk, Timestamps, Base):
    """Structured AI trade proposal gated by deterministic risk validation & approval gateway."""

    __tablename__ = "ai_trade_decisions"
    __table_args__ = (
        Index(
            "ix_ai_trade_decisions_user_status_created",
            "user_id",
            "approval_status",
            "created_at",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_agents.id", ondelete="SET NULL")
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_agent_runs.id", ondelete="SET NULL")
    )
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    operating_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    contract_identifier: Mapped[str | None] = mapped_column(String(64))
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    market_regime: Mapped[str] = mapped_column(String(48), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence_raw: Mapped[Decimal] = mapped_column(nullable=False)
    entry_price: Mapped[Decimal | None]
    stop_loss: Mapped[Decimal | None]
    take_profit: Mapped[Decimal | None]
    quantity: Mapped[Decimal | None]
    risk_reward_ratio: Mapped[Decimal | None]
    reasoning: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    risk_flags: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    decision_payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    risk_assessment: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    risk_approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    decided_by_user_at: Mapped[datetime | None]
    executed_order_id: Mapped[str | None] = mapped_column(String(64))
    rejection_reason: Mapped[str | None] = mapped_column(String(512))


class AITradeReview(UUIDPk, CreatedAt, Base):
    """Post-trade structured evaluation produced by ``TradeReviewAgent`` (read-only advisory)."""

    __tablename__ = "ai_trade_reviews"
    __table_args__ = (
        UniqueConstraint("user_id", "domain", "trade_ref_id"),
        Index("ix_ai_trade_reviews_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_agents.id", ondelete="SET NULL")
    )
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    trade_ref_id: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    entry_valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    strategy_followed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    regime_accurate: Mapped[bool] = mapped_column(Boolean, nullable=False)
    stop_appropriate: Mapped[bool] = mapped_column(Boolean, nullable=False)
    exit_appropriate: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ai_value_added: Mapped[bool] = mapped_column(Boolean, nullable=False)
    mfe_quote: Mapped[Decimal | None]
    mae_quote: Mapped[Decimal | None]
    slippage_bps: Mapped[Decimal | None]
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    observations: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    review_payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class TradeJournalEntry(UUIDPk, Timestamps, Base):
    """Automatically synchronized per-trade journal across Spot/Gold and Options ledgers.

    Rows are derived idempotently from closed ``trades`` / ``options_trades`` and enriched with
    MFE/MAE (from stored candles/quotes only, never fabricated), entry slippage, the linked AI
    decision (if any), and the post-trade AI review. Users may append free-text notes.
    """

    __tablename__ = "trade_journal_entries"
    __table_args__ = (
        UniqueConstraint("user_id", "domain", "trade_ref_id"),
        Index("ix_trade_journal_entries_user_exit", "user_id", "exit_time"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    trade_ref_id: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_agents.id", ondelete="SET NULL")
    )
    decision_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_trade_decisions.id", ondelete="SET NULL")
    )
    review_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_trade_reviews.id", ondelete="SET NULL")
    )
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(120))
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    entry_time: Mapped[datetime] = mapped_column(nullable=False)
    exit_time: Mapped[datetime] = mapped_column(nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(nullable=False)
    quantity: Mapped[Decimal] = mapped_column(nullable=False)
    stop_loss: Mapped[Decimal | None]
    take_profit: Mapped[Decimal | None]
    fees: Mapped[Decimal] = mapped_column(nullable=False)
    gross_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    return_pct: Mapped[Decimal] = mapped_column(nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    exit_reason: Mapped[str] = mapped_column(String(64), nullable=False)
    mfe_quote: Mapped[Decimal | None]
    mae_quote: Mapped[Decimal | None]
    slippage_bps: Mapped[Decimal | None]
    market_regime: Mapped[str | None] = mapped_column(String(48))
    entry_reasoning: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    ai_recommendation: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    risk_assessment: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    data_quality: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
