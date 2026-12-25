"""Putting back what an export says about photos and albums (OP-064).

The files come in through the normal uploads; this adds what the user had done to them. An import
only adds, so it can be run again at any time, and it never undoes what was done since:

* favorites are set, never cleared;
* tags are added, never taken away, and a word that is a tag here already keeps its spelling;
* a date or position is written only where the user has not set one here;
* an album that is still there keeps its name, cover, members and order, and gets back the photos
  that are missing from it, where they were. One that is gone is made again under an id that
  follows from the exported one, so another part, or another run, finds the same album.

Everything is scoped to the caller's library: an id of anything else is treated as not there.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Album, AlbumAsset, Asset
from openphotos.library import albums as album_service
from openphotos.library import dates, locations, tags
from openphotos.library.dates import DateEditError, Stamp
from openphotos.library.locations import LocationEdit, Position
from openphotos.library.pairs import display_ids
from openphotos.library.place_assign import assign_places
from openphotos.places.gazetteer import Gazetteer
from openphotos.sharing.cleaning import enqueue_album_check

_SAME_PLACE = 1e-6  # degrees, about 10 cm: what an XMP sidecar rounds away


@dataclass(frozen=True, slots=True)
class PhotoFacts:
    asset_id: uuid.UUID
    favorite: bool = False
    taken_at: Stamp | None = None
    location: Position | None = None
    location_removed: bool = False
    tags: tuple[str, ...] = ()  # clean names (``tags.clean``)


def _same_date(asset: Asset, stamp: Stamp) -> bool:
    current = dates.current_stamp(asset)
    if current is None or current.local != stamp.local:
        return False
    return stamp.offset_min is None or stamp.offset_min == current.offset_min


def _same_place(asset: Asset, position: Position) -> bool:
    current = locations.position_of(asset)
    return (
        current is not None
        and abs(current.lat - position.lat) < _SAME_PLACE
        and abs(current.lon - position.lon) < _SAME_PLACE
    )


async def photos(
    db: AsyncSession,
    library_id: uuid.UUID,
    facts: Sequence[PhotoFacts],
    gazetteer: Gazetteer | None,
) -> int:
    """How many of the photos are in the library. Does not commit."""
    assets = await dates.lock_assets(db, library_id, [f.asset_id for f in facts])
    edits: dict[uuid.UUID, LocationEdit] = {}
    for fact in facts:
        asset = assets.get(fact.asset_id)
        if asset is None:
            continue
        if fact.favorite and not asset.favorite:
            asset.favorite = True
        stamp = fact.taken_at
        if stamp and asset.taken_at_source != "user" and not _same_date(asset, stamp):
            dates.set_by_user(asset, stamp)
        if asset.gps_source == "user":
            continue
        if fact.location is not None:
            if not _same_place(asset, fact.location):
                edits[asset.id] = LocationEdit("set", fact.location)
        elif fact.location_removed:
            edits[asset.id] = LocationEdit("withhold")
    moved = await locations.edit_each(db, assets, edits) if edits else []
    await db.flush()
    if moved and gazetteer is not None:
        await assign_places(db, gazetteer, moved)
    await _tag(db, library_id, [f for f in facts if f.tags and f.asset_id in assets])
    return len(assets)


async def _tag(db: AsyncSession, library_id: uuid.UUID, facts: Sequence[PhotoFacts]) -> None:
    """At the limit of different tags the rest is left out, rather than stopping the import."""
    names = [name for fact in facts for name in fact.tags]
    known = await tags.ensure(db, library_id, names, all_or_none=False)
    photos: dict[frozenset[uuid.UUID], list[uuid.UUID]] = {}
    for fact in facts:
        ids = frozenset(known[name][0] for name in fact.tags if name in known)
        photos.setdefault(ids, []).append(fact.asset_id)
    for ids, asset_ids in photos.items():  # most photos of an event have the same tags
        await tags.put(db, library_id, asset_ids, ids)


def stamp_of(local: datetime, offset_min: int | None, utc: datetime | None) -> Stamp | None:
    """None for a date outside what the library takes (1900 to 2099)."""
    try:
        return dates.checked_stamp(local, offset_min, utc)
    except DateEditError:
        return None


@dataclass(frozen=True, slots=True)
class MemberFacts:
    asset_id: uuid.UUID
    position: Decimal | None = None
    added_at: datetime | None = None
    # Keeps the order of photos added at the same moment, which else follows from their ids.
    tie: timedelta = timedelta(0)


@dataclass(frozen=True, slots=True)
class AlbumFacts:
    exported_id: uuid.UUID
    name: str
    created_at: datetime | None
    cover: uuid.UUID | None
    members: Sequence[MemberFacts]


@dataclass(frozen=True, slots=True)
class RestoredAlbum:
    album_id: uuid.UUID
    added: int


def imported_id(library_id: uuid.UUID, exported_id: uuid.UUID) -> uuid.UUID:
    """The same for every part and every run, and another one in every library, so it says nothing
    about whether the exported id is taken by someone else's album."""
    return uuid.uuid5(library_id, f"openphotos-import:{exported_id}")


async def album(
    db: AsyncSession, library_id: uuid.UUID, user_id: uuid.UUID, facts: AlbumFacts
) -> RestoredAlbum:
    """Does not commit."""
    again = imported_id(library_id, facts.exported_id)
    found = list(
        await db.scalars(
            select(Album.id).where(
                Album.library_id == library_id, Album.id.in_([facts.exported_id, again])
            )
        )
    )
    # The original wins: photos deleted from it go back where they were.
    album_id = facts.exported_id if facts.exported_id in found else again
    if not found:
        values: dict[str, object] = {
            "id": again,
            "library_id": library_id,
            "name": facts.name,
            "created_by": user_id,
        }
        if facts.created_at is not None:
            values["created_at"] = facts.created_at
        # Two parts at the same time: the second one finds the album.
        await db.execute(insert(Album).values(values).on_conflict_do_nothing())

    wanted = [m.asset_id for m in facts.members]
    owned = await album_service.owned_assets(db, library_id, wanted)
    shown = await display_ids(db, library_id, list(owned))
    rows: dict[uuid.UUID, dict[str, object]] = {}
    for member in facts.members:
        if member.asset_id not in owned:
            continue
        asset_id = shown[member.asset_id]
        row: dict[str, object] = {
            "album_id": album_id,
            "asset_id": asset_id,
            "library_id": library_id,
            "position": member.position,
        }
        if member.added_at is not None:
            # In the original album the photos around it have their true times, without a tie.
            tie = timedelta(0) if album_id == facts.exported_id else member.tie
            row["added_at"] = member.added_at + tie
        # The displayed file of a RAW+JPEG pair speaks for both.
        if asset_id == member.asset_id or asset_id not in rows:
            rows[asset_id] = row
    added = 0
    # One statement has one set of columns.
    for dated in (True, False):
        batch = [r for r in rows.values() if ("added_at" in r) is dated]
        if batch:
            result = await db.execute(
                insert(AlbumAsset)
                .values(batch)
                .on_conflict_do_nothing(index_elements=["album_id", "asset_id"])
                .returning(AlbumAsset.asset_id)
            )
            added += len(result.all())
    if facts.cover is not None:
        cover = (await display_ids(db, library_id, [facts.cover]))[facts.cover]
        inside = select(AlbumAsset.asset_id).where(
            AlbumAsset.album_id == album_id,
            AlbumAsset.asset_id == cover,
            AlbumAsset.library_id == library_id,
        )
        await db.execute(
            update(Album)
            .where(Album.id == album_id, Album.cover_asset_id.is_(None), inside.exists())
            .values(cover_asset_id=cover)
        )
    if added:
        await album_service.touch(db, album_id)
        await enqueue_album_check(db, album_id)  # if it is shared (OP-063)
    return RestoredAlbum(album_id, added)
