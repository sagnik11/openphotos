"""Queue stages owned by the upload service.

* ``upload-verify``: a session whose whole-file hash could not be taken during completion (the
  API process did not see every part in order, and the file is above
  ``upload_inline_verify_max_bytes``) is read back, decrypted, hashed and finalized.
* ``upload-cleanup``: queued for every session at its expiry (and to retry a failed removal); it
  expires the library's stale sessions and removes the bucket leftovers of finished ones
  (aborted multipart uploads, objects of duplicate, failed and expired sessions).
"""

import uuid
from datetime import timedelta

from openphotos.jobs.registry import JobContext, register
from openphotos.uploads import service


def _upload_id(ctx: JobContext) -> uuid.UUID | None:
    raw = ctx.job.payload.get("uploadId")
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


@register(
    service.STAGE_VERIFY,
    version="1",
    concurrency=2,
    timeout=6 * 3600.0,  # reads the whole file back: 6 GB at 1 MB/s still fits
    lease=timedelta(minutes=15),
)
async def verify_upload(ctx: JobContext) -> None:
    upload_id = _upload_id(ctx)
    if upload_id is None:
        return
    store = await ctx.object_store()
    outcome = await service.verify(
        ctx.session, keyring=ctx.keyring, store=store, upload_id=upload_id
    )
    if outcome is not None:
        ctx.log.info(
            "upload verified",
            extra={"upload_id": str(upload_id), "state": outcome.state, "dup": outcome.duplicate},
        )


@register(service.STAGE_CLEANUP, version="1", concurrency=2, timeout=900.0)
async def clean_up_uploads(ctx: JobContext) -> None:
    store = await ctx.object_store()
    result = await service.sweep(ctx.session, store, ctx.job.library_id)
    if result.expired or result.cleaned:
        ctx.log.info("upload sweep", extra={"expired": result.expired, "cleaned": result.cleaned})
    if result.failed:
        raise RuntimeError(f"{result.failed} upload(s) could not be cleaned up; retrying")
