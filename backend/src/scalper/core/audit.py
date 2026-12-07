"""Audit-log helper. Never pass secrets in ``details``."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.logging import SENSITIVE_KEYS
from scalper.db.models import AuditLog


def record_audit(
    session: AsyncSession,
    *,
    action: str,
    user_id: uuid.UUID | None,
    actor_type: str = "user",
    entity_type: str | None = None,
    entity_id: uuid.UUID | str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    clean = {k: v for k, v in (details or {}).items() if k.lower() not in SENSITIVE_KEYS}
    session.add(
        AuditLog(
            user_id=user_id,
            actor_type=actor_type,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            ip_address=ip_address,
            request_id=request_id,
            details=clean,
        )
    )
