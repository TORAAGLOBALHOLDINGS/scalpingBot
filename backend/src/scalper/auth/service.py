"""Authentication business logic: registration, login, sessions, email flows, MFA."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.config import Settings
from scalper.core.email import EmailSender, OutgoingEmail
from scalper.core.errors import AppError
from scalper.core.ids import uuid7
from scalper.core.logging import get_logger
from scalper.db.models import EmailToken, User, UserSession
from scalper.domain.enums import EmailTokenPurpose
from scalper.security import passwords, totp
from scalper.security.crypto import KeyRing
from scalper.security.tokens import create_access_token, hash_token, new_opaque_token

log = get_logger("auth")


def INVALID_CREDENTIALS() -> AppError:
    return AppError(401, "invalid_credentials", "Invalid email or password")


def INVALID_TOKEN() -> AppError:
    return AppError(400, "invalid_token", "This link is invalid or has expired")


def SESSION_INVALID() -> AppError:
    return AppError(401, "session_invalid", "Session expired. Please sign in again.")


MFA_FIELD = "mfa_secret"


@dataclass(frozen=True, slots=True)
class ClientInfo:
    ip: str | None
    user_agent: str | None
    request_id: str | None


@dataclass(frozen=True, slots=True)
class IssuedSession:
    user: User
    session: UserSession
    access_token: str
    access_expires: datetime
    refresh_token: str
    refresh_expires: datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def normalize_email(raw: str) -> str:
    try:
        return validate_email(raw, check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise AppError(422, "invalid_email", "Invalid email address") from exc


class AuthService:
    def __init__(
        self,
        db: AsyncSession,
        settings: Settings,
        mailer: EmailSender,
        keyring: KeyRing,
        client: ClientInfo,
    ) -> None:
        self.db = db
        self.s = settings
        self.mailer = mailer
        self.keys = keyring
        self.client = client

    # ------------------------------------------------------------------ helpers
    def _audit(self, action: str, user_id: uuid.UUID | None, **details: object) -> None:
        record_audit(
            self.db, action=action, user_id=user_id, entity_type="user",
            entity_id=user_id, ip_address=self.client.ip, request_id=self.client.request_id,
            details=dict(details),
        )  # fmt: skip

    async def _user_by_email(self, email: str, *, for_update: bool = False) -> User | None:
        stmt = select(User).where(User.email == email)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def _lock_user(self, user_id: uuid.UUID) -> User:
        locked = (
            await self.db.execute(select(User).where(User.id == user_id).with_for_update())
        ).scalar_one_or_none()
        if locked is None or not locked.is_active:
            raise SESSION_INVALID()
        return locked

    async def _issue_email_token(
        self, user: User, purpose: EmailTokenPurpose, ttl: timedelta
    ) -> str:
        # Invalidate previous unused tokens of the same purpose.
        await self.db.execute(
            update(EmailToken)
            .where(
                EmailToken.user_id == user.id,
                EmailToken.purpose == purpose,
                EmailToken.used_at.is_(None),
            )
            .values(used_at=utcnow())
        )
        raw = new_opaque_token()
        self.db.add(
            EmailToken(
                user_id=user.id, purpose=purpose, token_hash=hash_token(raw),
                expires_at=utcnow() + ttl,
            )
        )  # fmt: skip
        return raw

    async def _consume_email_token(self, raw: str, purpose: EmailTokenPurpose) -> User:
        row = (
            await self.db.execute(
                select(EmailToken, User)
                .join(User, User.id == EmailToken.user_id)
                .where(EmailToken.token_hash == hash_token(raw), EmailToken.purpose == purpose)
                .with_for_update(of=EmailToken)
            )
        ).one_or_none()
        if row is None:
            raise INVALID_TOKEN()
        token, user = row
        if token.used_at is not None or token.expires_at <= utcnow() or not user.is_active:
            raise INVALID_TOKEN()
        token.used_at = utcnow()
        return user

    def _link(self, path: str, token: str) -> str:
        return f"{self.s.frontend_base_url.rstrip('/')}/{path}?token={token}"

    async def _send(self, to: str, subject: str, body: str) -> None:
        try:
            await self.mailer.send(OutgoingEmail(to=to, subject=subject, body=body))
        except Exception as exc:  # email outage must not break auth flows
            log.error("email_send_failed", subject=subject, error=type(exc).__name__)

    async def _create_session(
        self, user: User, *, family_id: uuid.UUID | None = None,
        rotated_from: uuid.UUID | None = None,
    ) -> IssuedSession:  # fmt: skip
        now = utcnow()
        raw_refresh = new_opaque_token(48)
        refresh_expires = now + timedelta(days=self.s.refresh_token_ttl_days)
        sess = UserSession(
            id=uuid7(),
            user_id=user.id,
            refresh_token_hash=hash_token(raw_refresh),
            family_id=family_id or uuid7(),
            rotated_from_id=rotated_from,
            user_agent=self.client.user_agent,
            ip_address=self.client.ip,
            expires_at=refresh_expires,
            last_used_at=now,
        )
        self.db.add(sess)
        await self.db.flush()
        access, access_exp = create_access_token(
            secret=self.s.jwt_secret.get_secret_value(),
            user_id=user.id,
            session_id=sess.id,
            role=user.role.value,
            ttl_seconds=self.s.access_token_ttl_seconds,
            now=now,
        )
        return IssuedSession(user, sess, access, access_exp, raw_refresh, refresh_expires)

    async def _revoke_sessions(
        self, user_id: uuid.UUID, reason: str, *, except_id: uuid.UUID | None = None
    ) -> None:
        stmt = (
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=utcnow(), revoked_reason=reason)
        )
        if except_id is not None:
            stmt = stmt.where(UserSession.id != except_id)
        await self.db.execute(stmt)

    # ------------------------------------------------------------- registration
    async def register(self, email: str, password: str, display_name: str | None) -> None:
        """Always succeeds from the caller's perspective (prevents account enumeration)."""
        email = normalize_email(email)
        existing = await self._user_by_email(email)
        if existing is not None:
            await self._send(
                email,
                "Sign-up attempt for your Scalper account",
                "Someone tried to create a Scalper account with this email address, which "
                "already has an account. If this was you, sign in or reset your password. "
                "Otherwise you can ignore this message.",
            )
            self._audit("register_duplicate", existing.id)
            await self.db.commit()
            return
        user = User(
            id=uuid7(),
            email=email,
            password_hash=passwords.hash_password(password),
            display_name=display_name,
        )
        self.db.add(user)
        await self.db.flush()
        raw = await self._issue_email_token(
            user, EmailTokenPurpose.VERIFY_EMAIL, timedelta(hours=self.s.email_verify_ttl_hours)
        )
        self._audit("register", user.id)
        await self.db.commit()
        await self._send(
            email,
            "Verify your Scalper email address",
            f"Confirm your email address:\n\n{self._link('verify-email', raw)}\n\n"
            f"This link expires in {self.s.email_verify_ttl_hours} hours.",
        )

    async def verify_email(self, raw_token: str) -> None:
        user = await self._consume_email_token(raw_token, EmailTokenPurpose.VERIFY_EMAIL)
        if user.email_verified_at is None:
            user.email_verified_at = utcnow()
        self._audit("email_verified", user.id)
        await self.db.commit()

    async def resend_verification(self, user: User) -> None:
        if user.email_verified_at is not None:
            return
        raw = await self._issue_email_token(
            user, EmailTokenPurpose.VERIFY_EMAIL, timedelta(hours=self.s.email_verify_ttl_hours)
        )
        await self.db.commit()
        await self._send(
            user.email,
            "Verify your Scalper email address",
            f"Confirm your email address:\n\n{self._link('verify-email', raw)}",
        )

    # -------------------------------------------------------------------- login
    async def login(self, email: str, password: str, totp_code: str | None) -> IssuedSession:
        try:
            email = normalize_email(email)
        except AppError:
            raise INVALID_CREDENTIALS() from None
        user = await self._user_by_email(email, for_update=True)
        now = utcnow()

        password_ok = passwords.verify_password(user.password_hash if user else None, password)
        if user is None:
            raise INVALID_CREDENTIALS()
        if user.locked_until is not None and user.locked_until > now:
            self._audit("login_blocked_locked", user.id)
            await self.db.commit()
            raise INVALID_CREDENTIALS()
        if not password_ok or not user.is_active:
            await self._register_failure(user, "bad_password")
            raise INVALID_CREDENTIALS()

        if user.mfa_enabled:
            if not totp_code:
                raise AppError(
                    401,
                    "mfa_required",
                    "Enter the code from your authenticator app or a recovery code",
                )
            if not self.verify_mfa_challenge(user, totp_code):
                await self._register_failure(user, "bad_mfa")
                raise AppError(401, "invalid_mfa_code", "Invalid authentication code")

        user.failed_login_count = 0
        user.locked_until = None
        user.last_login_at = now
        if passwords.needs_rehash(user.password_hash):
            user.password_hash = passwords.hash_password(password)
        issued = await self._create_session(user)
        self._audit("login", user.id, session_id=str(issued.session.id))
        await self.db.commit()
        return issued

    async def _register_failure(self, user: User, reason: str) -> None:
        user.failed_login_count += 1
        locked = user.failed_login_count >= self.s.max_failed_logins
        if locked:
            user.locked_until = utcnow() + timedelta(minutes=self.s.lockout_minutes)
            user.failed_login_count = 0
        self._audit("login_failed", user.id, reason=reason, locked=locked)
        await self.db.commit()
        if locked:
            await self._send(
                user.email,
                "Scalper account temporarily locked",
                f"Too many failed sign-in attempts. Sign-in is blocked for "
                f"{self.s.lockout_minutes} minutes. If this wasn't you, reset your password.",
            )

    # ----------------------------------------------------------------- sessions
    async def refresh(self, raw_refresh: str | None) -> IssuedSession:
        if not raw_refresh:
            raise SESSION_INVALID()
        row = (
            await self.db.execute(
                select(UserSession, User)
                .join(User, User.id == UserSession.user_id)
                .where(UserSession.refresh_token_hash == hash_token(raw_refresh))
                .with_for_update(of=UserSession)
            )
        ).one_or_none()
        if row is None:
            raise SESSION_INVALID()
        sess, user = row
        now = utcnow()
        if sess.revoked_at is not None:
            if sess.revoked_reason == "rotated":
                # A rotated (already used) refresh token was presented again: likely theft.
                await self.db.execute(
                    update(UserSession)
                    .where(
                        UserSession.family_id == sess.family_id, UserSession.revoked_at.is_(None)
                    )
                    .values(revoked_at=now, revoked_reason="reuse_detected")
                )
                self._audit("refresh_token_reuse_detected", user.id, family_id=str(sess.family_id))
                await self.db.commit()
                log.warning("refresh_token_reuse_detected", user_id=str(user.id))
            raise SESSION_INVALID()
        if sess.expires_at <= now or not user.is_active:
            raise SESSION_INVALID()
        sess.revoked_at = now
        sess.revoked_reason = "rotated"
        issued = await self._create_session(user, family_id=sess.family_id, rotated_from=sess.id)
        await self.db.commit()
        return issued

    async def logout(self, session: UserSession) -> None:
        if session.revoked_at is None:
            session.revoked_at = utcnow()
            session.revoked_reason = "logout"
        self._audit("logout", session.user_id, session_id=str(session.id))
        await self.db.commit()

    async def logout_all(self, user: User) -> None:
        await self._revoke_sessions(user.id, "logout_all")
        self._audit("logout_all", user.id)
        await self.db.commit()

    # ---------------------------------------------------------------- passwords
    async def forgot_password(self, email: str) -> None:
        try:
            email = normalize_email(email)
        except AppError:
            return
        user = await self._user_by_email(email)
        if user is None or not user.is_active:
            return
        raw = await self._issue_email_token(
            user,
            EmailTokenPurpose.RESET_PASSWORD,
            timedelta(minutes=self.s.password_reset_ttl_minutes),
        )
        self._audit("password_reset_requested", user.id)
        await self.db.commit()
        await self._send(
            email,
            "Reset your Scalper password",
            f"Reset your password:\n\n{self._link('reset-password', raw)}\n\n"
            f"This link expires in {self.s.password_reset_ttl_minutes} minutes. "
            "If you didn't request this, ignore this email.",
        )

    async def reset_password(self, raw_token: str, new_password: str) -> None:
        user = await self._consume_email_token(raw_token, EmailTokenPurpose.RESET_PASSWORD)
        locked_user = await self._lock_user(user.id)
        if locked_user.email_verified_at is None:
            # Proving inbox ownership via reset link verifies email and clears unverified MFA.
            locked_user.email_verified_at = utcnow()
            locked_user.mfa_enabled = False
            locked_user.mfa_secret_enc = None
            locked_user.mfa_last_step = None
            locked_user.mfa_recovery_hashes = []
        locked_user.password_hash = passwords.hash_password(new_password)
        locked_user.failed_login_count = 0
        locked_user.locked_until = None
        await self._revoke_sessions(locked_user.id, "password_reset")
        self._audit("password_reset", locked_user.id)
        await self.db.commit()
        await self._send(
            locked_user.email,
            "Your Scalper password was changed",
            "Your password was reset and all sessions were signed out. "
            "If this wasn't you, contact support immediately.",
        )

    async def change_password(
        self,
        user: User,
        current_session: UserSession,
        current: str,
        new: str,
        totp_code: str | None = None,
    ) -> None:
        locked_user = await self._lock_user(user.id)
        if not passwords.verify_password(locked_user.password_hash, current):
            await self._register_failure(locked_user, "bad_current_password")
            raise AppError(400, "invalid_password", "Current password is incorrect")
        if locked_user.mfa_enabled:
            if not totp_code:
                raise AppError(
                    401,
                    "mfa_required",
                    "Enter your 6-digit authenticator code or recovery code to change password",
                )
            if not self.verify_mfa_challenge(locked_user, totp_code):
                await self._register_failure(locked_user, "bad_mfa_password_change")
                raise AppError(400, "invalid_mfa_code", "Invalid authentication code")
        locked_user.password_hash = passwords.hash_password(new)
        locked_user.failed_login_count = 0
        await self._revoke_sessions(
            locked_user.id, "password_changed", except_id=current_session.id
        )
        self._audit("password_changed", locked_user.id)
        await self.db.commit()

    # ---------------------------------------------------------------------- MFA
    def _mfa_secret(self, user: User) -> str:
        if not user.mfa_secret_enc:
            raise AppError(400, "mfa_not_configured", "MFA is not configured")
        return self.keys.open_text(str(user.id), MFA_FIELD, user.mfa_secret_enc)

    def verify_mfa_challenge(self, locked_user: User, code: str) -> bool:
        """Verify either a 6-digit TOTP code or a single-use recovery code on ``locked_user``."""
        step = totp.match_totp_step(
            self._mfa_secret(locked_user), code, last_used_step=locked_user.mfa_last_step
        )
        if step is not None:
            locked_user.mfa_last_step = step
            return True
        remaining = totp.consume_recovery_code(code, locked_user.mfa_recovery_hashes or [])
        if remaining is not None:
            locked_user.mfa_recovery_hashes = remaining
            self._audit("mfa_recovery_code_used", locked_user.id, remaining=len(remaining))
            return True
        return False

    async def mfa_setup(self, user: User) -> tuple[str, str]:
        locked_user = await self._lock_user(user.id)
        if locked_user.mfa_enabled:
            raise AppError(409, "mfa_already_enabled", "MFA is already enabled")
        secret = totp.new_totp_secret()
        locked_user.mfa_secret_enc = self.keys.seal_text(str(locked_user.id), MFA_FIELD, secret)
        locked_user.mfa_last_step = None
        locked_user.mfa_recovery_hashes = []
        self._audit("mfa_setup_started", locked_user.id)
        await self.db.commit()
        return secret, totp.provisioning_uri(secret, locked_user.email)

    async def mfa_enable(self, user: User, code: str) -> list[str]:
        locked_user = await self._lock_user(user.id)
        if locked_user.mfa_enabled:
            raise AppError(409, "mfa_already_enabled", "MFA is already enabled")
        step = totp.match_totp_step(
            self._mfa_secret(locked_user), code, last_used_step=locked_user.mfa_last_step
        )
        if step is None:
            raise AppError(400, "invalid_mfa_code", "Invalid authentication code")
        recovery_codes, recovery_hashes = totp.generate_recovery_codes()
        locked_user.mfa_enabled = True
        locked_user.mfa_last_step = step
        locked_user.mfa_recovery_hashes = recovery_hashes
        self._audit("mfa_enabled", locked_user.id, recovery_codes_issued=len(recovery_codes))
        await self.db.commit()
        return recovery_codes

    async def mfa_regenerate_recovery_codes(
        self, user: User, password: str, code: str
    ) -> list[str]:
        locked_user = await self._lock_user(user.id)
        if not locked_user.mfa_enabled:
            raise AppError(400, "mfa_not_enabled", "MFA is not enabled")
        if not passwords.verify_password(locked_user.password_hash, password):
            await self._register_failure(locked_user, "bad_mfa_regen_password")
            raise AppError(400, "invalid_password", "Current password is incorrect")
        step = totp.match_totp_step(
            self._mfa_secret(locked_user), code, last_used_step=locked_user.mfa_last_step
        )
        if step is None:
            await self._register_failure(locked_user, "bad_mfa_regen_code")
            raise AppError(400, "invalid_mfa_code", "Invalid authentication code")
        recovery_codes, recovery_hashes = totp.generate_recovery_codes()
        locked_user.mfa_last_step = step
        locked_user.mfa_recovery_hashes = recovery_hashes
        self._audit(
            "mfa_recovery_codes_regenerated",
            locked_user.id,
            recovery_codes_issued=len(recovery_codes),
        )
        await self.db.commit()
        return recovery_codes

    async def mfa_disable(self, user: User, password: str, code: str) -> None:
        locked_user = await self._lock_user(user.id)
        if not locked_user.mfa_enabled:
            raise AppError(400, "mfa_not_enabled", "MFA is not enabled")
        if not passwords.verify_password(locked_user.password_hash, password):
            await self._register_failure(locked_user, "bad_mfa_disable_password")
            raise AppError(400, "invalid_password", "Current password is incorrect")
        if not self.verify_mfa_challenge(locked_user, code):
            await self._register_failure(locked_user, "bad_mfa_disable_code")
            raise AppError(400, "invalid_mfa_code", "Invalid authentication code")
        locked_user.mfa_enabled = False
        locked_user.mfa_secret_enc = None
        locked_user.mfa_last_step = None
        locked_user.mfa_recovery_hashes = []
        self._audit("mfa_disabled", locked_user.id)
        await self.db.commit()
