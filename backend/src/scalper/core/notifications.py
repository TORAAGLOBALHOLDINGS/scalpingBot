"""User-facing safety notification dispatcher (SMTP email & optional HTTPS webhook).

Dispatches best-effort alerts for critical trading safety events (emergency kill-switch
activations, risk circuit-breaker bot halts, and live balance-drift halts) while honoring
``users.preferences`` and blocking SSRF against private/loopback webhook destinations.
"""

from __future__ import annotations

import ipaddress
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from prometheus_client import Counter
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.config import get_settings
from scalper.core.email import EmailSender, OutgoingEmail, build_email_sender
from scalper.core.logging import get_logger
from scalper.db.models import User

log = get_logger("notifications")

NOTIFICATIONS_TOTAL = Counter(
    "scalper_notifications_total",
    "Safety notifications dispatched to users",
    ["channel", "event_type", "status"],
)


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    event_type: str
    title: str
    message: str
    severity: str = "critical"
    bot_id: uuid.UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)


def is_safe_webhook_url(raw_url: str) -> bool:
    """Allow only HTTPS webhooks targeting non-private, non-loopback hosts."""
    try:
        parsed = urlparse(raw_url.strip())
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _email_alerts_enabled(prefs: dict[str, Any]) -> bool:
    if prefs.get("email_alerts") is False:
        return False
    nested = prefs.get("notifications")
    return not (isinstance(nested, dict) and nested.get("email") is False)


def _extract_webhook_url(prefs: dict[str, Any]) -> str | None:
    direct = prefs.get("alert_webhook_url")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    nested = prefs.get("notifications")
    if isinstance(nested, dict):
        url = nested.get("webhook_url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    return None


class NotificationDispatcher:
    """Best-effort safety alert dispatcher; transport errors are logged, never raised."""

    def __init__(
        self,
        *,
        email_sender: EmailSender | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._email_sender = email_sender
        self._http_client = http_client

    async def notify_user(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        event: NotificationEvent,
    ) -> dict[str, bool]:
        user = await db.get(User, user_id)
        if user is None or not user.is_active:
            return {"email": False, "webhook": False}

        prefs = user.preferences if isinstance(user.preferences, dict) else {}
        sent_email = False
        sent_webhook = False

        if _email_alerts_enabled(prefs):
            sender = self._email_sender or build_email_sender(get_settings())
            bot_line = f"Bot ID: {event.bot_id}\n" if event.bot_id is not None else ""
            body = (
                f"[{event.severity.upper()}] {event.title}\n\n"
                f"{event.message}\n\n"
                f"{bot_line}"
                f"Event: {event.event_type}\n"
                f"Timestamp (UTC): {datetime.now(UTC).isoformat()}\n"
            )
            try:
                await sender.send(
                    OutgoingEmail(
                        to=user.email,
                        subject=f"[Scalper {event.severity.upper()}] {event.title}",
                        body=body,
                    )
                )
                sent_email = True
                NOTIFICATIONS_TOTAL.labels("email", event.event_type, "sent").inc()
            except Exception as exc:
                NOTIFICATIONS_TOTAL.labels("email", event.event_type, "error").inc()
                log.warning(
                    "notification_email_failed",
                    user_id=str(user_id),
                    event_type=event.event_type,
                    error=repr(exc),
                )

        webhook_url = _extract_webhook_url(prefs)
        if webhook_url:
            if not is_safe_webhook_url(webhook_url):
                NOTIFICATIONS_TOTAL.labels("webhook", event.event_type, "rejected_unsafe").inc()
                log.warning(
                    "notification_webhook_rejected_unsafe",
                    user_id=str(user_id),
                    event_type=event.event_type,
                )
            else:
                payload = {
                    "event_type": event.event_type,
                    "severity": event.severity,
                    "title": event.title,
                    "message": event.message,
                    "bot_id": str(event.bot_id) if event.bot_id is not None else None,
                    "details": event.details,
                    "ts": datetime.now(UTC).isoformat(),
                }
                try:
                    if self._http_client is not None:
                        resp = await self._http_client.post(webhook_url, json=payload, timeout=5.0)
                    else:
                        async with httpx.AsyncClient(timeout=5.0) as client:
                            resp = await client.post(webhook_url, json=payload)
                    resp.raise_for_status()
                    sent_webhook = True
                    NOTIFICATIONS_TOTAL.labels("webhook", event.event_type, "sent").inc()
                except Exception as exc:
                    NOTIFICATIONS_TOTAL.labels("webhook", event.event_type, "error").inc()
                    log.warning(
                        "notification_webhook_failed",
                        user_id=str(user_id),
                        event_type=event.event_type,
                        error=repr(exc),
                    )

        return {"email": sent_email, "webhook": sent_webhook}
