"""Who may read an asset's bytes (OP-029). One place, so sharing can extend it.

Today only the owner of the asset's library may read it. Shared albums (OP-06x) add a second
way in: a viewer of an album that contains the asset. That belongs in ``can_read_filter`` below
(an extra ``OR`` over the albums the user can view) and nowhere else: the media routes ask this
module and never compare owners themselves. A user who may not read an asset gets the same
answer as for an asset that does not exist, so ids reveal nothing.
"""

import uuid

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, AssetVideo, Library, StoredObject

# ``asset_videos.proxy_status`` values for which the ``video`` variant is the original itself.
ORIGINAL_PLAYS = ("direct", "off", "skipped")


def can_read_filter(user_id: uuid.UUID) -> ColumnElement[bool]:
    """SQL condition on ``assets`` (joined to ``libraries``) for what ``user_id`` may read."""
    # HOOK(OP-06x): or_(..., Asset.id.in_(assets of albums shared with the user))
    return Library.owner_id == user_id


async def readable_asset(db: AsyncSession, user_id: uuid.UUID, asset_id: uuid.UUID) -> Asset | None:
    return await db.scalar(
        select(Asset)
        .join(Library, Library.id == Asset.library_id)
        .where(Asset.id == asset_id, can_read_filter(user_id))
    )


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
