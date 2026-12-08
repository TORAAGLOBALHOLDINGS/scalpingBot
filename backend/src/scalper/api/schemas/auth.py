"""Request/response models for auth and user profile endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from scalper.domain.enums import UserRole
from scalper.security.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH

Password = Annotated[str, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)]
# Login accepts any length up to the max so policy changes don't lock out users.
LoginPassword = Annotated[str, Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)]
Email = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=320)]
Token = Annotated[
    str, StringConstraints(min_length=16, max_length=256, pattern=r"^[A-Za-z0-9_\-]+$")
]
TotpCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{6}$")]
MfaOrRecoveryCode = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        pattern=r"^(\d{6}|[A-Za-z0-9]{4}-?[A-Za-z0-9]{4})$",
    ),
]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterRequest(StrictModel):
    email: Email
    password: Password
    display_name: DisplayName | None = None


class LoginRequest(StrictModel):
    email: Email
    password: LoginPassword
    totp_code: MfaOrRecoveryCode | None = None


class TokenRequest(StrictModel):
    token: Token


class ForgotPasswordRequest(StrictModel):
    email: Email


class ResetPasswordRequest(StrictModel):
    token: Token
    new_password: Password


class ChangePasswordRequest(StrictModel):
    current_password: LoginPassword
    new_password: Password
    totp_code: MfaOrRecoveryCode | None = None


class MfaCodeRequest(StrictModel):
    code: TotpCode


class MfaDisableRequest(StrictModel):
    password: LoginPassword
    code: MfaOrRecoveryCode


class MfaRegenerateRequest(StrictModel):
    password: LoginPassword
    code: TotpCode


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MessageResponse(BaseModel):
    message: str


class MfaEnableResponse(MessageResponse):
    recovery_codes: list[str] = Field(default_factory=list)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str | None
    role: UserRole
    email_verified: bool
    mfa_enabled: bool
    mfa_recovery_codes_remaining: int = 0
    created_at: datetime
    last_login_at: datetime | None
    preferences: dict[str, Any]

    @classmethod
    def from_user(cls, user: Any) -> UserOut:
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            email_verified=user.email_verified_at is not None,
            mfa_enabled=user.mfa_enabled,
            mfa_recovery_codes_remaining=len(getattr(user, "mfa_recovery_hashes", None) or []),
            created_at=user.created_at,
            last_login_at=user.last_login_at,
            preferences=user.preferences or {},
        )


class SessionOut(BaseModel):
    user: UserOut
    access_expires_at: datetime


class UpdateProfileRequest(StrictModel):
    display_name: DisplayName | None = None
    preferences: dict[str, str | int | bool | None] | None = Field(default=None, max_length=50)


class SessionInfo(BaseModel):
    id: uuid.UUID
    created_at: datetime
    last_used_at: datetime | None
    ip_address: str | None
    user_agent: str | None
    current: bool
