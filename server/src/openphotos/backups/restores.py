"""What the server must not clean up after its database was restored from a backup.

A photo uploaded after the backup was made is in the bucket, but the restored database has no row
for it. To the automatic clean-up it looks like the leftover of a crash, and it may be the only
copy. So ``restore_backup`` notes the time between the backup and the restore, and nothing
that was written in that time is deleted for having no row. It stays until someone recovers it.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import DbBackup, Setting
from openphotos.keys.repo import (
    S_BACKUP_LAST_SUCCESS,
    S_BUCKET_KEYS,
    S_CREATED_AT,
    S_RESTORES,
    KeyRepository,
    parse_time,
    utcnow,
)

#: Before the backup: a large original can be in the bucket for hours before its row is written.
#: After the restore: the old server may still take uploads until the new one replaces it.
MARGIN = timedelta(days=1)
#: A backup younger than this may be stored and not recorded yet (it is given two hours).
IN_PROGRESS = timedelta(hours=3)
LONG_AGO = datetime(1970, 1, 2, tzinfo=UTC)  # leaves room for ``MARGIN``


@dataclass(frozen=True, slots=True)
class Restore:
    backed_up_at: datetime
    restored_at: datetime

    def covers(self, written: datetime) -> bool:
        return self.backed_up_at - MARGIN <= written <= self.restored_at + MARGIN


def backup_time(backup_id: uuid.UUID) -> datetime:
    """When the backup was begun: its id is a UUIDv7."""
    return datetime.fromtimestamp(int.from_bytes(backup_id.bytes[:6]) / 1000, UTC)


async def note_restore(repo: KeyRepository, backup_id: uuid.UUID) -> None:
    """In the restored database, in the caller's transaction. Earlier restores stay noted."""
    await _note(repo, str(backup_id), backup_time(backup_id))


async def note_outside_restore(repo: KeyRepository) -> None:
    """The same for a copy of the database that did not come from one of our backups. Nobody says
    how old it is, so it counts from the last regular work it remembers."""
    copies = await repo.get_setting(S_BUCKET_KEYS)
    times = [
        parse_time(copies.get("checked_at") if isinstance(copies, dict) else None),
        parse_time(await repo.get_setting(S_BACKUP_LAST_SUCCESS)),
        parse_time(await repo.get_setting(S_CREATED_AT)),
    ]
    await _note(repo, None, max((t for t in times if t is not None), default=LONG_AGO))


async def _note(repo: KeyRepository, backup: str | None, copied_at: datetime) -> None:
    earlier: Any = await repo.get_setting(S_RESTORES)
    entry = {
        "backup": backup,
        "backed_up_at": copied_at.isoformat(),
        "restored_at": utcnow().isoformat(),
    }
    await repo.set_setting(S_RESTORES, [*(earlier if isinstance(earlier, list) else []), entry])


async def restores(db: AsyncSession) -> list[Restore]:
    raw: Any = await db.scalar(select(Setting.value).where(Setting.key == S_RESTORES))
    found: list[Restore] = []
    for entry in raw if isinstance(raw, list) else []:
        start, end = parse_time(entry.get("backed_up_at")), parse_time(entry.get("restored_at"))
        if start is not None and end is not None:
            found.append(Restore(start, end))
    return found


def is_kept(known: Sequence[Restore], written: datetime) -> bool:
    return any(restore.covers(written) for restore in known)


# --- a database that was put back without a word ------------------------------------------


async def recorded_backups(db: AsyncSession) -> set[uuid.UUID]:
    return set(await db.scalars(select(DbBackup.id)))


def missed_backups(
    recorded: Iterable[uuid.UUID],
    in_bucket: Iterable[uuid.UUID],
    noted: Sequence[Restore],
    now: datetime,
) -> list[uuid.UUID]:
    """The backups that show that the host of this database put an older copy back, oldest first.

    Nobody notes such a restore. But a backup is stored in the bucket and then recorded in the
    database, so one that only the bucket has was made by a later state of the database. (One that
    could not be recorded looks the same. Then a few files too many are kept.)
    """
    return sorted(
        backup_id
        for backup_id in set(in_bucket) - set(recorded)
        if (made := backup_time(backup_id)) <= now - IN_PROGRESS and not is_kept(noted, made)
    )


def missed_times(
    recorded: Iterable[uuid.UUID], missed: Iterable[uuid.UUID], now: datetime
) -> list[Restore]:
    """When this database missed something. The older copy is at least as new as the last recorded
    backup before the missed one, and was put back before the next recorded one. Where there is
    no such backup (any more), the time is open on that side."""
    known = sorted(backup_time(b) for b in recorded)
    times: set[Restore] = set()
    for made in map(backup_time, missed):
        before = [k for k in known if k <= made]
        after = [k for k in known if k > made]
        times.add(Restore(before[-1] if before else LONG_AGO, after[0] if after else now))
    return sorted(times, key=lambda r: r.backed_up_at)
