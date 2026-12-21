"""The storage meter (OP-031): what a library, and the whole server, keep in the bucket.

No counters are maintained: the numbers come from three small aggregate queries, so they cannot
drift from ``stored_objects`` (the source of truth for what is in the bucket) and no write path
has to remember to update anything.

* bytes by class: one ``sum ... filter`` over ``stored_objects`` for the library. Migration 0015's
  index ``(library_id, role) include (bytes)`` makes it an index-only scan, so it touches no table
  pages. ``stored_objects.bytes`` is the ciphertext length in the bucket (what the bucket bills),
  not the plaintext size;
* photos and videos: a count over the library's live assets, as the library listing shows them (a
  RAW+JPEG pair counts once, the trash is left out);
* the trash: the stored bytes of the trashed assets, found through the trash index
  (``ix_assets_trash``), so its cost follows the size of the trash, not of the library.

``original_bytes`` and ``derivative_bytes`` include what is in the trash and not yet purged (it is
still in the bucket); ``trash_bytes`` says how much of that total the trash accounts for.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.schemas import ApiModel
from openphotos.db.models import Asset, Library, StoredObject
from openphotos.library import trash
from openphotos.library.pairs import displayed


class Usage(ApiModel):
    original_bytes: int  # the files as uploaded, encrypted
    derivative_bytes: int  # thumbnails, previews, posters, video proxies
    total_bytes: int  # original + derivative (everything in the bucket for this scope)
    photos: int  # live items, not in the trash (a RAW+JPEG pair is one)
    videos: int
    trash_items: int  # items in the trash (a pair is one), not yet purged
    trash_bytes: int  # stored bytes of everything in the trash, a part of ``total_bytes``
    objects: int  # bucket objects


class ServerUsage(Usage):
    libraries: int


async def _bytes(db: AsyncSession, library_id: uuid.UUID | None) -> tuple[int, int, int]:
    original = func.coalesce(
        func.sum(StoredObject.bytes).filter(StoredObject.role == "original"), 0
    )
    derivative = func.coalesce(
        func.sum(StoredObject.bytes).filter(StoredObject.role != "original"), 0
    )
    query = select(original, derivative, func.count())
    if library_id is not None:
        query = query.where(StoredObject.library_id == library_id)
    orig, deriv, objects = (await db.execute(query)).one()
    return int(orig), int(deriv), int(objects)


async def _counts(db: AsyncSession, library_id: uuid.UUID | None) -> tuple[int, int]:
    query = (
        select(Asset.kind, func.count())
        .where(Asset.trashed_at.is_(None), Asset.purge_requested_at.is_(None), displayed())
        .group_by(Asset.kind)
    )
    if library_id is not None:
        query = query.where(Asset.library_id == library_id)
    counts = {kind: int(n) for kind, n in (await db.execute(query)).tuples()}
    return counts.get("photo", 0), counts.get("video", 0)


async def _trash(db: AsyncSession, library_id: uuid.UUID | None) -> tuple[int, int]:
    items = select(func.count()).select_from(Asset).where(trash.shown_in_trash())
    stored = (
        select(func.coalesce(func.sum(StoredObject.bytes), 0))
        .select_from(StoredObject)
        .join(Asset, Asset.id == StoredObject.asset_id)
        .where(Asset.trashed_at.is_not(None))
    )
    if library_id is not None:
        items = items.where(Asset.library_id == library_id)
        stored = stored.where(Asset.library_id == library_id)
    return int(await db.scalar(items) or 0), int(await db.scalar(stored) or 0)


async def library_usage(db: AsyncSession, library_id: uuid.UUID) -> Usage:
    original, derivative, objects = await _bytes(db, library_id)
    photos, videos = await _counts(db, library_id)
    trash_items, trash_bytes = await _trash(db, library_id)
    return Usage(
        original_bytes=original,
        derivative_bytes=derivative,
        total_bytes=original + derivative,
        photos=photos,
        videos=videos,
        trash_items=trash_items,
        trash_bytes=trash_bytes,
        objects=objects,
    )


async def server_usage(db: AsyncSession) -> ServerUsage:
    original, derivative, objects = await _bytes(db, None)
    photos, videos = await _counts(db, None)
    trash_items, trash_bytes = await _trash(db, None)
    libraries = int(await db.scalar(select(func.count()).select_from(Library)) or 0)
    return ServerUsage(
        original_bytes=original,
        derivative_bytes=derivative,
        total_bytes=original + derivative,
        photos=photos,
        videos=videos,
        trash_items=trash_items,
        trash_bytes=trash_bytes,
        objects=objects,
        libraries=libraries,
    )
