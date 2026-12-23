"""Exchange account endpoints."""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

import httpx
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
    LinkMt5BridgeRequest,
    Mt5BridgeStatusResponse,
    SupportedExchangeOut,
)
from scalper.core import ratelimit as rl
from scalper.core.errors import AppError
from scalper.db.models import ExchangeAccount
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import AccountAdapterFactory, ExchangeError
from scalper.exchanges.mt5.client import (
    Mt5BridgeClient,
    Mt5Credentials,
    validate_mt5_bridge_url,
)
from scalper.exchanges.registry import build_account_adapter, list_specs
from scalper.exchanges.service import ExchangeAccountService

router = APIRouter(prefix="/api/exchanges", tags=["exchanges"])


def get_account_adapter_factory() -> AccountAdapterFactory:
    return build_account_adapter


def get_mt5_bridge_transport() -> httpx.AsyncBaseTransport | None:
    """Injectable transport hook so tests can route against an in-process MT5 Bridge ASGI app."""
    return None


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


def _parse_opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None


async def _fetch_managed_mt5_session(
    settings: SettingsDep,
    transport: httpx.AsyncBaseTransport | None,
) -> tuple[str | None, str | None, dict[str, Any] | None, str | None]:
    raw_url = (settings.mt5_bridge_url or "").strip()
    token = (
        settings.mt5_bridge_token.get_secret_value().strip() if settings.mt5_bridge_token else ""
    )
    if not raw_url or not token:
        return (raw_url or None, None, None, None)
    try:
        allow_local = settings.app_env.value != "production"
        clean_url = validate_mt5_bridge_url(
            raw_url,
            require_https=not allow_local,
            allow_loopback=allow_local,
        )
    except ValueError as exc:
        return (None, None, None, str(exc))

    client = Mt5BridgeClient(
        ExchangeEnvironment.SANDBOX,
        Mt5Credentials(account_login="bridgeprobe", bridge_token=token, bridge_url=clean_url),
        base_url=clean_url,
        transport=transport,
        ca_cert_path=settings.mt5_bridge_ca_cert,
    )
    try:
        data = await client.get("/v1/bridge/session", auth=True)
        if not isinstance(data, dict):
            return (clean_url, token, None, "Invalid /v1/bridge/session payload from MT5 Bridge.")
        return (clean_url, token, data, None)
    except ExchangeError as exc:
        return (clean_url, token, None, str(exc)[:240])
    finally:
        await client.close()


@router.get("/mt5-bridge/status", response_model=Mt5BridgeStatusResponse)
async def mt5_bridge_status(
    _user: VerifiedUser,
    settings: SettingsDep,
    transport: Annotated[httpx.AsyncBaseTransport | None, Depends(get_mt5_bridge_transport)],
) -> Mt5BridgeStatusResponse:
    clean_url, token, sess, err = await _fetch_managed_mt5_session(settings, transport)
    novnc = (settings.mt5_bridge_novnc_url or "").strip() or None
    if not clean_url or not token:
        return Mt5BridgeStatusResponse(
            configured=False,
            reachable=False,
            bridge_url=clean_url,
            novnc_url=novnc,
            error=err
            or (
                "Managed MT5 Bridge container is not configured yet "
                "(set SCALPER_MT5_BRIDGE_URL & SCALPER_MT5_BRIDGE_TOKEN and start --profile mt5)."
            ),
        )
    if sess is None:
        return Mt5BridgeStatusResponse(
            configured=True,
            reachable=False,
            bridge_url=clean_url,
            novnc_url=novnc,
            error=err or "MT5 Bridge container is unreachable.",
        )

    logged_in = bool(sess.get("logged_in", False))
    is_demo_val = sess.get("is_demo") if isinstance(sess.get("is_demo"), bool) else None
    rec_env: ExchangeEnvironment | None = None
    if logged_in:
        rec_env = (
            ExchangeEnvironment.SANDBOX
            if is_demo_val is not False
            else ExchangeEnvironment.PRODUCTION
        )

    return Mt5BridgeStatusResponse(
        configured=True,
        reachable=True,
        bridge_url=clean_url,
        novnc_url=novnc,
        terminal_running=bool(sess.get("terminal_running", False)),
        ipc_connected=bool(sess.get("ipc_connected", False)),
        novnc_ready=bool(sess.get("novnc_ready", False)),
        logged_in=logged_in,
        account_login=str(sess["login"]) if sess.get("login") else None,
        broker_server=str(sess["server"]) if sess.get("server") else None,
        currency=str(sess["currency"]) if sess.get("currency") else None,
        balance=_parse_opt_dec(sess.get("balance")),
        free_margin=_parse_opt_dec(sess.get("free_margin")),
        leverage=int(sess["leverage"]) if sess.get("leverage") else None,
        trade_allowed=bool(sess.get("trade_allowed", False)),
        trade_expert=bool(sess.get("trade_expert", False)),
        investor_mode=bool(sess.get("investor_mode", False)),
        is_demo=is_demo_val,
        recommended_environment=rec_env,
        error=str(sess["error"]) if sess.get("error") else None,
    )


@router.post(
    "/mt5-bridge/link",
    status_code=status.HTTP_201_CREATED,
    response_model=ConnectExchangeResponse,
)
async def link_mt5_bridge(
    body: LinkMt5BridgeRequest,
    user: VerifiedUser,
    svc: Service,
    settings: SettingsDep,
    limiter: Limiter,
    db: DbSession,
    transport: Annotated[httpx.AsyncBaseTransport | None, Depends(get_mt5_bridge_transport)],
) -> ConnectExchangeResponse:
    await enforce_limit(limiter, rl.EXCHANGE_CONNECT_USER, str(user.id))
    clean_url, token, sess, err = await _fetch_managed_mt5_session(settings, transport)
    if not clean_url or not token:
        raise AppError(
            503,
            "mt5_bridge_not_configured",
            err or "Managed MT5 Bridge container is not configured on this host.",
        )
    if sess is None:
        raise AppError(
            503,
            "mt5_bridge_unreachable",
            err or "MT5 Bridge container is unreachable. Verify `--profile mt5` is running.",
        )
    login = str(sess.get("login") or "").strip()
    if not sess.get("logged_in") or not login:
        raise AppError(
            409,
            "mt5_terminal_not_logged_in",
            "No broker account is logged into the MT5 terminal UI yet. Open the MT5 UI (noVNC) "
            "and sign into your broker account first.",
        )
    if body.expected_account_login and body.expected_account_login != login:
        raise AppError(
            409,
            "mt5_account_changed",
            f"MT5 terminal is currently logged into {login}, which differs from "
            f"{body.expected_account_login}. Refresh status and try again.",
        )

    is_demo = sess.get("is_demo")
    target_env = body.environment or (
        ExchangeEnvironment.SANDBOX if is_demo is not False else ExchangeEnvironment.PRODUCTION
    )
    composite_key = f"{clean_url}|{login}"

    result = await svc.connect(
        user,
        exchange="mt5",
        environment=target_env,
        label=body.label,
        api_key=composite_key,
        api_secret=token,
    )
    await db.refresh(result.account)
    return ConnectExchangeResponse(
        account=_out(result.account, result.key_hint),
        warnings=result.warnings,
    )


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
