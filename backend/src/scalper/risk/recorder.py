"""Persist risk decisions to ``risk_events`` (every rejection/halt; one row for approvals)."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from scalper.db.models import RiskEvent
from scalper.domain.enums import RiskResult
from scalper.risk.engine import RiskDecision


def record_decision(
    db: AsyncSession,
    decision: RiskDecision,
    *,
    user_id: uuid.UUID | None,
    bot_id: uuid.UUID | None,
    signal_id: uuid.UUID | None = None,
    order_id: uuid.UUID | None = None,
) -> list[RiskEvent]:
    rows: list[RiskEvent] = []
    if decision.approved:
        rows.append(
            RiskEvent(
                user_id=user_id,
                bot_id=bot_id,
                signal_id=signal_id,
                order_id=order_id,
                check_name="all_checks",
                result=RiskResult.PASS,
                message=f"{len(decision.checks)} checks passed",
                details={c.name: c.details for c in decision.checks if c.details},
            )
        )
    else:
        for c in decision.failures:
            rows.append(
                RiskEvent(
                    user_id=user_id,
                    bot_id=bot_id,
                    signal_id=signal_id,
                    order_id=order_id,
                    check_name=c.name,
                    result=c.result,
                    message=c.message[:512],
                    details=c.details,
                )
            )
    db.add_all(rows)
    return rows
