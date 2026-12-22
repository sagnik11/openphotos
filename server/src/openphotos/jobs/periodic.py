"""Recurring jobs: the worker arms a stage's job again when its interval has passed.

The queue has no scheduler (jobs run when queued), so the worker calls ``schedule_due`` every few
minutes. Each periodic stage keeps one job row per library (``asset_id`` null): the first call
inserts it, and later calls put the *same* row back in the queue once its last run finished at
least one interval ago, so a stage does not leave a row per run behind. A row that is queued or
running is left alone. Several workers may call it at once: an advisory lock lets one of them
through and the others skip the round.

Stages (OP-031):

* ``trash-sweep``: every hour, for each library (the auto-purge of expired trash);
* ``orphan-sweep``: every ``OPENPHOTOS_ORPHAN_SWEEP_INTERVAL_HOURS`` (weekly by default, 0 =
  off), once per server. A job needs a library, so its row belongs to the oldest one; the sweep
  itself covers the whole bucket.
* ``tiles-backfill`` (OP-039): every ``OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES`` (10 by
  default, 0 = off), for each library: queues deep-zoom tiles for large photos that have none,
  a batch at a time (``openphotos.jobs.tiles.backfill``).
* ``place-backfill`` (OP-025): every 10 minutes, for each library: names the places of photos
  that have a position and no current place (``openphotos.jobs.places``).
* ``location-check`` (OP-063): every hour, for each library: whatever sharing an album or adding
  to a shared one did not queue already (``openphotos.sharing.cleaning``).
* ``key-copies``: every 15 minutes, once per server: reads back the bucket copies of the keys
  and repairs them (``openphotos.jobs.keys``). It goes before backfill work.

Only stages the calling worker has a handler for are armed.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.db.models import Job, Library
from openphotos.jobs import queue
from openphotos.jobs.stages import (
    STAGE_KEY_COPIES,
    STAGE_LOCATION_CHECK,
    STAGE_ORPHAN_SWEEP,
    STAGE_PLACE_BACKFILL,
    STAGE_TILES_BACKFILL,
    STAGE_TRASH_SWEEP,
)
from openphotos.keys.lifecycle import KEY_COPIES_EVERY

ADVISORY_LOCK = 0x4F50_5053  # "OPPS": one scheduler round at a time across workers


@dataclass(frozen=True)
class Periodic:
    stage: str
    interval: timedelta
    per_library: bool  # False: one job for the server, on the oldest library
    priority: int = queue.PRIORITY_BACKFILL


def periodic_stages(settings: Settings) -> list[Periodic]:
    stages = [
        Periodic(STAGE_TRASH_SWEEP, timedelta(hours=1), per_library=True),
        Periodic(STAGE_PLACE_BACKFILL, timedelta(minutes=10), per_library=True),
        Periodic(STAGE_LOCATION_CHECK, timedelta(hours=1), per_library=True),
        Periodic(
            STAGE_KEY_COPIES, KEY_COPIES_EVERY, per_library=False, priority=queue.PRIORITY_FRESH
        ),
    ]
    if settings.tiles == "on" and settings.tiles_backfill_interval_minutes > 0:
        stages.append(
            Periodic(
                STAGE_TILES_BACKFILL,
                timedelta(minutes=settings.tiles_backfill_interval_minutes),
                per_library=True,
            )
        )
    if settings.orphan_sweep_interval_hours > 0:
        stages.append(
            Periodic(
                STAGE_ORPHAN_SWEEP,
                timedelta(hours=settings.orphan_sweep_interval_hours),
                per_library=False,
            )
        )
    return stages


async def _arm(db: AsyncSession, library_id: uuid.UUID, spec: Periodic, now: datetime) -> bool:
    last = (
        await db.execute(
            select(Job.id, Job.status, Job.updated_at)
            .where(Job.library_id == library_id, Job.stage == spec.stage, Job.asset_id.is_(None))
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )
    ).first()
    if last is None:
        await queue.enqueue(
            db,
            library_id=library_id,
            stage=spec.stage,
            priority=spec.priority,
            now=now,
        )
        return True
    if last.status in ("queued", "running") or last.updated_at > now - spec.interval:
        return False
    return await queue.rearm(db, last.id, now=now)


async def schedule_due(
    db: AsyncSession, settings: Settings, stages: Collection[str], *, now: datetime | None = None
) -> int:
    """Queues the periodic jobs that are due; returns how many. Commits."""
    now = now or queue.utcnow()
    got = await db.scalar(select(func.pg_try_advisory_xact_lock(ADVISORY_LOCK)))
    if not got:
        await db.rollback()
        return 0
    libraries = list(await db.scalars(select(Library.id).order_by(Library.created_at, Library.id)))
    armed = 0
    for spec in periodic_stages(settings):
        if spec.stage not in stages:
            continue
        for library_id in libraries if spec.per_library else libraries[:1]:
            armed += await _arm(db, library_id, spec, now)
    await db.commit()
    return armed
