"""Files of shared albums without their location (OP-063; 07-map-and-places.md section 8).

A person who downloads someone else's original, alone, in a ZIP, or as the video that plays
because there is no smaller copy, gets it without its location unless its owner included
locations (``openphotos.sharing.location``). How that is done is worked out once per file
(``media/scrub.py``) and stored in ``asset_location_plans``: which bytes to overwrite while the
original is decrypted and streamed. No second copy is stored and the original is never changed.

``decide`` says what to do with each file of a request:

* the reader's own file, or one whose location they may know: as it is, unless its owner removed
  or replaced the location the file has (OP-047), which then stays theirs;
* ``clean`` or ``patched``: sent, with the patches;
* ``unsafe`` (the location cannot be taken out with certainty): refused, unless its owner chose
  to send such files as they are;
* not looked at yet: up to ``ON_DEMAND`` files are checked now; with more, the job is queued and
  ``ChecksPending`` is raised. A file is never sent on the assumption that it is clean.

The ``location-check`` job (one per library) checks the photos that are in shared albums, and those
that others get from the shared library without their location (``openphotos.sharing.library``). It
is queued when an album is shared and when photos are added to a shared one, and runs every hour for
whatever is left, such as after ``scrub.SCRUB_VERSION`` was raised.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.keks import Kek
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import AlbumAsset, AlbumShare, Asset, AssetLocationPlan, Job
from openphotos.jobs import queue
from openphotos.jobs.stages import STAGE_LOCATION_CHECK
from openphotos.library.locations import withdrawn
from openphotos.library.pairs import album_scope
from openphotos.media import scrub
from openphotos.media.delivery import Target
from openphotos.media.extract import extract_metadata
from openphotos.media.rawscan import AsyncRangeSource
from openphotos.sharing.library import to_be_cleaned
from openphotos.sharing.location import granted_among
from openphotos.storage.types import ByteRange
from openphotos.uploads.media import NO_DECODER

log = logging.getLogger("openphotos.sharing")

ON_DEMAND = 20  # files checked while a download waits; each is a few reads of the bucket
AT_ONCE = 2  # checks at a time in one process, so their memory stays small (tens of MB each)


@dataclass(frozen=True)
class Plan:
    verdict: str  # clean, patched or unsafe
    patches: bytes | None = None  # scrub.encode
    reason: str | None = None


class ChecksPending(Exception):  # noqa: N818
    """Too many files of the request have not been looked at; the job is queued."""


@dataclass
class Decision:
    patches: dict[uuid.UUID, bytes] = field(default_factory=dict)  # asset id -> what to apply
    refused: set[uuid.UUID] = field(default_factory=set)


# --- Working out a plan -------------------------------------------------------------------------


async def make_plan(read: Callable[[int, int], Coroutine[Any, Any, bytes]], size: int) -> Plan:
    """Looks at one original through ranged reads. Storage errors propagate; a malformed file is
    ``unsafe``. The result is checked: our own metadata reader must find no position in it."""
    source = AsyncRangeSource(read, size, asyncio.get_running_loop())
    try:
        patches = await asyncio.to_thread(scrub.plan, source)
    except scrub.Unsafe as exc:
        return Plan("unsafe", reason=str(exc)[:200])

    async def patched(offset: int, length: int) -> bytes:
        return scrub.patch_bytes(await read(offset, length), offset, patches)

    left = await extract_metadata(patched, size)
    if left.gps is not None or left.dates.gps_utc is not None:
        return Plan("unsafe", reason="a location was still found")
    if not patches:
        return Plan("clean")
    return Plan("patched", patches=scrub.encode(patches))


async def plan_of(target: Target, estore: EncryptedStore, kek: Kek) -> Plan:
    if target.mime in NO_DECODER:
        # Built like MP4 in part, but what these cameras write between the frames is not public.
        return Plan("unsafe", reason="a cinema raw format")
    size = target.plaintext_bytes

    async def read(offset: int, length: int) -> bytes:
        length = min(length, size - offset)
        if offset < 0 or length <= 0:
            return b""
        stream = await estore.get_range(
            target.key,
            ByteRange(offset, offset + length - 1),
            kek=kek,
            expect=target.expect,
            header=target.header,
            plaintext_bytes=size,
        )
        return b"".join([chunk async for chunk in stream])

    return await make_plan(read, size)


async def save_plan(
    db: AsyncSession, asset_id: uuid.UUID, library_id: uuid.UUID, plan: Plan
) -> None:
    """Does not commit. Nothing is written for an asset purged meanwhile."""
    if await db.scalar(select(Asset.id).where(Asset.id == asset_id).with_for_update(read=True)):
        values = {
            "version": scrub.SCRUB_VERSION,
            "verdict": plan.verdict,
            "patches": plan.patches,
            "reason": plan.reason,
            "created_at": func.now(),
        }
        insert = pg_insert(AssetLocationPlan).values(
            asset_id=asset_id, library_id=library_id, **values
        )
        await db.execute(insert.on_conflict_do_update(index_elements=["asset_id"], set_=values))


# --- Deciding -------------------------------------------------------------------------------------


async def decide(
    db: AsyncSession,
    *,
    viewer_library: uuid.UUID | None,
    targets: Sequence[Target],
    keks: Mapping[tuple[uuid.UUID, int], Kek],
    store: Callable[[], Awaitable[EncryptedStore]],
    gate: asyncio.Semaphore,
) -> Decision:
    """What to do with these originals, all readable by the viewer. Ends the transaction when it
    has to look at files (no connection is held meanwhile), so read what you need first."""
    out = Decision()
    foreign = {t.asset_id: t for t in targets if t.library_id != viewer_library}
    if not foreign:
        return out
    if viewer_library is not None:
        granted = await granted_among(db, viewer_library, foreign)
        # Including the location gives the one its owner set, not the one they took back.
        for known in granted - await withdrawn(db, granted):
            del foreign[known]
    plans = await _stored(db, list(foreign))
    missing = [t for i, t in foreign.items() if i not in plans]
    if len(missing) > ON_DEMAND:
        for library_id in {t.library_id for t in missing}:
            await enqueue_check(db, library_id)
        await db.commit()
        raise ChecksPending
    unsafe_ok: set[uuid.UUID] = set()
    if viewer_library is not None:
        unsafe_ok = await granted_among(db, viewer_library, foreign, "uncleaned")
    if missing:
        await db.rollback()
        estore = await store()
        made: list[tuple[Target, Plan]] = []
        for target in missing:
            async with gate:
                kek = keks[(target.library_id, target.key_version)]
                made.append((target, await plan_of(target, estore, kek)))
        for target, plan in made:
            await save_plan(db, target.asset_id, target.library_id, plan)
            plans[target.asset_id] = plan
        await db.commit()
    for asset_id in foreign:
        plan = plans[asset_id]
        if plan.patches is not None:
            out.patches[asset_id] = plan.patches
        elif plan.verdict != "clean" and asset_id not in unsafe_ok:
            out.refused.add(asset_id)
    return out


async def must_clean(
    db: AsyncSession,
    *,
    viewer_library: uuid.UUID | None,
    library_id: uuid.UUID,
    asset_id: uuid.UUID,
) -> bool:
    """Whether what is cut out of this file (``openphotos.media.clips``) has to be without its
    location for this viewer. The first two rules of ``decide``; no query for one's own file. That
    the owner allows files that cannot be cleaned does not matter here: a cut can do without."""
    if library_id == viewer_library:
        return False
    if viewer_library is None:
        return True
    granted = await granted_among(db, viewer_library, [asset_id])
    return not granted - await withdrawn(db, granted) if granted else True


async def _stored(db: AsyncSession, asset_ids: list[uuid.UUID]) -> dict[uuid.UUID, Plan]:
    if not asset_ids:
        return {}
    rows = await db.execute(
        select(
            AssetLocationPlan.asset_id,
            AssetLocationPlan.verdict,
            AssetLocationPlan.patches,
        ).where(
            AssetLocationPlan.asset_id.in_(asset_ids),
            AssetLocationPlan.version == scrub.SCRUB_VERSION,
        )
    )
    return {i: Plan(v, bytes(p) if p is not None else None) for i, v, p in rows.tuples()}


# --- The job's work list ------------------------------------------------------------------------


def _checked() -> ColumnElement[bool]:
    return (
        exists()
        .where(
            AssetLocationPlan.asset_id == Asset.id,
            AssetLocationPlan.version == scrub.SCRUB_VERSION,
        )
        .correlate(Asset)
    )


async def unchecked(
    db: AsyncSession, library_id: uuid.UUID, *, limit: int, skip: Sequence[uuid.UUID] = ()
) -> list[uuid.UUID]:
    """Photos of the library in a shared album (themselves or the other file of their pair), or in
    the shared library when they need cleaning there, that have no current plan."""
    in_shared_album = (
        select(AlbumAsset.album_id)
        .join(AlbumShare, AlbumShare.album_id == AlbumAsset.album_id)
        .where(or_(AlbumAsset.asset_id == Asset.id, AlbumAsset.asset_id == Asset.paired_with))
        .correlate(Asset)
        .exists()
    )
    where = [
        Asset.library_id == library_id,
        Asset.trashed_at.is_(None),
        Asset.purge_requested_at.is_(None),
        or_(in_shared_album, to_be_cleaned(library_id)),
        ~_checked(),
    ]
    if skip:
        where.append(Asset.id.not_in(list(skip)))
    return list(await db.scalars(select(Asset.id).where(*where).order_by(Asset.id).limit(limit)))


async def enqueue_check(db: AsyncSession, library_id: uuid.UUID) -> bool:
    """Queues the library's ``location-check`` job unless it is waiting already. Uses its one row
    again when the last run is over. Does not commit."""
    last = (
        await db.execute(
            select(Job.id, Job.status)
            .where(
                Job.library_id == library_id,
                Job.stage == STAGE_LOCATION_CHECK,
                Job.asset_id.is_(None),
            )
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )
    ).first()
    if last is not None and last.status == "queued":
        return False
    if last is not None and last.status != "running":
        return await queue.rearm(db, last.id)
    # None yet, or one is running and may have looked already.
    await queue.enqueue(
        db, library_id=library_id, stage=STAGE_LOCATION_CHECK, priority=queue.PRIORITY_DERIVED
    )
    return True


async def enqueue_album_check(db: AsyncSession, album_id: uuid.UUID) -> None:
    """Queues the job for every library with photos in the album, if it is shared. Does not
    commit."""
    shared = await db.scalar(select(AlbumShare.id).where(AlbumShare.album_id == album_id).limit(1))
    if shared is None:
        return
    libraries = await db.scalars(
        select(Asset.library_id)
        .join(AlbumAsset, AlbumAsset.asset_id == Asset.id)
        .where(AlbumAsset.album_id == album_id)
        .distinct()
    )
    for library_id in list(libraries):
        await enqueue_check(db, library_id)


# --- What the sharing person is told ------------------------------------------------------------


@dataclass(frozen=True)
class AlbumFiles:
    """One person's own files in an album (both files of a pair count)."""

    files: int
    not_removable: int  # the location cannot be taken out of these
    unchecked: int


async def album_files(db: AsyncSession, album_id: uuid.UUID, library_id: uuid.UUID) -> AlbumFiles:
    unsafe = and_(
        AssetLocationPlan.version == scrub.SCRUB_VERSION, AssetLocationPlan.verdict == "unsafe"
    )
    current = AssetLocationPlan.version == scrub.SCRUB_VERSION
    row = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(unsafe),
                func.count().filter(current),
            )
            .select_from(Asset)
            .outerjoin(AssetLocationPlan, AssetLocationPlan.asset_id == Asset.id)
            .where(
                Asset.library_id == library_id,
                Asset.trashed_at.is_(None),
                Asset.purge_requested_at.is_(None),
                album_scope(album_id),
            )
        )
    ).one()
    files, not_removable, checked = (int(n) for n in row)
    return AlbumFiles(files, not_removable, files - checked)
