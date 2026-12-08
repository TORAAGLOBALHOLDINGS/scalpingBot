"""Exchange account endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from scalper.api.deps import (
    CurrentUser,
    DbSession,
    Keys,
    Limiter,
    ReqCtx,
    SettingsDep,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.schemas.exchanges import (
    BalanceOut,
    BalancesResponse,
    ConnectExchangeRequest,
    ConnectExchangeResponse,
    CredentialFieldOut,
    DisconnectResponse,
    ExchangeAccountOut,
    FeeTierOut,
    SupportedExchangeOut,
)
from scalper.core import ratelimit as rl
from scalper.db.models import ExchangeAccount
from scalper.exchanges.base import AccountAdapterFactory
from scalper.exchanges.registry import build_account_adapter, list_specs
from scalper.exchanges.service import ExchangeAccountService

router = APIRouter(prefix="/api/exchanges", tags=["exchanges"])


def get_account_adapter_factory() -> AccountAdapterFactory:
    return build_account_adapter


def get_exchange_service(
    db: DbSession,
    settings: SettingsDep,
    keys: Keys,
    ctx: ReqCtx,
    factory: Annotated[AccountAdapterFactory, Depends(get_account_adapter_factory)],
) -> ExchangeAccountService:
    return ExchangeAccountService(db, settings, keys, factory, ip=ctx.ip, request_id=ctx.request_id)


Service = Annotated[ExchangeAccountService, Depends(get_exchange_service)]


def _out(acct: ExchangeAccount, key_hint: str | None) -> ExchangeAccountOut:
    perms = acct.permissions or {}
    return ExchangeAccountOut(
        id=acct.id,
        exchange=acct.exchange,
        environment=acct.environment,
        label=acct.label,
        status=acct.status,
        key_hint=key_hint,
        can_view=perms.get("can_view"),
        can_trade=perms.get("can_trade"),
        transfer_enabled=acct.transfer_enabled,
        portfolio_id=acct.portfolio_id,
        fee_tier=FeeTierOut(**acct.fee_tier) if acct.fee_tier else None,
        last_validated_at=acct.last_validated_at,
        last_error=acct.last_error,
        created_at=acct.created_at,
    )


@router.get("/supported", response_model=list[SupportedExchangeOut])
async def supported(_user: CurrentUser) -> list[SupportedExchangeOut]:
    return [
        SupportedExchangeOut(
            id=s.id,
            display_name=s.display_name,
            environments=sorted(s.user_connectable_environments),
            default_symbol=s.default_symbol,
            credential_fields=[
                CredentialFieldOut(name=f.name, label=f.label, help=f.help, multiline=f.multiline)
                for f in s.credential_fields
            ],
            setup_instructions=list(s.setup_instructions),
            capabilities=s.capabilities.to_json(),
        )
        for s in list_specs()
    ]


@router.post(
    "/connect", status_code=status.HTTP_201_CREATED, response_model=ConnectExchangeResponse
)
async def connect(
    body: ConnectExchangeRequest, user: VerifiedUser, svc: Service, limiter: Limiter, db: DbSession
) -> ConnectExchangeResponse:
    await enforce_limit(limiter, rl.EXCHANGE_CONNECT_USER, str(user.id))
    result = await svc.connect(
        user,
        exchange=body.exchange,
        environment=body.environment,
        label=body.label,
        api_key=body.api_key,
        api_secret=body.api_secret.get_secret_value(),
    )
    await db.refresh(result.account)
    return ConnectExchangeResponse(
        account=_out(result.account, result.key_hint), warnings=result.warnings
    )


@router.get("", response_model=list[ExchangeAccountOut])
async def list_accounts(user: VerifiedUser, svc: Service) -> list[ExchangeAccountOut]:
    return [_out(a, h) for a, h in await svc.list_accounts(user)]


@router.get("/{account_id}/balances", response_model=BalancesResponse)
async def balances(
    account_id: uuid.UUID, user: VerifiedUser, svc: Service, limiter: Limiter
) -> BalancesResponse:
    await enforce_limit(limiter, rl.EXCHANGE_BALANCE_USER, str(user.id))
    acct, bals, fetched_at = await svc.balances(user, account_id)
    return BalancesResponse(
        account_id=acct.id,
        exchange=acct.exchange,
        environment=acct.environment,
        fetched_at=fetched_at,
        balances=[
            BalanceOut(asset=b.asset, available=b.available, hold=b.hold, total=b.total)
            for b in bals
        ],
    )


@router.post("/{account_id}/validate", response_model=ConnectExchangeResponse)
async def revalidate(
    account_id: uuid.UUID, user: VerifiedUser, svc: Service, limiter: Limiter, db: DbSession
) -> ConnectExchangeResponse:
    await enforce_limit(limiter, rl.EXCHANGE_CONNECT_USER, str(user.id))
    acct, warnings = await svc.revalidate(user, account_id)
    await db.refresh(acct)
    hint = next((h for a, h in await svc.list_accounts(user) if a.id == acct.id), None)
    return ConnectExchangeResponse(account=_out(acct, hint), warnings=warnings)


@router.delete("/{account_id}", response_model=DisconnectResponse)
async def disconnect(account_id: uuid.UUID, user: VerifiedUser, svc: Service) -> DisconnectResponse:
    await svc.disconnect(user, account_id)
    return DisconnectResponse(message="Exchange account disconnected")
