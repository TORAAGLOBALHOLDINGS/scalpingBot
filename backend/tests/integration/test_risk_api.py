"""Kill switch API + risk event persistence against PostgreSQL."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from scalper.db.models import AuditLog, Bot, BotConfig, RiskEvent, Strategy
from scalper.domain.enums import BotStatus, RiskResult, Side
from scalper.risk import kill_switch as ks
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import IntentPurpose, OrderIntent
from scalper.risk.recorder import record_decision
from tests.integration.conftest import STRATEGY_ID, ApiHarness
from tests.trading_helpers import account, limits, market
from tests.unit.test_risk import FEES

pytestmark = pytest.mark.integration


async def my_id(api: ApiHarness) -> uuid.UUID:
    return uuid.UUID((await api.client.get("/api/users/me")).json()["id"])


async def add_bot(
    api: ApiHarness, user_id: uuid.UUID, status: BotStatus = BotStatus.RUNNING
) -> Bot:
    bot = Bot(user_id=user_id, strategy_id=uuid.UUID(STRATEGY_ID), name="b", status=status)
    api.session.add(bot)
    await api.session.flush()
    return bot


async def test_user_kill_switch_halts_running_bots_and_blocks_trading(api: ApiHarness) -> None:
    await api.signup_verified()
    uid = await my_id(api)
    bot_id = (await add_bot(api, uid)).id  # keep the id: ORM objects are expired below
    r = await api.client.post(
        "/api/risk/kill-switch", json={"action": "activate", "reason": "panic"}
    )
    assert r.status_code == 200, r.text
    assert any("Emergency Kill Switch Activated" in m.subject for m in api.outbox.outbox)
    body = r.json()
    assert body["trading_blocked"] is True and body["kill_switches"][0]["scope"] == "user"
    api.session.expire_all()
    assert (await api.session.get(Bot, bot_id)).status is BotStatus.HALTED  # type: ignore[union-attr]
    state = await ks.kill_switch_state(api.session, uid, bot_id)
    assert state.active and state.scopes == ("user",)
    # idempotent activation
    assert (
        await api.client.post("/api/risk/kill-switch", json={"action": "activate"})
    ).status_code == 200
    # clear does not restart bots
    r = await api.client.post("/api/risk/kill-switch", json={"action": "clear"})
    assert r.json()["trading_blocked"] is False
    api.session.expire_all()
    assert (await api.session.get(Bot, bot_id)).status is BotStatus.HALTED  # type: ignore[union-attr]
    actions = (await api.session.execute(select(AuditLog.action))).scalars().all()
    assert {"kill_switch_activated", "kill_switch_cleared"} <= set(actions)


async def test_clear_without_active_switch_is_404(api: ApiHarness) -> None:
    await api.signup_verified()
    assert (
        await api.client.post("/api/risk/kill-switch", json={"action": "clear"})
    ).status_code == 404


async def test_bot_scope_requires_ownership(api: ApiHarness) -> None:
    await api.signup_verified("alice@example.com")
    alice_bot = await add_bot(api, await my_id(api))
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("bob@example.com")
    r = await api.client.post(
        "/api/risk/kill-switch",
        json={"action": "activate", "scope": "bot", "bot_id": str(alice_bot.id)},
    )
    assert r.status_code == 404
    r = await api.client.post("/api/risk/kill-switch", json={"action": "activate", "scope": "bot"})
    assert r.status_code == 422


async def test_global_kill_switch_admin_only(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.post(
        "/api/risk/kill-switch", json={"action": "activate", "scope": "global"}
    )
    assert r.status_code == 403
    await api.session.execute(text("UPDATE users SET role='admin'"))
    r = await api.client.post(
        "/api/risk/kill-switch", json={"action": "activate", "scope": "global"}
    )
    assert r.status_code == 200 and r.json()["trading_blocked"] is True


async def test_kill_switch_requires_csrf(api: ApiHarness) -> None:
    await api.signup_verified()
    r = await api.client.post(
        "/api/risk/kill-switch", json={"action": "activate"}, headers={"X-CSRF-Token": "wrong" * 10}
    )
    assert r.status_code == 403


async def test_risk_decisions_persisted(api: ApiHarness) -> None:
    await api.signup_verified()
    uid = await my_id(api)
    bot = await add_bot(api, uid)
    engine = RiskEngine()
    intent = OrderIntent(IntentPurpose.ENTRY, Side.BUY, Decimal("0.02"), Decimal("47000"))
    approved = engine.evaluate(intent, limits(), account(), market(), FEES, KillSwitchState(False))
    rejected = engine.evaluate(
        intent, limits(), account(trades_today=99), market(), FEES, KillSwitchState(True, ("user",))
    )
    record_decision(api.session, approved, user_id=uid, bot_id=bot.id)
    record_decision(api.session, rejected, user_id=uid, bot_id=bot.id)
    await api.session.flush()
    rows = (
        (await api.session.execute(select(RiskEvent).order_by(RiskEvent.check_name)))
        .scalars()
        .all()
    )
    assert {(r.check_name, r.result) for r in rows} == {
        ("all_checks", RiskResult.PASS),
        ("kill_switch", RiskResult.REJECT),
        ("trades_per_day", RiskResult.REJECT),
    }
    status = (await api.client.get("/api/risk/status")).json()
    assert len(status["recent_events"]) == 3 and status["bots"][0]["status"] == "running"


async def test_strategy_params_schema_seeded(api: ApiHarness) -> None:
    s = (
        await api.session.execute(select(Strategy).where(Strategy.code == "ema_scalper"))
    ).scalar_one()
    assert "ema_fast" in s.params_schema["properties"] and s.is_enabled is True


async def test_patch_risk_config_creates_immutable_versions(api: ApiHarness) -> None:
    await api.signup_verified("alice@example.com")
    uid = await my_id(api)
    bot_id = (await add_bot(api, uid)).id

    r1 = await api.client.patch(
        "/api/risk/config",
        json={
            "bot_id": str(bot_id),
            "max_daily_loss_quote": "250.5",
            "max_trades_per_day": 15,
            "use_ai_filter": False,
        },
    )
    assert r1.status_code == 200, r1.text
    v1 = r1.json()
    assert v1["version"] == 1
    assert v1["max_daily_loss_quote"] == "250.5"
    assert v1["max_trades_per_day"] == 15
    assert v1["use_ai_filter"] is False
    assert v1["capital_per_trade_pct"] == "5"
    assert v1["max_hold_minutes"] == 45

    r2 = await api.client.patch(
        "/api/risk/config",
        json={"bot_id": str(bot_id), "stop_loss_pct": "0.25", "max_hold_minutes": None},
    )
    assert r2.status_code == 200, r2.text
    v2 = r2.json()
    assert v2["version"] == 2 and v2["id"] != v1["id"]
    assert v2["stop_loss_pct"] == "0.25"
    assert v2["max_daily_loss_quote"] == "250.5"  # preserved from v1
    assert v2["max_hold_minutes"] is None

    api.session.expire_all()
    bot = await api.session.get(Bot, bot_id)
    assert bot is not None and str(bot.active_config_id) == v2["id"]
    configs = (
        (
            await api.session.execute(
                select(BotConfig).where(BotConfig.bot_id == bot_id).order_by(BotConfig.version)
            )
        )
        .scalars()
        .all()
    )
    assert len(configs) == 2
    assert configs[0].stop_loss_pct == Decimal("0.35")  # v1 immutable
    assert configs[1].stop_loss_pct == Decimal("0.25")
    actions = (await api.session.execute(select(AuditLog.action))).scalars().all()
    assert "risk_config_updated" in actions


async def test_patch_risk_config_validation_and_ownership(api: ApiHarness) -> None:
    await api.signup_verified("alice@example.com")
    alice_bot_id = (await add_bot(api, await my_id(api))).id

    # Empty patch rejected
    assert (
        await api.client.patch("/api/risk/config", json={"bot_id": str(alice_bot_id)})
    ).status_code == 422
    # Out-of-range values and explicit null on required fields rejected
    assert (
        await api.client.patch(
            "/api/risk/config",
            json={"bot_id": str(alice_bot_id), "capital_per_trade_pct": "150"},
        )
    ).status_code == 422
    assert (
        await api.client.patch(
            "/api/risk/config",
            json={"bot_id": str(alice_bot_id), "max_daily_loss_quote": None},
        )
    ).status_code == 422

    # Another user cannot modify Alice's bot config
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("bob@example.com")
    r = await api.client.patch(
        "/api/risk/config",
        json={"bot_id": str(alice_bot_id), "max_trades_per_day": 5},
    )
    assert r.status_code == 404
