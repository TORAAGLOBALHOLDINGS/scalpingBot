import re
import uuid

from scalper.core.ids import client_order_id, order_id_from_client_order_id, uuid7

STRICT_CLIENT_ID_RE = re.compile(r"^[.A-Z:/a-z0-9_-]{1,36}$")


def test_uuid7_version_and_variant() -> None:
    u = uuid7()
    assert u.version == 7
    assert u.variant == uuid.RFC_4122


def test_uuid7_is_monotonic_and_unique() -> None:
    ids = [uuid7() for _ in range(10_000)]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_client_order_id_roundtrip_and_format() -> None:
    oid = uuid7()
    coid = client_order_id(oid)
    assert STRICT_CLIENT_ID_RE.match(coid)
    assert len(coid) <= 36
    assert order_id_from_client_order_id(coid) == oid


def test_client_order_id_is_deterministic() -> None:
    oid = uuid7()
    assert client_order_id(oid) == client_order_id(oid)
    assert client_order_id(oid) != client_order_id(uuid7())
