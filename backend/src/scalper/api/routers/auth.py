"""Authentication endpoints (cookie-based sessions)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from scalper.api.cookies import (
    REFRESH_COOKIE,
    clear_auth_cookies,
    set_auth_cookies,
    set_csrf_cookie,
)
from scalper.api.deps import (
    Auth,
    CurrentUser,
    DbSession,
    Keys,
    Limiter,
    Mailer,
    ReqCtx,
    SettingsDep,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    MfaCodeRequest,
    MfaDisableRequest,
    MfaEnableResponse,
    MfaRegenerateRequest,
    MfaSetupResponse,
    RegisterRequest,
    ResetPasswordRequest,
    SessionOut,
    TokenRequest,
    UserOut,
)
from scalper.auth.service import AuthService, ClientInfo, IssuedSession, utcnow
from scalper.core import ratelimit as rl
from scalper.security.tokens import new_opaque_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


def get_auth_service(
    db: DbSession, settings: SettingsDep, mailer: Mailer, keys: Keys, ctx: ReqCtx
) -> AuthService:
    return AuthService(
        db, settings, mailer, keys, ClientInfo(ctx.ip, ctx.user_agent, ctx.request_id)
    )


Service = Annotated[AuthService, Depends(get_auth_service)]


def _session_response(
    response: Response, settings: SettingsDep, issued: IssuedSession
) -> SessionOut:
    set_auth_cookies(
        response, settings, access_token=issued.access_token,
        access_expires=issued.access_expires, refresh_token=issued.refresh_token,
        refresh_expires=issued.refresh_expires, now=utcnow(),
    )  # fmt: skip
    # Rotate the CSRF token on every authentication event.
    set_csrf_cookie(response, settings, new_opaque_token())
    return SessionOut(user=UserOut.from_user(issued.user), access_expires_at=issued.access_expires)


@router.get("/csrf", response_model=MessageResponse)
async def csrf(response: Response, settings: SettingsDep, request: Request) -> MessageResponse:
    if not request.cookies.get("sc_csrf"):
        set_csrf_cookie(response, settings, new_opaque_token())
    return MessageResponse(message="ok")


@router.post("/register", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse)
async def register(
    body: RegisterRequest, svc: Service, limiter: Limiter, ctx: ReqCtx
) -> MessageResponse:
    await enforce_limit(limiter, rl.REGISTER_IP, ctx.ip)
    await svc.register(body.email, body.password, body.display_name)
    return MessageResponse(
        message="If the address can be registered, a verification email has been sent."
    )


@router.post("/login", response_model=SessionOut)
async def login(
    body: LoginRequest, response: Response, svc: Service, limiter: Limiter, ctx: ReqCtx,
    settings: SettingsDep,
) -> SessionOut:  # fmt: skip
    await enforce_limit(limiter, rl.LOGIN_IP, ctx.ip)
    await enforce_limit(limiter, rl.LOGIN_EMAIL, body.email.lower())
    issued = await svc.login(body.email, body.password, body.totp_code)
    return _session_response(response, settings, issued)


@router.post("/refresh", response_model=SessionOut)
async def refresh(
    request: Request, response: Response, svc: Service, limiter: Limiter, ctx: ReqCtx,
    settings: SettingsDep,
) -> SessionOut:  # fmt: skip
    await enforce_limit(limiter, rl.REFRESH_IP, ctx.ip)
    try:
        issued = await svc.refresh(request.cookies.get(REFRESH_COOKIE))
    except Exception:
        clear_auth_cookies(response, settings)
        raise
    return _session_response(response, settings, issued)


@router.post("/logout", response_model=MessageResponse)
async def logout(
    auth: Auth, svc: Service, response: Response, settings: SettingsDep
) -> MessageResponse:
    await svc.logout(auth.session)
    clear_auth_cookies(response, settings)
    return MessageResponse(message="Signed out")


@router.post("/logout-all", response_model=MessageResponse)
async def logout_all(
    user: CurrentUser, svc: Service, response: Response, settings: SettingsDep
) -> MessageResponse:
    await svc.logout_all(user)
    clear_auth_cookies(response, settings)
    return MessageResponse(message="All sessions signed out")


@router.post("/verify-email", response_model=MessageResponse)
async def verify_email(
    body: TokenRequest, svc: Service, limiter: Limiter, ctx: ReqCtx
) -> MessageResponse:
    await enforce_limit(limiter, rl.VERIFY_IP, ctx.ip)
    await svc.verify_email(body.token)
    return MessageResponse(message="Email verified")


@router.post("/resend-verification", response_model=MessageResponse)
async def resend_verification(user: CurrentUser, svc: Service, limiter: Limiter) -> MessageResponse:
    await enforce_limit(limiter, rl.VERIFY_IP, str(user.id))
    await svc.resend_verification(user)
    return MessageResponse(message="If your email is unverified, a new link has been sent.")


@router.post(
    "/forgot-password", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse
)
async def forgot_password(
    body: ForgotPasswordRequest, svc: Service, limiter: Limiter, ctx: ReqCtx
) -> MessageResponse:
    await enforce_limit(limiter, rl.PASSWORD_RESET_IP, ctx.ip)
    await enforce_limit(limiter, rl.PASSWORD_RESET_EMAIL, body.email.lower())
    await svc.forgot_password(body.email)
    return MessageResponse(message="If an account exists, a reset link has been sent.")


@router.post("/reset-password", response_model=MessageResponse)
async def reset_password(
    body: ResetPasswordRequest, svc: Service, limiter: Limiter, ctx: ReqCtx
) -> MessageResponse:
    await enforce_limit(limiter, rl.PASSWORD_RESET_IP, ctx.ip)
    await svc.reset_password(body.token, body.new_password)
    return MessageResponse(message="Password updated. Please sign in.")


@router.post("/mfa/setup", response_model=MfaSetupResponse)
async def mfa_setup(user: VerifiedUser, svc: Service, limiter: Limiter) -> MfaSetupResponse:
    await enforce_limit(limiter, rl.MFA_USER, str(user.id))
    secret, uri = await svc.mfa_setup(user)
    return MfaSetupResponse(secret=secret, otpauth_uri=uri)


@router.post("/mfa/enable", response_model=MfaEnableResponse)
async def mfa_enable(
    body: MfaCodeRequest, user: VerifiedUser, svc: Service, limiter: Limiter
) -> MfaEnableResponse:
    await enforce_limit(limiter, rl.MFA_USER, str(user.id))
    recovery_codes = await svc.mfa_enable(user, body.code)
    return MfaEnableResponse(message="MFA enabled", recovery_codes=recovery_codes)


@router.post("/mfa/recovery-codes", response_model=MfaEnableResponse)
async def mfa_regenerate_recovery_codes(
    body: MfaRegenerateRequest, user: VerifiedUser, svc: Service, limiter: Limiter
) -> MfaEnableResponse:
    await enforce_limit(limiter, rl.MFA_USER, str(user.id))
    recovery_codes = await svc.mfa_regenerate_recovery_codes(user, body.password, body.code)
    return MfaEnableResponse(
        message="MFA recovery codes regenerated", recovery_codes=recovery_codes
    )


@router.post("/mfa/disable", response_model=MessageResponse)
async def mfa_disable(
    body: MfaDisableRequest, user: VerifiedUser, svc: Service, limiter: Limiter
) -> MessageResponse:
    await enforce_limit(limiter, rl.MFA_USER, str(user.id))
    await svc.mfa_disable(user, body.password, body.code)
    return MessageResponse(message="MFA disabled")
