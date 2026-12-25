"""Importing an export, or a folder with sidecars (OP-064). Contract: server/README.md, "Import".

The web client reads the archive and uploads the files the normal way (``api/uploads.py``). These
two routes then put back what the sidecars say, in batches, since the database may be far away.
What an import may change is decided in ``openphotos.library.restore``: it only adds, so sending the
same batch again does nothing.
"""

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, Field, NaiveDatetime, StringConstraints, field_validator
from sqlalchemy.exc import DBAPIError

from openphotos.api.errors import error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import AlbumName, Lib, _busy
from openphotos.api.places import Latitude, Longitude, Places
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.api.tags import TagName
from openphotos.auth.deps import Db
from openphotos.library import restore
from openphotos.library.dates import check_offset
from openphotos.library.locations import Position
from openphotos.library.restore import AlbumFacts, MemberFacts, PhotoFacts

router = APIRouter(
    prefix="/imports",
    tags=["library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 409, 422, 503),
)

MAX_PHOTOS = 500
MAX_MEMBERS = 1000
MAX_TAGS = 200  # of one photo


class ImportedDate(RequestModel):
    local: NaiveDatetime
    tz_offset_min: int | None = None
    utc: AwareDatetime | None = None  # read only without an offset: a moment with no known zone

    @field_validator("tz_offset_min")
    @classmethod
    def _offset(cls, value: int | None) -> int | None:
        return None if value is None else check_offset(value)


class ImportedLocation(RequestModel):
    lat: Latitude
    lon: Longitude
    alt: Annotated[float, Field(ge=-20_000, le=100_000, allow_inf_nan=False)] | None = None


class ImportedPhoto(RequestModel):
    """What the user had set. Leave out what the file itself says: the server reads that."""

    asset_id: uuid.UUID
    favorite: bool = False
    taken_at: ImportedDate | None = None
    location: ImportedLocation | None = None
    location_removed: bool = False
    tags: list[TagName] = Field(default_factory=list, max_length=MAX_TAGS)


class PhotosIn(RequestModel):
    photos: list[ImportedPhoto] = Field(min_length=1, max_length=MAX_PHOTOS)


class PhotosOut(ApiModel):
    found: int  # photos of the batch that are in the library


# A decimal of an album's manual order. They stay short unless one gap is used thousands of times.
PositionText = Annotated[str, StringConstraints(pattern=r"^-?\d+(\.\d+)?$", max_length=12_000)]


class ImportedMember(RequestModel):
    asset_id: uuid.UUID
    position: PositionText | None = None
    added_at: AwareDatetime | None = None
    # Microseconds after `addedAt` that keep the order of photos added at the same moment.
    tie: int = Field(default=0, ge=0, le=10**9)


class AlbumIn(RequestModel):
    exported_id: uuid.UUID
    name: AlbumName
    created_at: AwareDatetime | None = None
    cover: uuid.UUID | None = None  # an asset id; taken only if the photo is in the album by now
    # Up to 1000 at once; a larger album is sent in several requests.
    photos: list[ImportedMember] = Field(default_factory=list, max_length=MAX_MEMBERS)


class AlbumRestored(ApiModel):
    album_id: uuid.UUID
    added: int


def _photo(item: ImportedPhoto) -> PhotoFacts:
    date, place = item.taken_at, item.location
    return PhotoFacts(
        asset_id=item.asset_id,
        favorite=item.favorite,
        taken_at=restore.stamp_of(date.local, date.tz_offset_min, date.utc) if date else None,
        location=Position(place.lat, place.lon, place.alt) if place else None,
        location_removed=item.location_removed,
        tags=tuple(item.tags),
    )


@router.post("/photos", response_model=PhotosOut)
async def import_photos(body: PhotosIn, lib: Lib, db: Db, gazetteer: Places) -> PhotosOut:
    """Puts back favorites, tags, corrected dates and corrected or removed positions. Ids that are
    not the user's, or are in the trash, are skipped."""
    facts = {p.asset_id: _photo(p) for p in body.photos}
    try:
        found = await restore.photos(db, lib.library_id, list(facts.values()), gazetteer)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return PhotosOut(found=found)


@router.post("/albums", response_model=AlbumRestored)
async def import_album(body: AlbumIn, lib: Lib, db: Db) -> AlbumRestored:
    """Puts photos back into an album at their old places, making the album first if it is gone.
    Its cover is set if it has none. Ids that are not the user's are skipped."""
    facts = AlbumFacts(
        exported_id=body.exported_id,
        name=body.name,
        created_at=body.created_at,
        cover=body.cover,
        members=[
            MemberFacts(
                m.asset_id,
                Decimal(m.position) if m.position else None,
                m.added_at,
                timedelta(microseconds=m.tie),
            )
            for m in body.photos
        ],
    )
    done = await restore.album(db, lib.library_id, lib.user_id, facts)
    await db.commit()
    return AlbumRestored(album_id=done.album_id, added=done.added)
