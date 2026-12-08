"""Structured logging with key-based and value-pattern secret redaction."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "current_password",
        "new_password",
        "secret",
        "api_secret",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "cookie",
        "set-cookie",
        "mfa_secret",
        "mfa_secret_enc",
        "recovery_codes",
        "private_key",
        "signature",
        "credentials_master_key",
        "jwt_secret",
    }
)
REDACTED = "***REDACTED***"

_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_DSN_PW_RE = re.compile(
    r"\b((?:postgresql(?:\+asyncpg)?|redis|rediss|smtp)://[^:\s/@]*):([^@\s]+)@"
)
_OTPAUTH_SECRET_RE = re.compile(r"(?i)(otpauth://[^\s?]+\?[^\s]*?\bsecret=)([A-Z2-7]+=*)")


def redact_string(text: str) -> str:
    if "PRIVATE KEY-----" in text:
        text = _PEM_RE.sub(REDACTED, text)
    if "bearer " in text.lower():
        text = _BEARER_RE.sub(f"Bearer {REDACTED}", text)
    if "://" in text and "@" in text:
        text = _DSN_PW_RE.sub(rf"\1:{REDACTED}@", text)
    if "otpauth://" in text.lower():
        text = _OTPAUTH_SECRET_RE.sub(rf"\1{REDACTED}", text)
    return text


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, MutableMapping):
        return {
            k: (REDACTED if str(k).lower() in SENSITIVE_KEYS else _redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return type(value)(_redact(v) for v in value)
    return value


def redact_processor(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    for key in list(event_dict.keys()):
        if key.lower() in SENSITIVE_KEYS:
            event_dict[key] = REDACTED
        else:
            event_dict[key] = _redact(event_dict[key])
    return event_dict


def configure_logging(level: str = "INFO", json: bool = True) -> None:
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level, force=True)
    # Request lines can include query strings; keep third-party HTTP clients quiet.
    for noisy in ("httpx", "httpcore", "websockets"):
        logging.getLogger(noisy).setLevel(max(log_level, logging.WARNING))
    renderer: Any = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name)
