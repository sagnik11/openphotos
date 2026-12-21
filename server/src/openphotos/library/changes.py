"""Incremental sync: what changed in a library after a sequence number.

``library_changes`` keeps the latest change per asset and album, numbered per library at commit
time (migration 0013), so "everything after n" is exact: a client that applied the answer and
stores ``next`` has the library as of ``next``. Deletions (and assets moved to the trash) come back
as ids to drop.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import LibraryChange
from openphotos.library.albums import AlbumOut, list_albums
from openphotos.library.listing import last_seq
from openphotos.library.rows import AssetRow, load_rows

DEFAULT_LIMIT = 500
MAX_LIMIT = 2000


class CursorAhead(ValueError):
    """The client's number is past the library's last change (another server, or a restore)."""


@dataclass(frozen=True)
class ChangeRecord:
    seq: int
    entity: str
    entity_id: uuid.UUID
    op: str


@dataclass(frozen=True)
class Changes:
    assets: list[AssetRow]
    removed_assets: list[uuid.UUID]
    albums: list[AlbumOut]
    removed_albums: list[uuid.UUID]
    next: int
    more: bool


async def records_after(
    db: AsyncSession, library_id: uuid.UUID, since: int, limit: int
) -> list[ChangeRecord]:
    rows = await db.execute(
        select(LibraryChange.seq, LibraryChange.entity, LibraryChange.entity_id, LibraryChange.op)
        .where(LibraryChange.library_id == library_id, LibraryChange.seq > since)
        .order_by(LibraryChange.seq)
        .limit(limit)
    )
    return [ChangeRecord(int(s), e, i, o) for s, e, i, o in rows]


async def changes_since(
    db: AsyncSession, library_id: uuid.UUID, since: int, *, limit: int = DEFAULT_LIMIT
) -> Changes:
    limit = max(1, min(limit, MAX_LIMIT))
    current = await last_seq(db, library_id)
    if since > current:
        raise CursorAhead(since)
    records = await records_after(db, library_id, since, limit + 1)
    more = len(records) > limit
    records = records[:limit]
    upserted_assets = [r.entity_id for r in records if r.entity == "asset" and r.op == "upsert"]
    removed_assets = [r.entity_id for r in records if r.entity == "asset" and r.op == "delete"]
    upserted_albums = [r.entity_id for r in records if r.entity == "album" and r.op == "upsert"]
    removed_albums = [r.entity_id for r in records if r.entity == "album" and r.op == "delete"]
    assets = await load_rows(db, library_id, upserted_assets)
    # An asset trashed or deleted after its record was read is reported as removed.
    present = {row.id for row in assets}
    removed_assets += [i for i in upserted_assets if i not in present]
    albums = await list_albums(db, library_id, upserted_albums) if upserted_albums else []
    present_albums = {a.id for a in albums}
    removed_albums += [i for i in upserted_albums if i not in present_albums]
    nxt = records[-1].seq if records else since
    return Changes(
        assets=assets,
        removed_assets=removed_assets,
        albums=albums,
        removed_albums=removed_albums,
        next=nxt,
        more=more,
    )
