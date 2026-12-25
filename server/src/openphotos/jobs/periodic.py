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
* ``backup``: every 30 minutes, once per server: backs the database up if the last
  backup is about a day old (``openphotos.jobs.backup``). It goes before backfill work.
* ``ml-backfill``: every 10 minutes, once per server, unless smart search, faces and text are
  all off: queues the photos they have not looked at yet, a batch at a time
  (``openphotos.jobs.ml``).

Only stages the calling worker has a handler for are armed.

A worker that sleeps when idle (``OPENPHOTOS_WORKER_SLEEP=on``) cannot arm anything while it is
asleep. Before it stops, ``next_due`` says when to start it again for these stages: when the
first is due, but at least ``OPENPHOTOS_WORKER_WAKE_MINUTES`` after its last run. Everything that
came due meanwhile then runs in the same wake-up, so a stage with a short interval (the backfills)
causes no wake-ups of its own. A new stage needs nothing but its entry in ``periodic_stages``.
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
    STAGE_BACKUP,
    STAGE_KEY_COPIES,
    STAGE_LOCATION_CHECK,
    STAGE_ML_BACKFILL,
    STAGE_ORPHAN_SWEEP,
    STAGE_PLACE_BACKFILL,
    STAGE_TILES_BACKFILL,
    STAGE_TRASH_SWEEP,
    STAGE_UPLOAD_CLEANUP,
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
        # Under an hour: after a backup that took a while, this is due again at the next hourly
        # wake-up of a sleeping worker, together with the others, and needs none of its own.
        Periodic(
            STAGE_BACKUP, timedelta(minutes=30), per_library=False, priority=queue.PRIORITY_FRESH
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
    if "on" in (settings.smart_search, settings.faces, settings.text):
        stages.append(Periodic(STAGE_ML_BACKFILL, timedelta(minutes=10), per_library=False))
    if settings.orphan_sweep_interval_hours > 0:
        stages.append(
            Periodic(
                STAGE_ORPHAN_SWEEP,
                timedelta(hours=settings.orphan_sweep_interval_hours),
                per_library=False,
            )
        )
    return stages


# Every upload leaves an ``upload-cleanup`` job for the day its session would have expired. One run
# sweeps the whole library, and none of it is urgent, so a sleeping worker is not started for them
# one by one: they may wait as long as the recurring stages do.
PATIENT_STAGES = frozenset({STAGE_UPLOAD_CLEANUP})


def housekeeping_stages(settings: Settings) -> frozenset[str]:
    """Stages that do not count as activity: running one does not keep an idle worker up."""
    return PATIENT_STAGES | {spec.stage for spec in periodic_stages(settings)}


@dataclass(frozen=True)
class LastRun:
    id: uuid.UUID
    status: str
    updated_at: datetime


async def _last_run(db: AsyncSession, library_id: uuid.UUID, stage: str) -> LastRun | None:
    row = (
        await db.execute(
            select(Job.id, Job.status, Job.updated_at)
            .where(Job.library_id == library_id, Job.stage == stage, Job.asset_id.is_(None))
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )
    ).first()
    return LastRun(row.id, row.status, row.updated_at) if row is not None else None


async def _libraries(db: AsyncSession) -> list[uuid.UUID]:
    return list(await db.scalars(select(Library.id).order_by(Library.created_at, Library.id)))


async def _arm(
    db: AsyncSession, library_id: uuid.UUID, spec: Periodic, interval: timedelta, now: datetime
) -> bool:
    last = await _last_run(db, library_id, spec.stage)
    if last is None:
        await queue.enqueue(
            db,
            library_id=library_id,
            stage=spec.stage,
            priority=spec.priority,
            now=now,
        )
        return True
    if last.status in ("queued", "running") or last.updated_at > now - interval:
        return False
    return await queue.rearm(db, last.id, now=now)


async def schedule_due(
    db: AsyncSession,
    settings: Settings,
    stages: Collection[str],
    *,
    now: datetime | None = None,
    at_least: timedelta = timedelta(0),
) -> int:
    """Queues the periodic jobs that are due; returns how many. Commits. ``at_least`` leaves out
    what ran more recently than that, whatever its interval."""
    now = now or queue.utcnow()
    got = await db.scalar(select(func.pg_try_advisory_xact_lock(ADVISORY_LOCK)))
    if not got:
        await db.rollback()
        return 0
    libraries = await _libraries(db)
    armed = 0
    for spec in periodic_stages(settings):
        if spec.stage not in stages:
            continue
        interval = max(spec.interval, at_least)
        for library_id in libraries if spec.per_library else libraries[:1]:
            armed += await _arm(db, library_id, spec, interval, now)
    await db.commit()
    return armed


async def next_due(
    db: AsyncSession,
    settings: Settings,
    stages: Collection[str],
    *,
    at_least: timedelta,
    now: datetime | None = None,
) -> datetime:
    """When a sleeping worker has to be up again for the periodic stages (see the module
    docstring). Call it after ``schedule_due``, with nothing queued."""
    now = now or queue.utcnow()
    libraries = await _libraries(db)
    due = [now + timedelta(days=1)]
    for spec in periodic_stages(settings):
        if spec.stage not in stages:
            continue
        for library_id in libraries if spec.per_library else libraries[:1]:
            last = await _last_run(db, library_id, spec.stage)
            since = last.updated_at if last is not None else now
            due.append(since + max(spec.interval, at_least))
    return min(due)
