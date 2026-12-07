import base64
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from scalper.exchanges.coinbase.auth import (
    JWT_TTL_SECONDS,
    InvalidCoinbaseCredentials,
    load_signer,
)
from tests.fakes import coinbase_test_credentials

ED_KEY_ID = str(uuid.uuid4())


def test_ecdsa_rest_jwt_is_verifiable_and_bound_to_request() -> None:
    name, pem = coinbase_test_credentials()
    signer = load_signer(name, pem)
    assert signer.algorithm == "ES256"
    token = signer.rest_jwt(
        "get", "api.coinbase.com", "/api/v3/brokerage/accounts", now=1_700_000_000
    )
    public = signer.private_key.public_key()
    header = jwt.get_unverified_header(token)
    assert header["kid"] == name and header["alg"] == "ES256" and len(header["nonce"]) == 32
    claims = jwt.decode(
        token, public, algorithms=["ES256"], options={"verify_exp": False, "verify_nbf": False}
    )
    assert claims["sub"] == name and claims["iss"] == "cdp"
    assert claims["uri"] == "GET api.coinbase.com/api/v3/brokerage/accounts"
    assert claims["exp"] - claims["nbf"] == JWT_TTL_SECONDS


def test_nonce_is_unique_per_token() -> None:
    signer = load_signer(*coinbase_test_credentials())
    a = jwt.get_unverified_header(signer.rest_jwt("GET", "h", "/p"))["nonce"]
    b = jwt.get_unverified_header(signer.rest_jwt("GET", "h", "/p"))["nonce"]
    assert a != b


def test_websocket_jwt_has_no_uri() -> None:
    signer = load_signer(*coinbase_test_credentials())
    claims = jwt.decode(signer.websocket_jwt(), options={"verify_signature": False})
    assert "uri" not in claims


def test_literal_backslash_n_pem_is_repaired() -> None:
    name, pem = coinbase_test_credentials()
    mangled = '"' + pem.strip().replace("\n", "\\n") + '"'
    assert load_signer(name, mangled).algorithm == "ES256"


def _ed_key() -> ed25519.Ed25519PrivateKey:
    return ed25519.Ed25519PrivateKey.generate()


def test_ed25519_pem() -> None:
    key = _ed_key()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    signer = load_signer(ED_KEY_ID, pem)
    assert signer.algorithm == "EdDSA"
    token = signer.rest_jwt("GET", "api.coinbase.com", "/x")
    jwt.decode(token, key.public_key(), algorithms=["EdDSA"])


@pytest.mark.parametrize("length", [32, 64])
def test_ed25519_base64_secret(length: int) -> None:
    key = _ed_key()
    seed = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    secret = base64.b64encode((seed + pub)[:length]).decode()
    signer = load_signer(ED_KEY_ID, secret)
    jwt.decode(signer.rest_jwt("GET", "h", "/p"), key.public_key(), algorithms=["EdDSA"])


def test_corrupted_ed25519_secret_rejected() -> None:
    key = _ed_key()
    seed = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    secret = base64.b64encode(seed + b"\x00" * 32).decode()
    with pytest.raises(InvalidCoinbaseCredentials, match="corrupted"):
        load_signer(ED_KEY_ID, secret)


def test_wrong_curve_rejected() -> None:
    pem = (
        ec.generate_private_key(ec.SECP384R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with pytest.raises(InvalidCoinbaseCredentials, match="P-256"):
        load_signer(coinbase_test_credentials()[0], pem)


@pytest.mark.parametrize(
    "name", ["", "my-key", "organizations/x/apiKeys/y", "../../etc/passwd", "a" * 300]
)
def test_invalid_key_name_rejected(name: str) -> None:
    with pytest.raises(InvalidCoinbaseCredentials):
        load_signer(name, coinbase_test_credentials()[1])


def test_garbage_secret_rejected_without_echo() -> None:
    secret = "-----BEGIN EC PRIVATE KEY-----\nTOPSECRETGARBAGE\n-----END EC PRIVATE KEY-----"
    with pytest.raises(InvalidCoinbaseCredentials) as info:
        load_signer(coinbase_test_credentials()[0], secret)
    assert "TOPSECRET" not in str(info.value)
    assert info.value.__cause__ is None
