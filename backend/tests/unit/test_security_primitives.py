import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pyotp
import pytest

from scalper.security import passwords
from scalper.security.tokens import (
    InvalidToken,
    create_access_token,
    decode_access_token,
    hash_token,
    new_opaque_token,
)
from scalper.security.totp import STEP_SECONDS, match_totp_step, new_totp_secret

SECRET = "s" * 48


# --- passwords -----------------------------------------------------------------
def test_password_hash_is_argon2id_and_verifies() -> None:
    h = passwords.hash_password("correct horse battery staple")
    assert h.startswith("$argon2id$")
    assert passwords.verify_password(h, "correct horse battery staple")
    assert not passwords.verify_password(h, "wrong password!!")


def test_verify_with_unknown_user_is_false() -> None:
    assert passwords.verify_password(None, "anything") is False


def test_verify_with_garbage_hash_is_false() -> None:
    assert passwords.verify_password("not-a-hash", "x") is False


# --- access tokens ---------------------------------------------------------------
def _token(**kw: object) -> str:
    args: dict = dict(  # type: ignore[type-arg]
        secret=SECRET, user_id=uuid.uuid4(), session_id=uuid.uuid4(), role="user", ttl_seconds=600
    )
    args.update(kw)
    return create_access_token(**args)[0]


def test_access_token_round_trip() -> None:
    uid, sid = uuid.uuid4(), uuid.uuid4()
    tok, exp = create_access_token(
        secret=SECRET, user_id=uid, session_id=sid, role="admin", ttl_seconds=600
    )
    claims = decode_access_token(tok, secret=SECRET)
    assert (claims.user_id, claims.session_id, claims.role) == (uid, sid, "admin")
    assert claims.expires_at == exp.replace(microsecond=0)


def test_expired_token_rejected() -> None:
    tok = _token(now=datetime.now(UTC) - timedelta(hours=1), ttl_seconds=60)
    with pytest.raises(InvalidToken):
        decode_access_token(tok, secret=SECRET)


def test_wrong_secret_rejected() -> None:
    with pytest.raises(InvalidToken):
        decode_access_token(_token(), secret="other" * 10)


def test_alg_none_rejected() -> None:
    payload = jwt.decode(_token(), options={"verify_signature": False})
    forged = jwt.encode(payload, key=None, algorithm="none")  # type: ignore[arg-type]
    with pytest.raises(InvalidToken):
        decode_access_token(forged, secret=SECRET)


def test_wrong_type_rejected() -> None:
    payload = jwt.decode(_token(), options={"verify_signature": False})
    payload["typ"] = "refresh"
    forged = jwt.encode(payload, SECRET, algorithm="HS256")
    with pytest.raises(InvalidToken):
        decode_access_token(forged, secret=SECRET)


def test_tampered_role_rejected() -> None:
    head, body, sig = _token().split(".")
    import base64
    import json

    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    claims["role"] = "admin"
    new_body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with pytest.raises(InvalidToken):
        decode_access_token(f"{head}.{new_body}.{sig}", secret=SECRET)


def test_opaque_tokens_unique_and_hash_stable() -> None:
    a, b = new_opaque_token(), new_opaque_token()
    assert a != b and len(a) >= 40
    assert hash_token(a) == hash_token(a) and len(hash_token(a)) == 64


# --- TOTP ------------------------------------------------------------------------
def test_totp_accepts_current_code() -> None:
    secret = new_totp_secret()
    now = 1_700_000_000.0
    code = pyotp.TOTP(secret).at(now)
    assert match_totp_step(secret, code, now=now) == int(now // STEP_SECONDS)


def test_totp_allows_one_step_drift_only() -> None:
    secret = new_totp_secret()
    now = 1_700_000_000.0
    prev = pyotp.TOTP(secret).at(now - STEP_SECONDS)
    old = pyotp.TOTP(secret).at(now - 3 * STEP_SECONDS)
    assert match_totp_step(secret, prev, now=now) is not None
    assert match_totp_step(secret, old, now=now) is None


def test_totp_replay_rejected() -> None:
    secret = new_totp_secret()
    now = 1_700_000_000.0
    code = pyotp.TOTP(secret).at(now)
    step = match_totp_step(secret, code, now=now)
    assert step is not None
    assert match_totp_step(secret, code, last_used_step=step, now=now) is None


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", "12 34 5x"])
def test_totp_rejects_malformed(bad: str) -> None:
    assert match_totp_step(new_totp_secret(), bad) is None
