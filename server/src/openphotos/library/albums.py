"""Manual albums: list with counts and covers, create, rename, set the cover, delete, and change
membership. Every function is scoped to one library; an album or asset of another library is
treated as absent (the routes answer 404)."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.schemas import ApiModel
from openphotos.db.models import Album, AlbumAsset, Asset
from openphotos.library.pairs import displayed, in_album
from openphotos.library.rows import variant_versions


class AlbumCover(ApiModel):
    asset_id: uuid.UUID
    thumb: str | None  # version of the cover's thumbnail, for /api/assets/{id}/thumb?v=


class AlbumOut(ApiModel):
    id: uuid.UUID
    name: str
    count: int  # assets in the album that are not in the trash
    cover: AlbumCover | None  # the chosen cover, else the newest photo; null when empty
    cover_asset_id: uuid.UUID | None  # the chosen cover only
    created_at: datetime
    updated_at: datetime


async def list_albums(
    db: AsyncSession, library_id: uuid.UUID, ids: Sequence[uuid.UUID] | None = None
) -> list[AlbumOut]:
    # Counted as the album page lists it: a RAW+JPEG pair is one item.
    count = (
        select(func.count())
        .select_from(Asset)
        .where(
            Asset.library_id == Album.library_id,
            Asset.trashed_at.is_(None),
            displayed(),
            in_album(Album.id),
        )
        .scalar_subquery()
    )
    chosen = (
        select(Asset.id)
        .where(Asset.id == Album.cover_asset_id, Asset.trashed_at.is_(None))
        .scalar_subquery()
    )
    newest = (
        select(Asset.id)
        .where(
            Asset.library_id == Album.library_id,
            Asset.trashed_at.is_(None),
            displayed(),
            in_album(Album.id),
        )
        .order_by(Asset.taken_at_sort.desc(), Asset.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    query = (
        select(Album, count, func.coalesce(chosen, newest))
        .where(Album.library_id == library_id)
        .order_by(func.lower(Album.name), Album.id)
    )
    if ids is not None:
        query = query.where(Album.id.in_(list(ids)))
    rows = (await db.execute(query)).tuples().all()
    covers = [cover for _, _, cover in rows if cover is not None]
    versions = await variant_versions(db, covers)
    return [
        AlbumOut(
            id=album.id,
            name=album.name,
            count=int(n or 0),
            cover=AlbumCover(asset_id=cover, thumb=versions[cover].get("thumb"))
            if cover is not None
            else None,
            cover_asset_id=album.cover_asset_id,
            created_at=album.created_at,
            updated_at=album.updated_at,
        )
        for album, n, cover in rows
    ]


async def get_album(db: AsyncSession, library_id: uuid.UUID, album_id: uuid.UUID) -> Album | None:
    return await db.scalar(
        select(Album).where(Album.id == album_id, Album.library_id == library_id)
    )


async def album_out(db: AsyncSession, library_id: uuid.UUID, album_id: uuid.UUID) -> AlbumOut:
    (out,) = await list_albums(db, library_id, [album_id])
    return out


async def owned_assets(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """Which of these ids are assets of the library that are not in the trash."""
    if not asset_ids:
        return set()
    found = await db.scalars(
        select(Asset.id).where(
            Asset.library_id == library_id,
            Asset.id.in_(list(asset_ids)),
            Asset.trashed_at.is_(None),
        )
    )
    return set(found)


async def add_assets(
    db: AsyncSession, library_id: uuid.UUID, album_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> int:
    """Adds assets (already checked to belong to the library); returns how many were new."""
    if not asset_ids:
        return 0
    result = await db.execute(
        insert(AlbumAsset)
        .values(
            [{"album_id": album_id, "asset_id": a, "library_id": library_id} for a in asset_ids]
        )
        .on_conflict_do_nothing(index_elements=["album_id", "asset_id"])
        .returning(AlbumAsset.asset_id)
    )
    added = len(result.all())
    if added:
        await _touch(db, album_id)
    return added


async def remove_assets(
    db: AsyncSession, library_id: uuid.UUID, album_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> int:
    if not asset_ids:
        return 0
    result = await db.execute(
        delete(AlbumAsset)
        .where(
            AlbumAsset.album_id == album_id,
            AlbumAsset.library_id == library_id,
            AlbumAsset.asset_id.in_(list(asset_ids)),
        )
        .returning(AlbumAsset.asset_id)
    )
    removed = len(result.all())
    if removed:
        await _touch(db, album_id)
    return removed


async def touch_albums_of(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> int:
    """Bumps ``updated_at`` of every album that holds one of the assets. An album's count and
    cover follow the trash (trashed assets are not counted), and the change feed only reports an
    album when its row changes, so moving assets to or from the trash touches the albums."""
    if not asset_ids:
        return 0
    holding = select(AlbumAsset.album_id).where(AlbumAsset.asset_id.in_(list(asset_ids)))
    result = await db.execute(
        update(Album)
        .where(Album.library_id == library_id, Album.id.in_(holding))
        .values(updated_at=func.now())
        .returning(Album.id)
    )
    return len(result.all())


async def _touch(db: AsyncSession, album_id: uuid.UUID) -> None:
    await db.execute(update(Album).where(Album.id == album_id).values(updated_at=func.now()))
