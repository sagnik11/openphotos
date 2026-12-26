"""Sending plain-text mail over SMTP: what the mails about shares (``sharing.mail``) and accounts
(``auth.mail``) have in common.

Only the worker sends mail, from jobs. ``send_message`` blocks: run it in a thread, and hold no
database connection meanwhile. ``failure`` turns what went wrong into one of a few fixed words and,
at most, the three-digit code of the mail server: its text may repeat what it was sent, so it goes
neither into a log nor to the browser.
"""

import smtplib
import socket
import ssl
from contextlib import suppress
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Literal

from openphotos.config import Settings

# Cloudflare Email Service writes these headers itself and documents them as not the sender's.
_CLOUDFLARE = ".mx.cloudflare.net"

Reason = Literal[
    "host_not_found",  # no such name
    "unreachable",  # nothing answers there, or not in time
    "encryption_failed",  # TLS: the certificate, or a port that does not speak it
    "not_supported",  # the server offers no STARTTLS or no sign-in
    "login_refused",
    "sender_refused",
    "recipient_refused",
    "try_later",  # any 4xx: a daily limit, greylisting
    "rejected",  # any other 5xx
    "failed",  # something else
]


@dataclass(frozen=True)
class Failure:
    reason: Reason
    code: int | None = None

    def __str__(self) -> str:
        return self.reason if self.code is None else f"{self.reason} ({self.code})"


def new_message(settings: Settings, *, to: str, subject: str, body: str) -> EmailMessage:
    """Plain text: no HTML, no pictures, no tracking."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from or ""
    msg["To"] = to
    msg["Auto-Submitted"] = "auto-generated"  # no out-of-office replies
    if not (settings.smtp_host or "").lower().endswith(_CLOUDFLARE):
        domain = parseaddr(settings.smtp_from or "")[1].rpartition("@")[2]
        msg["Date"] = formatdate()
        msg["Message-ID"] = make_msgid(domain=domain or "openphotos.invalid")
    msg.set_content(body)
    return msg


def send_message(settings: Settings, msg: EmailMessage) -> None:
    """Blocking SMTP delivery (run in a thread). Port 465: implicit TLS; otherwise STARTTLS
    unless ``OPENPHOTOS_SMTP_STARTTLS=false``. Certificates are verified."""
    host = settings.smtp_host or ""
    timeout = settings.smtp_timeout_seconds
    context = ssl.create_default_context()
    client: smtplib.SMTP
    if settings.smtp_port == 465:
        client = smtplib.SMTP_SSL(host, settings.smtp_port, timeout=timeout, context=context)
    else:
        client = smtplib.SMTP(host, settings.smtp_port, timeout=timeout)
    try:
        if settings.smtp_port != 465 and settings.smtp_starttls:
            client.starttls(context=context)
        if settings.smtp_user:
            password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
            client.login(settings.smtp_user, password)
        client.send_message(msg)
    finally:
        # The mail is taken or refused by now. A server that fails at the goodbye changes neither,
        # and must not have a mail that was taken sent again.
        with suppress(smtplib.SMTPException, OSError):
            client.quit()
        client.close()


def failure(exc: Exception) -> Failure:
    """Why ``send_message`` raised, in words that are safe to show."""
    code: int | None = None
    reason: Reason = "failed"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        code = next((status for status, _ in exc.recipients.values()), None)
        reason = "recipient_refused"
    elif isinstance(exc, smtplib.SMTPResponseException):
        code = exc.smtp_code
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            reason = "login_refused"
        elif isinstance(exc, smtplib.SMTPSenderRefused):
            reason = "sender_refused"
        else:
            reason = "rejected"
    elif isinstance(exc, smtplib.SMTPNotSupportedError):
        reason = "not_supported"
    elif isinstance(exc, ssl.SSLError):
        reason = "encryption_failed"
    elif isinstance(exc, socket.gaierror):
        reason = "host_not_found"
    elif isinstance(exc, smtplib.SMTPServerDisconnected) or (
        isinstance(exc, OSError) and not isinstance(exc, smtplib.SMTPException)
    ):
        reason = "unreachable"
    if code is None or not 400 <= code <= 599:
        return Failure(reason)
    return Failure("try_later" if code < 500 else reason, code)
