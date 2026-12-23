"""What the server must not clean up after its database was restored from a backup.

A photo uploaded after the backup was made is in the bucket, but the restored database has no row
for it. To the automatic clean-up it looks like the leftover of a crash, and it may be the only
copy. So ``restore_backup`` notes the time between the backup and the restore, and nothing
that was written in that time is deleted for having no row. It stays until someone recovers it.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Setting
from openphotos.keys.repo import (
    S_BACKUP_LAST_SUCCESS,
    S_BUCKET_KEYS,
    S_CREATED_AT,
    S_RESTORES,
    KeyRepository,
    parse_time,
    utcnow,
)
from openphotos.storage.protocol import ObjectStore

#: Before the backup: a large original can be in the bucket for hours before its row is written.
#: After the restore: the old server may still take uploads until the new one replaces it.
MARGIN = timedelta(days=1)
EPOCH = datetime(1970, 1, 2, tzinfo=UTC)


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
    await _note(repo, None, max((t for t in times if t is not None), default=EPOCH))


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


async def keeps(db: AsyncSession, store: ObjectStore, key: str) -> bool:
    """Whether this object may be a photo the restored database does not know."""
    known = await restores(db)
    if not known:
        return False
    found = await store.head(key)
    return found is not None and is_kept(known, found.last_modified)
