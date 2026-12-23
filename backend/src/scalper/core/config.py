"""Application configuration.

All settings come from environment variables (prefix ``SCALPER_``) or an env file.
Safety invariants enforced here:

* Live (real-money) trading is OFF by default and may only be switched on
  in the ``production`` environment.
* Production refuses to start with development placeholder secrets.
"""

from __future__ import annotations

import base64
import binascii
from enum import StrEnum
from functools import lru_cache
from typing import Any
from urllib.parse import quote, unquote

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_PLACEHOLDER = "dev-insecure-change-me"


class AppEnv(StrEnum):
    LOCAL = "local"
    TEST = "test"
    SANDBOX = "sandbox"
    PAPER = "paper"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCALPER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: AppEnv = AppEnv.LOCAL
    app_name: str = "scalper"
    log_level: str = "INFO"
    log_json: bool = True

    # Infrastructure
    database_url: str = "postgresql+asyncpg://scalper:scalper@localhost:5432/scalper"
    database_pool_size: int = Field(default=10, ge=1, le=100)
    redis_url: str = "redis://localhost:6379/0"

    # Optional discrete DB / Redis fields (safe with base64 passwords containing '/', '+', '@', ':')
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None
    postgres_host: str | None = None
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str | None = None
    redis_password: SecretStr | None = None
    redis_host: str | None = None
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0, le=15)

    # Secrets (placeholders are rejected in production)
    jwt_secret: SecretStr = SecretStr(_DEV_PLACEHOLDER)
    # base64-encoded 32-byte key used to wrap per-record credential data keys
    credentials_master_key: SecretStr = SecretStr(_DEV_PLACEHOLDER)
    credentials_master_key_version: int = Field(default=1, ge=1)
    # Retired master keys kept only to decrypt/re-wrap old records: {version: base64 key}
    credentials_previous_keys: dict[int, SecretStr] = Field(default_factory=dict)

    # Auth
    access_token_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    refresh_token_ttl_days: int = Field(default=14, ge=1, le=90)
    email_verify_ttl_hours: int = Field(default=24, ge=1)
    password_reset_ttl_minutes: int = Field(default=60, ge=5, le=240)
    max_failed_logins: int = Field(default=5, ge=3)
    lockout_minutes: int = Field(default=15, ge=1)
    rate_limit_enabled: bool = True

    # Email
    email_backend: str = Field(default="console", pattern="^(console|smtp)$")
    email_from: str = "Scalper <no-reply@localhost>"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = False
    frontend_base_url: str = "http://localhost:3000"

    # HTTP
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    cookie_secure: bool = True
    trusted_proxies: str = "127.0.0.1"

    # Trading safety
    live_trading_enabled: bool = False
    # Options Trading domain has its own, independent live-trading kill flag.
    options_live_trading_enabled: bool = False
    default_exchange: str = "coinbase"
    default_symbol: str = "BTC/USD"

    # Market data engine & multi-instrument registry (Phase 1: BTC, ETH, SOL spot)
    md_exchange: str = "coinbase"
    md_symbols: list[str] = Field(default_factory=lambda: ["BTC/USD", "ETH/USD", "SOL/USD"])
    live_approved_symbols: list[str] = Field(default_factory=lambda: ["BTC/USD"])
    extra_instruments: list[dict[str, Any]] = Field(default_factory=list)
    md_startup_backfill_hours: int = Field(default=24, ge=0, le=24 * 365)
    md_book_snapshot_interval_s: float = Field(default=1.0, ge=0.1)
    md_verify_interval_s: float = Field(default=300.0, ge=30)
    engine_metrics_port: int = Field(default=9101, ge=1024, le=65535)

    # AI / ML decision-support filter
    ml_artifacts_dir: str = "artifacts/models"
    ml_default_model_name: str = "btc_scalper_meta"

    # Observability & scheduled maintenance worker (Phase 10)
    metrics_bearer_token: SecretStr | None = None
    worker_metrics_port: int = Field(default=9102, ge=1024, le=65535)
    worker_interval_s: float = Field(default=60.0, ge=5.0)
    retention_market_trades_days: int = Field(default=30, ge=1, le=3650)
    retention_orderbook_days: int = Field(default=90, ge=1, le=3650)
    retention_sessions_days: int = Field(default=30, ge=1, le=3650)

    # Real-time SSE bounds & caching (Batch 3)
    sse_max_streams_per_user: int = Field(default=3, ge=1, le=20)
    sse_min_interval_ms: int = Field(default=1000, ge=50, le=10000)
    sse_auth_recheck_seconds: float = Field(default=15.0, ge=0.05, le=300.0)
    sse_cache_ttl_ms: int = Field(default=2000, ge=100, le=30000)

    # SaaS tenant quotas & engine lease HA (Batch 4)
    max_bots_per_user: int = Field(default=10, ge=1, le=100)
    max_concurrent_backtests_per_user: int = Field(default=2, ge=1, le=20)
    engine_lease_ttl_ms: int = Field(default=15000, ge=1000, le=120000)
    engine_require_lease: bool = False

    # AI Trading Studio, isolated code worker quotas, and optional GenAI / MLflow integration
    studio_sandbox_timeout_s: float = Field(default=8.0, ge=1.0, le=60.0)
    studio_sandbox_max_mem_mb: int = Field(default=384, ge=64, le=4096)
    studio_max_hpo_trials: int = Field(default=30, ge=2, le=200)
    studio_monitoring_interval_s: int = Field(default=900, ge=30, le=86400)
    mlflow_tracking_uri: str | None = None
    genai_provider: str = "grounded_local"
    genai_api_key: SecretStr | None = None
    genai_model: str = "gpt-4o-mini"
    genai_base_url: str = "https://api.openai.com/v1"

    # Event-driven background AI Agent scheduler (off by default; never calls LLMs on ticks)
    ai_agent_scheduler_enabled: bool = False
    ai_agent_sweep_interval_s: float = Field(default=60.0, ge=15.0, le=3600.0)
    ai_agent_max_concurrency: int = Field(default=2, ge=1, le=10)

    # Optional managed MetaTrader 5 Desktop UI (noVNC) & HTTPS/WSS Bridge container (--profile mt5)
    mt5_bridge_url: str | None = None
    mt5_bridge_token: SecretStr | None = None
    mt5_bridge_ca_cert: str | None = None
    mt5_bridge_novnc_url: str = "http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale"

    @model_validator(mode="after")
    def _enforce_safety(self) -> Settings:
        if self.postgres_host:
            pg_user = quote(self.postgres_user or "scalper", safe="")
            pg_pw_raw = (
                self.postgres_password.get_secret_value()
                if self.postgres_password is not None
                else ""
            )
            pg_auth = f"{pg_user}:{quote(pg_pw_raw, safe='')}" if pg_pw_raw else pg_user
            pg_db = quote(self.postgres_db or "scalper", safe="")
            self.database_url = (
                f"postgresql+asyncpg://{pg_auth}@{self.postgres_host}:{self.postgres_port}/{pg_db}"
            )
        else:
            self.database_url = _normalize_dsn_credentials(self.database_url)

        if self.redis_host:
            rd_pw_raw = (
                self.redis_password.get_secret_value() if self.redis_password is not None else ""
            )
            rd_auth = f":{quote(rd_pw_raw, safe='')}@" if rd_pw_raw else ""
            self.redis_url = f"redis://{rd_auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"
        else:
            self.redis_url = _normalize_dsn_credentials(self.redis_url)

        if self.live_trading_enabled and self.app_env is not AppEnv.PRODUCTION:
            raise ValueError("live_trading_enabled may only be true when app_env=production")
        if self.options_live_trading_enabled and self.app_env is not AppEnv.PRODUCTION:
            raise ValueError(
                "options_live_trading_enabled may only be true when app_env=production"
            )
        if not self.allows_dev_secrets:
            for name in ("jwt_secret", "credentials_master_key"):
                value: SecretStr = getattr(self, name)
                if (
                    value.get_secret_value() == _DEV_PLACEHOLDER
                    or len(value.get_secret_value()) < 32
                ):
                    raise ValueError(f"{name} must be set to a strong secret in {self.app_env}")
            if not self.cookie_secure:
                raise ValueError(f"cookie_secure must be true in {self.app_env}")
            if not _is_b64_key(self.credentials_master_key.get_secret_value()):
                raise ValueError(
                    "credentials_master_key must be base64-encoded 32 random bytes "
                    f"in {self.app_env}"
                )
        if self.app_env is AppEnv.PRODUCTION and self.email_backend != "smtp":
            raise ValueError("email_backend must be smtp in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION

    @property
    def allows_dev_secrets(self) -> bool:
        return self.app_env in {AppEnv.LOCAL, AppEnv.TEST}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def _is_b64_key(value: str) -> bool:
    try:
        return len(base64.b64decode(value, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


def _normalize_dsn_credentials(url: str) -> str:
    """Percent-encode unescaped special characters (e.g. '/', '+', '@', ':') inside DSN userinfo."""
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" not in rest:
        return url
    userinfo, hostpart = rest.rsplit("@", 1)
    if ":" in userinfo:
        raw_user, raw_pw = userinfo.split(":", 1)
        enc_user = quote(unquote(raw_user), safe="") if raw_user else ""
        enc_pw = quote(unquote(raw_pw), safe="")
        return f"{scheme}://{enc_user}:{enc_pw}@{hostpart}"
    enc_user = quote(unquote(userinfo), safe="")
    return f"{scheme}://{enc_user}@{hostpart}"
