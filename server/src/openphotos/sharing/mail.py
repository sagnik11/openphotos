"""The optional "an album was shared with you" mail, sent by a ``share-email`` job.

Off unless ``OPENPHOTOS_SMTP_HOST`` and ``OPENPHOTOS_SMTP_FROM`` are set; then the share route
queues one job per share (``emailSent: true`` in its answer means "queued") and the worker sends a
plain-text mail. Without SMTP nothing is queued, and the API returns the link for the sharer to
send themselves. A mail problem never fails or blocks a share: the job retries a few times, logs,
and gives up quietly.

The job reads the share when it runs, so a share revoked in the meantime sends nothing. For a new
person the payload carries the invite token (the mail must contain the link); the queue deletes it
when the job ends, however it ends (``jobs.queue``). The database holding it for that
long is within the operator's trust (docs/design/security.md).
"""

import asyncio
import uuid
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.db.models import Album, AlbumShare, User
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, register
from openphotos.mail import failure, new_message, send_message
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
    if invite_url is not None:
        body = (
            f"{sharer} shared the album {album} with you: {invite_url}\n\n"
            "The link creates your account on this OpenPhotos server (sign up with this email\n"
            "address). It works once and expires; the album is then under Shared albums.\n"
        )
    else:
        body = f"{sharer} shared the album {album} with you: {album_url}\n"
    subject = f"{sharer} shared the album {album} with you"
    return new_message(settings, to=to, subject=subject, body=body)


@register(STAGE, version="1", concurrency=2, timeout=120, max_attempts=MAX_ATTEMPTS)
async def share_email(ctx: JobContext) -> None:
    payload = ctx.job.payload
    try:
        share_id = uuid.UUID(str(payload.get("share_id")))
    except ValueError:
        return
    async with ctx.reader() as db:
        row = (
            await db.execute(
                select(AlbumShare, Album.name, User.display_name)
                .join(Album, Album.id == AlbumShare.album_id)
                .outerjoin(User, User.id == AlbumShare.created_by)
                .where(AlbumShare.id == share_id)
            )
        ).first()
    if row is None:  # revoked (or the album deleted) before the mail went out
        return
    share, album_name, sharer_name = row.tuple()
    token = payload.get("invite_token")
    if share.user_id is None and not token:
        return  # queued again after it had ended: the link is gone, and without it they get nowhere
    msg = compose(
        settings=ctx.settings,
        to=share.email,
        sharer=sharer_name or "Someone",
        album=album_name,
        album_id=share.album_id,
        invite_url=invite_link(ctx.settings.public_url, str(token))
        if share.user_id is None
        else None,
    )
    try:
        await asyncio.to_thread(send_message, ctx.settings, msg)
    except Exception as exc:  # noqa: BLE001 - its text may repeat what was sent: keep the word only
        failed = failure(exc)
        if ctx.job.attempts < ctx.job.max_attempts:
            raise RuntimeError(f"share mail not sent yet: {failed}") from None
        ctx.log.warning("share mail for share %s not sent: %s", share_id, failed)
