"""Schema constraints that protect trading/accounting invariants."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.ids import client_order_id, uuid7
from scalper.db.models import (
    AuditLog,
    Candle,
    KillSwitch,
    ModelVersion,
    Order,
    Position,
    Strategy,
)
from scalper.domain.enums import (
    KillSwitchScope,
    ModelStatus,
    OrderType,
    Side,
    TradingMode,
)
from tests.integration.conftest import make_bot, make_config, make_user, now

pytestmark = pytest.mark.integration


async def expect_integrity_error(
    session: AsyncSession, obj: object, match: str | None = None
) -> None:
    """Assert the insert is rejected by the DB, optionally by a specific constraint."""
    with pytest.raises((IntegrityError, DBAPIError), match=match):
        async with session.begin_nested():
            session.add(obj)
            await session.flush()


async def test_seeded_strategy_exists_and_is_disabled(session: AsyncSession) -> None:
    s = (await session.execute(select(Strategy).where(Strategy.code == "ema_scalper"))).scalar_one()
    assert s.is_enabled is False


async def test_email_must_be_lowercase(session: AsyncSession) -> None:
    from scalper.db.models import User

    await expect_integrity_error(
        session, User(email="Trader@Example.com", password_hash="x"), "email_lowercase"
    )


async def test_email_unique(session: AsyncSession) -> None:
    from scalper.db.models import User

    await make_user(session, "dup@example.com")
    await expect_integrity_error(
        session, User(email="dup@example.com", password_hash="x"), "uq_users_email"
    )


async def test_live_bot_requires_confirmation(session: AsyncSession) -> None:
    from scalper.db.models import Bot, ExchangeAccount
    from scalper.domain.enums import ExchangeEnvironment

    user = await make_user(session)
    acct = ExchangeAccount(
        user_id=user.id, exchange="coinbase", environment=ExchangeEnvironment.PRODUCTION
    )
    session.add(acct)
    await session.flush()
    from tests.integration.conftest import STRATEGY_ID

    await expect_integrity_error(
        session,
        Bot(
            user_id=user.id,
            strategy_id=uuid.UUID(STRATEGY_ID),
            exchange_account_id=acct.id,
            name="live",
            mode=TradingMode.LIVE,
        ),
        "live_requires_confirmation",
    )


async def test_non_paper_bot_requires_exchange_account(session: AsyncSession) -> None:
    from scalper.db.models import Bot
    from tests.integration.conftest import STRATEGY_ID

    user = await make_user(session)
    await expect_integrity_error(
        session,
        Bot(
            user_id=user.id,
            strategy_id=uuid.UUID(STRATEGY_ID),
            name="tn",
            mode=TradingMode.SANDBOX,
        ),
        "exchange_required_for_non_paper",
    )


async def test_bot_defaults_to_paper_and_stopped(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    await session.refresh(bot)
    assert bot.mode is TradingMode.PAPER
    assert bot.status.value == "stopped"


@pytest.mark.parametrize(
    "override",
    [
        {"capital_per_trade_pct": Decimal("0")},
        {"capital_per_trade_pct": Decimal("150")},
        {"stop_loss_pct": Decimal("-1")},
        {"min_ai_confidence": Decimal("1.5")},
        {"max_trades_per_day": 0},
        {"max_daily_loss_quote": Decimal("0")},
    ],
)
async def test_bot_config_rejects_unsafe_values(session: AsyncSession, override: dict) -> None:  # type: ignore[type-arg]
    from scalper.db.models import BotConfig
    from tests.integration.conftest import config_kwargs

    user = await make_user(session)
    bot = await make_bot(session, user)
    await expect_integrity_error(session, BotConfig(bot_id=bot.id, **config_kwargs(**override)))


async def test_active_config_back_reference(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    cfg = await make_config(session, bot)
    bot.active_config_id = cfg.id
    await session.flush()
    await session.refresh(bot)
    assert bot.active_config_id == cfg.id


def _order(bot_id: uuid.UUID, **kw: object) -> Order:
    oid = uuid7()
    base: dict[str, object] = dict(
        id=oid,
        client_order_id=client_order_id(oid),
        bot_id=bot_id,
        mode=TradingMode.PAPER,
        symbol="BTC/USDT",
        side=Side.BUY,
        type=OrderType.MARKET,
        purpose="entry",
        quantity=Decimal("0.001"),
    )
    base.update(kw)
    return Order(**base)


async def test_order_filled_qty_cannot_exceed_quantity(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    await expect_integrity_error(
        session, _order(bot.id, filled_qty=Decimal("0.002")), "filled_within_qty"
    )


async def test_limit_order_requires_price(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    await expect_integrity_error(
        session, _order(bot.id, type=OrderType.LIMIT), "limit_requires_price"
    )


async def test_client_order_id_unique(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    first = _order(bot.id)
    session.add(first)
    await session.flush()
    await expect_integrity_error(
        session, _order(bot.id, client_order_id=first.client_order_id), "client_order_id"
    )


async def test_invalid_enum_value_rejected_by_db(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    with pytest.raises(DBAPIError):
        async with session.begin_nested():
            await session.execute(
                text(
                    "INSERT INTO orders (id, client_order_id, bot_id, mode, symbol, side, type, "
                    "purpose, quantity, filled_qty, filled_quote, fee_total, state, row_version, "
                    "created_at, updated_at) VALUES (gen_random_uuid(), 'x1', :bot, 'paper', "
                    "'BTC/USDT', 'buy', 'market', 'entry', 1, 0, 0, 0, 'teleported', 1, now(), "
                    "now())"
                ),
                {"bot": bot.id},
            )


async def test_one_open_position_per_bot_symbol(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    session.add(Position(bot_id=bot.id, mode=TradingMode.PAPER, symbol="BTC/USDT", opened_at=now()))
    await session.flush()
    await expect_integrity_error(
        session,
        Position(bot_id=bot.id, mode=TradingMode.PAPER, symbol="BTC/USDT", opened_at=now()),
        "uq_positions_one_open",
    )


async def test_decimal_round_trip_is_exact(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    tiny = Decimal("0.000000000000000001")
    big = Decimal("12345678901234567890.123456789012345678")
    o = _order(bot.id, quantity=big, price=tiny, type=OrderType.LIMIT)
    session.add(o)
    await session.flush()
    row = (
        await session.execute(
            text("SELECT quantity, price FROM orders WHERE id = :id"), {"id": o.id}
        )
    ).one()
    assert row.quantity == big
    assert row.price == tiny
    assert isinstance(row.quantity, Decimal)


async def test_optimistic_locking_on_orders(session: AsyncSession) -> None:
    user = await make_user(session)
    bot = await make_bot(session, user)
    o = _order(bot.id)
    session.add(o)
    await session.flush()
    assert o.row_version == 1
    o.state_reason = "touched"
    await session.flush()
    assert o.row_version == 2


async def test_audit_log_is_append_only(session: AsyncSession) -> None:
    entry = AuditLog(actor_type="system", action="test")
    session.add(entry)
    await session.flush()
    with pytest.raises(DBAPIError, match="append-only"):
        async with session.begin_nested():
            await session.execute(
                update(AuditLog).where(AuditLog.id == entry.id).values(action="tampered")
            )
    with pytest.raises(DBAPIError, match="append-only"):
        async with session.begin_nested():
            await session.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": entry.id})


async def test_single_active_global_kill_switch(session: AsyncSession) -> None:
    session.add(KillSwitch(scope=KillSwitchScope.GLOBAL, reason="a", activated_at=now()))
    await session.flush()
    await expect_integrity_error(
        session,
        KillSwitch(scope=KillSwitchScope.GLOBAL, reason="b", activated_at=now()),
        "uq_kill_switches_active_scope",
    )


async def test_kill_switch_scope_id_consistency(session: AsyncSession) -> None:
    await expect_integrity_error(
        session,
        KillSwitch(scope=KillSwitchScope.BOT, reason="x", activated_at=now()),
        "scope_id_matches_scope",
    )


async def test_only_one_active_model_version(session: AsyncSession) -> None:
    def mv(version: int) -> ModelVersion:
        t = now()
        return ModelVersion(
            name="tp_before_sl", version=version, algorithm="xgboost",
            feature_set_hash="h", label_spec={}, train_start=t, train_end=t, val_start=t,
            val_end=t, test_start=t, test_end=t, artifact_uri="file:///m",
            artifact_sha256="0" * 64, status=ModelStatus.ACTIVE,
        )  # fmt: skip

    session.add(mv(1))
    await session.flush()
    await expect_integrity_error(session, mv(2), "uq_model_versions_one_active")


async def test_candle_ohlc_sanity(session: AsyncSession) -> None:
    t = now()
    await expect_integrity_error(
        session,
        Candle(
            exchange="coinbase",
            symbol="BTC/USDT",
            interval="1m",
            open_time=t,
            close_time=t,
            open=Decimal(100),
            high=Decimal(90),
            low=Decimal(80),
            close=Decimal(85),
            volume=Decimal(1),
            quote_volume=Decimal(100),
            trade_count=1,
            taker_buy_volume=Decimal(0),
        ),
        "high_",
    )
