"""The storage meter (OP-031): what a library, and the whole server, keep in the bucket.

No counters are maintained: the numbers come from a few small aggregates (in one statement, because
the database may be far away), so they cannot drift from ``stored_objects`` (the source of truth for
what is in the bucket) and no write path has to remember to update anything.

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
from typing import Any, TypeVar

from sqlalchemy import Row, Select, func, literal, select, true, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from openphotos.api.schemas import ApiModel
from openphotos.db.models import Asset, Library, StoredObject
from openphotos.library import trash
from openphotos.library.pairs import displayed

Q = TypeVar("Q", bound=Select[*tuple[Any, ...]])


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


def _totals(library_id: uuid.UUID | None) -> Select[*tuple[Any, ...]]:
    """One row: the numbers of a library, or of the whole server (None)."""

    def scoped(query: Q, column: InstrumentedAttribute[uuid.UUID]) -> Q:
        return query if library_id is None else query.where(column == library_id)

    size = func.sum(StoredObject.bytes)
    stored = scoped(
        select(
            func.coalesce(size.filter(StoredObject.role == "original"), 0).label("original"),
            func.coalesce(size.filter(StoredObject.role != "original"), 0).label("derivative"),
            func.count().label("objects"),
        ).select_from(StoredObject),
        StoredObject.library_id,
    ).subquery("stored")
    live = scoped(
        select(
            func.count().filter(Asset.kind == "photo").label("photos"),
            func.count().filter(Asset.kind == "video").label("videos"),
        )
        .select_from(Asset)
        .where(Asset.trashed_at.is_(None), Asset.purge_requested_at.is_(None), displayed()),
        Asset.library_id,
    ).subquery("live")
    trash_items = scoped(
        select(func.count()).select_from(Asset).where(trash.shown_in_trash()), Asset.library_id
    )
    trash_bytes = scoped(
        select(func.coalesce(size, 0))
        .select_from(StoredObject)
        .join(Asset, Asset.id == StoredObject.asset_id)
        .where(Asset.trashed_at.is_not(None)),
        Asset.library_id,
    )
    libraries = select(func.count()).select_from(Library).scalar_subquery()
    return select(
        literal(library_id is None).label("server"),
        stored.c.original,
        stored.c.derivative,
        stored.c.objects,
        live.c.photos,
        live.c.videos,
        trash_items.scalar_subquery().label("trash_items"),
        trash_bytes.scalar_subquery().label("trash_bytes"),
        (libraries if library_id is None else literal(1)).label("libraries"),
    ).join_from(stored, live, true())


def _usage(row: Row[*tuple[Any, ...]]) -> Usage:
    original, derivative = int(row.original), int(row.derivative)
    return Usage(
        original_bytes=original,
        derivative_bytes=derivative,
        total_bytes=original + derivative,
        photos=row.photos,
        videos=row.videos,
        trash_items=row.trash_items,
        trash_bytes=int(row.trash_bytes),
        objects=row.objects,
    )


async def usage_of(
    db: AsyncSession, library_id: uuid.UUID, *, server: bool
) -> tuple[Usage, ServerUsage | None]:
    """The library's numbers and, with ``server``, those of the whole server: one round trip."""
    query = _totals(library_id)
    found = await db.execute(union_all(query, _totals(None)) if server else query)
    rows = {row.server: row for row in found}
    mine = _usage(rows[False])
    if not server:
        return mine, None
    whole = rows[True]
    return mine, ServerUsage(**_usage(whole).model_dump(), libraries=whole.libraries)
