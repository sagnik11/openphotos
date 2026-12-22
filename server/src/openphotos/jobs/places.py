"""The ``place`` stage (OP-025): which country, region and city a photo was taken in.

The lookup is offline, in the bundled gazetteer (``openphotos.places.gazetteer``), and takes about
a tenth of a millisecond; ``openphotos.library.place_assign`` writes the result.

* ``place``: one asset (and its RAW+JPEG partner). ``metadata`` queues it for every file with a
  position, forced, so a metadata re-run places the file again. Whatever else changes a position
  (OP-047) can call ``queue_place``, or ``assign_places`` itself.
* ``place-backfill``: per library, every 10 minutes (``openphotos.jobs.periodic``). The work list is
  the database: assets with a position whose ``place_version`` is not the current one. That covers
  photos from before places existed, a new gazetteer or new rules, and any position that changed
  without a ``place`` job.

The backfill does the work itself instead of queueing a job per photo, which would cost far more
than the lookups. It is bounded so it never holds up an upload: lowest priority, one at a time,
``BACKFILL_LIMIT`` photos per run in short transactions of ``BACKFILL_CHUNK``, and it skips rows
that another transaction holds. 100 000 photos take about ten runs.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.stages import STAGE_PLACE, STAGE_PLACE_BACKFILL
from openphotos.library.place_assign import assign_places
from openphotos.places.gazetteer import (
    PLACE_VERSION,
    Gazetteer,
    GazetteerError,
    load_gazetteer,
)

BACKFILL_CHUNK = 250
BACKFILL_LIMIT = 10_000


async def queue_place(
    db: AsyncSession, asset: Asset, *, priority: int = queue.PRIORITY_DERIVED
) -> None:
    """Queue the ``place`` stage for an asset whose position may have changed. Does not commit."""
    await queue.enqueue(
        db,
        library_id=asset.library_id,
        stage=STAGE_PLACE,
        asset_id=asset.id,
        priority=priority,
        version=PLACE_VERSION,
        force=True,
    )


def _gazetteer(ctx: JobContext) -> Gazetteer:
    try:
        return load_gazetteer(ctx.settings.places_dir)
    except GazetteerError as exc:
        raise PermanentError(f"no gazetteer: {exc}") from None


@register(STAGE_PLACE, version=PLACE_VERSION, concurrency=4, timeout=60)
async def place(ctx: JobContext) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError("place job has no asset")
    await assign_places(ctx.session, _gazetteer(ctx), [ctx.job.asset_id])


@dataclass(frozen=True)
class BackfillResult:
    placed: int
    more: bool  # the limit was reached: the next run goes on


async def backfill(
    db: AsyncSession,
    gazetteer: Gazetteer,
    library_id: uuid.UUID,
    *,
    limit: int = BACKFILL_LIMIT,
    chunk: int = BACKFILL_CHUNK,
) -> BackfillResult:
    """Places up to ``limit`` assets of the library that need it, newest uploads first. Commits
    after each ``chunk``."""
    placed = seen = 0
    before: uuid.UUID | None = None
    while seen < limit:
        stale = select(Asset.id).where(
            Asset.library_id == library_id,
            Asset.trashed_at.is_(None),
            Asset.gps_lat.is_not(None),
            Asset.gps_lon.is_not(None),
            Asset.place_version.is_distinct_from(PLACE_VERSION),
        )
        if before is not None:  # past the rows that were skipped
            stale = stale.where(Asset.id < before)
        size = min(chunk, limit - seen)
        ids = list(await db.scalars(stale.order_by(Asset.id.desc()).limit(size)))
        if not ids:
            return BackfillResult(placed, False)
        placed += await assign_places(db, gazetteer, ids, skip_locked=True)
        await db.commit()
        seen += len(ids)
        before = ids[-1]
    return BackfillResult(placed, True)


@register(STAGE_PLACE_BACKFILL, version="1", concurrency=1, timeout=600)
async def place_backfill(ctx: JobContext) -> None:
    result = await backfill(ctx.session, _gazetteer(ctx), ctx.job.library_id)
    if result.placed:
        ctx.did_work()
        ctx.log.info(
            "places backfilled", extra={"placed": result.placed, "reached_limit": result.more}
        )
