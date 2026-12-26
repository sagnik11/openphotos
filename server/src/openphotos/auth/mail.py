"""Mails about an account, sent by ``account-email`` jobs. Without SMTP nobody queues any.

``kind`` in the payload says which:

* ``reset``: "Forgot password?". The auth service queues it in the statement that makes the link
  (auth/src/forgot.ts). The payload holds the token of the link, because the mail has to contain it;
  the queue deletes it when the job ends, however it ends (``jobs.queue``).
* ``changed``: "Your password was changed", after a reset link was used. Queued with the change.
* ``test``: the owner's test mail (``api.admin_mail``). One attempt, and what came of it is kept in
  the payload for the page that waits for it.
* none at all: somebody asked for a link for an address that has no account, a disabled one, or one
  that has had its mails for this hour. The job does nothing. It exists because from outside such a
  request must look like any other, and whether the worker of a server where it sleeps runs can be
  seen from outside.

The link is built from ``OPENPHOTOS_PUBLIC_URL`` and nothing else.
"""

import asyncio
import json
import uuid
from datetime import timedelta
from email.message import EmailMessage

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, register
from openphotos.mail import Failure, failure, new_message, send_message

STAGE = "account-email"
MAX_ATTEMPTS = 3
#: Finished jobs of this stage are deleted after this time: they belong to no photo, and anybody
#: can have them made.
KEEP = timedelta(days=7)


def reset_mail(settings: Settings, *, to: str, token: str) -> EmailMessage:
    # The token is in the fragment, which a browser sends to no server (auth/src/accounts.ts).
    return new_message(
        settings,
        to=to,
        subject="Choose a new password for OpenPhotos",
        body=(
            f"Somebody asked for a new password for your account on {settings.public_url}\n\n"
            "To choose one, open this link:\n\n"
            f"{settings.public_url}/reset#{token}\n\n"
            "It works once, within one hour.\n\n"
            "If you did not ask for this, ignore this mail. Nothing has changed, and your\n"
            "password stays as it is. Do not pass the link on: whoever has it can get into\n"
            "your account.\n"
        ),
    )


def changed_mail(settings: Settings, *, to: str, at: str | None) -> EmailMessage:
    when = f" on {at} (UTC)" if at else ""
    return new_message(
        settings,
        to=to,
        subject="Your OpenPhotos password was changed",
        body=(
            f"The password of your account on {settings.public_url} was changed{when}\n"
            "with a reset link. All devices were signed out and all connected apps were\n"
            "disconnected.\n\n"
            "If this was you, there is nothing to do.\n\n"
            "If it was not you, somebody else may be able to read your mail. Change the\n"
            "password of your mailbox first. Then use Forgot password on the sign-in page of\n"
            "OpenPhotos, look under Account for passkeys you do not know, and tell the person\n"
            "who runs the server.\n"
        ),
    )


def test_mail(settings: Settings, *, to: str) -> EmailMessage:
    return new_message(
        settings,
        to=to,
        subject="Test mail from OpenPhotos",
        body=(
            f"Mail from {settings.public_url} works.\n\n"
            "People who forget their password can have a reset link sent to them.\n"
        ),
    )


async def queue_test_mail(
    db: AsyncSession, *, library_id: uuid.UUID, user_id: uuid.UUID
) -> uuid.UUID:
    job = await queue.enqueue(
        db,
        library_id=library_id,
        stage=STAGE,
        payload={"kind": "test", "user_id": str(user_id)},
        priority=queue.PRIORITY_FRESH,
        max_attempts=1,
    )
    return job.id


async def _message(ctx: JobContext) -> EmailMessage | None:
    """The mail this job is for, or None when there is nothing to send (any more)."""
    payload = ctx.job.payload
    kind = payload.get("kind")
    if kind == "reset":
        token = payload.get("reset_token")
        if not token:
            return None
        async with ctx.reader() as db:
            to = await db.scalar(
                text(
                    "SELECT u.email FROM invites i JOIN users u ON u.id = i.user_id "
                    "WHERE i.id = CAST(:id AS uuid) AND i.purpose = 'reset' AND i.used_at IS NULL "
                    "AND i.expires_at > now() AND NOT u.banned"
                ),
                {"id": payload["invite_id"]},
            )
        return reset_mail(ctx.settings, to=to, token=str(token)) if to else None
    if kind not in ("changed", "test"):
        return None
    async with ctx.reader() as db:
        to = await db.scalar(
            text("SELECT email FROM users WHERE id = CAST(:id AS uuid)"), {"id": payload["user_id"]}
        )
    if not to:
        return None
    if kind == "test":
        return test_mail(ctx.settings, to=to)
    return changed_mail(ctx.settings, to=to, at=payload.get("changed_at"))


async def _send(ctx: JobContext, msg: EmailMessage) -> Failure | None:
    if not ctx.settings.smtp_enabled:  # switched off since the job was queued
        return Failure("failed")
    try:
        await asyncio.to_thread(send_message, ctx.settings, msg)
    except Exception as exc:  # noqa: BLE001 - its text may repeat what was sent: keep the word only
        return failure(exc)
    return None


@register(STAGE, version="1", concurrency=2, timeout=120, max_attempts=MAX_ATTEMPTS)
async def account_email(ctx: JobContext) -> None:
    msg = await _message(ctx)
    failed = await _send(ctx, msg) if msg is not None else None
    if ctx.job.payload.get("kind") == "test":
        if msg is None:
            failed = Failure("failed")
        result = {"result": failed.reason if failed else "sent"}
        if failed and failed.code:
            result["code"] = str(failed.code)
        await ctx.session.execute(
            text("UPDATE jobs SET payload = payload || CAST(:result AS jsonb) WHERE id = :id"),
            {"id": ctx.job.id, "result": json.dumps(result)},
        )
    elif failed and ctx.job.attempts < ctx.job.max_attempts:
        raise RuntimeError(f"mail not sent yet: {failed}")
    if failed:
        ctx.log.warning("%s mail not sent: %s", ctx.job.payload.get("kind"), failed)
    await ctx.session.execute(
        text(
            "DELETE FROM jobs WHERE stage = :stage AND updated_at < now() - CAST(:keep AS interval)"
            " AND status IN ('succeeded', 'dead', 'cancelled')"
        ),
        {"stage": STAGE, "keep": KEEP},
    )
