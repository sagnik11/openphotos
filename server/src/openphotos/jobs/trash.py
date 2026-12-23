"""Queue stages for the trash and bucket housekeeping (OP-031).

* ``trash-purge``: deletes the assets marked ``purge_requested_at`` (``library.purge``): objects
  first, rows last, in batches, so it is safe to run again after a crash. Work that is still
  locked by a processing job when the run ends fails the attempt, and the backoff retries it.
* ``trash-sweep``: the auto-purge. Hourly per library (``jobs.periodic``) it marks what has been
  in the trash longer than ``OPENPHOTOS_TRASH_RETENTION_DAYS`` and queues a purge. Not while the
  database looks like an older copy (``library.trash_hold``).
* ``orphan-sweep``: deletes derivatives no row refers to, older than
  ``OPENPHOTOS_ORPHAN_GRACE_HOURS``, and counts such originals (``library.orphans``). Before the
  owner has connected a bucket it succeeds without doing anything.

None of the three carries an asset id (a job row of an asset is deleted with it), and none has a
payload: the database says what to do.
"""

import time
import uuid
from datetime import timedelta

from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, register
from openphotos.jobs.stages import STAGE_ORPHAN_SWEEP, STAGE_TRASH_PURGE, STAGE_TRASH_SWEEP
from openphotos.library import orphans, purge, trash, trash_hold
from openphotos.storage.factory import StorageNotConfigured

PURGE_BUDGET_SECONDS = 600.0  # then queue a follow-up job instead of holding the worker


@register(
    STAGE_TRASH_PURGE, version="1", concurrency=1, timeout=3600.0, lease=timedelta(minutes=15)
)
async def trash_purge(ctx: JobContext) -> None:
    store = await ctx.object_store()
    library_id = ctx.job.library_id
    started = time.monotonic()
    total = purge.PurgeResult()
    while True:
        done = await purge.purge_batch(
            ctx.session, store, library_id, cache_dir=ctx.settings.ciphertext_cache_dir
        )
        if done.assets == 0:
            break
        total = purge.PurgeResult(
            total.assets + done.assets, total.objects + done.objects, total.bytes + done.bytes
        )
        if time.monotonic() - started > PURGE_BUDGET_SECONDS:
            if await purge.pending_count(ctx.session, library_id):
                await purge.enqueue_purge(ctx.session, library_id)
            break
    if total.assets:
        ctx.log.info(
            "trash purged",
            extra={"assets": total.assets, "objects": total.objects, "bytes": total.bytes},
        )
    # Marked assets that a processing job still held were skipped: try again with backoff.
    if time.monotonic() - started <= PURGE_BUDGET_SECONDS and (
        left := await purge.pending_count(ctx.session, library_id)
    ):
        raise RuntimeError(f"{left} asset(s) are busy; purging them again later")


@register(STAGE_TRASH_SWEEP, version="1", concurrency=1, timeout=600.0)
async def trash_sweep(ctx: JobContext) -> None:
    library_id = ctx.job.library_id
    days, now = ctx.settings.trash_retention_days, queue.utcnow()
    marked: list[uuid.UUID] = []
    if await trash.expired_count(ctx.session, retention_days=days, now=now, library_id=library_id):
        held = await trash_hold.check(ctx.session, await ctx.object_store(), now=now)
        if not held:
            marked = await trash.expire(ctx.session, library_id, retention_days=days, now=now)
    pending = await purge.pending_count(ctx.session, library_id)
    if pending:  # also picks up marks whose purge job was lost or went dead
        await purge.enqueue_purge(ctx.session, library_id)
    if marked:
        ctx.log.info("trash retention expired", extra={"assets": len(marked)})


@register(
    STAGE_ORPHAN_SWEEP, version="1", concurrency=1, timeout=6 * 3600.0, lease=timedelta(minutes=15)
)
async def orphan_sweep(ctx: JobContext) -> None:
    try:
        store = await ctx.object_store()
    except StorageNotConfigured:
        # A new instance whose owner has not connected a bucket yet: nothing can be orphaned in
        # a bucket that is not there. The next run comes after the sweep interval.
        ctx.log.info("orphan sweep skipped: no bucket is connected yet")
        return
    report = await orphans.sweep_orphans(
        ctx.session,
        store,
        grace=timedelta(hours=ctx.settings.orphan_grace_hours),
        dry_run=False,
    )
    await orphans.record(ctx.session, report)
    if report.held or report.missed:
        ctx.log.warning(
            "the bucket holds originals this database does not know, or the database is an older "
            "copy; the originals are kept",
            extra={"held": report.held, "database_set_back": bool(report.missed)},
        )
    if report.deleted:
        ctx.log.warning(
            "deleted orphaned bucket objects",
            extra={"objects": report.deleted, "bytes": report.orphan_bytes},
        )
