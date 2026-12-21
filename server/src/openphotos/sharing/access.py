"""Who may see an album: the owner of its library, and the people it is shared with.

An album lives in its owner's library. A share with ``user_id`` set (an active share) lets that
user see the album and read its assets: ``viewer`` read-only, ``contributor`` also adds and
removes assets of their own library. A pending share (no account yet) grants nothing. Revoking
deletes the share row, so every check below stops matching at once.

``visible_album_ids`` is what ``openphotos.media.access.can_read_filter`` builds on: the only
place that decides which bytes a user may read.
"""

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import CompoundSelect, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Album, AlbumShare, Library, User

AlbumRole = Literal["owner", "viewer", "contributor"]


@dataclass(frozen=True)
class AlbumAccess:
    album: Album
    role: AlbumRole
    share: AlbumShare | None  # the user's share; None for the owner

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"

    @property
    def can_contribute(self) -> bool:
        return self.role in ("owner", "contributor")


def visible_album_ids(user_id: uuid.UUID) -> CompoundSelect:
    """Ids of the albums ``user_id`` owns or has an active share of (a subquery)."""
    owned = (
        select(Album.id)
        .join(Library, Library.id == Album.library_id)
        .where(Library.owner_id == user_id)
        .correlate(None)  # never against an enclosing query's libraries: an access rule
    )
    shared = select(AlbumShare.album_id).where(AlbumShare.user_id == user_id).correlate(None)
    return union_all(owned, shared)


async def album_access(
    db: AsyncSession, user_id: uuid.UUID, library_id: uuid.UUID, album_id: uuid.UUID
) -> AlbumAccess | None:
    """How ``user_id`` (whose library is ``library_id``) may use the album; None: not at all."""
    album = await db.scalar(select(Album).where(Album.id == album_id))
    if album is None:
        return None
    if album.library_id == library_id:
        return AlbumAccess(album, "owner", None)
    share = await db.scalar(
        select(AlbumShare).where(AlbumShare.album_id == album_id, AlbumShare.user_id == user_id)
    )
    if share is None:
        return None
    role: AlbumRole = "contributor" if share.role == "contributor" else "viewer"
    return AlbumAccess(album, role, share)


async def shared_album_ids(db: AsyncSession, user_id: uuid.UUID) -> set[uuid.UUID]:
    """The albums shared with ``user_id`` (active shares)."""
    rows = await db.scalars(select(AlbumShare.album_id).where(AlbumShare.user_id == user_id))
    return set(rows)


async def owner_names(db: AsyncSession, library_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Library id -> its owner's display name."""
    if not library_ids:
        return {}
    rows = await db.execute(
        select(Library.id, User.display_name)
        .join(User, User.id == Library.owner_id)
        .where(Library.id.in_(list(library_ids)))
    )
    return {lib: name for lib, name in rows.tuples()}
