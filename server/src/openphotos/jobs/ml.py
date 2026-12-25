"""``ml-backfill``: queues the photos that smart search and people have not looked at yet.

One job for the server, every 10 minutes (``jobs.periodic``), when a switch goes on, and when the
last job of a batch is done. It queues a batch at backfill priority: at first only the ``TRIAL``
photos whose time says what the rest will cost, then ``BATCH`` at a time. If the owner has to be
asked about the cost it takes the waiting jobs back (``ml.progress``).

It also deletes the face pictures no face refers to (what was left of a deletion that took too long
for a request, ``ml.erase``) and what ``ml.people.tidy`` names, and has faces grouped again where
that was not wanted when its time came.

A run that finds nothing to do does not count as work, so a worker that may sleep does.
"""

from functools import partial

from openphotos.jobs import queue
from openphotos.jobs.embed import FOR_THE_API
from openphotos.jobs.registry import JobContext, register
from openphotos.jobs.stages import STAGE_ML_BACKFILL
from openphotos.ml import erase, features, files, manifest, people, progress
from openphotos.storage.ciphertext_cache import evict_files
from openphotos.storage.factory import StorageNotConfigured

BATCH = 200
SWEEP_SECONDS = 300.0


@register(STAGE_ML_BACKFILL, version="1", concurrency=1, timeout=900.0)
async def ml_backfill(ctx: JobContext) -> None:
    db, settings = ctx.session, ctx.settings
    if features.PEOPLE.allowed(settings):
        try:
            cache = settings.ciphertext_cache_dir
            gone = await erase.loose_pictures(
                db,
                ctx.object_store,
                seconds=SWEEP_SECONDS,
                evict=partial(evict_files, cache) if cache is not None else None,
            )
        except StorageNotConfigured:
            return
        await people.tidy(db)
        if gone:
            ctx.did_work()
            ctx.log.info("face pictures deleted", extra={"objects": gone})
    found = features.available(settings)
    if not found:
        return
    now = await features.overview(db, found, server=True)
    if now.paused:
        return
    moment = queue.utcnow()  # the same for both: they take turns, whoever was queued first
    for feature in found:
        if not now.on(feature):
            continue
        left, live = now.left[feature.name], now.live[feature.name]
        row = now.progress.get(feature.name)
        if feature is features.SEARCH and row is not None and row["items_timed"]:
            await _for_the_api(ctx)
        if not left:
            if feature is features.PEOPLE and (again := await features.regroup(db)):
                ctx.did_work()
                ctx.log.info("groupings queued", extra={"count": again})
            if row is not None and row["state"] != progress.IDLE and not live:
                await progress.set_state(db, feature, progress.IDLE)
            continue
        if progress.must_ask(settings, row, left):
            if row is not None and row["state"] != progress.NEEDS_OK:
                await progress.set_state(db, feature, progress.NEEDS_OK)
                ctx.log.info("asking the owner about the cost", extra={"feature": feature.name})
            await features.cancel_queued(db, [feature])
            continue
        if row is not None and row["state"] == progress.NEEDS_OK:  # less is left than before
            await progress.set_state(db, feature, progress.INDEXING)
        timed = row["items_timed"] if row is not None else 0
        batch = BATCH if timed >= progress.TRIAL else progress.TRIAL - timed
        queued = await features.fill(db, feature, batch - live, now=moment)
        if queued:
            ctx.did_work()
            ctx.log.info("photos queued", extra={"feature": feature.name, "count": queued})


async def _for_the_api(ctx: JobContext) -> None:
    """The ``embed`` jobs put the part for the texts into the bucket. If it is lost later, by a move
    to another bucket perhaps, nobody would, for there are no jobs any more."""
    wanted = manifest.model(features.SEARCH.name).files
    try:
        found = [wanted[n] for n in FOR_THE_API if n in wanted]
        await files.keep(await ctx.object_store(), found, look_again=True)
    except (files.ModelUnavailable, StorageNotConfigured) as exc:
        ctx.log.warning("the search model is not in the bucket: %s", exc)
