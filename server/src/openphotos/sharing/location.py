"""Whose locations a person may know in shared albums (OP-063; 07-map-and-places.md section 8).

A photo's location is its owner's to give, album by album, and off until they do:

* the album's owner decides per person (``album_shares.include_location``), about the photos of
  their own library;
* a contributor decides for the whole album (``own_location`` on their own share), about the
  photos they added. The album's owner cannot decide that for them.

Both choices have a second part, ``send_uncleaned`` and ``own_uncleaned``: files whose location
cannot be taken out may be sent as they are. Without it they are not sent at all.

``granted_assets`` turns the choices into asset ids. ``filters.location_visible`` (rows, filters,
counts) and ``openphotos.sharing.cleaning`` (files) both build on it, so what a person sees and
what they download never disagree.
"""

import uuid
from collections.abc import Collection
from typing import Literal

from sqlalchemy import CompoundSelect, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from openphotos.db.models import AlbumAsset, AlbumShare, Asset, Library

Grant = Literal["location", "uncleaned"]


def _grants(viewer_library: uuid.UUID, what: Grant) -> CompoundSelect:
    """(album, library): the viewer may know that library's photos in that album."""
    mine, theirs, seen = aliased(AlbumShare), aliased(AlbumShare), aliased(AlbumShare)
    me, them = aliased(Library), aliased(Library)
    by_owner = mine.include_location if what == "location" else mine.send_uncleaned
    by_contributor = theirs.own_location if what == "location" else theirs.own_uncleaned
    viewer = select(me.owner_id).where(me.id == viewer_library).correlate(None).scalar_subquery()
    from_owner = select(mine.album_id, mine.library_id).where(
        mine.user_id == viewer, by_owner.is_(True)
    )
    from_contributors = (
        select(theirs.album_id, them.id)
        .join(them, them.owner_id == theirs.user_id)
        .where(
            by_contributor.is_(True),
            or_(
                theirs.library_id == viewer_library,
                theirs.album_id.in_(select(seen.album_id).where(seen.user_id == viewer)),
            ),
        )
    )
    return union(from_owner, from_contributors)


def granted_assets(viewer_library: uuid.UUID, what: Grant = "location") -> CompoundSelect:
    """Ids of other people's photos (both files of a RAW+JPEG pair) covered by such a choice. Not
    correlated with anything, so the database works it out once per query; with no choice made,
    which is the usual case, it is empty at once."""
    grant = _grants(viewer_library, what).subquery("location_grant")
    member, photo, twin = aliased(AlbumAsset), aliased(Asset), aliased(Asset)
    direct = (
        select(photo.id)
        .join(member, member.asset_id == photo.id)
        .join(grant, (grant.c[0] == member.album_id) & (grant.c[1] == photo.library_id))
    )
    pair = (
        select(twin.id)
        .join(member, member.asset_id == twin.paired_with)
        .join(grant, (grant.c[0] == member.album_id) & (grant.c[1] == twin.library_id))
    )
    return union(direct, pair)


async def granted_among(
    db: AsyncSession,
    viewer_library: uuid.UUID,
    asset_ids: Collection[uuid.UUID],
    what: Grant = "location",
) -> set[uuid.UUID]:
    """Which of these photos of other people are covered."""
    if not asset_ids:
        return set()
    granted = granted_assets(viewer_library, what)
    return set(
        await db.scalars(
            select(Asset.id).where(Asset.id.in_(list(asset_ids)), Asset.id.in_(granted))
        )
    )


async def grants_of(db: AsyncSession, viewer_library: uuid.UUID) -> list[tuple[str, str]]:
    """The choices in force for the viewer, for the ETag of what depends on them."""
    rows = await db.execute(_grants(viewer_library, "location"))
    return sorted((str(album), str(library)) for album, library in rows.tuples())
