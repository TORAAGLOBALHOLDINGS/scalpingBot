"""Outbound email: console backend for development, SMTP for deployment."""

from __future__ import annotations

from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol

import aiosmtplib

from scalper.core.config import Settings
from scalper.core.logging import get_logger

log = get_logger("email")


@dataclass(frozen=True, slots=True)
class OutgoingEmail:
    to: str
    subject: str
    body: str


class EmailSender(Protocol):
    async def send(self, message: OutgoingEmail) -> None: ...


class ConsoleEmailSender:
    """Logs emails instead of sending them. Never use in production (enforced by config)."""

    async def send(self, message: OutgoingEmail) -> None:
        # Body is logged deliberately in dev so links can be clicked; config forbids
        # this backend in production.
        log.info("email_console", to=message.to, subject=message.subject, body=message.body)


@dataclass
class MemoryEmailSender:
    """Test double that records messages."""

    outbox: list[OutgoingEmail] = field(default_factory=list)

    async def send(self, message: OutgoingEmail) -> None:
        self.outbox.append(message)


class SmtpEmailSender:
    def __init__(self, settings: Settings) -> None:
        self._s = settings

    async def send(self, message: OutgoingEmail) -> None:
        msg = EmailMessage()
        msg["From"] = self._s.email_from
        msg["To"] = message.to
        msg["Subject"] = message.subject
        msg.set_content(message.body)
        await aiosmtplib.send(
            msg,
            hostname=self._s.smtp_host,
            port=self._s.smtp_port,
            username=self._s.smtp_username,
            password=self._s.smtp_password.get_secret_value() if self._s.smtp_password else None,
            start_tls=self._s.smtp_starttls,
            timeout=10,
        )


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.email_backend == "smtp":
        return SmtpEmailSender(settings)
    return ConsoleEmailSender()
