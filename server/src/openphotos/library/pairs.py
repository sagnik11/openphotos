"""RAW+JPEG pairs in the library (OP-027 links them, OP-030 shows them).

The metadata stage links a RAW and the JPEG (or HEIF) shot with it through ``assets.paired_with``
on both rows. The library shows a pair as one item, the JPEG:

* Listings, counts and the change feed leave out a RAW whose partner is live (not in the trash);
  ``includeRawPairs`` on the listing puts them back. If the JPEG goes to the trash on its own, the
  RAW shows again by itself.
* The JPEG's row names its partner (``pair``), so the grid can badge it "RAW" and the viewer can
  offer both originals.
* Favorites and albums apply to the displayed asset: a write that names the hidden RAW lands on
  its JPEG. Album membership recorded on either file counts for the pair (an album may have been
  given the RAW before the pair was linked).
* Moving a pair's displayed item to the trash moves both files.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import ColumnElement, and_, exists, not_, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from openphotos.db.models import Album, AlbumAsset, AlbumShare, Asset, Library

_Partner = aliased(Asset, name="partner")


def hidden_twin() -> ColumnElement[bool]:
    """True for a RAW whose paired JPEG is live: the pair shows as the JPEG."""
    return and_(
        Asset.is_raw.is_(True),
        Asset.paired_with.is_not(None),
        exists().where(_Partner.id == Asset.paired_with, _Partner.trashed_at.is_(None)),
    )


def displayed() -> ColumnElement[bool]:
    return not_(hidden_twin())


def in_album(
    album_id: uuid.UUID | ColumnElement[uuid.UUID] | InstrumentedAttribute[uuid.UUID],
) -> ColumnElement[bool]:
    """The asset, or the other file of its pair, is in the album.

    Correlated explicitly: nested in a per-album subquery (``list_albums``), automatic correlation
    would only look one level up and match the album table inside the EXISTS (any album)."""
    return (
        exists()
        .where(
            AlbumAsset.album_id == album_id,
            or_(AlbumAsset.asset_id == Asset.id, AlbumAsset.asset_id == Asset.paired_with),
        )
        .correlate_except(AlbumAsset)
    )


def album_scope(
    album_id: uuid.UUID | ColumnElement[uuid.UUID] | InstrumentedAttribute[uuid.UUID],
    album_library: ColumnElement[uuid.UUID] | InstrumentedAttribute[uuid.UUID] | None = None,
) -> ColumnElement[bool]:
    """The assets of an album, wherever they live: the album's library, or the library of a
    recipient (a contributor adds assets of their own library, SHR-5). ``in_album`` decides
    membership; the library condition keeps the scan to the libraries that can hold members.
    Pass ``album_library`` when the album row is already in the query (a correlated column)."""
    recipients = (
        select(Library.id)
        .join(AlbumShare, AlbumShare.user_id == Library.owner_id)
        .where(AlbumShare.album_id == album_id)
        .correlate_except(Library, AlbumShare)
    )
    if album_library is None:
        libraries = union_all(select(Album.library_id).where(Album.id == album_id), recipients)
        in_library = Asset.library_id.in_(libraries)
    else:
        in_library = or_(Asset.library_id == album_library, Asset.library_id.in_(recipients))
    return and_(in_library, in_album(album_id))


async def display_ids(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """Each id -> the id of the item the library shows for it (itself, or a hidden RAW's JPEG)."""
    out = {i: i for i in asset_ids}
    if not asset_ids:
        return out
    rows = await db.execute(
        select(Asset.id, Asset.paired_with).where(
            Asset.library_id == library_id, Asset.id.in_(list(asset_ids)), hidden_twin()
        )
    )
    for asset_id, partner in rows.tuples():
        if partner is not None:
            out[asset_id] = partner
    return out


async def with_partners(
    db: AsyncSession, library_id: uuid.UUID | None, asset_ids: Sequence[uuid.UUID]
) -> list[uuid.UUID]:
    """The ids plus the other file of each pair among them (for the trash). ``library_id``
    None: in any library (taking assets out of an album, which is scoped by the album)."""
    if not asset_ids:
        return []
    where: list[ColumnElement[bool]] = [
        Asset.id.in_(list(asset_ids)),
        Asset.paired_with.is_not(None),
    ]
    if library_id is not None:
        where.append(Asset.library_id == library_id)
    partners = await db.scalars(select(Asset.paired_with).where(*where))
    return list(dict.fromkeys([*asset_ids, *(p for p in partners if p is not None)]))
