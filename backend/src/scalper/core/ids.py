"""Identifier helpers.

UUIDv7 (RFC 9562) gives time-ordered primary keys, which index well and make
order/event ids sortable by creation time.
"""

from __future__ import annotations

import base64
import os
import threading
import time
import uuid

_lock = threading.Lock()
_last_ms = 0
_seq = 0


def uuid7() -> uuid.UUID:
    """Generate an RFC 9562 UUIDv7, monotonic within this process."""
    global _last_ms, _seq
    with _lock:
        ms = time.time_ns() // 1_000_000
        if ms <= _last_ms:
            # same or backwards millisecond: bump the 12-bit counter (rand_a)
            ms = _last_ms
            _seq = (_seq + 1) & 0xFFF
            if _seq == 0:  # counter exhausted, advance the virtual clock
                ms += 1
        else:
            _seq = int.from_bytes(os.urandom(2), "big") & 0x7FF  # leave headroom
        _last_ms = ms
        rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
        value = (ms & ((1 << 48) - 1)) << 80
        value |= 0x7 << 76  # version
        value |= _seq << 64
        value |= 0b10 << 62  # variant
        value |= rand_b
        return uuid.UUID(int=value)


def client_order_id(order_id: uuid.UUID, prefix: str = "sc") -> str:
    """Deterministic exchange clientOrderId derived from the internal order id.

    ``prefix`` + 26 lowercase base32 chars = 28 chars of ``[a-z2-7]``: accepted by Coinbase
    (``client_order_id``) and by the strictest common formats (e.g. ``^[.A-Z:/a-z0-9_-]{1,36}$``).
    The same internal order always maps to the same clientOrderId, which makes
    submission idempotent and lets the reconciler look orders up after a crash.
    """
    encoded = base64.b32encode(order_id.bytes).decode("ascii").rstrip("=").lower()
    return f"{prefix}{encoded}"


def order_id_from_client_order_id(value: str, prefix: str = "sc") -> uuid.UUID:
    if not value.startswith(prefix):
        raise ValueError("clientOrderId does not carry the expected prefix")
    encoded = value[len(prefix) :].upper()
    padding = "=" * (-len(encoded) % 8)
    return uuid.UUID(bytes=base64.b32decode(encoded + padding))
