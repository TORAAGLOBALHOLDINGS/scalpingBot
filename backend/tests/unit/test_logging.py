from scalper.core.logging import REDACTED, redact_processor


def test_top_level_sensitive_keys_redacted() -> None:
    out = redact_processor(None, "info", {"event": "x", "api_secret": "s3cr3t", "Password": "p"})
    assert out["api_secret"] == REDACTED
    assert out["Password"] == REDACTED
    assert out["event"] == "x"


def test_nested_sensitive_keys_redacted() -> None:
    out = redact_processor(
        None,
        "info",
        {
            "event": "x",
            "payload": {"headers": {"Authorization": "Bearer abc"}, "ok": 1},
            "items": [{"token": "t"}],
        },
    )
    assert out["payload"]["headers"]["Authorization"] == REDACTED
    assert out["payload"]["ok"] == 1
    assert out["items"][0]["token"] == REDACTED
