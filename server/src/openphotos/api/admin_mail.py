"""``/api/admin/mail``: whether this server sends mail, and a test mail. Owner only.

"Forgot password?" never tells the person asking that a mail could not be sent, so this is where the
owner finds out. The test goes the way every mail goes: a job, the worker (woken if it sleeps), the
mail server. It goes to the owner's own address, never to one from the request.

The answers name the server, the port and the sender, never the user name or the password, and say
why a mail failed in one of a few fixed words (``openphotos.mail.Reason``), never in the mail
server's.
"""

import uuid
from typing import Literal, get_args

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select

from openphotos.api.errors import api_error, error_responses
from openphotos.api.schemas import ApiModel
from openphotos.auth.audit import audit
from openphotos.auth.deps import AppSettings, Db, Owner, client_address, reads_only
from openphotos.auth.library import ensure_library
from openphotos.auth.mail import STAGE, queue_test_mail
from openphotos.db.models import Job
from openphotos.mail import Reason
from openphotos.uploads.runtime import RateLimiter

TESTS_PER_MINUTE = 3


async def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/admin/mail",
    tags=["mail"],
    dependencies=[Depends(no_store)],
    responses=error_responses(401, 403),
)


class MailStatus(ApiModel):
    configured: bool  # OPENPHOTOS_SMTP_HOST and OPENPHOTOS_SMTP_FROM are set
    host: str | None
    port: int | None
    sender: str | None
    test_to: str  # where a test mail goes: the owner's own address


class MailTest(ApiModel):
    id: uuid.UUID
    status: Literal["waiting", "sending", "sent", "failed"]
    reason: Reason | None = None
    code: int | None = None  # the mail server's three-digit code, if it gave one


@router.get("", response_model=MailStatus)
@reads_only
async def mail_status(owner: Owner, settings: AppSettings) -> MailStatus:
    on = settings.smtp_enabled
    return MailStatus(
        configured=on,
        host=settings.smtp_host if on else None,
        port=settings.smtp_port if on else None,
        sender=settings.smtp_from if on else None,
        test_to=owner.user.email,
    )


@router.post("/test", response_model=MailTest, status_code=202, responses=error_responses(409, 429))
async def send_test(request: Request, owner: Owner, db: Db, settings: AppSettings) -> MailTest:
    if not settings.smtp_enabled:
        raise api_error(409, "mail_off", "This server has no mail settings.")
    limiter: RateLimiter = request.app.state.mail_limiter
    wait = limiter.take("mail-test", owner.user.id, TESTS_PER_MINUTE)
    if wait > 0:
        raise api_error(
            429,
            "rate_limited",
            "Too many test mails; wait a moment.",
            headers={"Retry-After": str(max(1, round(wait)))},
        )
    user = owner.user
    library_id = owner.library_id or await ensure_library(
        db, request.app.state.keyring, user_id=user.id, display_name=user.display_name
    )
    job_id = await queue_test_mail(db, library_id=library_id, user_id=user.id)
    audit(db, "mail.test", actor_id=user.id, ip=client_address(request))
    await db.commit()
    return MailTest(id=job_id, status="waiting")


@router.get("/test/{test_id}", response_model=MailTest, responses=error_responses(404))
@reads_only
async def test_result(test_id: uuid.UUID, _owner: Owner, db: Db) -> MailTest:
    row = (
        await db.execute(
            select(Job.status, Job.payload).where(
                Job.id == test_id, Job.stage == STAGE, Job.payload["kind"].astext == "test"
            )
        )
    ).first()
    if row is None:
        raise api_error(404, "not_found", "There is no such test.")
    if row.status == "queued":
        return MailTest(id=test_id, status="waiting")
    if row.status == "running":
        return MailTest(id=test_id, status="sending")
    result = row.payload.get("result")
    if result == "sent":
        return MailTest(id=test_id, status="sent")
    # Without a result the worker was stopped, or ran out of time, in the middle of it.
    reason: Reason = result if result in get_args(Reason) else "failed"
    code = row.payload.get("code")
    return MailTest(id=test_id, status="failed", reason=reason, code=int(code) if code else None)
