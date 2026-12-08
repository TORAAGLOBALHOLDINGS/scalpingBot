"""Envelope encryption for exchange API credentials and MFA secrets.

Scheme
------
* Each record gets a fresh random 256-bit *data key* (DK).
* Plaintext fields are sealed with AES-256-GCM under the DK.
* The DK is sealed with AES-256-GCM under the versioned *master key* (MK).
* Associated data binds every ciphertext to its record id and field name, so
  ciphertexts cannot be swapped between rows or fields without detection.
* Blob layout: ``nonce (12 bytes) || ciphertext+tag``.

The master key lives only in the process environment (or a KMS in future).
Rotation: add a new version, keep old versions in ``credentials_previous_keys``
until every record has been re-wrapped with ``KeyRing.rewrap``.
"""

from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from scalper.core.config import Settings

NONCE_LEN = 12
KEY_LEN = 32


class DecryptionError(Exception):
    """Ciphertext was tampered with, bound to another record, or the key is wrong."""


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < NONCE_LEN + 16:
        raise DecryptionError("ciphertext too short")
    try:
        return AESGCM(key).decrypt(blob[:NONCE_LEN], blob[NONCE_LEN:], aad)
    except InvalidTag as exc:
        raise DecryptionError("authentication failed") from exc


def _decode_master_key(value: str, *, allow_derived: bool) -> bytes:
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) == KEY_LEN:
            return raw
    except (binascii.Error, ValueError):
        pass
    if not allow_derived:
        raise ValueError("master key must be base64-encoded 32 bytes")
    # Local/test convenience only: derive a 256-bit key via HKDF-SHA256.
    return HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=b"scalper-hkdf-salt-v1",
        info=b"scalper-dev-master-key",
    ).derive(value.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class SealedRecord:
    fields: dict[str, bytes]
    wrapped_data_key: bytes
    master_key_version: int


class KeyRing:
    def __init__(self, keys: dict[int, bytes], current_version: int) -> None:
        if current_version not in keys:
            raise ValueError("current master key version missing from key ring")
        for k in keys.values():
            if len(k) != KEY_LEN:
                raise ValueError("master keys must be 32 bytes")
        self._keys = dict(keys)
        self.current_version = current_version

    @classmethod
    def from_settings(cls, settings: Settings) -> KeyRing:
        allow = settings.allows_dev_secrets
        keys = {
            settings.credentials_master_key_version: _decode_master_key(
                settings.credentials_master_key.get_secret_value(), allow_derived=allow
            )
        }
        for version, secret in settings.credentials_previous_keys.items():
            keys[version] = _decode_master_key(secret.get_secret_value(), allow_derived=allow)
        return cls(keys, settings.credentials_master_key_version)

    def _key(self, version: int) -> bytes:
        try:
            return self._keys[version]
        except KeyError as exc:
            raise DecryptionError(f"unknown master key version {version}") from exc

    @staticmethod
    def _aad(record_id: str, field: str) -> bytes:
        return f"scalper|{record_id}|{field}".encode()

    # --- envelope (multiple fields, one data key) -------------------------
    def seal_record(self, record_id: str, fields: dict[str, str]) -> SealedRecord:
        dk = AESGCM.generate_key(bit_length=256)
        try:
            sealed = {
                name: _seal(dk, value.encode("utf-8"), self._aad(record_id, name))
                for name, value in fields.items()
            }
            wrapped = _seal(
                self._key(self.current_version), dk, self._aad(record_id, "__data_key__")
            )
        finally:
            del dk
        return SealedRecord(sealed, wrapped, self.current_version)

    def open_record(
        self, record_id: str, wrapped_data_key: bytes, version: int, fields: dict[str, bytes]
    ) -> dict[str, str]:
        dk = _open(self._key(version), wrapped_data_key, self._aad(record_id, "__data_key__"))
        try:
            return {
                name: _open(dk, blob, self._aad(record_id, name)).decode("utf-8")
                for name, blob in fields.items()
            }
        finally:
            del dk

    def rewrap(self, record_id: str, wrapped_data_key: bytes, version: int) -> tuple[bytes, int]:
        """Re-wrap a data key under the current master key (key rotation)."""
        dk = _open(self._key(version), wrapped_data_key, self._aad(record_id, "__data_key__"))
        new = _seal(self._key(self.current_version), dk, self._aad(record_id, "__data_key__"))
        return new, self.current_version

    # --- single small secret (e.g. TOTP seed) ---------------------------
    def seal_text(self, record_id: str, field: str, value: str) -> str:
        blob = _seal(
            self._key(self.current_version), value.encode("utf-8"), self._aad(record_id, field)
        )
        return f"v{self.current_version}:{base64.b64encode(blob).decode('ascii')}"

    def open_text(self, record_id: str, field: str, token: str) -> str:
        try:
            prefix, b64 = token.split(":", 1)
            version = int(prefix.removeprefix("v"))
            blob = base64.b64decode(b64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise DecryptionError("malformed sealed text") from exc
        return _open(self._key(version), blob, self._aad(record_id, field)).decode("utf-8")
