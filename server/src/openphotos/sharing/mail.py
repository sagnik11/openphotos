"""The optional "an album was shared with you" mail, sent by a ``share-email`` job.

Off unless ``OPENPHOTOS_SMTP_HOST`` and ``OPENPHOTOS_SMTP_FROM`` are set; then the share route
queues one job per share (``emailSent: true`` in its answer means "queued") and the worker sends a
plain-text mail. Without SMTP nothing is queued, and the API returns the link for the sharer to
send themselves. A mail problem never fails or blocks a share: the job retries a few times, logs,
and gives up quietly.

The job reads the share when it runs, so a share revoked in the meantime sends nothing. For a new
person the payload carries the invite token (the mail must contain the link); the job deletes it
from its own payload when it finishes (sent, given up, or nothing to send). The database holding
it for that long is within the operator's trust (docs/design/security.md).
"""

import asyncio
import smtplib
import ssl
import uuid
from email.message import EmailMessage
from email.utils import make_msgid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.db.models import Album, AlbumShare, User
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, register
from openphotos.sharing.invites import invite_link

STAGE = "share-email"
MAX_ATTEMPTS = 3


async def queue_share_email(
    db: AsyncSession,
    settings: Settings,
    *,
    share: AlbumShare,
    invite_token: str | None,
) -> bool:
    """Queues the mail in the caller's transaction; False (nothing queued) without SMTP."""
    if not settings.smtp_enabled:
        return False
    payload: dict[str, str] = {"share_id": str(share.id)}
    if invite_token is not None:
        payload["invite_token"] = invite_token
    await queue.enqueue(
        db,
        library_id=share.library_id,
        stage=STAGE,
        payload=payload,
        priority=queue.PRIORITY_FRESH,
        max_attempts=MAX_ATTEMPTS,
    )
    return True


def compose(
    *,
    settings: Settings,
    to: str,
    sharer: str,
    album: str,
    album_id: uuid.UUID,
    invite_url: str | None,
) -> EmailMessage:
    """The plain-text message (no HTML, no tracking)."""
    album_url = f"{settings.public_url}/albums/{album_id}"
    msg = EmailMessage()
    msg["Subject"] = f"{sharer} shared the album {album} with you"
    msg["From"] = settings.smtp_from or ""
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain="openphotos.invalid")
    if invite_url is not None:
        body = (
            f"{sharer} shared the album {album} with you: {invite_url}\n\n"
            "The link creates your account on this OpenPhotos server (sign up with this email\n"
            "address). It works once and expires; the album is then under Shared albums.\n"
        )
    else:
        body = f"{sharer} shared the album {album} with you: {album_url}\n"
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
    with client:
        if settings.smtp_port != 465 and settings.smtp_starttls:
            client.starttls(context=context)
        if settings.smtp_user:
            password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
            client.login(settings.smtp_user, password)
        client.send_message(msg)


async def _scrub(db: AsyncSession, job_id: uuid.UUID) -> None:
    await db.execute(
        text("UPDATE jobs SET payload = payload - 'invite_token' WHERE id = :id"), {"id": job_id}
    )


@register(STAGE, version="1", concurrency=2, timeout=120, max_attempts=MAX_ATTEMPTS)
async def share_email(ctx: JobContext) -> None:
    db = ctx.session
    payload = ctx.job.payload
    try:
        share_id = uuid.UUID(str(payload.get("share_id")))
    except ValueError:
        await _scrub(db, ctx.job.id)
        return
    row = (
        await db.execute(
            select(AlbumShare, Album.name, User.display_name)
            .join(Album, Album.id == AlbumShare.album_id)
            .outerjoin(User, User.id == AlbumShare.created_by)
            .where(AlbumShare.id == share_id)
        )
    ).first()
    if row is None:  # revoked (or the album deleted) before the mail went out
        await _scrub(db, ctx.job.id)
        return
    share, album_name, sharer_name = row.tuple()
    token = payload.get("invite_token")
    invite_url = (
        invite_link(ctx.settings.public_url, str(token))
        if token and share.user_id is None
        else None
    )
    msg = compose(
        settings=ctx.settings,
        to=share.email,
        sharer=sharer_name or "Someone",
        album=album_name,
        album_id=share.album_id,
        invite_url=invite_url,
    )
    try:
        await asyncio.to_thread(send_message, ctx.settings, msg)
    except (OSError, smtplib.SMTPException) as exc:
        if ctx.job.attempts < ctx.job.max_attempts:
            raise RuntimeError(f"share mail not sent yet: {type(exc).__name__}") from None
        ctx.log.warning("share mail for share %s not sent: %s", share.id, type(exc).__name__)
    await _scrub(db, ctx.job.id)
