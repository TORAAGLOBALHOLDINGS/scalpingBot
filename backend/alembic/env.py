"""Alembic environment (async, URL from application settings)."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import scalper.options.persistence.models  # noqa: F401  (register options_* tables)
from scalper.core.config import get_settings
from scalper.db.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Objects created by raw SQL in migrations (or by TimescaleDB itself) that are not
# modelled in SQLAlchemy metadata; exclude them from autogenerate/`alembic check`.
_UNMODELLED_INDEXES = {"ix_market_trades_ts", "ix_orderbook_snapshots_ts"}
_HYPERTABLES = {
    "candles",
    "market_trades",
    "orderbook_snapshots",
    "options_market_quotes",
    "options_underlying_bars",
}


def include_object(obj, name, type_, reflected, compare_to):  # type: ignore[no-untyped-def]
    if type_ == "index" and reflected and compare_to is None:
        if name in _UNMODELLED_INDEXES:
            return False
        table = getattr(getattr(obj, "table", None), "name", None)
        if table in _HYPERTABLES and name and name.endswith("_idx"):
            return False
    return True


def _url() -> str:
    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_do_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
