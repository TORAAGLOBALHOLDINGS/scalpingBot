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


@pytest.mark.parametrize("env", [AppEnv.PRODUCTION, AppEnv.SANDBOX, AppEnv.PAPER])
def test_non_local_envs_reject_placeholder_secrets(env: AppEnv) -> None:
    with pytest.raises(ValidationError, match="strong secret"):
        Settings(_env_file=None, app_env=env, cookie_secure=True)  # type: ignore[call-arg]


@pytest.mark.parametrize("env", [AppEnv.PRODUCTION, AppEnv.SANDBOX, AppEnv.PAPER])
def test_non_local_envs_reject_non_b64_master_key_and_insecure_cookies(env: AppEnv) -> None:
    with pytest.raises(ValidationError, match="cookie_secure"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            app_env=env,
            jwt_secret=STRONG,
            credentials_master_key=B64_KEY,
            cookie_secure=False,
        )
    with pytest.raises(ValidationError, match="base64"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            app_env=env,
            jwt_secret=STRONG,
            credentials_master_key=STRONG,
            cookie_secure=True,
        )


def test_sandbox_and_paper_with_strong_secrets_succeed() -> None:
    for env in (AppEnv.SANDBOX, AppEnv.PAPER):
        s = Settings(  # type: ignore[call-arg]
            _env_file=None,
            app_env=env,
            jwt_secret=STRONG,
            credentials_master_key=B64_KEY,
            cookie_secure=True,
        )
        assert s.allows_dev_secrets is False
        assert s.live_trading_enabled is False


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


def test_base64_passwords_with_slashes_and_special_chars_are_url_encoded() -> None:
    from redis.asyncio import Redis
    from sqlalchemy.engine import make_url

    tricky_pw = "aB3+cD/mfOxcsjZXho4Zha3RgZbOMvNfOx5=@:?"
    s = Settings(  # type: ignore[call-arg]
        _env_file=None,
        postgres_user="scalper",
        postgres_password=tricky_pw,
        postgres_host="postgres",
        postgres_port=5432,
        postgres_db="scalper",
        redis_password=tricky_pw,
        redis_host="redis",
        redis_port=6379,
    )
    pg_parsed = make_url(s.database_url)
    assert pg_parsed.host == "postgres"
    assert pg_parsed.port == 5432
    assert pg_parsed.password == tricky_pw

    # Verify redis.asyncio parses host, port, and password without ValueError
    client = Redis.from_url(s.redis_url)
    conn_kwargs = client.connection_pool.connection_kwargs
    assert conn_kwargs["host"] == "redis"
    assert conn_kwargs["port"] == 6379
    assert conn_kwargs["password"] == tricky_pw


def test_raw_dsn_with_unescaped_slash_in_password_is_normalized() -> None:
    from redis.asyncio import Redis

    raw = "redis://:pre/mfOxcsjZXho4Zha3RgZbOMvNfOx5=@redis:6379/0"
    s = Settings(_env_file=None, redis_url=raw)  # type: ignore[call-arg]
    client = Redis.from_url(s.redis_url)
    conn_kwargs = client.connection_pool.connection_kwargs
    assert conn_kwargs["host"] == "redis"
    assert conn_kwargs["port"] == 6379
    assert conn_kwargs["password"] == "pre/mfOxcsjZXho4Zha3RgZbOMvNfOx5="
