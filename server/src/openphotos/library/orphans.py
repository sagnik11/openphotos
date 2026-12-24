"""Bucket objects that no database row refers to (OP-031): leftovers are deleted, originals never.

Where they come from: an upload that crashed after its object was assembled but before its row
was written, a derivative written just before a crash, and a thumbnail job that raced a purge.
But also from a database that was put back to an older copy, by a restore of ours or by its host
(PlanetScale has backups of its own). Then they are photos, and the bucket has the only copy.
Nothing about the object tells the two apart, and nothing about the database does for sure. So:

* An **original** (``o/``) without a row is never deleted here, however old it is. It is counted,
  and the owner is told (``record``, Admin > Storage).
* A **derivative** (``d/``) can be made again from its original, and is deleted when it is older
  than the grace period. Not if it was written in a time that the database missed, which is known
  from a restore of ours or from backups in the bucket that the database has not recorded
  (``openphotos.backups.restores``): someone may still put the right copy back.

"Without a row" means that no ``stored_objects`` row has the key, and no upload session that is
still to be cleaned up (``uploads.cleaned_at`` null) has it as its ``object_key``. That covers
sessions that are open, and finished ones whose own cleanup job has not run yet. The grace period
is at least 24 hours (``MIN_GRACE``): an upload writes its object long before the row that points
at it exists, and a resumable session lives for days. ``keys/``, ``backups/``, ``meta/`` and
``models/`` (the model files of ``openphotos.ml``) are never touched.

If the bucket cannot list its backups or its originals, the sweep fails before it deletes anything.

``dry_run`` reports without deleting. The scheduled ``orphan-sweep`` job deletes; the CLI
(``openphotos storage sweep-orphans``) defaults to a dry run.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.backups import restores
from openphotos.backups.service import list_bucket_backups
from openphotos.db.models import StoredObject, Upload
from openphotos.keys.repo import S_HELD_FILES
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ObjectInfo

log = logging.getLogger("openphotos.orphans")

ORIGINALS, DERIVATIVES = "o/", "d/"
PREFIXES = (ORIGINALS, DERIVATIVES)  # originals first: if they cannot be listed, all stays
MIN_GRACE = timedelta(hours=24)
PAGE = 1000
SAMPLE = 200  # orphans kept in the report for display


@dataclass
class OrphanReport:
    dry_run: bool
    grace: timedelta
    scanned: int = 0  # objects listed under the library prefixes
    young: int = 0  # skipped: newer than the grace period
    referenced: int = 0  # skipped: a row (or a live upload session) has the key
    held: int = 0  # originals without a row, never deleted
    held_bytes: int = 0
    held_from: datetime | None = None  # when the first and the last of them were stored
    held_to: datetime | None = None
    #: Backups only the bucket has, oldest first: the database was put back to an older copy.
    missed_backups: list[uuid.UUID] = field(default_factory=list[uuid.UUID])
    missed: list[restores.Restore] = field(default_factory=list[restores.Restore])
    kept: int = 0  # derivatives without a row, from a time the database missed
    orphans: int = 0  # derivatives without a row, and old enough
    orphan_bytes: int = 0
    deleted: int = 0  # orphans actually deleted (0 on a dry run)
    sample: list[ObjectInfo] = field(default_factory=list[ObjectInfo])  # first ``SAMPLE`` orphans

    def hold(self, found: Sequence[ObjectInfo]) -> None:
        self.held += len(found)
        self.held_bytes += sum(o.size for o in found)
        times = [o.last_modified for o in found]
        self.held_from = min([*times, *([self.held_from] if self.held_from else [])], default=None)
        self.held_to = max([*times, *([self.held_to] if self.held_to else [])], default=None)


async def referenced_keys(db: AsyncSession, keys: Sequence[str]) -> set[str]:
    """Which of ``keys`` a stored object or an upload session still refers to."""
    if not keys:
        return set()
    found = set(await db.scalars(select(StoredObject.key).where(StoredObject.key.in_(keys))))
    found.update(
        await db.scalars(
            select(Upload.object_key).where(
                Upload.object_key.in_(keys), Upload.cleaned_at.is_(None)
            )
        )
    )
    return found


async def sweep_orphans(
    db: AsyncSession,
    store: ObjectStore,
    *,
    grace: timedelta,
    dry_run: bool,
    now: datetime | None = None,
) -> OrphanReport:
    """One pass over the library prefixes. A grace period under 24 hours is raised to 24."""
    now = now or datetime.now(UTC)
    grace = max(grace, MIN_GRACE)
    cutoff = now - grace
    report = OrphanReport(dry_run=dry_run, grace=grace)
    noted = await restores.restores(db)
    # Read before and after the listing: a backup that is made or pruned meanwhile is not unknown.
    recorded = await restores.recorded_backups(db)
    await db.rollback()
    stored = [backup.id for backup in await list_bucket_backups(store)]
    recorded |= await restores.recorded_backups(db)
    await db.rollback()
    report.missed_backups = restores.missed_backups(recorded, stored, noted, now)
    report.missed = restores.missed_times(recorded, report.missed_backups, now)
    missed = [*noted, *report.missed]
    for prefix in PREFIXES:
        cursor: str | None = None
        while True:
            page = await store.list_page(prefix, cursor=cursor, limit=PAGE)
            report.scanned += len(page.items)
            old = [o for o in page.items if o.last_modified <= cutoff]
            report.young += len(page.items) - len(old)
            known = await referenced_keys(db, [o.key for o in old])
            await db.rollback()  # do not sit in a transaction while the bucket is slow
            report.referenced += len(known)
            unknown = [o for o in old if o.key not in known]
            if prefix == ORIGINALS:
                report.hold(unknown)
                unknown = []
            orphans = [o for o in unknown if not restores.is_kept(missed, o.last_modified)]
            report.kept += len(unknown) - len(orphans)
            report.orphans += len(orphans)
            report.orphan_bytes += sum(o.size for o in orphans)
            room = SAMPLE - len(report.sample)
            if room > 0:
                report.sample.extend(orphans[:room])
            if orphans and not dry_run:
                await store.delete([o.key for o in orphans])
                report.deleted += len(orphans)
            cursor = page.next_cursor
            if cursor is None:
                break
    log.info(
        "orphan sweep %s",
        "dry run" if dry_run else "finished",
        extra={
            "scanned": report.scanned,
            "held": report.held,
            "database_set_back": bool(report.missed),
            "kept": report.kept,
            "orphans": report.orphans,
            "deleted": report.deleted,
            "bytes": report.orphan_bytes,
        },
    )
    return report


async def record(db: AsyncSession, report: OrphanReport, *, now: datetime | None = None) -> None:
    """What the owner sees in Admin > Storage. Commits."""
    since = report.missed[0].backed_up_at if report.missed else None
    backup = report.missed_backups[-1] if report.missed_backups else None
    await SqlKeyRepository(db).set_setting(
        S_HELD_FILES,
        {
            "checked_at": (now or datetime.now(UTC)).isoformat(),
            "count": report.held,
            "bytes": report.held_bytes,
            "from": report.held_from.isoformat() if report.held_from else None,
            "to": report.held_to.isoformat() if report.held_to else None,
            "set_back": since is not None,
            "set_back_to": since.isoformat() if since and since != restores.LONG_AGO else None,
            # The newest backup that still knows what this database has missed. Newer ones do not.
            "backup": str(backup) if backup else None,
        },
    )
    await db.commit()
