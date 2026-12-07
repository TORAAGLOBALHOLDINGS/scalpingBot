import pytest
from pydantic import ValidationError

from scalper.core.config import AppEnv, Settings

STRONG = "x" * 48
B64_KEY = "A" * 43 + "="  # base64 of 32 bytes


def test_live_trading_disabled_by_default() -> None:
    assert Settings(_env_file=None).live_trading_enabled is False  # type: ignore[call-arg]


@pytest.mark.parametrize("env", [AppEnv.LOCAL, AppEnv.TEST, AppEnv.SANDBOX, AppEnv.PAPER])
def test_live_trading_rejected_outside_production(env: AppEnv) -> None:
    with pytest.raises(ValidationError, match="live_trading_enabled"):
        Settings(_env_file=None, app_env=env, live_trading_enabled=True)  # type: ignore[call-arg]


def test_production_rejects_placeholder_secrets() -> None:
    with pytest.raises(ValidationError, match="strong secret"):
        Settings(_env_file=None, app_env=AppEnv.PRODUCTION, cookie_secure=True)  # type: ignore[call-arg]


def test_production_requires_smtp() -> None:
    with pytest.raises(ValidationError, match="smtp"):
        Settings(  # type: ignore[call-arg]
            _env_file=None, app_env=AppEnv.PRODUCTION, jwt_secret=STRONG,
            credentials_master_key=B64_KEY, cookie_secure=True, email_backend="console",
        )  # fmt: skip


def test_production_rejects_insecure_cookies() -> None:
    with pytest.raises(ValidationError, match="cookie_secure"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            app_env=AppEnv.PRODUCTION,
            jwt_secret=STRONG,
            credentials_master_key=STRONG,
            cookie_secure=False,
        )


def test_production_with_strong_secrets_ok_and_live_still_off() -> None:
    s = Settings(  # type: ignore[call-arg]
        _env_file=None,
        app_env=AppEnv.PRODUCTION,
        jwt_secret=STRONG,
        credentials_master_key=B64_KEY,
        cookie_secure=True,
        email_backend="smtp",
    )
    assert s.is_production
    assert s.live_trading_enabled is False


def test_secrets_not_in_repr() -> None:
    s = Settings(_env_file=None, jwt_secret=STRONG)  # type: ignore[call-arg]
    assert STRONG not in repr(s)
    assert STRONG not in str(s.model_dump())
