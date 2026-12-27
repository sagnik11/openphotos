"""The request side of the shared filter model (OP-036; ``openphotos.library.filters``).

One set of fields for ``GET /api/assets`` (query string), ``POST /api/assets/query``,
``POST /api/timeline/index`` and ``POST /api/facets`` (JSON). Unknown fields are refused (422
``extra_forbidden``); every domain check has its own error ``type`` in the 422 body, listed in
server/README.md, "Filters and facets".
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    NaiveDatetime,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy import Numeric, cast, func, select
from sqlalchemy import Text as Text_
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error
from openphotos.api.schemas import RequestModel
from openphotos.db.models import Face
from openphotos.library import tags
from openphotos.library.filters import (
    MEDIA_KINDS,
    BBox,
    Filter,
    MediaKind,
    Orientation,
    name_pattern,
)
from openphotos.library.places import parse_place_id, resolve_circles
from openphotos.ml import features
from openphotos.sharing.access import album_access

MAX_VALUES = 100  # per list
MAX_ALBUMS = 50

Text = Annotated[str, StringConstraints(max_length=200)]
Year = Annotated[int, Field(ge=1, le=9998)]
MimeType = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=100)
]

# The two values of ``placeIds`` that are not ids.
NO_LOCATION = "none"
UNNAMED = "unnamed"


def _place_id(value: Any) -> Any:
    text = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
    if not isinstance(text, str):
        return text
    if text in (NO_LOCATION, UNNAMED) or parse_place_id(text) is not None:
        return text
    raise PydanticCustomError(
        "invalid_place", "A place is its id from /api/places, 'none' or 'unnamed'"
    )


PlaceId = Annotated[str, BeforeValidator(_place_id)]

_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_DAY = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
_DAYS_IN_MONTH = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # February: leap years exist


class BBoxIn(RequestModel):
    """A map rectangle in degrees. ``west`` greater than ``east`` crosses the antimeridian."""

    west: float = Field(ge=-180, le=180)
    south: float = Field(ge=-90, le=90)
    east: float = Field(ge=-180, le=180)
    north: float = Field(ge=-90, le=90)

    @model_validator(mode="after")
    def _ordered(self) -> "BBoxIn":
        if self.south > self.north:
            raise PydanticCustomError("invalid_bbox", "south must not be above north")
        return self


def _box(value: BBoxIn | None) -> BBox | None:
    return BBox(value.west, value.south, value.east, value.north) if value else None


class FilterFields(RequestModel):
    """Every field is optional. AND across fields, OR within a list."""

    favorite: bool = False
    album_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_ALBUMS)
    q: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    include_raw_pairs: bool = False
    taken_from: NaiveDatetime | None = None
    taken_to: NaiveDatetime | None = None
    years: list[Year] = Field(default_factory=list, max_length=MAX_VALUES)
    months: list[str] = Field(default_factory=list, max_length=MAX_VALUES)
    on_this_day: str | None = None
    kinds: list[MediaKind] = Field(default_factory=list, max_length=len(MEDIA_KINDS))
    camera_makes: list[Text] = Field(default_factory=list, max_length=MAX_VALUES)
    camera_models: list[Text] = Field(default_factory=list, max_length=MAX_VALUES)
    lenses: list[Text] = Field(default_factory=list, max_length=MAX_VALUES)
    has_location: bool | None = None
    bbox: BBoxIn | None = None
    # GeoNames ids (a country or region takes everything in it), ids of personal places,
    # ``none`` (no location) and ``unnamed`` (a location without a named place).
    place_ids: list[PlaceId] = Field(default_factory=list, max_length=MAX_VALUES)
    file_types: list[MimeType] = Field(default_factory=list, max_length=MAX_VALUES)
    orientations: list[Orientation] = Field(default_factory=list, max_length=4)
    uploaded_by: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_VALUES)
    # People of the caller's own library: any of them, or all of them in one photo.
    person_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_VALUES)
    people_match: Literal["any", "all"] = "any"
    # The caller's own tags, in the same way.
    tag_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_VALUES)
    tags_match: Literal["any", "all"] = "any"
    # Earlier names (OP-034), still accepted: one album, one of photo or video.
    album_id: uuid.UUID | None = None
    kind: Literal["photo", "video"] | None = None

    @field_validator("months")
    @classmethod
    def _months(cls, value: list[str]) -> list[str]:
        for month in value:
            if not _MONTH.match(month) or month.startswith("0000"):
                raise PydanticCustomError("invalid_month", "A month is YYYY-MM, as 2024-06")
        return value

    @field_validator("on_this_day")
    @classmethod
    def _on_this_day(cls, value: str | None) -> str | None:
        if value is None:
            return None
        match = _DAY.match(value)
        if not match or int(match[2]) > _DAYS_IN_MONTH[int(match[1]) - 1]:
            raise PydanticCustomError("invalid_on_this_day", "On this day is MM-DD, as 12-20")
        return value

    @model_validator(mode="after")
    def _range(self) -> "FilterFields":
        if self.taken_from and self.taken_to and self.taken_from >= self.taken_to:
            raise PydanticCustomError("date_range_inverted", "takenFrom must be before takenTo")
        return self

    def _more_albums(self) -> list[uuid.UUID]:
        return [self.album_id] if self.album_id else []

    def to_filter(self) -> Filter:
        kinds = [*self.kinds, *([self.kind] if self.kind else [])]
        places = dict.fromkeys(parse_place_id(p) for p in self.place_ids)
        return Filter(
            favorite=self.favorite,
            albums=tuple(dict.fromkeys([*self.album_ids, *self._more_albums()])),
            q=self.q or None,
            include_raw_pairs=self.include_raw_pairs,
            taken_from=self.taken_from,
            taken_to=self.taken_to,
            years=tuple(dict.fromkeys(self.years)),
            months=tuple(dict.fromkeys(self.months)),
            on_this_day=self.on_this_day,
            kinds=tuple(dict.fromkeys(kinds)),
            camera_makes=tuple(dict.fromkeys(self.camera_makes)),
            camera_models=tuple(dict.fromkeys(self.camera_models)),
            lenses=tuple(dict.fromkeys(self.lenses)),
            has_location=self.has_location,
            bbox=_box(self.bbox),
            places=tuple(p for p in places if isinstance(p, int)),
            personal_places=tuple(p for p in places if isinstance(p, uuid.UUID)),
            place_none=NO_LOCATION in self.place_ids,
            place_unnamed=UNNAMED in self.place_ids,
            file_types=tuple(dict.fromkeys(self.file_types)),
            orientations=tuple(dict.fromkeys(self.orientations)),
            uploaded_by=tuple(dict.fromkeys(self.uploaded_by)),
            people=tuple(dict.fromkeys(self.person_ids)),
            people_all=self.people_match == "all",
            tags=tuple(dict.fromkeys(self.tag_ids)),
            tags_all=self.tags_match == "all",
        )


class FilterBody(FilterFields):
    """The JSON form."""


class FilterParams(FilterFields):
    """The query-string form: lists are repeated parameters (``years=2023&years=2024``),
    ``bbox`` is ``west,south,east,north``, and ``album`` is the earlier single-album name."""

    # A GET may carry parameters this API does not know (a cache buster, a proxy's): they are
    # ignored, as in 04-browse-sort-filter.md section 6. Bodies stay strict.
    model_config = ConfigDict(extra="ignore")

    album: uuid.UUID | None = None

    @field_validator("bbox", mode="before")
    @classmethod
    def _parse_bbox(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                west, south, east, north = (float(p) for p in value.split(","))
            except ValueError:
                raise PydanticCustomError(
                    "invalid_bbox", "bbox is west,south,east,north in degrees"
                ) from None
            return {"west": west, "south": south, "east": east, "north": north}
        return value

    def _more_albums(self) -> list[uuid.UUID]:
        return [*super()._more_albums(), *([self.album] if self.album else [])]


async def check_albums(
    db: AsyncSession, user_id: uuid.UUID, library_id: uuid.UUID, flt: Filter
) -> bool:
    """404 for an album the user neither owns nor has an active share of (the same answer as for
    one that does not exist). Returns whether all of them are the user's own."""
    own = True
    for album_id in flt.albums:
        access = await album_access(db, user_id, library_id, album_id)
        if access is None:
            raise api_error(404, "not_found", "No such album.")
        own = own and access.is_owner
    return own


def people_not_here() -> HTTPException:
    return api_error(
        422, "people_not_here", "People are for your own photos, not for somebody else's album."
    )


def tags_not_here() -> HTTPException:
    return api_error(
        422, "tags_not_here", "Tags are for your own photos, not for somebody else's album."
    )


async def prepare_filter(
    db: AsyncSession,
    user_id: uuid.UUID,
    library_id: uuid.UUID,
    flt: Filter,
    *,
    others: Sequence[uuid.UUID] = (),
    people: bool = True,
) -> Filter:
    """What every route does between the request and the query: checks the albums, looks up where
    the viewer's personal places are, and what is known about the people and the tags. ``people``:
    the operator has not switched them off. ``others``: the libraries that the viewer sees in the
    shared library (``LibraryRef.others``). People and tags find the viewer's own photos in it."""
    own = await check_albums(db, user_id, library_id, flt)
    if not flt.albums:
        flt = replace(flt, libraries=tuple(others))
    if flt.people and not own:
        raise people_not_here()
    if flt.tags and not own:
        raise tags_not_here()
    flt = replace(flt, people_here=people and own, tags_here=own)
    if flt.people and flt.people_here:
        state = await _people_state(db, library_id, flt.people)
        flt = replace(flt, people_state=state, people_here=state is not None)
    if flt.tags or flt.q:
        pattern = name_pattern(flt.q) if flt.q else None
        flt = replace(flt, tags_state=await tags.state_of(db, library_id, flt.tags, pattern))
    return await resolve_circles(db, library_id, flt)


async def _people_state(
    db: AsyncSession, library_id: uuid.UUID, people: tuple[uuid.UUID, ...]
) -> str | None:
    """Changes when one of them is found in another photo, or in one less. None: switched off."""
    pair = cast(Face.person_id, Text_) + cast(Face.asset_id, Text_)
    photos = (
        select(func.count(), func.sum(cast(func.hashtextextended(pair, 0), Numeric)).label("sum"))
        .where(
            Face.library_id == library_id,
            Face.person_id.in_(people),
            Face.forgotten_at.is_(None),
        )
        .subquery()
    )
    on = features.switched_on(features.PEOPLE, library_id)
    row = (await db.execute(select(on, photos))).one()
    return f"{row[1]}:{row[2]}" if row[0] else None
