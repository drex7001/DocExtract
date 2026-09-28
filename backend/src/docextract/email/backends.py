"""Email delivery backends. `ses` is Amazon SES through its SMTP endpoint (D-018)."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage as MIMEMessage
from email.utils import formatdate, make_msgid
from typing import Protocol

from docextract.config import Settings
from docextract.logs import get_logger

log = get_logger("docextract.email")


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    text: str
    html: str


class EmailBackend(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class ConsoleBackend:
    """Development / no-SMTP self-host: the message (including any link) goes to the log."""

    async def send(self, message: EmailMessage) -> None:
        log.info("email_console", to=message.to, subject=message.subject, body=message.text)


class MemoryBackend:
    """Tests: keeps sent messages in `outbox`."""

    def __init__(self) -> None:
        self.outbox: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.outbox.append(message)


class SMTPBackend:
    def __init__(self, settings: Settings, *, timeout_s: float = 20.0) -> None:
        assert settings.smtp_host is not None  # enforced by Settings validation
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._username = settings.smtp_username
        self._password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
        self._security = settings.smtp_security
        self._sender = settings.resolved_email_from
        self._timeout_s = timeout_s

    async def send(self, message: EmailMessage) -> None:
        await asyncio.to_thread(self._send_sync, message)
        log.info("email_sent", to=message.to, subject=message.subject)

    def _mime(self, message: EmailMessage) -> MIMEMessage:
        mime = MIMEMessage()
        mime["From"] = self._sender
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime["Date"] = formatdate(usegmt=True)
        mime["Message-ID"] = make_msgid(domain=self._sender.rsplit("@", 1)[-1].rstrip(">"))
        mime.set_content(message.text)
        mime.add_alternative(message.html, subtype="html")
        return mime

    def connect(self) -> smtplib.SMTP:
        context = ssl.create_default_context()
        client: smtplib.SMTP
        if self._security == "tls":
            client = smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout_s, context=context)
        else:
            client = smtplib.SMTP(self._host, self._port, timeout=self._timeout_s)
            if self._security == "starttls":
                client.starttls(context=context)
        if self._username:
            client.login(self._username, self._password or "")
        return client

    def _send_sync(self, message: EmailMessage) -> None:
        with self.connect() as client:
            client.send_message(self._mime(message))


def backend_for(settings: Settings) -> EmailBackend:
    if settings.email_backend in ("smtp", "ses"):
        return SMTPBackend(settings)
    return ConsoleBackend()
