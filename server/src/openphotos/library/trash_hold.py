"""The trash is not emptied by itself while the database looks like an older copy.

A photo that was taken out of the trash is in it again when the database goes back to an older
copy, and its time there may be over at once. So before ``trash-sweep`` marks anything, ``check``
looks for signs of such a copy:

* a restore of ours (``openphotos.backups.restores``), or
* a backup in the bucket that ``db_backups`` does not list. The host of the database put an older
  copy back without a word. (A backup that is being made looks the same for a moment. Then nothing
  is deleted this time, and the owner is not told.)

While there is a sign that the owner has not confirmed, nothing is marked. **Admin > Storage** says
so, and the owner ends it with "The Trash is in order" (``confirm``). If the bucket cannot list its
backups, the job fails and nothing is marked either. What a person deletes by hand is not affected.

Not covered: an older copy that is newer than the last backup in the bucket. Nothing shows it.
"""

import logging
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.backups import restores
from openphotos.backups.service import list_bucket_backups
from openphotos.keys.repo import S_TRASH_CONFIRMED, S_TRASH_HOLD, parse_time
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.trash")


@dataclass(frozen=True, slots=True)
class Hold:
    since: datetime
    signs: tuple[str, ...]
    set_back_to: datetime | None  # about when the older copy was made; None: unknown


def _strings(raw: Any) -> set[str]:
    return {s for s in raw if isinstance(s, str)} if isinstance(raw, list) else set()


async def current(db: AsyncSession) -> Hold | None:
    """What the last sweep found and the owner has not confirmed."""
    raw: Any = await SqlKeyRepository(db).get_setting(S_TRASH_HOLD)
    if not isinstance(raw, dict):
        return None
    since = parse_time(raw.get("since"))
    signs = tuple(sorted(_strings(raw.get("signs"))))
    return Hold(since, signs, parse_time(raw.get("set_back_to"))) if since and signs else None


async def check(db: AsyncSession, store: ObjectStore, *, now: datetime | None = None) -> bool:
    """Whether the trash must not be emptied now. Records it for the owner. Commits."""
    now = now or datetime.now(UTC)
    repo = SqlKeyRepository(db)
    noted = await restores.restores(db)
    # Read before and after the listing: a backup that is made or pruned meanwhile is not unknown.
    recorded = await restores.recorded_backups(db)
    await db.rollback()  # do not sit in a transaction while the bucket is slow
    stored = {backup.id for backup in await list_bucket_backups(store)}
    recorded |= await restores.recorded_backups(db)
    confirmed = _strings(await repo.get_setting(S_TRASH_CONFIRMED))

    backups = {f"backup:{b}": b for b in stored - recorded}
    ours = {f"restore:{r.restored_at.isoformat()}": r for r in noted}
    if not (backups.keys() | ours.keys()) - confirmed:
        await repo.delete_setting(S_TRASH_HOLD)
        await db.commit()
        return False

    missed: list[uuid.UUID] = [
        b
        for sign, b in backups.items()
        if sign not in confirmed and restores.backup_time(b) <= now - restores.IN_PROGRESS
    ]
    open_restores = [r for sign, r in ours.items() if sign not in confirmed]
    if missed or open_restores:
        known = await current(db)
        back_to = min(
            r.backed_up_at for r in (*restores.missed_times(recorded, missed, now), *open_restores)
        )
        signs = {f"backup:{b}" for b in missed} | (ours.keys() - confirmed)
        await repo.set_setting(
            S_TRASH_HOLD,
            {
                "since": (known.since if known else now).isoformat(),
                "signs": sorted(signs),
                "set_back_to": back_to.isoformat() if back_to != restores.LONG_AGO else None,
            },
        )
    await db.commit()
    log.warning(
        "the trash is not emptied: the database may be an older copy",
        extra={"unknown_backups": len(backups), "restores": len(open_restores)},
    )
    return True


async def confirm(db: AsyncSession, signs: Collection[str], *, actor_id: uuid.UUID | None) -> bool:
    """The owner says that the trash is in order. False if there are other signs by now than the
    ones the owner has seen. Does not commit."""
    hold = await current(db)
    if hold is None:
        return True
    if set(signs) != set(hold.signs):
        return False
    repo = SqlKeyRepository(db)
    confirmed = _strings(await repo.get_setting(S_TRASH_CONFIRMED))
    await repo.set_setting(S_TRASH_CONFIRMED, sorted(confirmed | set(signs)), actor_id=actor_id)
    await repo.delete_setting(S_TRASH_HOLD)
    return True
