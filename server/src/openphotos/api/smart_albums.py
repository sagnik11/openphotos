"""Smart albums (OP-066): a filter with a name.

* ``GET /api/smart-albums``: the caller's own, with their filters.
* ``POST``, ``PATCH /{id}``, ``DELETE /{id}``: save one, rename it or change its filter, forget it.

Nothing here lists photos. The client sends the saved filter to the timeline, the facets and the
listing like any other, so the same checks apply to it every time it is opened: which albums the
user may read now, and which locations (``filters.location_visible``).

A smart album belongs to the person who made it and cannot be shared: every photo that matches
later would be shared with it, without anybody deciding so. There is no route and no table for it.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, Self

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.filters import FilterBody, people_not_here, tags_not_here
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import AlbumName, Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db
from openphotos.db.models import Album, Library, SmartAlbum
from openphotos.library.filters import DEFAULT_SORT, Sort
from openphotos.sharing.access import visible_album_ids

router = APIRouter(
    prefix="/smart-albums",
    tags=["smart albums"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

MAX_SMART_ALBUMS = 200  # per library


class SavedFilter(FilterBody):
    """The shared filter, as far as the filter bar can show it: a smart album must not be narrower
    than what its page says it is."""

    @model_validator(mode="after")
    def _showable(self) -> Self:
        whole_days = all(
            at is None or at == datetime(at.year, at.month, at.day)
            for at in (self.taken_from, self.taken_to)
        )
        if self.bbox or self.include_raw_pairs or self.album_id or self.kind or not whole_days:
            raise PydanticCustomError(
                "filter_not_savable",
                "A smart album cannot hold bbox, includeRawPairs, albumId, kind or a time of day",
            )
        if not self.stored():
            raise PydanticCustomError("empty_filter", "A smart album needs at least one filter")
        return self

    def stored(self) -> dict[str, Any]:
        """Only the fields that are set, as they go over the wire."""
        data = self.model_dump(mode="json", by_alias=True, exclude_defaults=True)
        return {k: v for k, v in data.items() if v not in (None, "", [])}


class SmartAlbumCreate(RequestModel):
    name: AlbumName
    filter: SavedFilter
    sort: Sort = DEFAULT_SORT


class SmartAlbumPatch(RequestModel):
    name: AlbumName | None = None
    filter: SavedFilter | None = None
    sort: Sort | None = None


class SmartAlbumOut(ApiModel):
    id: uuid.UUID
    name: str
    filter: dict[str, Any]  # the fields of the shared filter that are set
    sort: str
    # Albums in the filter that were deleted, or are no longer shared with the user: the timeline
    # answers 404 for a filter that names them.
    missing_albums: list[uuid.UUID]
    created_at: datetime
    updated_at: datetime


def _albums_in(stored: dict[str, Any]) -> set[uuid.UUID]:
    return {uuid.UUID(a) for a in stored.get("albumIds", [])}


async def _readable(
    db: AsyncSession, user_id: uuid.UUID, ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Which of these albums the user may read now."""
    wanted = list(ids)
    if not wanted:
        return set()
    found = await db.scalars(
        select(Album.id).where(Album.id.in_(wanted), Album.id.in_(visible_album_ids(user_id)))
    )
    return set(found)


async def _out(
    db: AsyncSession, user_id: uuid.UUID, rows: Sequence[SmartAlbum]
) -> list[SmartAlbumOut]:
    used = {row.id: _albums_in(row.filter) for row in rows}
    readable = await _readable(db, user_id, set[uuid.UUID]().union(*used.values()))
    return [
        SmartAlbumOut(
            id=row.id,
            name=row.name,
            filter=row.filter,
            sort=row.sort,
            missing_albums=sorted(used[row.id] - readable),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def _check_albums(db: AsyncSession, user_id: uuid.UUID, saved: SavedFilter) -> None:
    wanted = set(saved.album_ids)
    if await _readable(db, user_id, wanted) != wanted:
        raise api_error(404, "not_found", "No such album.")
    if wanted and (saved.person_ids or saved.tag_ids):
        own = await db.scalars(
            select(Album.id)
            .join(Library, Library.id == Album.library_id)
            .where(Album.id.in_(wanted), Library.owner_id == user_id)
        )
        if set(own) != wanted:
            raise people_not_here() if saved.person_ids else tags_not_here()


def _not_found() -> HTTPException:
    return api_error(404, "not_found", "No such smart album.")


@router.get("", response_model=list[SmartAlbumOut])
async def list_smart_albums(lib: Lib, db: Db) -> list[SmartAlbumOut]:
    rows = await db.scalars(
        select(SmartAlbum)
        .where(SmartAlbum.library_id == lib.library_id)
        .order_by(func.lower(SmartAlbum.name), SmartAlbum.id)
    )
    return await _out(db, lib.user_id, rows.all())


@router.post("", response_model=SmartAlbumOut, status_code=201)
async def create_smart_album(body: SmartAlbumCreate, lib: Lib, db: Db) -> SmartAlbumOut:
    await _check_albums(db, lib.user_id, body.filter)
    count = await db.scalar(
        select(func.count()).select_from(SmartAlbum).where(SmartAlbum.library_id == lib.library_id)
    )
    if (count or 0) >= MAX_SMART_ALBUMS:
        raise api_error(
            409, "too_many_smart_albums", f"A library has at most {MAX_SMART_ALBUMS} smart albums."
        )
    row = SmartAlbum(
        library_id=lib.library_id, name=body.name, filter=body.filter.stored(), sort=body.sort
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    (out,) = await _out(db, lib.user_id, [row])
    await db.commit()
    return out


@router.patch("/{smart_album_id}", response_model=SmartAlbumOut)
async def update_smart_album(
    smart_album_id: uuid.UUID, body: SmartAlbumPatch, lib: Lib, db: Db
) -> SmartAlbumOut:
    values: dict[str, Any] = {"updated_at": func.now()}
    if body.name is not None:
        values["name"] = body.name
    if body.filter is not None:
        await _check_albums(db, lib.user_id, body.filter)
        values["filter"] = body.filter.stored()
    if body.sort is not None:
        values["sort"] = body.sort
    row = await db.scalar(
        update(SmartAlbum)
        .where(SmartAlbum.id == smart_album_id, SmartAlbum.library_id == lib.library_id)
        .values(**values)
        .returning(SmartAlbum)
    )
    if row is None:
        raise _not_found()
    (out,) = await _out(db, lib.user_id, [row])
    await db.commit()
    return out


@router.delete("/{smart_album_id}", status_code=204, response_class=Response)
async def delete_smart_album(smart_album_id: uuid.UUID, lib: Lib, db: Db) -> Response:
    """Forgets the filter. No photo is touched."""
    gone = await db.scalar(
        delete(SmartAlbum)
        .where(SmartAlbum.id == smart_album_id, SmartAlbum.library_id == lib.library_id)
        .returning(SmartAlbum.id)
    )
    if gone is None:
        raise _not_found()
    await db.commit()
    return Response(status_code=204)
