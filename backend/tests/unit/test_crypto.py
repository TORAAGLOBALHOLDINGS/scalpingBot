import base64
import os

import pytest
from pydantic import SecretStr

from scalper.core.config import AppEnv, Settings
from scalper.security.crypto import DecryptionError, KeyRing


def ring(version: int = 1, **extra: bytes) -> KeyRing:
    return KeyRing({version: os.urandom(32), **{int(k[1:]): v for k, v in extra.items()}}, version)


def test_record_round_trip() -> None:
    kr = ring()
    sealed = kr.seal_record("rec-1", {"api_key": "KEY123", "api_secret": "SECRET456"})
    assert b"KEY123" not in sealed.fields["api_key"]
    assert b"SECRET456" not in sealed.fields["api_secret"]
    out = kr.open_record("rec-1", sealed.wrapped_data_key, sealed.master_key_version, sealed.fields)
    assert out == {"api_key": "KEY123", "api_secret": "SECRET456"}


def test_each_seal_uses_fresh_nonce_and_key() -> None:
    kr = ring()
    a = kr.seal_record("r", {"f": "same"})
    b = kr.seal_record("r", {"f": "same"})
    assert a.fields["f"] != b.fields["f"]
    assert a.wrapped_data_key != b.wrapped_data_key


def test_tampered_ciphertext_detected() -> None:
    kr = ring()
    s = kr.seal_record("r", {"f": "secret"})
    blob = bytearray(s.fields["f"])
    blob[-1] ^= 0x01
    with pytest.raises(DecryptionError):
        kr.open_record("r", s.wrapped_data_key, 1, {"f": bytes(blob)})


def test_ciphertext_bound_to_record_id() -> None:
    kr = ring()
    s = kr.seal_record("account-A", {"f": "secret"})
    with pytest.raises(DecryptionError):
        kr.open_record("account-B", s.wrapped_data_key, 1, s.fields)


def test_ciphertext_bound_to_field_name() -> None:
    kr = ring()
    s = kr.seal_record("r", {"api_key": "k", "api_secret": "s"})
    swapped = {"api_key": s.fields["api_secret"], "api_secret": s.fields["api_key"]}
    with pytest.raises(DecryptionError):
        kr.open_record("r", s.wrapped_data_key, 1, swapped)


def test_wrong_master_key_fails() -> None:
    s = ring().seal_record("r", {"f": "secret"})
    with pytest.raises(DecryptionError):
        ring().open_record("r", s.wrapped_data_key, 1, s.fields)


def test_unknown_key_version_fails() -> None:
    kr = ring()
    s = kr.seal_record("r", {"f": "x"})
    with pytest.raises(DecryptionError):
        kr.open_record("r", s.wrapped_data_key, 99, s.fields)


def test_shredded_record_cannot_be_opened() -> None:
    kr = ring()
    with pytest.raises(DecryptionError):
        kr.open_record("r", b"", 1, {"f": b""})


def test_key_rotation_rewrap() -> None:
    old_key, new_key = os.urandom(32), os.urandom(32)
    old = KeyRing({1: old_key}, 1)
    s = old.seal_record("r", {"f": "secret"})
    rotated = KeyRing({1: old_key, 2: new_key}, 2)
    wrapped, version = rotated.rewrap("r", s.wrapped_data_key, 1)
    assert version == 2
    only_new = KeyRing({2: new_key}, 2)
    assert only_new.open_record("r", wrapped, 2, s.fields) == {"f": "secret"}


def test_seal_text_round_trip_and_tamper() -> None:
    kr = ring()
    token = kr.seal_text("user-1", "mfa_secret", "JBSWY3DPEHPK3PXP")
    assert token.startswith("v1:")
    assert "JBSWY3DPEHPK3PXP" not in token
    assert kr.open_text("user-1", "mfa_secret", token) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(DecryptionError):
        kr.open_text("user-2", "mfa_secret", token)
    with pytest.raises(DecryptionError):
        kr.open_text("user-1", "mfa_secret", "v1:not-base64!!")


def test_from_settings_accepts_b64_key() -> None:
    key = base64.b64encode(os.urandom(32)).decode()
    s = Settings(_env_file=None, credentials_master_key=SecretStr(key))  # type: ignore[call-arg]
    kr = KeyRing.from_settings(s)
    assert kr.current_version == 1


def test_dev_passphrase_is_derived_via_hkdf_in_local_and_test_only() -> None:
    s_local = Settings(_env_file=None, app_env=AppEnv.LOCAL)  # type: ignore[call-arg]
    kr = KeyRing.from_settings(s_local)
    tok = kr.seal_text("u1", "mfa_secret", "TOTPSECRET")
    assert kr.open_text("u1", "mfa_secret", tok) == "TOTPSECRET"


def test_production_requires_real_b64_key() -> None:
    with pytest.raises(ValueError, match="base64"):
        Settings(  # type: ignore[call-arg]
            _env_file=None, app_env=AppEnv.PRODUCTION, jwt_secret="x" * 48,
            credentials_master_key="y" * 48, email_backend="smtp", cookie_secure=True,
        )  # fmt: skip
