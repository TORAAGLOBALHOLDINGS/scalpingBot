"""Atomic persistence helpers for authoritative exchange balance snapshots."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.ids import uuid7
from scalper.core.money import quantize_db
from scalper.db.models.exchange import ExchangeBalanceSnapshot


async def upsert_balance_snapshots(
    db: AsyncSession,
    *,
    exchange_account_id: uuid.UUID,
    fetched_at: datetime,
    balances: Sequence[tuple[str, Decimal, Decimal]],
) -> None:
    """Atomically upsert ``(exchange_account_id, fetched_at, asset)`` balance rows.

    Multiple bots sharing one ``exchange_account_id`` (such as ``1m`` and ``5m`` Gold bots on
    the same MT5 bridge account) reconcile concurrently on shared 5-minute candle boundaries;
    using ``INSERT ... ON CONFLICT DO UPDATE`` eliminates ``UniqueViolationError`` races across
    concurrent async database sessions.
    """
    deduped: dict[str, dict[str, object]] = {}
    for asset_raw, avail_raw, hold_raw in balances:
        asset_name = asset_raw.strip().upper()
        if not asset_name:
            continue
        deduped[asset_name] = {
            "id": uuid7(),
            "exchange_account_id": exchange_account_id,
            "fetched_at": fetched_at,
            "asset": asset_name,
            "available": quantize_db(max(Decimal(0), avail_raw)),
            "hold": quantize_db(max(Decimal(0), hold_raw)),
        }
    if not deduped:
        return

    stmt = pg_insert(ExchangeBalanceSnapshot).values(list(deduped.values()))
    stmt = stmt.on_conflict_do_update(
        index_elements=["exchange_account_id", "fetched_at", "asset"],
        set_={
            "available": stmt.excluded.available,
            "hold": stmt.excluded.hold,
        },
    )
    await db.execute(stmt)
