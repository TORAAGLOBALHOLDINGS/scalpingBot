"""Authentication, session, MFA and RBAC behaviour through the HTTP API."""

from __future__ import annotations

import pyotp
import pytest
from sqlalchemy import func, select, text

from scalper.db.models import AuditLog, User, UserSession
from scalper.domain.enums import UserRole
from tests.integration.conftest import PASSWORD, ApiHarness

pytestmark = pytest.mark.integration


async def user_row(api: ApiHarness, email: str = "trader@example.com") -> User:
    api.session.expire_all()
    return (await api.session.execute(select(User).where(User.email == email))).scalar_one()


# ----------------------------------------------------------------- registration
async def test_register_sends_verification_and_hashes_password(api: ApiHarness) -> None:
    await api.register("New.User@Example.com")
    user = await user_row(api, "new.user@example.com")  # normalised to lowercase
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash
    assert user.email_verified_at is None
    assert "verify-email?token=" in api.outbox.outbox[-1].body


async def test_duplicate_registration_is_indistinguishable(api: ApiHarness) -> None:
    await api.register()
    r = await api.client.post(
        "/api/auth/register", json={"email": "trader@example.com", "password": PASSWORD}
    )
    assert r.status_code == 202
    count = (await api.session.execute(select(func.count()).select_from(User))).scalar_one()
    assert count == 1
    assert "already has an account" in api.outbox.outbox[-1].body


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "a@example.com", "password": "Tiny-pw-7"},
        {"email": "a@example.com", "password": "x" * 200},
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "a@example.com", "password": PASSWORD, "role": "admin"},  # mass assignment
    ],
)
async def test_register_input_validation(api: ApiHarness, payload: dict) -> None:  # type: ignore[type-arg]
    r = await api.client.post("/api/auth/register", json=payload)
    assert r.status_code == 422
    assert payload["password"] not in r.text  # submitted values are never echoed


# ------------------------------------------------------------ email verification
async def test_verify_email_token_is_single_use(api: ApiHarness) -> None:
    await api.register()
    token = api.last_token()
    assert (
        await api.client.post("/api/auth/verify-email", json={"token": token})
    ).status_code == 200
    assert (await user_row(api)).email_verified_at is not None
    r = await api.client.post("/api/auth/verify-email", json={"token": token})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_token"


async def test_verify_email_rejects_garbage(api: ApiHarness) -> None:
    r = await api.client.post("/api/auth/verify-email", json={"token": "A" * 43})
    assert r.status_code == 400


# ----------------------------------------------------------------------- login
async def test_login_sets_secure_cookie_flags_and_no_tokens_in_body(api: ApiHarness) -> None:
    await api.register()
    r = await api.client.post(
        "/api/auth/login", json={"email": "trader@example.com", "password": PASSWORD}
    )
    assert r.status_code == 200
    cookies = r.headers.get_list("set-cookie")
    access = next(c for c in cookies if c.startswith("sc_access="))
    refresh = next(c for c in cookies if c.startswith("sc_refresh="))
    assert "httponly" in access.lower() and "path=/api" in access.lower()
    assert "httponly" in refresh.lower() and "samesite=strict" in refresh.lower()
    assert "path=/api/auth" in refresh.lower()
    body = r.text
    assert api.client.cookies.get("sc_access") not in body
    assert "token" not in r.json()


async def test_wrong_password_and_unknown_email_look_identical(api: ApiHarness) -> None:
    await api.register()
    r1 = await api.client.post(
        "/api/auth/login", json={"email": "trader@example.com", "password": "Wrong-password-123"}
    )
    r2 = await api.client.post(
        "/api/auth/login", json={"email": "ghost@example.com", "password": "Wrong-password-123"}
    )
    assert r1.status_code == r2.status_code == 401
    assert r1.json() == r2.json()


async def test_account_lockout_after_repeated_failures(api: ApiHarness) -> None:
    await api.register()
    for _ in range(5):
        await api.client.post(
            "/api/auth/login",
            json={"email": "trader@example.com", "password": "Wrong-password-123"},
        )
    api.limiter._counts.clear()  # isolate lockout from rate limiting
    r = await api.client.post(
        "/api/auth/login", json={"email": "trader@example.com", "password": PASSWORD}
    )
    assert r.status_code == 401
    assert (await user_row(api)).locked_until is not None
    assert "temporarily locked" in api.outbox.outbox[-1].subject


async def test_login_rate_limited_per_email(api: ApiHarness) -> None:
    statuses = []
    for _ in range(7):
        r = await api.client.post(
            "/api/auth/login", json={"email": "victim@example.com", "password": "Whatever-123456"}
        )
        statuses.append(r.status_code)
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429
    assert int(r.headers["retry-after"]) > 0


# -------------------------------------------------------------------- sessions
async def test_me_requires_auth(api: ApiHarness) -> None:
    assert (await api.client.get("/api/users/me")).status_code == 401


async def test_tampered_access_cookie_rejected(api: ApiHarness) -> None:
    await api.signup_verified()
    good = api.client.cookies.get("sc_access")
    assert good
    api.client.cookies.set("sc_access", good[:-3] + "abc", path="/api")
    assert (await api.client.get("/api/users/me")).status_code == 401


async def test_me_returns_profile_without_sensitive_fields(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.get("/api/users/me")
    assert r.status_code == 200
    body = r.json()
    assert body["email_verified"] is True
    for forbidden in ("password_hash", "mfa_secret_enc", "failed_login_count"):
        assert forbidden not in body


async def test_refresh_rotates_and_reuse_revokes_family(api: ApiHarness) -> None:
    await api.signup_verified()
    old_refresh = api.client.cookies.get("sc_refresh")
    r = await api.client.post("/api/auth/refresh")
    assert r.status_code == 200
    new_refresh = api.client.cookies.get("sc_refresh")
    assert new_refresh and new_refresh != old_refresh
    assert (await api.client.get("/api/users/me")).status_code == 200

    # Attacker replays the old (rotated) refresh token.
    api.client.cookies.set("sc_refresh", old_refresh, path="/api/auth")
    r = await api.client.post("/api/auth/refresh")
    assert r.status_code == 401
    # The legitimate (newest) session is now revoked too.
    api.client.cookies.set("sc_refresh", new_refresh, path="/api/auth")
    assert (await api.client.post("/api/auth/refresh")).status_code == 401
    reasons = (await api.session.execute(select(UserSession.revoked_reason))).scalars().all()
    assert "reuse_detected" in reasons
    assert (
        await api.session.execute(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "refresh_token_reuse_detected")
        )
    ).scalar_one() == 1


async def test_logout_invalidates_access_token_immediately(api: ApiHarness) -> None:
    await api.signup_verified()
    stolen = api.client.cookies.get("sc_access")
    assert (await api.client.post("/api/auth/logout")).status_code == 200
    api.client.cookies.set("sc_access", stolen, path="/api")
    assert (await api.client.get("/api/users/me")).status_code == 401


async def test_cannot_revoke_another_users_session(api: ApiHarness) -> None:
    await api.signup_verified("alice@example.com")
    alice_session = (
        await api.session.execute(select(UserSession.id).where(UserSession.revoked_at.is_(None)))
    ).scalar_one()
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("bob@example.com")
    r = await api.client.delete(f"/api/users/me/sessions/{alice_session}")
    assert r.status_code == 404


async def test_session_listing_marks_current(api: ApiHarness) -> None:
    await api.signup_verified()
    sessions = (await api.client.get("/api/users/me/sessions")).json()
    assert len(sessions) == 1 and sessions[0]["current"] is True


# -------------------------------------------------------------- password reset
async def test_password_reset_flow_revokes_sessions(api: ApiHarness) -> None:
    await api.signup_verified()
    stolen = api.client.cookies.get("sc_access")
    r = await api.client.post("/api/auth/forgot-password", json={"email": "trader@example.com"})
    assert r.status_code == 202
    token = api.last_token()
    new_pw = "Brand-New-Password-42"
    r = await api.client.post(
        "/api/auth/reset-password", json={"token": token, "new_password": new_pw}
    )
    assert r.status_code == 200
    api.client.cookies.set("sc_access", stolen, path="/api")
    assert (await api.client.get("/api/users/me")).status_code == 401
    # token is single-use
    r = await api.client.post(
        "/api/auth/reset-password", json={"token": token, "new_password": new_pw}
    )
    assert r.status_code == 400
    r = await api.client.post(
        "/api/auth/login", json={"email": "trader@example.com", "password": PASSWORD}
    )
    assert r.status_code == 401
    await api.login(password=new_pw)


async def test_forgot_password_unknown_email_sends_nothing(api: ApiHarness) -> None:
    r = await api.client.post("/api/auth/forgot-password", json={"email": "ghost@example.com"})
    assert r.status_code == 202
    assert api.outbox.outbox == []


async def test_change_password_keeps_current_session_only(api: ApiHarness) -> None:
    await api.signup_verified()
    # second login = second session
    other = (await api.session.execute(select(func.count()).select_from(UserSession))).scalar_one()
    await api.login()
    r = await api.client.post(
        "/api/users/me/password",
        json={"current_password": PASSWORD, "new_password": "Another-Strong-Pass-7"},
    )
    assert r.status_code == 200
    assert (await api.client.get("/api/users/me")).status_code == 200
    active = (
        await api.session.execute(
            select(func.count()).select_from(UserSession).where(UserSession.revoked_at.is_(None))
        )
    ).scalar_one()
    assert other == 1 and active == 1


async def test_change_password_requires_current(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.post(
        "/api/users/me/password",
        json={"current_password": "Not-my-password-1", "new_password": "Another-Strong-Pass-7"},
    )
    assert r.status_code == 400


# ------------------------------------------------------------------------- MFA
async def test_mfa_enrolment_login_and_replay_protection(api: ApiHarness) -> None:
    await api.signup_verified()
    setup = (await api.client.post("/api/auth/mfa/setup")).json()
    secret = setup["secret"]
    assert setup["otpauth_uri"].startswith("otpauth://totp/")
    stored = (await user_row(api)).mfa_secret_enc
    assert stored and secret not in stored  # encrypted at rest

    code = pyotp.TOTP(secret).now()
    assert (await api.client.post("/api/auth/mfa/enable", json={"code": code})).status_code == 200

    api.client.cookies.clear()
    await api.csrf()
    r = await api.client.post(
        "/api/auth/login", json={"email": "trader@example.com", "password": PASSWORD}
    )
    assert r.status_code == 401 and r.json()["error"]["code"] == "mfa_required"

    # The code used for enrolment cannot be replayed for login.
    r = await api.client.post(
        "/api/auth/login",
        json={"email": "trader@example.com", "password": PASSWORD, "totp_code": code},
    )
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_mfa_code"

    # Simulate the next time step being used legitimately.
    user = await user_row(api)
    user.mfa_last_step = (user.mfa_last_step or 0) - 2
    await api.session.flush()
    await api.login(totp_code=pyotp.TOTP(secret).now())


async def test_mfa_wrong_code_rejected_on_enable(api: ApiHarness) -> None:
    await api.signup_verified()
    await api.client.post("/api/auth/mfa/setup")
    r = await api.client.post("/api/auth/mfa/enable", json={"code": "000000"})
    assert r.status_code == 400


async def test_unverified_user_cannot_enrol_mfa_and_mfa_user_must_step_up_on_password_change(
    api: ApiHarness,
) -> None:
    # 1. Unverified user cannot call /api/auth/mfa/setup (blocks pre-verification hijack)
    await api.csrf()
    await api.client.post(
        "/api/auth/register",
        json={"email": "unverified@example.com", "password": PASSWORD},
    )
    verify_token = api.last_token()
    await api.login(email="unverified@example.com")
    r_unverified_mfa = await api.client.post("/api/auth/mfa/setup")
    assert r_unverified_mfa.status_code == 403
    assert r_unverified_mfa.json()["error"]["code"] == "email_not_verified"

    # 2. Once verified and MFA enabled, changing password requires a fresh TOTP code
    await api.client.post("/api/auth/verify-email", json={"token": verify_token})
    setup = (await api.client.post("/api/auth/mfa/setup")).json()
    secret = setup["secret"]
    code = pyotp.TOTP(secret).now()
    assert (await api.client.post("/api/auth/mfa/enable", json={"code": code})).status_code == 200

    # Missing totp_code -> 401 mfa_required
    r_missing = await api.client.post(
        "/api/users/me/password",
        json={"current_password": PASSWORD, "new_password": "Updated-Strong-Pass-99"},
    )
    assert r_missing.status_code == 401
    assert r_missing.json()["error"]["code"] == "mfa_required"

    # Fresh step TOTP -> 200 OK
    u = await user_row(api, "unverified@example.com")
    u.mfa_last_step = (u.mfa_last_step or 0) - 2
    await api.session.flush()
    r_ok = await api.client.post(
        "/api/users/me/password",
        json={
            "current_password": PASSWORD,
            "new_password": "Updated-Strong-Pass-99",
            "totp_code": pyotp.TOTP(secret).now(),
        },
    )
    assert r_ok.status_code == 200


# ------------------------------------------------------------------------ RBAC
async def test_admin_endpoints_require_admin_role(api: ApiHarness) -> None:
    await api.signup_verified()
    assert (await api.client.get("/api/admin/users")).status_code == 403
    await api.session.execute(
        text("UPDATE users SET role = 'admin' WHERE email = 'trader@example.com'")
    )
    r = await api.client.get("/api/admin/users")
    assert r.status_code == 200 and r.json()[0]["role"] == UserRole.ADMIN.value


async def test_role_claim_in_jwt_is_not_trusted_over_db(api: ApiHarness) -> None:
    """Even if a token says admin, the DB role is authoritative."""
    import jwt

    from scalper.core.config import get_settings

    await api.signup_verified()
    tok = api.client.cookies.get("sc_access")
    payload = jwt.decode(tok, options={"verify_signature": False})
    payload["role"] = "admin"
    forged = jwt.encode(payload, get_settings().jwt_secret.get_secret_value(), algorithm="HS256")
    api.client.cookies.set("sc_access", forged, path="/api")
    assert (await api.client.get("/api/admin/users")).status_code == 403


# ----------------------------------------------------------------------- audit
async def test_audit_trail_records_auth_events_without_secrets(api: ApiHarness) -> None:
    await api.signup_verified()
    rows = (await api.session.execute(select(AuditLog))).scalars().all()
    actions = {r.action for r in rows}
    assert {"register", "email_verified", "login"} <= actions
    dump = " ".join(str(r.details) for r in rows)
    assert PASSWORD not in dump


async def test_profile_update(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.patch(
        "/api/users/me", json={"display_name": "Trader Joe", "preferences": {"theme": "dark"}}
    )
    assert r.status_code == 200
    assert r.json()["display_name"] == "Trader Joe"
    assert r.json()["preferences"] == {"theme": "dark"}
    r = await api.client.patch("/api/users/me", json={"email": "evil@example.com"})
    assert r.status_code == 422
