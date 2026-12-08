"""TOTP (RFC 6238) and single-use recovery code helpers for MFA."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Sequence

import pyotp

ISSUER = "Scalper"
STEP_SECONDS = 30
RECOVERY_CODE_COUNT = 8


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


def _normalize_recovery_code(raw: str) -> str | None:
    cleaned = raw.strip().replace("-", "").replace(" ", "").upper()
    if len(cleaned) != 8 or not cleaned.isalnum() or not cleaned.isascii():
        return None
    return cleaned


def _hash_recovery_code(normalized: str) -> str:
    return hashlib.sha256(f"scalper-mfa-recovery:{normalized}".encode("ascii")).hexdigest()


def generate_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> tuple[list[str], list[str]]:
    """Generate ``count`` single-use ``XXXX-XXXX`` recovery codes and their SHA-256 digests."""
    codes: list[str] = []
    hashes: list[str] = []
    seen: set[str] = set()
    while len(codes) < count:
        raw = secrets.token_hex(4).upper()
        if raw in seen:
            continue
        seen.add(raw)
        codes.append(f"{raw[:4]}-{raw[4:]}")
        hashes.append(_hash_recovery_code(raw))
    return codes, hashes


def consume_recovery_code(raw_code: str, stored_hashes: Sequence[str]) -> list[str] | None:
    """Verify and burn a single-use recovery code in constant time across ``stored_hashes``.

    Returns the remaining hashes with the consumed entry removed, or ``None`` if unmatched.
    """
    normalized = _normalize_recovery_code(raw_code)
    if normalized is None or not stored_hashes:
        return None
    candidate_hash = _hash_recovery_code(normalized)
    matched_idx: int | None = None
    for idx, digest in enumerate(stored_hashes):
        if hmac.compare_digest(str(digest), candidate_hash):
            matched_idx = idx
    if matched_idx is None:
        return None
    return [str(h) for i, h in enumerate(stored_hashes) if i != matched_idx]
