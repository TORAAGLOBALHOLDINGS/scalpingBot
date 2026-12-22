"""Encrypted AI Provider Vault, Spend/RPM Governance, and Explicit Fallback Service."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.ai_providers.base import (
    AIProvider,
    AIProviderBudgetExceededError,
    AIProviderError,
    AIProviderNotConfiguredError,
    AIProviderRateLimitError,
    ProviderCallResult,
    sanitize_provider_message,
)
from scalper.ai_providers.gemini_provider import GeminiProvider
from scalper.ai_providers.metrics import (
    AI_PROVIDER_COST_USD_TOTAL,
    AI_PROVIDER_FAILURES_TOTAL,
    AI_PROVIDER_LATENCY_SECONDS,
    AI_PROVIDER_REQUESTS_TOTAL,
    AI_PROVIDER_TOKENS_TOTAL,
)
from scalper.ai_providers.openai_provider import OpenAIProvider
from scalper.ai_providers.schemas import (
    SUPPORTED_PROVIDERS,
    ConnectionResult,
    ModelInfo,
)
from scalper.core.audit import record_audit
from scalper.core.ids import uuid7
from scalper.core.logging import get_logger
from scalper.core.ratelimit import Limit, MemoryRateLimiter, RateLimiter
from scalper.db.models.ai_agents import (
    AIProviderCredential,
    AIProviderSetting,
    AIUsageRecord,
)
from scalper.db.models.identity import User
from scalper.security.crypto import KeyRing

log = get_logger("ai_providers.service")

ProviderFactory = Callable[[str, str, float], AIProvider]


def _default_provider_factory(provider: str, api_key: str, timeout_seconds: float) -> AIProvider:
    if provider == "openai":
        return OpenAIProvider(api_key, timeout_seconds=timeout_seconds)
    if provider == "gemini":
        return GeminiProvider(api_key, timeout_seconds=timeout_seconds)
    raise ValueError(f"Unsupported AI provider {provider!r}")


def mask_api_key(raw_key: str) -> str:
    """Validate and return a non-reversible masked suffix (e.g. ``••••a9f1``)."""
    cleaned = raw_key.strip()
    if len(cleaned) < 12 or any(ch in cleaned for ch in ("\n", "\r", "\t", " ")):
        raise ValueError(
            "API key must be at least 12 characters with no whitespace or newline characters."
        )
    return f"••••{cleaned[-4:]}"


def _credential_aad_record_id(user_id: uuid.UUID, cred_id: uuid.UUID) -> str:
    return f"ai_provider:{user_id}:{cred_id}"


@dataclass(frozen=True, slots=True)
class SpendWindowSummary:
    daily_spent_usd: Decimal
    monthly_spent_usd: Decimal
    daily_requests: int
    monthly_requests: int
    daily_tokens: int
    monthly_tokens: int


class AIProviderService:
    """Tenant-isolated service managing encrypted LLM keys, model discovery, and budgets."""

    def __init__(
        self,
        db: AsyncSession,
        keyring: KeyRing,
        *,
        rate_limiter: RateLimiter | None = None,
        provider_factory: ProviderFactory = _default_provider_factory,
    ) -> None:
        self.db = db
        self.keyring = keyring
        self.rate_limiter: RateLimiter = rate_limiter or MemoryRateLimiter()
        self.provider_factory = provider_factory

    @staticmethod
    def _validate_provider_name(provider: str) -> str:
        norm = provider.lower().strip()
        if norm not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"Unsupported AI provider {provider!r}. Expected one of {SUPPORTED_PROVIDERS}"
            )
        return norm

    async def get_or_create_settings(self, user: User) -> AIProviderSetting:
        row = (
            await self.db.execute(
                select(AIProviderSetting).where(AIProviderSetting.user_id == user.id)
            )
        ).scalar_one_or_none()
        if row is not None:
            return row
        row = AIProviderSetting(
            user_id=user.id,
            default_provider="openai",
            default_model=None,
            fallback_enabled=False,
            fallback_provider=None,
            fallback_model=None,
            temperature=Decimal("0.2"),
            max_output_tokens=2048,
            request_timeout_seconds=30,
            max_requests_per_minute=20,
            daily_budget_usd=Decimal("5.00"),
            monthly_budget_usd=Decimal("50.00"),
            default_analysis_frequency_seconds=300,
        )
        self.db.add(row)
        await self.db.flush()
        return row

    async def update_settings(
        self,
        user: User,
        updates: dict[str, Any],
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIProviderSetting:
        row = await self.get_or_create_settings(user)
        if "default_provider" in updates and updates["default_provider"] is not None:
            row.default_provider = self._validate_provider_name(str(updates["default_provider"]))
        if "default_model" in updates:
            val = updates["default_model"]
            row.default_model = str(val).strip() if val else None
        if "fallback_enabled" in updates and updates["fallback_enabled"] is not None:
            row.fallback_enabled = bool(updates["fallback_enabled"])
        if "fallback_provider" in updates:
            fp = updates["fallback_provider"]
            row.fallback_provider = self._validate_provider_name(str(fp)) if fp else None
        if "fallback_model" in updates:
            fm = updates["fallback_model"]
            row.fallback_model = str(fm).strip() if fm else None
        if row.fallback_enabled and row.fallback_provider == row.default_provider:
            raise ValueError("Fallback provider must differ from default provider.")
        if "temperature" in updates and updates["temperature"] is not None:
            t = Decimal(str(updates["temperature"]))
            if not (Decimal(0) <= t <= Decimal(2)):
                raise ValueError("temperature must be between 0.0 and 2.0")
            row.temperature = t
        if "max_output_tokens" in updates and updates["max_output_tokens"] is not None:
            row.max_output_tokens = int(updates["max_output_tokens"])
        if "request_timeout_seconds" in updates and updates["request_timeout_seconds"] is not None:
            row.request_timeout_seconds = int(updates["request_timeout_seconds"])
        if "max_requests_per_minute" in updates and updates["max_requests_per_minute"] is not None:
            row.max_requests_per_minute = int(updates["max_requests_per_minute"])
        if "daily_budget_usd" in updates and updates["daily_budget_usd"] is not None:
            row.daily_budget_usd = Decimal(str(updates["daily_budget_usd"]))
        if "monthly_budget_usd" in updates and updates["monthly_budget_usd"] is not None:
            row.monthly_budget_usd = Decimal(str(updates["monthly_budget_usd"]))
        if (
            "default_analysis_frequency_seconds" in updates
            and updates["default_analysis_frequency_seconds"] is not None
        ):
            row.default_analysis_frequency_seconds = int(
                updates["default_analysis_frequency_seconds"]
            )
        if row.monthly_budget_usd < row.daily_budget_usd:
            raise ValueError("monthly_budget_usd must be >= daily_budget_usd")

        record_audit(
            self.db,
            action="ai_provider_settings_updated",
            user_id=user.id,
            entity_type="ai_provider_setting",
            entity_id=row.id,
            ip_address=ip_address,
            request_id=request_id,
            details={
                "default_provider": row.default_provider,
                "default_model": row.default_model,
                "fallback_enabled": row.fallback_enabled,
                "fallback_provider": row.fallback_provider,
                "daily_budget_usd": str(row.daily_budget_usd),
                "monthly_budget_usd": str(row.monthly_budget_usd),
            },
        )
        await self.db.flush()
        return row

    async def get_credential(self, user: User, provider: str) -> AIProviderCredential | None:
        norm = self._validate_provider_name(provider)
        return (
            await self.db.execute(
                select(AIProviderCredential).where(
                    AIProviderCredential.user_id == user.id,
                    AIProviderCredential.provider == norm,
                    AIProviderCredential.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()

    async def save_credential(
        self,
        user: User,
        *,
        provider: str,
        api_key: str,
        selected_model: str | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIProviderCredential:
        norm = self._validate_provider_name(provider)
        hint = mask_api_key(api_key)
        existing = (
            await self.db.execute(
                select(AIProviderCredential).where(
                    AIProviderCredential.user_id == user.id,
                    AIProviderCredential.provider == norm,
                )
            )
        ).scalar_one_or_none()

        if existing is None:
            cred_id = uuid7()
            sealed = self.keyring.seal_record(
                _credential_aad_record_id(user.id, cred_id),
                {"api_key": api_key.strip()},
            )
            cred = AIProviderCredential(
                id=cred_id,
                user_id=user.id,
                provider=norm,
                api_key_ciphertext=sealed.fields["api_key"],
                data_key_wrapped=sealed.wrapped_data_key,
                master_key_version=sealed.master_key_version,
                key_hint=hint,
                status="pending_validation",
                selected_model=selected_model.strip() if selected_model else None,
                available_models=[],
                last_tested_at=None,
                last_error=None,
                revoked_at=None,
            )
            self.db.add(cred)
            audit_action = "ai_provider_credential_saved"
        else:
            sealed = self.keyring.seal_record(
                _credential_aad_record_id(user.id, existing.id),
                {"api_key": api_key.strip()},
            )
            existing.api_key_ciphertext = sealed.fields["api_key"]
            existing.data_key_wrapped = sealed.wrapped_data_key
            existing.master_key_version = sealed.master_key_version
            existing.key_hint = hint
            existing.status = "pending_validation"
            if selected_model is not None:
                existing.selected_model = selected_model.strip() or None
            existing.last_error = None
            existing.revoked_at = None
            cred = existing
            audit_action = "ai_provider_credential_rotated"

        await self.db.flush()
        record_audit(
            self.db,
            action=audit_action,
            user_id=user.id,
            entity_type="ai_provider_credential",
            entity_id=cred.id,
            ip_address=ip_address,
            request_id=request_id,
            details={"provider": norm, "key_hint": hint},
        )
        await self.db.flush()
        return cred

    async def update_credential_by_id(
        self,
        user: User,
        credential_id: uuid.UUID,
        *,
        api_key: str | None = None,
        selected_model: str | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AIProviderCredential:
        cred = (
            await self.db.execute(
                select(AIProviderCredential).where(
                    AIProviderCredential.id == credential_id,
                    AIProviderCredential.user_id == user.id,
                    AIProviderCredential.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if cred is None:
            raise LookupError("AI provider credential not found")

        if api_key is not None and api_key.strip():
            hint = mask_api_key(api_key)
            sealed = self.keyring.seal_record(
                _credential_aad_record_id(user.id, cred.id),
                {"api_key": api_key.strip()},
            )
            cred.api_key_ciphertext = sealed.fields["api_key"]
            cred.data_key_wrapped = sealed.wrapped_data_key
            cred.master_key_version = sealed.master_key_version
            cred.key_hint = hint
            cred.status = "pending_validation"
            cred.last_error = None

        if selected_model is not None:
            cred.selected_model = selected_model.strip() or None

        record_audit(
            self.db,
            action="ai_provider_credential_updated",
            user_id=user.id,
            entity_type="ai_provider_credential",
            entity_id=cred.id,
            ip_address=ip_address,
            request_id=request_id,
            details={
                "provider": cred.provider,
                "key_rotated": bool(api_key and api_key.strip()),
                "selected_model": cred.selected_model,
            },
        )
        await self.db.flush()
        return cred

    async def delete_credential_by_id(
        self,
        user: User,
        credential_id: uuid.UUID,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> str:
        cred = (
            await self.db.execute(
                select(AIProviderCredential).where(
                    AIProviderCredential.id == credential_id,
                    AIProviderCredential.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if cred is None:
            raise LookupError("AI provider credential not found")

        provider_name = cred.provider
        # Crypto-shred key material prior to row deletion
        cred.api_key_ciphertext = b""
        cred.data_key_wrapped = b""
        cred.key_hint = "0000"
        cred.revoked_at = datetime.now(UTC)
        await self.db.flush()
        await self.db.delete(cred)
        record_audit(
            self.db,
            action="ai_provider_credential_deleted",
            user_id=user.id,
            entity_type="ai_provider_credential",
            entity_id=credential_id,
            ip_address=ip_address,
            request_id=request_id,
            details={"provider": provider_name},
        )
        await self.db.flush()
        return provider_name

    def _decrypt_key(self, user: User, cred: AIProviderCredential) -> str:
        opened = self.keyring.open_record(
            _credential_aad_record_id(user.id, cred.id),
            cred.data_key_wrapped,
            cred.master_key_version,
            {"api_key": cred.api_key_ciphertext},
        )
        return opened["api_key"]

    async def build_provider_client(
        self, user: User, provider: str
    ) -> tuple[AIProvider, AIProviderCredential]:
        norm = self._validate_provider_name(provider)
        cred = await self.get_credential(user, norm)
        if cred is None:
            raise AIProviderNotConfiguredError(
                f"No API key configured for {norm}. Configure it in AI Provider Settings.",
                provider=norm,
            )
        settings = await self.get_or_create_settings(user)
        raw_key = self._decrypt_key(user, cred)
        client = self.provider_factory(
            norm,
            raw_key,
            float(settings.request_timeout_seconds),
        )
        return client, cred

    async def test_provider_connection(
        self,
        user: User,
        provider: str,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ConnectionResult:
        norm = self._validate_provider_name(provider)
        client, cred = await self.build_provider_client(user, norm)
        now = datetime.now(UTC)
        result = await client.test_connection()

        if result.ok:
            cred.status = "connected"
            cred.last_tested_at = now
            cred.last_error = None
            cred.available_models = [m.model_dump(mode="json") for m in result.discovered_models]
            if not cred.selected_model and result.default_recommended_model:
                cred.selected_model = result.default_recommended_model
            settings = await self.get_or_create_settings(user)
            if (
                settings.default_provider == norm
                and not settings.default_model
                and cred.selected_model
            ):
                settings.default_model = cred.selected_model
            AI_PROVIDER_REQUESTS_TOTAL.labels(norm, "test_connection", "succeeded").inc()
        else:
            cred.status = "invalid" if result.error_code == "ai_provider_auth_failed" else "error"
            cred.last_error = sanitize_provider_message(result.message)
            AI_PROVIDER_REQUESTS_TOTAL.labels(norm, "test_connection", "failed").inc()
            AI_PROVIDER_FAILURES_TOTAL.labels(norm, result.error_code or "error").inc()

        self.db.add(
            AIUsageRecord(
                user_id=user.id,
                agent_id=None,
                provider=norm,
                model=cred.selected_model or "discovery",
                operation="test_connection",
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                estimated_cost_usd=Decimal(0),
                latency_ms=result.latency_ms,
                status="succeeded" if result.ok else "failed",
                used_fallback=False,
                error_code=result.error_code,
            )
        )
        record_audit(
            self.db,
            action="ai_provider_connection_tested",
            user_id=user.id,
            entity_type="ai_provider_credential",
            entity_id=cred.id,
            ip_address=ip_address,
            request_id=request_id,
            details={
                "provider": norm,
                "ok": result.ok,
                "models_count": len(result.discovered_models),
                "error_code": result.error_code,
            },
        )
        await self.db.flush()
        return result

    async def list_available_models(
        self,
        user: User,
        provider: str,
        *,
        refresh: bool = False,
    ) -> list[ModelInfo]:
        norm = self._validate_provider_name(provider)
        cred = await self.get_credential(user, norm)
        if cred is None:
            raise AIProviderNotConfiguredError(
                f"No API key configured for {norm}.",
                provider=norm,
            )
        if not refresh and cred.available_models:
            return [ModelInfo.model_validate(m) for m in cred.available_models]
        client, _ = await self.build_provider_client(user, norm)
        models = await client.get_available_models()
        cred.available_models = [m.model_dump(mode="json") for m in models]
        if not cred.selected_model and models:
            cred.selected_model = models[0].id
        await self.db.flush()
        return models

    async def get_spend_summary(
        self, user: User, *, now: datetime | None = None
    ) -> SpendWindowSummary:
        ref = now or datetime.now(UTC)
        day_start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = ref.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        day_row = (
            await self.db.execute(
                select(
                    func.coalesce(func.sum(AIUsageRecord.estimated_cost_usd), Decimal(0)),
                    func.count(AIUsageRecord.id),
                    func.coalesce(func.sum(AIUsageRecord.total_tokens), 0),
                ).where(
                    AIUsageRecord.user_id == user.id,
                    AIUsageRecord.created_at >= day_start,
                )
            )
        ).one()

        month_row = (
            await self.db.execute(
                select(
                    func.coalesce(func.sum(AIUsageRecord.estimated_cost_usd), Decimal(0)),
                    func.count(AIUsageRecord.id),
                    func.coalesce(func.sum(AIUsageRecord.total_tokens), 0),
                ).where(
                    AIUsageRecord.user_id == user.id,
                    AIUsageRecord.created_at >= month_start,
                )
            )
        ).one()

        return SpendWindowSummary(
            daily_spent_usd=Decimal(str(day_row[0])).quantize(Decimal("0.000001")),
            monthly_spent_usd=Decimal(str(month_row[0])).quantize(Decimal("0.000001")),
            daily_requests=int(day_row[1]),
            monthly_requests=int(month_row[1]),
            daily_tokens=int(day_row[2]),
            monthly_tokens=int(month_row[2]),
        )

    async def _enforce_rpm_and_budget(
        self,
        user: User,
        settings: AIProviderSetting,
        *,
        provider: str,
        model: str,
        operation: str,
        agent_id: uuid.UUID | None = None,
    ) -> None:
        rpm_limit = Limit("ai_provider_user_rpm", settings.max_requests_per_minute, 60)
        dec = await self.rate_limiter.hit(rpm_limit, str(user.id))
        if not dec.allowed:
            self.db.add(
                AIUsageRecord(
                    user_id=user.id,
                    agent_id=agent_id,
                    provider=provider,
                    model=model,
                    operation=operation,
                    status="rate_limited",
                    used_fallback=False,
                    error_code="user_rpm_exceeded",
                )
            )
            await self.db.flush()
            raise AIProviderRateLimitError(
                f"Per-user AI request limit ({settings.max_requests_per_minute}/min) reached.",
                provider=provider,
                retry_after_seconds=float(dec.retry_after),
            )

        spend = await self.get_spend_summary(user)
        if spend.daily_spent_usd >= settings.daily_budget_usd:
            self.db.add(
                AIUsageRecord(
                    user_id=user.id,
                    agent_id=agent_id,
                    provider=provider,
                    model=model,
                    operation=operation,
                    status="budget_blocked",
                    used_fallback=False,
                    error_code="daily_budget_exceeded",
                )
            )
            await self.db.flush()
            raise AIProviderBudgetExceededError(
                f"Daily AI spend limit (${settings.daily_budget_usd:.2f}) reached "
                f"(${spend.daily_spent_usd:.4f} spent today UTC).",
                provider=provider,
            )
        if spend.monthly_spent_usd >= settings.monthly_budget_usd:
            self.db.add(
                AIUsageRecord(
                    user_id=user.id,
                    agent_id=agent_id,
                    provider=provider,
                    model=model,
                    operation=operation,
                    status="budget_blocked",
                    used_fallback=False,
                    error_code="monthly_budget_exceeded",
                )
            )
            await self.db.flush()
            raise AIProviderBudgetExceededError(
                f"Monthly AI spend limit (${settings.monthly_budget_usd:.2f}) reached "
                f"(${spend.monthly_spent_usd:.4f} spent this month UTC).",
                provider=provider,
            )

    async def execute_with_policy[T: BaseModel](
        self,
        user: User,
        *,
        operation: str,
        runner: Callable[[AIProvider, str, float, int], Awaitable[ProviderCallResult[T]]],
        preferred_provider: str | None = None,
        preferred_model: str | None = None,
        agent_id: uuid.UUID | None = None,
    ) -> ProviderCallResult[T]:
        """Run a typed LLM operation enforcing RPM, USD spend caps, and explicit opt-in fallback.

        Never silently switches providers unless ``settings.fallback_enabled`` is True.
        """
        settings = await self.get_or_create_settings(user)
        primary_prov = self._validate_provider_name(preferred_provider or settings.default_provider)
        primary_client, primary_cred = await self.build_provider_client(user, primary_prov)
        primary_model = (
            preferred_model
            or (settings.default_model if primary_prov == settings.default_provider else None)
            or primary_cred.selected_model
        )
        if not primary_model:
            raise AIProviderNotConfiguredError(
                f"No model selected for {primary_prov}. Test connection or select a model.",
                provider=primary_prov,
            )

        await self._enforce_rpm_and_budget(
            user,
            settings,
            provider=primary_prov,
            model=primary_model,
            operation=operation,
            agent_id=agent_id,
        )

        temp = float(settings.temperature)
        max_tok = int(settings.max_output_tokens)

        try:
            res = await runner(primary_client, primary_model, temp, max_tok)
            self._record_success_metrics_and_row(
                user.id, agent_id, operation, res, used_fallback=False
            )
            await self.db.flush()
            return res
        except AIProviderError as primary_exc:
            self._record_failure_metrics_and_row(
                user.id, agent_id, primary_prov, primary_model, operation, primary_exc
            )
            await self.db.flush()
            can_fallback = (
                settings.fallback_enabled
                and bool(settings.fallback_provider)
                and settings.fallback_provider != primary_prov
                and primary_exc.retryable
            )
            if not can_fallback:
                raise

            fb_prov = self._validate_provider_name(str(settings.fallback_provider))
            fb_client, fb_cred = await self.build_provider_client(user, fb_prov)
            fb_model = settings.fallback_model or fb_cred.selected_model
            if not fb_model:
                raise primary_exc
            try:
                fb_res = await runner(fb_client, fb_model, temp, max_tok)
                wrapped = ProviderCallResult(
                    output=fb_res.output,
                    usage=fb_res.usage,
                    provider=fb_res.provider,
                    model=fb_res.model,
                    used_fallback=True,
                )
                self._record_success_metrics_and_row(
                    user.id, agent_id, operation, wrapped, used_fallback=True
                )
                await self.db.flush()
                return wrapped
            except AIProviderError as fb_exc:
                self._record_failure_metrics_and_row(
                    user.id, agent_id, fb_prov, fb_model, operation, fb_exc
                )
                await self.db.flush()
                raise

    def _record_success_metrics_and_row(
        self,
        user_id: uuid.UUID,
        agent_id: uuid.UUID | None,
        operation: str,
        res: ProviderCallResult[Any],
        *,
        used_fallback: bool,
    ) -> None:
        AI_PROVIDER_REQUESTS_TOTAL.labels(res.provider, operation, "succeeded").inc()
        AI_PROVIDER_LATENCY_SECONDS.labels(res.provider, operation).observe(
            res.usage.latency_ms / 1000.0
        )
        AI_PROVIDER_TOKENS_TOTAL.labels(res.provider, "prompt").inc(res.usage.prompt_tokens)
        AI_PROVIDER_TOKENS_TOTAL.labels(res.provider, "completion").inc(res.usage.completion_tokens)
        AI_PROVIDER_COST_USD_TOTAL.labels(res.provider).inc(float(res.usage.estimated_cost_usd))
        self.db.add(
            AIUsageRecord(
                user_id=user_id,
                agent_id=agent_id,
                provider=res.provider,
                model=res.model,
                operation=operation,
                prompt_tokens=res.usage.prompt_tokens,
                completion_tokens=res.usage.completion_tokens,
                total_tokens=res.usage.total_tokens,
                estimated_cost_usd=res.usage.estimated_cost_usd,
                latency_ms=res.usage.latency_ms,
                status="succeeded",
                used_fallback=used_fallback,
                error_code=None,
            )
        )

    def _record_failure_metrics_and_row(
        self,
        user_id: uuid.UUID,
        agent_id: uuid.UUID | None,
        provider: str,
        model: str,
        operation: str,
        exc: AIProviderError,
    ) -> None:
        AI_PROVIDER_REQUESTS_TOTAL.labels(provider, operation, "failed").inc()
        AI_PROVIDER_FAILURES_TOTAL.labels(provider, exc.code).inc()
        self.db.add(
            AIUsageRecord(
                user_id=user_id,
                agent_id=agent_id,
                provider=provider,
                model=model,
                operation=operation,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                estimated_cost_usd=Decimal(0),
                latency_ms=0,
                status="failed",
                used_fallback=False,
                error_code=exc.code,
            )
        )
