"""TOTP (RFC 6238) helpers for optional MFA, with replay protection."""

from __future__ import annotations

import hmac
import time

import pyotp

ISSUER = "Scalper"
STEP_SECONDS = 30


def new_totp_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, account_name: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=account_name, issuer_name=ISSUER)


def match_totp_step(
    secret: str, code: str, *, last_used_step: int | None = None, now: float | None = None
) -> int | None:
    """Return the matched time step, or None.

    Accepts one step of clock drift either side, and rejects any step at or
    before ``last_used_step`` so a code cannot be replayed.
    """
    code = code.strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return None
    totp = pyotp.TOTP(secret, interval=STEP_SECONDS)
    current = int((now if now is not None else time.time()) // STEP_SECONDS)
    for step in (current - 1, current, current + 1):
        if last_used_step is not None and step <= last_used_step:
            continue
        if hmac.compare_digest(totp.at(step * STEP_SECONDS), code):
            return step
    return None
