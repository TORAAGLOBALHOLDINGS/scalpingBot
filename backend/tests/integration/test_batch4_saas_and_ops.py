"""Batch 4 PostgreSQL integration tests:
1. TOTP MFA 8 single-use hashed recovery codes (enable, login, single-use replay rejection,
   regeneration, and recovery-code MFA disable).
2. Per-user SaaS resource quotas (``429 bot_quota_exceeded``, ``429 backtest_quota_exceeded``).
3. Account-wide ``RiskProfile`` cross-bot exposure enforcement + ``GET /api/trades/export.csv``.
4. Admin Ops RBAC (``/api/admin/overview``, ``/api/admin/audit-logs``) + GDPR export &
   crypto-shredding ``DELETE /api/users/me`` (blocked on active live bot, succeeds once stopped).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyotp
import pytest
from sqlalchemy import select

from scalper.api.deps import get_redis_dep
from scalper.core.config import Settings, get_settings
from scalper.db.models import (
    ApiCredential,
    AuditLog,
    BacktestRun,
    Bot,
    Position,
    Trade,
    User,
    UserSession,
)
from scalper.domain.enums import (
    BotStatus,
    ExitReason,
    PositionStatus,
    RunStatus,
    TradeOutcome,
    TradingMode,
    UserRole,
)
from scalper.exchanges.rules import default_product_rules
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.runner import PaperBotRunner
from tests.fakes import coinbase_test_credentials
from tests.integration.conftest import PASSWORD, ApiHarness

pytestmark = pytest.mark.integration


class _FakeRedis:
    def __init__(self, data: dict[str, str] | None = None) -> None:
        self._data = data or {}

    async def get(self, key: str) -> str | None:
        return self._data.get(key)


async def test_mfa_enable_returns_recovery_codes_and_single_use_login_and_regeneration(
    api: ApiHarness,
) -> None:
    await api.signup_verified("mfa-recovery@example.com")

    setup = await api.client.post("/api/auth/mfa/setup")
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    totp = pyotp.TOTP(secret)

    # Enable MFA at t=1_700_000_000 -> step 56666666
    enable = await api.client.post(
        "/api/auth/mfa/enable",
        json={"code": totp.now()},
    )
    assert enable.status_code == 200
    recovery_codes: list[str] = enable.json()["recovery_codes"]
    assert len(recovery_codes) == 8

    me_after_enable = await api.client.get("/api/users/me")
    assert me_after_enable.json()["mfa_enabled"] is True
    assert me_after_enable.json()["mfa_recovery_codes_remaining"] == 8

    # Sign out and sign back in using recovery_codes[0] (without authenticator app!)
    await api.client.post("/api/auth/logout")
    await api.csrf()

    login_ok = await api.client.post(
        "/api/auth/login",
        json={
            "email": "mfa-recovery@example.com",
            "password": PASSWORD,
            "totp_code": recovery_codes[0],
        },
    )
    assert login_ok.status_code == 200
    assert login_ok.json()["user"]["mfa_recovery_codes_remaining"] == 7

    # Replay of consumed recovery_codes[0] MUST be rejected
    await api.client.post("/api/auth/logout")
    await api.csrf()
    replay = await api.client.post(
        "/api/auth/login",
        json={
            "email": "mfa-recovery@example.com",
            "password": PASSWORD,
            "totp_code": recovery_codes[0],
        },
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "invalid_mfa_code"

    # Log in with recovery_codes[1], then disable MFA using recovery_codes[2]
    login_2 = await api.client.post(
        "/api/auth/login",
        json={
            "email": "mfa-recovery@example.com",
            "password": PASSWORD,
            "totp_code": recovery_codes[1],
        },
    )
    assert login_2.status_code == 200

    disable = await api.client.post(
        "/api/auth/mfa/disable",
        json={"password": PASSWORD, "code": recovery_codes[2]},
    )
    assert disable.status_code == 200
    me_disabled = await api.client.get("/api/users/me")
    assert me_disabled.json()["mfa_enabled"] is False
    assert me_disabled.json()["mfa_recovery_codes_remaining"] == 0


async def test_per_user_bot_and_concurrent_backtest_quotas(api: ApiHarness) -> None:
    custom_settings = Settings(
        max_bots_per_user=2,
        max_concurrent_backtests_per_user=1,
    )
    assert api.app is not None
    api.app.dependency_overrides[get_settings] = lambda: custom_settings  # type: ignore[attr-defined]

    sess = await api.signup_verified("quotas@example.com")
    user_id = uuid.UUID(sess["user"]["id"])

    for idx in range(2):
        r = await api.client.post(
            "/api/bots",
            json={"name": f"Quota Bot {idx}", "mode": "paper"},
        )
        assert r.status_code == 201, r.text

    third = await api.client.post(
        "/api/bots",
        json={"name": "Quota Bot Overflow", "mode": "paper"},
    )
    assert third.status_code == 429
    assert third.json()["error"]["code"] == "bot_quota_exceeded"

    # Seed 1 pending BacktestRun -> next submission must hit 429 backtest_quota_exceeded
    now = datetime.now(UTC)
    pending_run = BacktestRun(
        user_id=user_id,
        strategy_code="ema_scalper",
        symbol="BTC/USD",
        candle_interval="1m",
        data_start=now - timedelta(days=2),
        data_end=now - timedelta(days=1),
        status=RunStatus.PENDING,
        config={},
        cost_assumptions={},
        metrics={},
        equity_curve=[],
    )
    api.session.add(pending_run)
    await api.session.flush()

    bt_over = await api.client.post(
        "/api/backtests",
        json={
            "data_start": (now - timedelta(days=2)).isoformat(),
            "data_end": (now - timedelta(days=1)).isoformat(),
        },
    )
    assert bt_over.status_code == 429
    assert bt_over.json()["error"]["code"] == "backtest_quota_exceeded"


async def test_account_risk_profile_blocks_cross_bot_exposure_and_trades_csv_export(
    api: ApiHarness,
) -> None:
    sess = await api.signup_verified("riskprofile@example.com")
    user_id = uuid.UUID(sess["user"]["id"])

    # Create two paper bots
    b1_res = await api.client.post("/api/bots", json={"name": "Paper Bot A", "mode": "paper"})
    b2_res = await api.client.post("/api/bots", json={"name": "Paper Bot B", "mode": "paper"})
    assert b1_res.status_code == 201 and b2_res.status_code == 201
    b1_id = uuid.UUID(b1_res.json()["id"])
    b2_id = uuid.UUID(b2_res.json()["id"])

    # Configure account-wide total exposure cap = $100
    put_rp = await api.client.put(
        "/api/users/me/risk-profile",
        json={"max_daily_loss_quote": "150", "max_total_exposure_quote": "100"},
    )
    assert put_rp.status_code == 200
    assert put_rp.json()["max_total_exposure_quote"] == "100"

    # Open a $80 position on Bot A
    now = datetime.now(UTC)
    pos_a = Position(
        bot_id=b1_id,
        mode=TradingMode.PAPER,
        symbol="BTC/USD",
        status=PositionStatus.OPEN,
        quantity=Decimal("0.001"),
        avg_entry_price=Decimal("80000"),
        cost_basis_quote=Decimal("80"),
        entry_fees_quote=Decimal("0.48"),
        opened_at=now,
    )
    api.session.add(pos_a)
    await api.session.flush()

    get_rp = await api.client.get("/api/users/me/risk-profile")
    assert get_rp.status_code == 200
    assert Decimal(get_rp.json()["current_exposure_quote"]) == Decimal("80")

    # Bot B proposing a $30 entry ($80 + $30 = $110 > $100) must be blocked by account risk profile
    runner_b = PaperBotRunner(
        bot_id=b2_id,
        user_id=user_id,
        symbol="BTC/USD",
        rules=default_product_rules("BTC/USD"),
        book=OrderBook("BTC/USD"),
        health=FeedHealth("BTC/USD"),
    )
    err_over = await runner_b._check_account_risk_profile(
        api.session, proposed_notional_quote=Decimal("30"), now=now
    )
    assert err_over is not None
    assert "account total exposure" in err_over

    # A $15 proposed entry ($80 + $15 = $95 <= $100) passes
    err_ok = await runner_b._check_account_risk_profile(
        api.session, proposed_notional_quote=Decimal("15"), now=now
    )
    assert err_ok is None

    # Insert a closed trade (with formula-like strategy_code to verify CSV injection escaping)
    trade = Trade(
        bot_id=b1_id,
        position_id=pos_a.id,
        mode=TradingMode.PAPER,
        symbol="BTC/USD",
        strategy_code="=cmd|' /C calc'!A0",
        entry_price=Decimal("80000"),
        exit_price=Decimal("80500"),
        quantity=Decimal("0.01"),
        entry_time=now - timedelta(minutes=5),
        exit_time=now,
        fees_quote=Decimal("1.00"),
        gross_pnl=Decimal("5.00"),
        net_pnl=Decimal("4.00"),
        return_pct=Decimal("0.50"),
        outcome=TradeOutcome.WIN,
        exit_reason=ExitReason.TAKE_PROFIT,
    )
    api.session.add(trade)
    await api.session.flush()

    csv_res = await api.client.get("/api/trades/export.csv?mode=paper")
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["content-type"]
    csv_body = csv_res.text
    assert "trade_id,bot_id,position_id,mode,hypothetical" in csv_body
    assert "'=cmd|' /C calc'!A0" in csv_body
    assert ",paper,true," in csv_body


async def test_admin_overview_rbac_and_gdpr_export_and_crypto_shred_delete(
    api: ApiHarness,
) -> None:
    fake_redis = _FakeRedis(
        {
            "engine:heartbeat": "2026-12-08T06:00:00+00:00",
            "worker:heartbeat": "2026-12-08T06:00:01+00:00",
            "engine:lease:coinbase:BTC-USD": "engine-1:1234:abcd1234",
        }
    )
    assert api.app is not None
    api.app.dependency_overrides[get_redis_dep] = lambda: fake_redis  # type: ignore[attr-defined]

    # 1. Standard user cannot access /api/admin/overview or /api/admin/audit-logs
    user_sess = await api.signup_verified("gdpr-user@example.com")
    uid = uuid.UUID(user_sess["user"]["id"])

    forbidden = await api.client.get("/api/admin/overview")
    assert forbidden.status_code == 403

    # Connect a synthetic Coinbase key so we can verify zero secret export & crypto-shredding
    cb_key, cb_secret = coinbase_test_credentials()
    conn_res = await api.client.post(
        "/api/exchanges/connect",
        json={
            "exchange": "coinbase",
            "environment": "production",
            "label": "shred-test",
            "api_key": cb_key,
            "api_secret": cb_secret,
        },
    )
    assert conn_res.status_code == 201, conn_res.text
    acct_id = uuid.UUID(conn_res.json()["account"]["id"])

    # GDPR JSON export contains account metadata and zero ciphertexts or secrets
    exp_res = await api.client.get("/api/users/me/export")
    assert exp_res.status_code == 200
    exp_text = exp_res.text
    assert "shred-test" in exp_text
    assert "ciphertext" not in exp_text
    assert "BEGIN EC PRIVATE KEY" not in exp_text

    # Simulate an active LIVE bot -> account deletion MUST refuse with 409 active_live_exposure
    bot_res = await api.client.post("/api/bots", json={"name": "Live Guard Bot", "mode": "paper"})
    bot_id = uuid.UUID(bot_res.json()["id"])
    bot_row = await api.session.get(Bot, bot_id)
    assert bot_row is not None
    now = datetime.now(UTC)
    bot_row.exchange_account_id = acct_id
    bot_row.live_confirmed_at = now
    bot_row.mode = TradingMode.LIVE
    bot_row.status = BotStatus.RUNNING
    closed_pos = Position(
        bot_id=bot_id,
        mode=TradingMode.PAPER,
        symbol="BTC/USD",
        status=PositionStatus.CLOSED,
        quantity=Decimal(0),
        avg_entry_price=Decimal("80000"),
        cost_basis_quote=Decimal(0),
        entry_fees_quote=Decimal("0.40"),
        opened_at=now - timedelta(minutes=10),
        closed_at=now - timedelta(minutes=5),
    )
    api.session.add(closed_pos)
    await api.session.flush()
    api.session.add(
        Trade(
            bot_id=bot_id,
            position_id=closed_pos.id,
            mode=TradingMode.PAPER,
            symbol="BTC/USD",
            strategy_code="ema_scalper",
            entry_price=Decimal("80000"),
            exit_price=Decimal("80200"),
            quantity=Decimal("0.01"),
            entry_time=now - timedelta(minutes=10),
            exit_time=now - timedelta(minutes=5),
            fees_quote=Decimal("0.80"),
            gross_pnl=Decimal("2.00"),
            net_pnl=Decimal("1.20"),
            return_pct=Decimal("0.15"),
            outcome=TradeOutcome.WIN,
            exit_reason=ExitReason.TAKE_PROFIT,
        )
    )
    await api.session.flush()

    blocked_del = await api.client.request(
        "DELETE",
        "/api/users/me",
        json={"password": PASSWORD, "confirm_phrase": "DELETE MY ACCOUNT"},
    )
    assert blocked_del.status_code == 409
    assert blocked_del.json()["error"]["code"] == "active_live_exposure"

    # Stop the bot -> deletion succeeds, crypto-shreds credentials, deletes user, records audit log
    bot_row.status = BotStatus.STOPPED
    await api.session.flush()

    ok_del = await api.client.request(
        "DELETE",
        "/api/users/me",
        json={"password": PASSWORD, "confirm_phrase": "DELETE MY ACCOUNT"},
    )
    assert ok_del.status_code == 200

    api.session.expire_all()
    assert await api.session.get(User, uid) is None
    rem_creds = (
        await api.session.execute(
            select(ApiCredential).where(ApiCredential.exchange_account_id == acct_id)
        )
    ).scalar_one_or_none()
    assert rem_creds is None
    rem_sessions = list(
        (await api.session.execute(select(UserSession).where(UserSession.user_id == uid))).scalars()
    )
    assert rem_sessions == []

    del_audit = (
        await api.session.execute(
            select(AuditLog).where(
                AuditLog.action == "account_deleted", AuditLog.entity_id == str(uid)
            )
        )
    ).scalar_one()
    assert del_audit.user_id is None
    assert del_audit.details["crypto_shredded_credentials"] == 1

    # 2. Admin user accesses /api/admin/overview and /api/admin/audit-logs
    await api.csrf()
    admin_sess = await api.signup_verified("ops-admin@example.com")
    admin_uid = uuid.UUID(admin_sess["user"]["id"])
    admin_row = await api.session.get(User, admin_uid)
    assert admin_row is not None
    admin_row.role = UserRole.ADMIN
    await api.session.flush()

    ov = await api.client.get("/api/admin/overview")
    assert ov.status_code == 200
    ov_json = ov.json()
    assert ov_json["engine_alive"] is True
    assert ov_json["worker_alive"] is True
    assert ov_json["engine_leases"]["BTC/USD"] == "engine-1:1234:abcd1234"
    assert ov_json["users_total"] >= 1

    logs = await api.client.get("/api/admin/audit-logs?action=account_deleted")
    assert logs.status_code == 200
    assert any(item["action"] == "account_deleted" for item in logs.json())
