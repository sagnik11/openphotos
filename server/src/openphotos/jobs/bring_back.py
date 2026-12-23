"""Queue stage ``bring-back`` (OP-072): the run the owner started in Admin > Storage
(``openphotos.library.bring_back``).

It has the lowest priority, and it waits between two files (at most a minute) while other
work is queued or someone is uploading. A single file can be a video of many gigabytes: it is read
as a stream, the worker renews the lease meanwhile, and only one file is read at a time.

After ``BUDGET_SECONDS`` it queues itself again. A worker does not go to sleep while a job runs or
waits; if it is stopped all the same, the job goes back to the queue and starts with the file it
was at.
"""

import asyncio
import time
from datetime import timedelta

from sqlalchemy import exists, or_, select

from openphotos.db.models import Job, Upload
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers, register
from openphotos.jobs.stages import STAGE_BRING_BACK
from openphotos.library import bring_back

BUDGET_SECONDS = 600.0
YIELD_LOOKS = 20  # between two files, a minute; then the next one is taken all the same
LOOK_EVERY = 3.0
CHUNKS = 1024  # 64 MiB. Within a file, after so much: a short break while others wait
BREAK_SECONDS = 3.0
UPLOADING = timedelta(seconds=30)  # a part arrived within this time: someone is uploading


async def _others_wait(ctx: JobContext) -> bool:
    now = queue.utcnow()
    jobs = exists().where(
        Job.status == "queued",
        Job.run_after <= now,
        Job.priority < queue.PRIORITY_BACKFILL,
        Job.stage.in_(sorted(load_handlers())),
    )
    uploads = exists().where(Upload.state == "uploading", Upload.updated_at > now - UPLOADING)
    async with ctx.reader() as db:
        return bool(await db.scalar(select(or_(jobs, uploads))))


async def _let_others_go_first(ctx: JobContext) -> None:
    for _ in range(YIELD_LOOKS):
        if not await _others_wait(ctx):
            return
        await asyncio.sleep(LOOK_EVERY)


class _Pause:
    """Called for every chunk of a file."""

    def __init__(self, ctx: JobContext) -> None:
        self._ctx = ctx
        self._chunks = 0

    async def __call__(self) -> None:
        self._chunks += 1
        if self._chunks % CHUNKS == 0 and await _others_wait(self._ctx):
            await asyncio.sleep(BREAK_SECONDS)


@register(
    STAGE_BRING_BACK, version="1", concurrency=1, timeout=24 * 3600.0, lease=timedelta(minutes=15)
)
async def bring_back_files(ctx: JobContext) -> None:
    db, started = ctx.session, time.monotonic()
    run = await bring_back.current(db)
    if run is None or run.finished_at is not None:
        return
    store = await ctx.object_store()
    grace = timedelta(hours=ctx.settings.orphan_grace_hours)
    await db.rollback()
    todo = await bring_back.held_files(db, store, after=run.after, grace=grace)
    run = await bring_back.save_found(db, run, todo)
    for n, held in enumerate(todo):
        if n and time.monotonic() - started > BUDGET_SECONDS:
            await bring_back.enqueue(db)  # committed with this job
            return
        await _let_others_go_first(ctx)
        run = await bring_back.bring_back_one(
            db,
            store,
            ctx.keyring,
            run,
            held,
            pause=_Pause(ctx),
            part_size=ctx.settings.upload_part_size_bytes,
        )
    await bring_back.finish(db, store, run, grace=grace)
    ctx.log.info(
        "brought files back into the libraries",
        extra={"files": run.handled, "added": run.added, "second_copies": run.duplicate},
    )
