"""Coinbase Developer Platform (CDP) API-key authentication for Advanced Trade.

Every REST request carries a fresh JWT (``Authorization: Bearer <jwt>``) signed with
the key's private key and valid for 120 seconds. Supported key types:

* ECDSA P-256 — SEC1/PKCS8 PEM (``-----BEGIN EC PRIVATE KEY-----``) → ``ES256``
* Ed25519     — PKCS8 PEM, or the base64 secret shown by the CDP portal
                (64 bytes = seed ‖ public key, or a 32-byte seed) → ``EdDSA``

The private key object lives only in memory for the lifetime of a client.
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets
import time
from dataclasses import dataclass

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

JWT_TTL_SECONDS = 120
JWT_NBF_LEEWAY_SECONDS = 5

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
# ECDSA keys: "organizations/{org}/apiKeys/{key}"; Ed25519 keys: bare key id (UUID).
KEY_NAME_RE = re.compile(rf"^(organizations/{_UUID}/apiKeys/{_UUID}|{_UUID})$")

SigningKey = ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey


class InvalidCoinbaseCredentials(ValueError):
    """Raised with a SAFE message (never includes key material)."""


@dataclass(frozen=True, slots=True)
class CoinbaseSigner:
    key_name: str
    algorithm: str  # "ES256" | "EdDSA"
    private_key: SigningKey

    def _token(self, payload_extra: dict[str, str], now: int | None) -> str:
        issued = int(time.time()) if now is None else now
        nbf = max(0, issued - JWT_NBF_LEEWAY_SECONDS) if now is None else issued
        payload: dict[str, object] = {
            "sub": self.key_name,
            "iss": "cdp",
            "nbf": nbf,
            "exp": nbf + JWT_TTL_SECONDS,
            **payload_extra,
        }
        headers = {"kid": self.key_name, "nonce": secrets.token_hex(16), "typ": "JWT"}
        return jwt.encode(payload, self.private_key, algorithm=self.algorithm, headers=headers)

    def rest_jwt(self, method: str, host: str, path: str, *, now: int | None = None) -> str:
        """JWT bound to one request: ``uri`` = "<METHOD> <host><path>" (no query string)."""
        return self._token({"uri": f"{method.upper()} {host}{path}"}, now)

    def websocket_jwt(self, *, now: int | None = None) -> str:
        return self._token({}, now)


def normalize_key_name(raw: str) -> str:
    name = raw.strip()
    if not KEY_NAME_RE.match(name):
        raise InvalidCoinbaseCredentials(
            "API key name must look like 'organizations/<org-id>/apiKeys/<key-id>' "
            "(ECDSA) or be the key id (Ed25519)."
        )
    return name


def normalize_private_key(raw: str) -> str:
    """Fix common copy/paste damage (literal '\\n', CRLF, surrounding quotes/space)."""
    value = raw.strip().strip('"').strip("'").replace("\\n", "\n").replace("\r\n", "\n")
    return value.strip() + ("\n" if value.startswith("-----BEGIN") else "")


def load_signer(key_name: str, private_key: str) -> CoinbaseSigner:
    name = normalize_key_name(key_name)
    secret = normalize_private_key(private_key)
    if secret.startswith("-----BEGIN"):
        try:
            key = serialization.load_pem_private_key(secret.encode(), password=None)
        except (ValueError, TypeError):
            raise InvalidCoinbaseCredentials("Private key is not a valid PEM key.") from None
        if isinstance(key, ec.EllipticCurvePrivateKey):
            if not isinstance(key.curve, ec.SECP256R1):
                raise InvalidCoinbaseCredentials("ECDSA keys must use the P-256 curve.")
            return CoinbaseSigner(name, "ES256", key)
        if isinstance(key, ed25519.Ed25519PrivateKey):
            return CoinbaseSigner(name, "EdDSA", key)
        raise InvalidCoinbaseCredentials("Unsupported private key type (use ECDSA or Ed25519).")
    try:
        raw = base64.b64decode(secret, validate=True)
    except (binascii.Error, ValueError):
        raise InvalidCoinbaseCredentials(
            "Private key must be a PEM block or the base64 Ed25519 secret from the CDP portal."
        ) from None
    if len(raw) not in (32, 64):
        raise InvalidCoinbaseCredentials("Ed25519 secret has an unexpected length.")
    ed_key = ed25519.Ed25519PrivateKey.from_private_bytes(raw[:32])
    if len(raw) == 64:
        public = ed_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        if public != raw[32:]:
            raise InvalidCoinbaseCredentials("Ed25519 secret is corrupted (public key mismatch).")
    return CoinbaseSigner(name, "EdDSA", ed_key)
