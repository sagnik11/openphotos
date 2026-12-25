"""Favorites, several photos at once. One at a time, with ``If-Match``, is ``api.library``."""

import uuid
from collections.abc import Sequence

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset


async def set_favorites(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID], value: bool
) -> set[uuid.UUID]:
    """Marks these photos of the library, or takes the mark away. ``asset_ids`` are those the
    library shows (``pairs.display_ids``): the favorite of a pair is the JPEG's. What is in the
    trash stays as it is. Returns those that were different before. Does not commit."""
    if not asset_ids:
        return set()
    changed = await db.scalars(
        update(Asset)
        .where(
            Asset.library_id == library_id,
            Asset.id.in_(list(asset_ids)),
            Asset.trashed_at.is_(None),
            Asset.favorite.is_not(value),
        )
        .values(favorite=value)
        .returning(Asset.id)
    )
    return set(changed)
