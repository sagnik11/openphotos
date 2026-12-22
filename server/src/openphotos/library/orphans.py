"""Finding and deleting bucket objects that no database row refers to (OP-031).

Where they come from: an upload that crashed after its object was assembled but before its row
was written, a derivative written just before a crash, and a thumbnail job that raced a purge.

The sweep lists the library prefixes (``o/`` originals, ``d/`` derivatives; ``keys/``, ``backups/``
and ``meta/`` are never touched) and deletes an object only when **all** of these hold:

* it is older than the grace period, at least 24 hours (``MIN_GRACE``): an upload writes its
  object long before the row that points at it exists, and a resumable session lives for days;
* no ``stored_objects`` row has its key;
* no upload session that is still to be cleaned up (``uploads.cleaned_at`` null) has it as its
  ``object_key``. That covers sessions that are open, and finished ones whose own cleanup job
  has not run yet;
* it was not written between a backup and a restore of that backup: then it may be a photo that
  the restored database does not know (``openphotos.backups.restores``).

``dry_run`` reports without deleting. The scheduled ``orphan-sweep`` job deletes; the CLI
(``openphotos storage sweep-orphans``) defaults to a dry run.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.backups import restores
from openphotos.db.models import StoredObject, Upload
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ObjectInfo

log = logging.getLogger("openphotos.orphans")

PREFIXES = ("o/", "d/")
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
    kept: int = 0  # skipped: from between a backup and its restore
    orphans: int = 0  # unreferenced and old enough
    orphan_bytes: int = 0
    deleted: int = 0  # orphans actually deleted (0 on a dry run)
    sample: list[ObjectInfo] = field(default_factory=list[ObjectInfo])  # first ``SAMPLE`` orphans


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
    prefixes: Sequence[str] = PREFIXES,
) -> OrphanReport:
    """One pass over the library prefixes. A grace period under 24 hours is raised to 24."""
    now = now or datetime.now(UTC)
    grace = max(grace, MIN_GRACE)
    cutoff = now - grace
    report = OrphanReport(dry_run=dry_run, grace=grace)
    known_restores = await restores.restores(db)
    for prefix in prefixes:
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
            orphans = [o for o in unknown if not restores.is_kept(known_restores, o.last_modified)]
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
            "kept": report.kept,
            "orphans": report.orphans,
            "deleted": report.deleted,
            "bytes": report.orphan_bytes,
        },
    )
    return report
