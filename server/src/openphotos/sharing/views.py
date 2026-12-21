"""Albums as a share recipient sees them: the owner's ``AlbumOut`` plus role, owner and date.

(Separate from ``openphotos.sharing.access``, which ``openphotos.media.access`` imports and so must
not import the library modules.)
"""

import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import AlbumShare
from openphotos.library import albums as album_service
from openphotos.library.albums import AlbumOut
from openphotos.sharing.access import AlbumAccess, owner_names


def _as_recipient(out: AlbumOut, share: AlbumShare, owner_name: str | None) -> AlbumOut:
    role = "contributor" if share.role == "contributor" else "viewer"
    return out.model_copy(
        update={
            "role": role,
            "owner_name": owner_name,
            "shared_with": None,
            "shared_at": share.accepted_at,
        }
    )


async def album_view(db: AsyncSession, access: AlbumAccess) -> AlbumOut:
    album = access.album
    out = await album_service.album_out(db, album.library_id, album.id)
    if access.share is None:
        return out
    names = await owner_names(db, {album.library_id})
    return _as_recipient(out, access.share, names.get(album.library_id))


async def shared_with_me(db: AsyncSession, user_id: uuid.UUID) -> list[AlbumOut]:
    """Every album shared with the user (active shares), newest share first."""
    shares = list(
        await db.scalars(
            select(AlbumShare)
            .where(AlbumShare.user_id == user_id)
            .order_by(AlbumShare.accepted_at.desc(), AlbumShare.id.desc())
        )
    )
    by_library: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for share in shares:
        by_library[share.library_id].append(share.album_id)
    found: dict[uuid.UUID, AlbumOut] = {}
    for library_id, ids in by_library.items():
        for out in await album_service.list_albums(db, library_id, ids):
            found[out.id] = out
    names = await owner_names(db, set(by_library))
    return [
        _as_recipient(found[s.album_id], s, names.get(s.library_id))
        for s in shares
        if s.album_id in found
    ]
