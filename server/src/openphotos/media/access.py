"""Who may read an asset's bytes (OP-029, SHR-5). One place: the media routes and the ZIP
download ask this module and never compare owners themselves.

A user may read:

* every asset of their own library (the trash included, until it is purged), and
* any asset that is not in the trash and is in an album they own or that is shared with them
  (an active share; ``openphotos.sharing.access``), or is the other file of a RAW+JPEG pair that
  is in such an album. That covers a contributor's assets in someone else's album too, and
* while the server has a shared library and they belong to it, the photos of the others who do
  (``openphotos.sharing.library`` has the rule).

Nothing else: not the rest of the album owner's library, not a trashed asset of a shared album,
and nothing once the share is revoked (the row is deleted, so the next request no longer
matches). A user who may not read an asset gets the same answer as for an asset that does not
exist, so ids reveal nothing.

The trash (OP-031): the owner can still read an asset in the trash, nobody else can
(``can_read_filter`` and ``_readable`` both say so). An asset marked for purge
(``purge_requested_at``) is unreadable for everyone, owner included.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from openphotos.db.models import AlbumAsset, Asset, AssetTile, AssetVideo, Library, StoredObject
from openphotos.sharing.access import visible_album_ids
from openphotos.sharing.library import in_shared_library

# ``asset_videos.proxy_status`` values for which the ``video`` variant is the original itself.
ORIGINAL_PLAYS = ("direct", "off", "skipped")


def can_read_filter(user_id: uuid.UUID) -> ColumnElement[bool]:
    """SQL condition on ``assets`` (joined to ``libraries``) for what ``user_id`` may read."""
    in_visible_album = (
        select(AlbumAsset.album_id)
        .where(
            or_(AlbumAsset.asset_id == Asset.id, AlbumAsset.asset_id == Asset.paired_with),
            AlbumAsset.album_id.in_(visible_album_ids(user_id)),
        )
        .correlate_except(AlbumAsset)
        .exists()
    )
    return or_(
        Library.owner_id == user_id,
        and_(Asset.trashed_at.is_(None), in_visible_album),
        in_shared_library(viewer=user_id),
    )


def _readable(statement: Any, user_id: uuid.UUID, asset_id: uuid.UUID) -> Any:
    """``statement``, which selects from ``assets``, for this asset, if the user may read it."""
    return statement.join(Library, Library.id == Asset.library_id).where(
        Asset.id == asset_id,
        Asset.purge_requested_at.is_(None),
        can_read_filter(user_id),
        or_(Library.owner_id == user_id, Asset.trashed_at.is_(None)),
    )


async def readable_asset(db: AsyncSession, user_id: uuid.UUID, asset_id: uuid.UUID) -> Asset | None:
    return await db.scalar(_readable(select(Asset), user_id, asset_id))


async def readable_objects(
    db: AsyncSession, user_id: uuid.UUID, asset_id: uuid.UUID, roles: Sequence[str]
) -> tuple[Asset, dict[str, StoredObject], str | None] | None:
    """An asset the user may read (only the columns that serving a file needs), its newest stored
    object of each of ``roles`` and the proxy status of a video; None: not readable. One statement,
    because every thumbnail asks this."""
    found = await db.execute(
        _readable(select(Asset, StoredObject, AssetVideo.proxy_status), user_id, asset_id)
        .outerjoin(
            StoredObject,
            and_(
                StoredObject.asset_id == Asset.id,
                StoredObject.library_id == Asset.library_id,
                StoredObject.role.in_(roles),
            ),
        )
        .outerjoin(AssetVideo, AssetVideo.asset_id == Asset.id)
        .options(
            load_only(Asset.library_id, Asset.kind, Asset.mime, Asset.file_name, raiseload=True)
        )
        .order_by(StoredObject.created_at, StoredObject.id)
    )
    rows: list[Any] = list(found.all())
    if not rows:
        return None
    objects = {row[1].role: row[1] for row in rows if row[1] is not None}  # later rows win
    return rows[0][0], objects, rows[0][2]


async def readable_tiles(
    db: AsyncSession, user_id: uuid.UUID, asset_id: uuid.UUID
) -> tuple[AssetTile, StoredObject] | None:
    """The deep-zoom pyramid of an asset the user may read, and its pack; None: there is none, or
    they may not."""
    found = await db.execute(
        _readable(select(AssetTile, StoredObject).select_from(Asset), user_id, asset_id)
        .join(AssetTile, AssetTile.asset_id == Asset.id)
        .join(
            StoredObject,
            and_(
                StoredObject.id == AssetTile.object_id,
                StoredObject.library_id == Asset.library_id,
            ),
        )
    )
    row: Any = found.first()
    return None if row is None else (row[0], row[1])


async def stored_objects_of(db: AsyncSession, asset: Asset) -> dict[str, StoredObject]:
    """The newest stored object per role for the asset (a regenerated derivative replaces the
    old row; re-keying inserts the new row before it deletes the old one)."""
    rows = await db.scalars(
        select(StoredObject)
        .where(StoredObject.asset_id == asset.id, StoredObject.library_id == asset.library_id)
        .order_by(StoredObject.created_at, StoredObject.id)
    )
    return {row.role: row for row in rows}  # later rows win


async def video_is_original(db: AsyncSession, asset: Asset) -> bool:
    """Does the ``video`` variant of this asset mean its original (no proxy was made or needed)?"""
    if asset.kind != "video":
        return False
    status = await db.scalar(select(AssetVideo.proxy_status).where(AssetVideo.asset_id == asset.id))
    return status in ORIGINAL_PLAYS
