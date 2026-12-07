from __future__ import annotations

import os

# Deterministic, safe settings for every test run (set before scalper imports).
os.environ.setdefault("SCALPER_APP_ENV", "test")
os.environ.setdefault("SCALPER_LOG_JSON", "false")
os.environ.setdefault("SCALPER_LIVE_TRADING_ENABLED", "false")
os.environ.setdefault("SCALPER_COOKIE_SECURE", "false")  # httpx test client uses http://
os.environ.setdefault("SCALPER_EMAIL_BACKEND", "console")
os.environ.setdefault("SCALPER_JWT_SECRET", "test-only-jwt-secret-" + "x" * 32)
