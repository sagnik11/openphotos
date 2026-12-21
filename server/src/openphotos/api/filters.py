"""The request side of the shared filter model (OP-036; ``openphotos.library.filters``).

One set of fields for ``GET /api/assets`` (query string), ``POST /api/assets/query``,
``POST /api/timeline/index`` and ``POST /api/facets`` (JSON). Unknown fields are refused (422
``extra_forbidden``); every domain check has its own error ``type`` in the 422 body, listed in
server/README.md, "Filters and facets".
"""

import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    NaiveDatetime,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error
from openphotos.api.schemas import RequestModel
from openphotos.library.filters import MEDIA_KINDS, BBox, Filter, MediaKind, Orientation
from openphotos.sharing.access import album_access

MAX_VALUES = 100  # per list
MAX_ALBUMS = 50

Text = Annotated[str, StringConstraints(max_length=200)]
Year = Annotated[int, Field(ge=1, le=9998)]
MimeType = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=100)
]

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
    file_types: list[MimeType] = Field(default_factory=list, max_length=MAX_VALUES)
    orientations: list[Orientation] = Field(default_factory=list, max_length=4)
    uploaded_by: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_VALUES)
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
            file_types=tuple(dict.fromkeys(self.file_types)),
            orientations=tuple(dict.fromkeys(self.orientations)),
            uploaded_by=tuple(dict.fromkeys(self.uploaded_by)),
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
) -> None:
    """404 for an album the user neither owns nor has an active share of (the same answer as for
    one that does not exist)."""
    for album_id in flt.albums:
        if await album_access(db, user_id, library_id, album_id) is None:
            raise api_error(404, "not_found", "No such album.")
