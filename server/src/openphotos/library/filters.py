"""The one filter model (OP-036): the listing, the timeline index and the facet counts all compile
the same ``Filter`` to the same SQL, so a view, its scrubber and its counts always agree.

Logic (documented in server/README.md, "Filters and facets"): AND across facets, OR within a
facet. A facet is one filter control; the ``FACETS`` below name them, and ``facet_conditions``
returns one condition per facet that has a selection, so ``POST /api/facets`` can leave out the
facet it is counting (disjunctive faceting) while every other consumer ANDs them all.

Scope is not a facet: without albums the scope is the viewer's own library, with the photos of
the others while there is a shared library (``openphotos.sharing.library``); with albums (the
album facet) it is the members of those albums, wherever they live (a shared album's owner and
contributors). The caller has checked that the viewer may read each album.
"""

import json
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, get_args

from sqlalchemy import (
    ColumnElement,
    and_,
    case,
    exists,
    extract,
    false,
    func,
    not_,
    or_,
    select,
    union,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from openphotos.db.models import (
    Album,
    AlbumAsset,
    AlbumShare,
    Asset,
    AssetTag,
    Camera,
    Face,
    Library,
    Place,
)
from openphotos.db.session import SCAN_SETTINGS, SCANS_READY
from openphotos.library.pairs import displayed
from openphotos.library.tags import has_tag_like, tagged
from openphotos.places.gazetteer import EARTH_KM, KM_PER_DEGREE, lon_ranges, lon_reach
from openphotos.sharing.library import in_shared_library
from openphotos.sharing.location import location_granted

Sort = Literal[
    "taken-desc",
    "taken-asc",
    "uploaded-desc",
    "uploaded-asc",
    "name-asc",
    "name-desc",
    "size-desc",
    "size-asc",
]
SORTS: tuple[str, ...] = get_args(Sort)
DEFAULT_SORT: Sort = "taken-desc"

MediaKind = Literal["photo", "video", "raw", "screenshot"]
MEDIA_KINDS: tuple[str, ...] = get_args(MediaKind)
Orientation = Literal["landscape", "portrait", "square", "panorama"]
ORIENTATIONS: tuple[str, ...] = get_args(Orientation)

# Every facet, in the order the response lists them.
FACETS = (
    "date",
    "kind",
    "cameraMake",
    "cameraModel",
    "lens",
    "location",
    "place",
    "fileType",
    "orientation",
    "favorite",
    "album",
    "uploadedBy",
    "people",
    "tags",
)

# Shapes, in integer percent, so the predicates stay integer arithmetic on the dimension columns.
SQUARE_TOLERANCE = 2  # within 2 % of equal sides
PANORAMA_RATIO_X10 = 25  # the long side is at least 2.5 times the short one

# Names start with these (case-insensitive) for ``screenshot``: what phones and desktops call the
# files they write. The metadata has no screenshot flag to read.
SCREENSHOT_PREFIXES = ("screenshot", "screen_shot", "bildschirmfoto", "capture d%cran")
SCREENSHOT_INITIALS = tuple(c for p in SCREENSHOT_PREFIXES for c in (p[0], p[0].upper()))


@dataclass(frozen=True)
class BBox:
    """A map rectangle. ``west`` greater than ``east`` crosses the antimeridian."""

    west: float
    south: float
    east: float
    north: float


@dataclass(frozen=True)
class Circle:
    """A personal place on the map."""

    lat: float
    lon: float
    radius_m: int


@dataclass(frozen=True)
class Filter:
    """What to list. Every field narrows; the default lists the viewer's whole library."""

    favorite: bool = False
    albums: tuple[uuid.UUID, ...] = ()
    # Substring of the file name, or of a tag the viewer gave the photo. Case-insensitive.
    q: str | None = None
    # The RAW of a RAW+JPEG pair is normally left out (the JPEG shows the pair).
    include_raw_pairs: bool = False
    # Date: ``taken_from`` inclusive and ``taken_to`` exclusive on the timeline key (wall clock),
    # AND any of ``years`` / ``months`` (OR together), AND ``on_this_day``.
    taken_from: datetime | None = None
    taken_to: datetime | None = None
    years: tuple[int, ...] = ()
    months: tuple[str, ...] = ()  # "YYYY-MM"
    on_this_day: str | None = None  # "MM-DD"
    kinds: tuple[str, ...] = ()
    camera_makes: tuple[str, ...] = ()
    camera_models: tuple[str, ...] = ()
    lenses: tuple[str, ...] = ()
    has_location: bool | None = None
    bbox: BBox | None = None
    # Place (OP-046), OR together: gazetteer ids (a region or country takes all of it), the
    # viewer's personal places, no location at all, and a location without a named place.
    places: tuple[int, ...] = ()
    personal_places: tuple[uuid.UUID, ...] = ()
    place_none: bool = False
    place_unnamed: bool = False
    # Where ``personal_places`` are: ``openphotos.library.places.resolve_circles`` fills it in.
    circles: tuple[Circle, ...] = ()
    file_types: tuple[str, ...] = ()  # stored MIME types, lowercase
    orientations: tuple[str, ...] = ()
    uploaded_by: tuple[uuid.UUID, ...] = ()
    # Ids of people of the viewer's own library, any of them or all together in one photo.
    people: tuple[uuid.UUID, ...] = ()
    people_all: bool = False
    # Filled in by ``api.filters.prepare_filter``. False: people is switched off, or the scope has
    # somebody else's album in it, where nothing about people is shown.
    people_here: bool = True
    # Which photos the people are in, as a number: who is in a photo changes without a change in
    # the library's sequence.
    people_state: str | None = None
    # Ids of the viewer's own tags, any of them or all on one photo. ``tags_here`` and
    # ``tags_state`` are like those of the people; the state is also for ``q``.
    tags: tuple[uuid.UUID, ...] = ()
    tags_all: bool = False
    tags_here: bool = True
    tags_state: str | None = None
    # The libraries of others in the shared library, for a scope without albums. Filled in by
    # ``prepare_filter``; without it only the viewer's own library is listed. It is there for the
    # planner and the ETag: what may be seen is asked again in the statement (``scope_condition``).
    libraries: tuple[uuid.UUID, ...] = ()

    @property
    def album_id(self) -> uuid.UUID | None:
        """The single album, for callers that scope to one."""
        return self.albums[0] if len(self.albums) == 1 else None

    def canonical(self) -> str:
        """A stable text form (sets sorted, text folded) for the ETag."""
        box = self.bbox
        return json.dumps(
            [
                self.favorite,
                sorted(str(a) for a in self.albums),
                (self.q or "").lower() or None,
                self.include_raw_pairs,
                self.taken_from.isoformat() if self.taken_from else None,
                self.taken_to.isoformat() if self.taken_to else None,
                sorted(self.years),
                sorted(self.months),
                self.on_this_day,
                sorted(self.kinds),
                sorted(self.camera_makes),
                sorted(self.camera_models),
                sorted(self.lenses),
                self.has_location,
                [box.west, box.south, box.east, box.north] if box else None,
                sorted(self.places),
                sorted(str(p) for p in self.personal_places),
                [self.place_none, self.place_unnamed],
                sorted([c.lat, c.lon, c.radius_m] for c in self.circles),
                sorted(self.file_types),
                sorted(self.orientations),
                sorted(str(u) for u in self.uploaded_by),
                sorted(str(p) for p in self.people),
                [self.people_all, self.people_here, self.people_state],
                sorted(str(t) for t in self.tags),
                [self.tags_all, self.tags_here, self.tags_state],
                sorted(str(i) for i in self.libraries),
            ],
            separators=(",", ":"),
        )


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def name_pattern(text: str) -> str:
    """The text anywhere in a name, for ``ILIKE`` with a backslash as the escape."""
    return f"%{_like_escape(text)}%"


# --- Facet conditions -------------------------------------------------------------------------


def _month_range(month: str) -> tuple[datetime, datetime]:
    year, mon = int(month[:4]), int(month[5:7])
    nxt = datetime(year + (mon == 12), mon % 12 + 1, 1)
    return datetime(year, mon, 1), nxt


def date_condition(flt: Filter) -> ColumnElement[bool] | None:
    parts: list[ColumnElement[bool]] = []
    if flt.taken_from is not None:
        parts.append(Asset.taken_at_sort >= flt.taken_from)
    if flt.taken_to is not None:
        parts.append(Asset.taken_at_sort < flt.taken_to)
    spans = [(datetime(y, 1, 1), datetime(y + 1, 1, 1)) for y in sorted(set(flt.years))]
    spans += [_month_range(m) for m in sorted(set(flt.months))]
    if spans:
        # Ranges on the key, so ``ix_assets_timeline`` serves them.
        parts.append(
            or_(*(and_(Asset.taken_at_sort >= a, Asset.taken_at_sort < b) for a, b in spans))
        )
    if flt.on_this_day:
        month, day = int(flt.on_this_day[:2]), int(flt.on_this_day[3:5])
        parts.append(extract("month", Asset.taken_at_sort) == month)
        parts.append(extract("day", Asset.taken_at_sort) == day)
    return and_(*parts) if parts else None


def has_raw() -> ColumnElement[bool]:
    """The item is a RAW, or is the JPEG of a pair whose RAW is live."""
    partner = aliased(Asset, name="kind_partner")
    return or_(
        Asset.is_raw.is_(True),
        case(
            (Asset.paired_with.is_(None), false()),
            else_=exists().where(
                partner.id == Asset.paired_with,
                partner.is_raw.is_(True),
                partner.trashed_at.is_(None),
            ),
        ),
    )


def is_screenshot() -> ColumnElement[bool]:
    # ILIKE is slow (about a microsecond a row in a UTF-8 locale), so the first letter, which
    # almost every name fails, goes first: the test is evaluated in this order.
    return and_(
        Asset.kind == "photo",
        func.left(Asset.file_name, 1).in_(SCREENSHOT_INITIALS),
        or_(*(Asset.file_name.ilike(f"{p}%", escape="\\") for p in SCREENSHOT_PREFIXES)),
    )


def kind_test(kind: str) -> ColumnElement[bool]:
    if kind == "raw":
        return has_raw()
    if kind == "screenshot":
        return is_screenshot()
    return Asset.kind == kind


def orientation_test(name: str) -> ColumnElement[bool]:
    w, h = Asset.width, Asset.height
    known = and_(w > 0, h > 0)
    if name == "landscape":
        return and_(known, w * 100 > h * (100 + SQUARE_TOLERANCE))
    if name == "portrait":
        return and_(known, h * 100 > w * (100 + SQUARE_TOLERANCE))
    if name == "square":
        return and_(
            known,
            w * 100 <= h * (100 + SQUARE_TOLERANCE),
            h * 100 <= w * (100 + SQUARE_TOLERANCE),
        )
    return and_(  # panorama
        known,
        or_(w * 10 >= h * PANORAMA_RATIO_X10, h * 10 >= w * PANORAMA_RATIO_X10),
    )


def location_visible(viewer_library: uuid.UUID) -> ColumnElement[bool]:
    """May the viewer know where this photo was taken (07-map-and-places.md section 8)? Their own
    photo, or one of somebody else that comes with it (``sharing.location``). The one rule for
    every filter, facet and count that reads a place: coordinates, and anything derived
    from them. A photo it does not hold for is treated as one with no location, whether it has one
    or not, so no combination of filters tells the two apart. Changing the rule needs a new
    ``timeline.LOCATION_RULE``."""
    return or_(Asset.library_id == viewer_library, location_granted(viewer_library))


def has_gps(viewer_library: uuid.UUID) -> ColumnElement[bool]:
    """The photo has a location the viewer may know of. Never null."""
    return and_(
        location_visible(viewer_library), Asset.gps_lat.is_not(None), Asset.gps_lon.is_not(None)
    )


def location_condition(viewer_library: uuid.UUID, flt: Filter) -> ColumnElement[bool] | None:
    parts: list[ColumnElement[bool]] = []
    if flt.has_location is True:
        parts.append(has_gps(viewer_library))
    elif flt.has_location is False:
        parts.append(not_(has_gps(viewer_library)))
    if flt.bbox is not None:
        b = flt.bbox
        lon = (
            and_(Asset.gps_lon >= b.west, Asset.gps_lon <= b.east)
            if b.west <= b.east
            else or_(Asset.gps_lon >= b.west, Asset.gps_lon <= b.east)
        )
        parts.append(
            and_(
                location_visible(viewer_library),
                Asset.gps_lat >= b.south,
                Asset.gps_lat <= b.north,
                lon,
            )
        )
    return and_(*parts) if parts else None


def in_circle(circle: Circle) -> ColumnElement[bool]:
    """The position is within the circle: a box first (``ix_assets_gps`` serves it), then the
    great-circle distance, compared as sin^2 of half the angle to save the arcsine."""
    km = circle.radius_m / 1000
    lat, lon = Asset.gps_lat, Asset.gps_lon
    reach = km / KM_PER_DEGREE
    ranges = lon_ranges(circle.lon, lon_reach(circle.lat, km))
    half = func.power(func.sin(func.radians(lat - circle.lat) / 2), 2) + func.cos(
        func.radians(lat)
    ) * math.cos(math.radians(circle.lat)) * func.power(
        func.sin(func.radians(lon - circle.lon) / 2), 2
    )
    return and_(
        lat.between(circle.lat - reach, circle.lat + reach),
        or_(*(lon.between(west, east) for west, east in ranges)),
        half <= math.sin(km / EARTH_KM / 2) ** 2,
    )


def in_places(place_ids: Sequence[int]) -> ColumnElement[bool]:
    """In one of these places of the gazetteer, or in a place they contain."""
    ids = sorted(set(place_ids))
    return Asset.place_id.in_(
        select(Place.id).where(
            or_(Place.id.in_(ids), Place.region_id.in_(ids), Place.country_id.in_(ids))
        )
    )


def no_place(viewer_library: uuid.UUID) -> ColumnElement[bool]:
    """No location the viewer may know of: exactly ``hasLocation: false``. A photo whose location
    is withheld is in here with those that have none, so nothing tells which it is."""
    return not_(has_gps(viewer_library))


def unnamed_place(viewer_library: uuid.UUID) -> ColumnElement[bool]:
    """A location that has no place: open sea, far from anywhere, or not looked up yet."""
    return and_(has_gps(viewer_library), Asset.place_id.is_(None))


def place_condition(viewer_library: uuid.UUID, flt: Filter) -> ColumnElement[bool] | None:
    somewhere: list[ColumnElement[bool]] = [in_circle(c) for c in flt.circles]
    if flt.places:
        somewhere.append(in_places(flt.places))
    if flt.place_unnamed:
        somewhere.append(unnamed_place(viewer_library))
    parts: list[ColumnElement[bool]] = []
    if somewhere:
        parts.append(and_(location_visible(viewer_library), or_(*somewhere)))
    if flt.place_none:
        parts.append(no_place(viewer_library))
    if not parts:
        # A personal place that does not exist (or is somebody else's) matches nothing.
        return false() if flt.personal_places else None
    return or_(*parts)


def _camera_in(column: InstrumentedAttribute[str], values: tuple[str, ...]) -> ColumnElement[bool]:
    return Asset.camera_id.in_(select(Camera.id).where(column.in_(list(values))))


def people_condition(viewer_library: uuid.UUID, flt: Filter) -> ColumnElement[bool]:
    """The people are in the photo. Faces and people are always the viewer's own: a face in
    somebody else's photo is never in ``faces`` with this library."""
    ids = sorted(set(flt.people))
    if not flt.people_here:
        return false()
    photos = select(Face.asset_id).where(
        Face.library_id == viewer_library,
        Face.person_id.in_(ids),
        Face.forgotten_at.is_(None),
    )
    if flt.people_all and len(ids) > 1:
        photos = photos.group_by(Face.asset_id).having(
            func.count(Face.person_id.distinct()) == len(ids)
        )
    return and_(Asset.library_id == viewer_library, Asset.id.in_(photos))


def tags_condition(viewer_library: uuid.UUID, flt: Filter) -> ColumnElement[bool]:
    """The tags are on the photo. Only ever a photo of the viewer: nobody tags those of others."""
    ids = sorted(set(flt.tags))
    if not flt.tags_here:
        return false()
    on = tagged(viewer_library, AssetTag.tag_id.in_(ids))
    photos = select(on.c.asset_id)
    if flt.tags_all and len(ids) > 1:
        photos = photos.group_by(on.c.asset_id).having(func.count() == len(ids))
    return and_(Asset.library_id == viewer_library, Asset.id.in_(photos))


def facet_conditions(viewer_library: uuid.UUID, flt: Filter) -> dict[str, ColumnElement[bool]]:
    """One condition per facet that has a selection (OR within the facet). The album facet is
    the scope, not a condition: see ``scope_condition``."""
    out: dict[str, ColumnElement[bool]] = {}
    date = date_condition(flt)
    if date is not None:
        out["date"] = date
    if flt.kinds:
        out["kind"] = or_(*(kind_test(k) for k in sorted(set(flt.kinds))))
    if flt.camera_makes:
        out["cameraMake"] = _camera_in(Camera.make, flt.camera_makes)
    if flt.camera_models:
        out["cameraModel"] = _camera_in(Camera.model, flt.camera_models)
    if flt.lenses:
        out["lens"] = _camera_in(Camera.lens, flt.lenses)
    location = location_condition(viewer_library, flt)
    if location is not None:
        out["location"] = location
    place = place_condition(viewer_library, flt)
    if place is not None:
        out["place"] = place
    if flt.file_types:
        out["fileType"] = Asset.mime.in_(sorted(set(flt.file_types)))
    if flt.orientations:
        out["orientation"] = or_(*(orientation_test(o) for o in sorted(set(flt.orientations))))
    if flt.favorite:
        out["favorite"] = and_(Asset.favorite.is_(True), Asset.library_id == viewer_library)
    if flt.uploaded_by:
        out["uploadedBy"] = Asset.uploaded_by.in_(sorted(set(flt.uploaded_by)))
    if flt.people:
        out["people"] = people_condition(viewer_library, flt)
    if flt.tags:
        out["tags"] = tags_condition(viewer_library, flt)
    return out


def album_members(album_id: uuid.UUID) -> ColumnElement[bool]:
    """The assets of an album, wherever they live (the album's library, or a recipient's: a
    contributor adds assets of their own). Same set as ``pairs.album_scope``, written as a
    semi-join on the album's few thousand ids at most (an asset, or the other file of its
    RAW+JPEG pair, is a member) rather than a membership test per asset of the library."""
    partner = aliased(Asset, name="member_partner")
    members = union(
        select(AlbumAsset.asset_id).where(AlbumAsset.album_id == album_id),
        select(partner.id)
        .join(AlbumAsset, AlbumAsset.asset_id == partner.paired_with)
        .where(AlbumAsset.album_id == album_id),
    )
    recipients = (
        select(Library.id)
        .join(AlbumShare, AlbumShare.user_id == Library.owner_id)
        .where(AlbumShare.album_id == album_id)
    )
    libraries = union_all(select(Album.library_id).where(Album.id == album_id), recipients)
    return and_(Asset.library_id.in_(libraries), Asset.id.in_(members))


def scope_condition(viewer_library: uuid.UUID, flt: Filter) -> ColumnElement[bool]:
    """The viewer's library and what they see of the shared one, or the members of the selected
    albums (one of them: OR)."""
    if flt.albums:
        return or_(*(album_members(a) for a in dict.fromkeys(flt.albums)))
    own = Asset.library_id == viewer_library
    if not flt.libraries:
        return own
    return and_(
        Asset.library_id.in_([viewer_library, *flt.libraries]),
        or_(own, in_shared_library(viewer_library=viewer_library)),
    )


def base_conditions(viewer_library: uuid.UUID, flt: Filter) -> list[ColumnElement[bool]]:
    """What is never listed or counted, and the search by name: not facets."""
    where: list[ColumnElement[bool]] = [
        Asset.trashed_at.is_(None),
        # Purge applies to trashed assets only, so this is implied; it is said explicitly
        # because an asset marked for purge must never be listed, whatever changes later.
        Asset.purge_requested_at.is_(None),
    ]
    if not flt.include_raw_pairs:
        where.append(displayed())
    if flt.q:
        pattern = name_pattern(flt.q)
        named = Asset.file_name.ilike(pattern, escape="\\")
        where.append(or_(named, has_tag_like(viewer_library, pattern)) if flt.tags_here else named)
    return where


def conditions(viewer_library: uuid.UUID, flt: Filter) -> list[ColumnElement[bool]]:
    """Every condition of the filter, for a listing. Favorites are always the viewer's own: a
    recipient never sees or filters on the owner's favorite flags."""
    return [
        scope_condition(viewer_library, flt),
        *base_conditions(viewer_library, flt),
        *facet_conditions(viewer_library, flt).values(),
    ]


async def no_jit(db: AsyncSession) -> None:
    """``SCAN_SETTINGS`` for the current transaction, unless the connection has them already (the
    API's do: ``db.session.api_engine``).

    ``jit``: these statements are cheap per row but their estimated cost is high (they scan a
    library), which makes Postgres JIT-compile them: about 0.6 s at 100 000 assets, more than the
    query itself. ``work_mem``: room for the facet statement's row set (100 000 narrow rows), so
    it stays in memory instead of spilling to a temp file. ``plan_cache_mode``: a driver that
    prepares a statement after a few calls makes Postgres reuse a generic plan, which cannot see
    the dates or ids in it: a year of 14 000 rows planned like a whole library."""
    if (await db.connection()).info.get(SCANS_READY):
        return
    await db.execute(select(*(func.set_config(k, v, True) for k, v in SCAN_SETTINGS.items())))


# --- Sort -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SortSpec:
    name: str
    key: Callable[[], Any]  # the primary key expression; ``Asset.id`` breaks ties
    descending: bool
    kind: Literal["taken", "uploaded", "name", "size"]

    def order_by(self) -> list[ColumnElement]:
        primary = self.key()
        if self.descending:
            return [primary.desc(), Asset.id.desc()]
        return [primary.asc(), Asset.id.asc()]


def _spec(name: str) -> SortSpec:
    field, _, direction = name.partition("-")
    keys: dict[str, Callable[[], Any]] = {
        "taken": lambda: Asset.taken_at_sort,
        "uploaded": lambda: Asset.uploaded_at,
        "name": lambda: func.lower(Asset.file_name),
        "size": lambda: Asset.bytes,
    }
    return SortSpec(name, keys[field], direction == "desc", field)  # type: ignore[arg-type]


SORT_SPECS = {name: _spec(name) for name in SORTS}


def sort_spec(sort: str) -> SortSpec:
    return SORT_SPECS[sort]


__all__ = [
    "DEFAULT_SORT",
    "FACETS",
    "MEDIA_KINDS",
    "ORIENTATIONS",
    "SORTS",
    "BBox",
    "Circle",
    "Filter",
    "MediaKind",
    "Orientation",
    "Sort",
    "SortSpec",
    "base_conditions",
    "conditions",
    "facet_conditions",
    "has_gps",
    "kind_test",
    "location_visible",
    "name_pattern",
    "no_jit",
    "orientation_test",
    "scope_condition",
    "sort_spec",
]
