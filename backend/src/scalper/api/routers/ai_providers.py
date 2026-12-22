"""REST API for encrypted AI Provider credential management (OpenAI & Google Gemini),
live connection testing, dynamic model discovery, spend/RPM governance, and usage tracking.

Security invariants:
* Requires authenticated session (``CurrentUser`` for reads; ``VerifiedUser`` + CSRF for mutations).
* Plaintext API keys are accepted ONLY in write-only ``POST``/``PUT`` request bodies, sealed
  immediately via ``KeyRing`` (AES-256-GCM), and NEVER echoed in responses or written to logs.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import desc, select

from scalper.ai_providers.base import (
    AIProviderAuthError,
    AIProviderBudgetExceededError,
    AIProviderError,
    AIProviderNotConfiguredError,
    AIProviderRateLimitError,
)
from scalper.ai_providers.schemas import ConnectionResult, ModelInfo
from scalper.ai_providers.service import AIProviderService
from scalper.api.deps import (
    CurrentUser,
    DbSession,
    Keys,
    Limiter,
    ReqCtx,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.core import ratelimit as rl
from scalper.db.models.ai_agents import (
    AIProviderCredential,
    AIProviderSetting,
    AIUsageRecord,
)

router = APIRouter(prefix="/api/ai/providers", tags=["ai-providers"])

ProviderLiteral = Literal["openai", "gemini"]

PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "openai": "OpenAI",
    "gemini": "Google Gemini",
}


def get_ai_provider_service(
    db: DbSession,
    keyring: Keys,
    limiter: Limiter,
) -> AIProviderService:
    return AIProviderService(db, keyring, rate_limiter=limiter)


ProviderSvc = Annotated[AIProviderService, Depends(get_ai_provider_service)]


class StrictReq(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaveCredentialRequest(StrictReq):
    provider: ProviderLiteral
    api_key: str = Field(min_length=12, max_length=512, repr=False)
    selected_model: str | None = Field(default=None, max_length=120)


class UpdateCredentialRequest(StrictReq):
    api_key: str | None = Field(default=None, min_length=12, max_length=512, repr=False)
    selected_model: str | None = Field(default=None, max_length=120)


class UpdateProviderSettingsRequest(StrictReq):
    default_provider: ProviderLiteral | None = None
    default_model: str | None = Field(default=None, max_length=120)
    fallback_enabled: bool | None = None
    fallback_provider: ProviderLiteral | None = None
    fallback_model: str | None = Field(default=None, max_length=120)
    temperature: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("2"))
    max_output_tokens: int | None = Field(default=None, ge=64, le=32768)
    request_timeout_seconds: int | None = Field(default=None, ge=5, le=180)
    max_requests_per_minute: int | None = Field(default=None, ge=1, le=600)
    daily_budget_usd: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("10000"))
    monthly_budget_usd: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100000"))
    default_analysis_frequency_seconds: int | None = Field(default=None, ge=15, le=86400)


class ProviderCardOut(BaseModel):
    provider: ProviderLiteral
    display_name: str
    configured: bool
    credential_id: uuid.UUID | None
    status: str
    key_hint: str | None
    selected_model: str | None
    available_models: list[ModelInfo]
    last_tested_at: datetime | None
    updated_at: datetime | None
    last_error: str | None


class ProviderSettingsOut(BaseModel):
    default_provider: str
    default_model: str | None
    fallback_enabled: bool
    fallback_provider: str | None
    fallback_model: str | None
    temperature: DecimalStr
    max_output_tokens: int
    request_timeout_seconds: int
    max_requests_per_minute: int
    daily_budget_usd: DecimalStr
    monthly_budget_usd: DecimalStr
    default_analysis_frequency_seconds: int
    updated_at: datetime


class SpendSummaryOut(BaseModel):
    daily_spent_usd: DecimalStr
    monthly_spent_usd: DecimalStr
    daily_budget_remaining_usd: DecimalStr
    monthly_budget_remaining_usd: DecimalStr
    daily_requests: int
    monthly_requests: int
    daily_tokens: int
    monthly_tokens: int


class ProvidersOverviewOut(BaseModel):
    providers: list[ProviderCardOut]
    settings: ProviderSettingsOut
    spend: SpendSummaryOut


class UsageRecordOut(BaseModel):
    id: uuid.UUID
    provider: str
    model: str
    operation: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost_usd: DecimalStr
    latency_ms: int
    status: str
    used_fallback: bool
    error_code: str | None
    created_at: datetime


class UsageHistoryOut(BaseModel):
    spend: SpendSummaryOut
    items: list[UsageRecordOut]


class DeleteCredentialOut(BaseModel):
    deleted: bool
    provider: str


def _card_from_cred(
    provider: ProviderLiteral, cred: AIProviderCredential | None
) -> ProviderCardOut:
    disp = PROVIDER_DISPLAY_NAMES[provider]
    if cred is None:
        return ProviderCardOut(
            provider=provider,
            display_name=disp,
            configured=False,
            credential_id=None,
            status="not_configured",
            key_hint=None,
            selected_model=None,
            available_models=[],
            last_tested_at=None,
            updated_at=None,
            last_error=None,
        )
    models: list[ModelInfo] = []
    for raw_m in cred.available_models or []:
        try:
            models.append(ModelInfo.model_validate(raw_m))
        except ValidationError:
            pass
    return ProviderCardOut(
        provider=provider,
        display_name=disp,
        configured=True,
        credential_id=cred.id,
        status=cred.status,
        key_hint=cred.key_hint,
        selected_model=cred.selected_model,
        available_models=models,
        last_tested_at=cred.last_tested_at,
        updated_at=cred.updated_at,
        last_error=cred.last_error,
    )


def _settings_out(row: AIProviderSetting) -> ProviderSettingsOut:
    return ProviderSettingsOut(
        default_provider=row.default_provider,
        default_model=row.default_model,
        fallback_enabled=row.fallback_enabled,
        fallback_provider=row.fallback_provider,
        fallback_model=row.fallback_model,
        temperature=row.temperature.quantize(Decimal("0.01")),
        max_output_tokens=row.max_output_tokens,
        request_timeout_seconds=row.request_timeout_seconds,
        max_requests_per_minute=row.max_requests_per_minute,
        daily_budget_usd=row.daily_budget_usd.quantize(Decimal("0.01")),
        monthly_budget_usd=row.monthly_budget_usd.quantize(Decimal("0.01")),
        default_analysis_frequency_seconds=row.default_analysis_frequency_seconds,
        updated_at=row.updated_at,
    )


async def _build_spend_out(
    svc: AIProviderService, user: CurrentUser, settings: AIProviderSetting
) -> SpendSummaryOut:
    sp = await svc.get_spend_summary(user)
    rem_day = max(Decimal(0), settings.daily_budget_usd - sp.daily_spent_usd).quantize(
        Decimal("0.000001")
    )
    rem_month = max(Decimal(0), settings.monthly_budget_usd - sp.monthly_spent_usd).quantize(
        Decimal("0.000001")
    )
    return SpendSummaryOut(
        daily_spent_usd=sp.daily_spent_usd,
        monthly_spent_usd=sp.monthly_spent_usd,
        daily_budget_remaining_usd=rem_day,
        monthly_budget_remaining_usd=rem_month,
        daily_requests=sp.daily_requests,
        monthly_requests=sp.monthly_requests,
        daily_tokens=sp.daily_tokens,
        monthly_tokens=sp.monthly_tokens,
    )


def _translate_provider_error(exc: Exception) -> ApiError:
    if isinstance(exc, ValueError):
        return ApiError(422, "invalid_ai_provider_input", str(exc))
    if isinstance(exc, LookupError):
        return ApiError(404, "ai_provider_credential_not_found", str(exc))
    if isinstance(exc, AIProviderNotConfiguredError):
        return ApiError(400, exc.code, str(exc))
    if isinstance(exc, AIProviderAuthError):
        return ApiError(401, exc.code, str(exc))
    if isinstance(exc, AIProviderRateLimitError):
        return ApiError(429, exc.code, str(exc))
    if isinstance(exc, AIProviderBudgetExceededError):
        return ApiError(429, exc.code, str(exc))
    if isinstance(exc, AIProviderError):
        return ApiError(502, exc.code, str(exc))
    return ApiError(500, "ai_provider_internal_error", "Unexpected AI provider error")


@router.get("", response_model=ProvidersOverviewOut)
async def list_providers_overview(
    user: CurrentUser,
    svc: ProviderSvc,
    db: DbSession,
) -> ProvidersOverviewOut:
    settings = await svc.get_or_create_settings(user)
    openai_cred = await svc.get_credential(user, "openai")
    gemini_cred = await svc.get_credential(user, "gemini")
    spend = await _build_spend_out(svc, user, settings)
    await db.commit()
    return ProvidersOverviewOut(
        providers=[
            _card_from_cred("openai", openai_cred),
            _card_from_cred("gemini", gemini_cred),
        ],
        settings=_settings_out(settings),
        spend=spend,
    )


@router.post(
    "/credentials",
    response_model=ProviderCardOut,
    status_code=status.HTTP_201_CREATED,
)
async def save_provider_credential(
    body: SaveCredentialRequest,
    user: VerifiedUser,
    svc: ProviderSvc,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> ProviderCardOut:
    await enforce_limit(limiter, rl.AI_PROVIDER_MUTATE_USER, str(user.id))
    try:
        cred = await svc.save_credential(
            user,
            provider=body.provider,
            api_key=body.api_key,
            selected_model=body.selected_model,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        await db.refresh(cred)
        return _card_from_cred(body.provider, cred)
    except Exception as exc:
        await db.rollback()
        raise _translate_provider_error(exc) from None


@router.put("/credentials/{credential_id}", response_model=ProviderCardOut)
async def update_provider_credential(
    credential_id: uuid.UUID,
    body: UpdateCredentialRequest,
    user: VerifiedUser,
    svc: ProviderSvc,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> ProviderCardOut:
    await enforce_limit(limiter, rl.AI_PROVIDER_MUTATE_USER, str(user.id))
    try:
        cred = await svc.update_credential_by_id(
            user,
            credential_id,
            api_key=body.api_key,
            selected_model=body.selected_model,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        await db.refresh(cred)
        prov: ProviderLiteral = "gemini" if cred.provider == "gemini" else "openai"
        return _card_from_cred(prov, cred)
    except Exception as exc:
        await db.rollback()
        raise _translate_provider_error(exc) from None


@router.delete("/credentials/{credential_id}", response_model=DeleteCredentialOut)
async def delete_provider_credential(
    credential_id: uuid.UUID,
    user: VerifiedUser,
    svc: ProviderSvc,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> DeleteCredentialOut:
    await enforce_limit(limiter, rl.AI_PROVIDER_MUTATE_USER, str(user.id))
    try:
        prov = await svc.delete_credential_by_id(
            user,
            credential_id,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        return DeleteCredentialOut(deleted=True, provider=prov)
    except Exception as exc:
        await db.rollback()
        raise _translate_provider_error(exc) from None


@router.post("/{provider}/test", response_model=ConnectionResult)
async def test_provider(
    provider: ProviderLiteral,
    user: VerifiedUser,
    svc: ProviderSvc,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> ConnectionResult:
    await enforce_limit(limiter, rl.AI_PROVIDER_TEST_USER, str(user.id))
    try:
        res = await svc.test_provider_connection(
            user,
            provider,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        return res
    except Exception as exc:
        await db.rollback()
        raise _translate_provider_error(exc) from None


@router.get("/{provider}/models", response_model=list[ModelInfo])
async def list_provider_models(
    provider: ProviderLiteral,
    user: CurrentUser,
    svc: ProviderSvc,
    db: DbSession,
    refresh: Annotated[bool, Query()] = False,
) -> list[ModelInfo]:
    try:
        models = await svc.list_available_models(user, provider, refresh=refresh)
        await db.commit()
        return models
    except Exception as exc:
        await db.rollback()
        raise _translate_provider_error(exc) from None


@router.get("/settings", response_model=ProviderSettingsOut)
async def get_provider_settings(
    user: CurrentUser,
    svc: ProviderSvc,
    db: DbSession,
) -> ProviderSettingsOut:
    row = await svc.get_or_create_settings(user)
    await db.commit()
    return _settings_out(row)


@router.put("/settings", response_model=ProviderSettingsOut)
async def update_provider_settings(
    body: UpdateProviderSettingsRequest,
    user: VerifiedUser,
    svc: ProviderSvc,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> ProviderSettingsOut:
    await enforce_limit(limiter, rl.AI_PROVIDER_MUTATE_USER, str(user.id))
    try:
        updates = body.model_dump(exclude_unset=True)
        row = await svc.update_settings(
            user,
            updates,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        await db.refresh(row)
        return _settings_out(row)
    except Exception as exc:
        await db.rollback()
        raise _translate_provider_error(exc) from None


@router.get("/usage", response_model=UsageHistoryOut)
async def list_provider_usage(
    user: CurrentUser,
    svc: ProviderSvc,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> UsageHistoryOut:
    settings = await svc.get_or_create_settings(user)
    spend = await _build_spend_out(svc, user, settings)
    rows = list(
        (
            await db.execute(
                select(AIUsageRecord)
                .where(AIUsageRecord.user_id == user.id)
                .order_by(desc(AIUsageRecord.created_at))
                .limit(limit)
            )
        ).scalars()
    )
    await db.commit()
    return UsageHistoryOut(
        spend=spend,
        items=[
            UsageRecordOut(
                id=r.id,
                provider=r.provider,
                model=r.model,
                operation=r.operation,
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
                total_tokens=r.total_tokens,
                estimated_cost_usd=r.estimated_cost_usd.quantize(Decimal("0.00000001")),
                latency_ms=r.latency_ms,
                status=r.status,
                used_fallback=r.used_fallback,
                error_code=r.error_code,
                created_at=r.created_at,
            )
            for r in rows
        ],
    )
