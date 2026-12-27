"""The places of a library (OP-046): names, counts, visits, nearby places, personal places.

The list, its counts and visits are the viewer's own library; the facet of a shared album also
counts photos whose owner included their location (``filters.location_visible``). Names come from
the public gazetteer. The ``places`` table is shared by every user of the server, and a row
exists only because somebody has a photo there, so nothing may be answered from it on its own: a
name is taken from the gazetteer file, and from the table only for the place of a photo whose
location the viewer may know (``known_places``).

What a library's owner calls a place (``place_names``) and their personal places are read for that
library alone. Including locations in a share does not include them.
"""

import uuid
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Integer, case, cast, func, literal, select, union_all
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, PersonalPlace, Place, PlaceName
from openphotos.library import filters
from openphotos.library.filters import Circle, Filter
from openphotos.places.gazetteer import Gazetteer, Node, distance_km

MAX_PLACE_ID = 2**31 - 1
MAX_PERSONAL_PLACES = 50  # per library: each is a query of its own
VISIT_GAP = timedelta(days=7)  # a longer time without a photo starts another visit
MAX_VISITS = 100
NEARBY_KM = 50.0
MAX_NEARBY = 6

PlaceId = int | uuid.UUID  # a place of the gazetteer, or a personal place


def parse_place_id(value: str) -> PlaceId | None:
    """An id as the API writes it: a GeoNames number or the UUID of a personal place."""
    if value.isascii() and value.isdecimal():
        number = int(value) if len(value) <= 10 else 0
        return number if 0 < number <= MAX_PLACE_ID else None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


# --- Names ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlaceInfo:
    """A place of the gazetteer, as a row of ``places`` holds it."""

    id: int
    kind: str
    name: str
    country_code: str
    region_id: int | None
    country_id: int | None
    lat: float
    lon: float

    @classmethod
    def of(cls, row: Place) -> "PlaceInfo":
        return cls(
            id=row.id,
            kind=row.kind,
            name=row.name,
            country_code=row.country_code,
            region_id=row.region_id,
            country_id=row.country_id,
            lat=row.lat,
            lon=row.lon,
        )

    @property
    def parent_id(self) -> int | None:
        return self.region_id or self.country_id

    def columns(self) -> dict[str, Any]:
        return asdict(self)


def info_chain(gazetteer: Gazetteer, node: Node) -> Iterator[PlaceInfo]:
    """The place, then its region and its country."""
    lineage = gazetteer.lineage(node)
    for i, n in enumerate(lineage):
        above = {p.kind: p.id for p in lineage[i + 1 :]}
        yield PlaceInfo(
            id=n.id,
            kind=n.kind,
            name=n.name,
            country_code=n.country_code,
            region_id=above.get("region"),
            country_id=above.get("country"),
            lat=n.lat,
            lon=n.lon,
        )


async def known_places(
    db: AsyncSession, gazetteer: Gazetteer | None, ids: Iterable[int], own: Iterable[int] = ()
) -> dict[int, PlaceInfo]:
    """These places and everything that contains them, by id. Unknown ids are left out. ``own``
    are the places of photos whose location the viewer may know: those (only) are also looked for
    in the database, for a photo that was placed with another version of the gazetteer."""
    out: dict[int, PlaceInfo] = {}
    own = set(own)
    if gazetteer is not None:
        for place_id in own.union(ids):
            node = gazetteer.by_id(place_id) if place_id not in out else None
            if node is not None:
                out.update((i.id, i) for i in info_chain(gazetteer, node))
    missing = own - out.keys()
    while missing:  # the places, then what contains them
        rows = await db.scalars(select(Place).where(Place.id.in_(missing)))
        found = [PlaceInfo.of(p) for p in rows]
        out.update((i.id, i) for i in found)
        above = {a for i in found for a in (i.region_id, i.country_id) if a is not None}
        missing = above - out.keys()
        if not found:
            break
    return out


async def custom_names(db: AsyncSession, library_id: uuid.UUID) -> dict[int, str]:
    rows = await db.execute(
        select(PlaceName.place_id, PlaceName.name).where(PlaceName.library_id == library_id)
    )
    return {place_id: name for place_id, name in rows.tuples()}


# --- Personal places --------------------------------------------------------------------------


async def personal_places(db: AsyncSession, library_id: uuid.UUID) -> list[PersonalPlace]:
    found = await db.scalars(
        select(PersonalPlace)
        .where(PersonalPlace.library_id == library_id)
        .order_by(func.lower(PersonalPlace.name), PersonalPlace.id)
    )
    return list(found)


async def personal_place(
    db: AsyncSession, library_id: uuid.UUID, place_id: uuid.UUID
) -> PersonalPlace | None:
    return await db.scalar(
        select(PersonalPlace).where(
            PersonalPlace.id == place_id, PersonalPlace.library_id == library_id
        )
    )


def circle_of(place: PersonalPlace) -> Circle:
    return Circle(place.lat, place.lon, place.radius_m)


def holding(places: Iterable[PersonalPlace], lat: float, lon: float) -> list[PersonalPlace]:
    """The personal places a position is in."""
    return [p for p in places if distance_km(p.lat, p.lon, lat, lon) * 1000 <= p.radius_m]


async def resolve_circles(db: AsyncSession, library_id: uuid.UUID, flt: Filter) -> Filter:
    """The filter with the positions of its personal places. One that does not exist, or that is
    another library's, is dropped without a word: the filter then matches nothing for it."""
    if not flt.personal_places:
        return flt
    found = await db.scalars(
        select(PersonalPlace).where(
            PersonalPlace.library_id == library_id, PersonalPlace.id.in_(flt.personal_places)
        )
    )
    return replace(flt, circles=tuple(circle_of(p) for p in found))


# --- Counts -----------------------------------------------------------------------------------


@dataclass
class Stats:
    """The photos of a place."""

    count: int = 0
    first: datetime | None = None  # wall clock (``taken_at_sort``)
    last: datetime | None = None
    cover: uuid.UUID | None = None  # the newest photo

    def add(self, other: "Stats") -> None:
        self.count += other.count
        if other.first is not None and (self.first is None or other.first < self.first):
            self.first = other.first
        if other.last is not None and (self.last is None or other.last > self.last):
            self.last, self.cover = other.last, other.cover


@dataclass
class PlaceNode:
    """A place with the places in it that have photos."""

    info: PlaceInfo
    stats: Stats = field(default_factory=Stats)
    children: list["PlaceNode"] = field(default_factory=list)


def build_tree(infos: dict[int, PlaceInfo], stats: dict[int, Stats]) -> dict[int, PlaceNode]:
    """Every place of ``stats`` and what contains it, linked, by id. A region or country counts
    the photos of its cities and those that have only the region or the country."""
    nodes: dict[int, PlaceNode] = {}

    def node_of(info: PlaceInfo) -> PlaceNode:
        node = nodes.get(info.id)
        if node is None:
            node = nodes[info.id] = PlaceNode(info)
            parent = infos.get(info.parent_id or 0)
            if parent is not None:
                node_of(parent).children.append(node)
        return node

    for place_id, own in stats.items():
        info = infos.get(place_id)
        while info is not None:
            node_of(info).stats.add(own)
            info = infos.get(info.parent_id or 0)
    return nodes


def _photos(library_id: uuid.UUID, others: Sequence[uuid.UUID]) -> list[ColumnElement[bool]]:
    """The photos whose place the person may know."""
    return [*_in_scope(library_id, others), filters.location_visible(library_id)]


def _in_scope(library_id: uuid.UUID, others: Sequence[uuid.UUID]) -> list[ColumnElement[bool]]:
    return [
        filters.scope_condition(library_id, Filter(libraries=tuple(others))),
        *filters.base_conditions(library_id, Filter()),
    ]


async def place_stats(
    db: AsyncSession, library_id: uuid.UUID, others: Sequence[uuid.UUID] = ()
) -> dict[int, Stats]:
    """For each place that is the most specific one of a photo: those photos."""
    where = (*_photos(library_id, others), Asset.place_id.is_not(None))
    counted = await db.execute(
        select(
            Asset.place_id,
            func.count(),
            func.min(Asset.taken_at_sort),
            func.max(Asset.taken_at_sort),
        )
        .where(*where)
        .group_by(Asset.place_id)
    )
    out = {
        place: Stats(int(n), first, last)
        for place, n, first, last in counted.tuples()
        if place is not None
    }
    newest = await db.execute(
        select(Asset.place_id, Asset.id)
        .where(*where)
        .distinct(Asset.place_id)
        .order_by(Asset.place_id, Asset.taken_at_sort.desc(), Asset.id.desc())
    )
    for place, asset_id in newest.tuples():
        if place in out:
            out[place].cover = asset_id
    return out


@dataclass(frozen=True)
class Unplaced:
    no_location: int
    unnamed: int


async def unplaced(
    db: AsyncSession, library_id: uuid.UUID, others: Sequence[uuid.UUID] = ()
) -> Unplaced:
    """As the filters count them: a photo whose location is kept from the person has none."""
    row = (
        await db.execute(
            select(
                func.count().filter(filters.no_place(library_id)),
                func.count().filter(filters.unnamed_place(library_id)),
            )
            .select_from(Asset)
            .where(*_in_scope(library_id, others))
        )
    ).one()
    return Unplaced(int(row[0]), int(row[1]))


async def personal_stats(
    db: AsyncSession,
    library_id: uuid.UUID,
    places: Sequence[PersonalPlace],
    others: Sequence[uuid.UUID] = (),
) -> dict[uuid.UUID, Stats]:
    if not places:
        return {}
    newest = aggregate_order_by(Asset.id, Asset.taken_at_sort.desc(), Asset.id.desc())
    branches = [
        select(
            literal(i, Integer),
            func.count(Asset.id),
            func.min(Asset.taken_at_sort),
            func.max(Asset.taken_at_sort),
            func.array_agg(newest)[1],
        ).where(*_photos(library_id, others), filters.in_circle(circle_of(p)))
        for i, p in enumerate(places)
    ]
    rows = await db.execute(union_all(*branches))
    return {places[i].id: Stats(int(n), a, b, cover) for i, n, a, b, cover in rows}


async def personal_counts(
    db: AsyncSession,
    viewer_library: uuid.UUID,
    flt: Filter,
    places: Sequence[PersonalPlace],
) -> dict[uuid.UUID, int]:
    """For the facet: per personal place, the items in it that match the rest of the filter."""
    if not places:
        return {}
    selected = filters.facet_conditions(viewer_library, flt)
    where = [
        filters.scope_condition(viewer_library, flt),
        filters.location_visible(viewer_library),
        *filters.base_conditions(viewer_library, flt),
        *(condition for facet, condition in selected.items() if facet != "place"),
    ]
    branches = [
        select(literal(i, Integer), func.count(Asset.id)).where(
            *where, filters.in_circle(circle_of(p))
        )
        for i, p in enumerate(places)
    ]
    rows = await db.execute(union_all(*branches))
    return {places[i].id: int(n) for i, n in rows}


# --- One place --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Visit:
    first: datetime
    last: datetime
    count: int
    cover: uuid.UUID


@dataclass(frozen=True)
class Bounds:
    west: float  # greater than ``east`` when the photos lie across the antimeridian
    south: float
    east: float
    north: float


@dataclass(frozen=True)
class PlacePhotos:
    stats: Stats
    bounds: Bounds | None
    visits: list[Visit]  # newest first, at most ``MAX_VISITS``
    visit_count: int


async def place_photos(
    db: AsyncSession,
    library_id: uuid.UUID,
    place: int | Circle,
    others: Sequence[uuid.UUID] = (),
) -> PlacePhotos:
    here = filters.in_circle(place) if isinstance(place, Circle) else filters.in_places([place])
    where = (*_photos(library_id, others), filters.has_gps(library_id), here)
    lat, lon = Asset.gps_lat, Asset.gps_lon
    south, north, west, east, east_side, west_side = (
        await db.execute(
            select(
                func.min(lat),
                func.max(lat),
                func.min(lon),
                func.max(lon),
                func.min(lon).filter(lon >= 0),
                func.max(lon).filter(lon < 0),
            ).where(*where)
        )
    ).one()
    if south is None or north is None or west is None or east is None:
        return PlacePhotos(Stats(), None, [], 0)
    if (
        east_side is not None
        and west_side is not None
        and west_side + 360 - east_side < east - west
    ):  # narrower across the antimeridian (Fiji)
        west, east = east_side, west_side

    before = func.lag(Asset.taken_at_sort).over(order_by=(Asset.taken_at_sort, Asset.id))
    photos = (
        select(
            Asset.id.label("id"),
            Asset.taken_at_sort.label("at"),
            case((Asset.taken_at_sort - before > VISIT_GAP, 1), else_=0).label("starts"),
        )
        .where(*where)
        .subquery("photos")
    )
    p = photos.c
    numbered = select(
        p.id, p.at, func.sum(p.starts).over(order_by=(p.at, p.id)).label("visit")
    ).subquery("numbered")
    n = numbered.c
    rows = (
        await db.execute(
            select(
                func.min(n.at),
                func.max(n.at),
                func.count(),
                func.array_agg(aggregate_order_by(n.id, n.at.desc(), n.id.desc()))[1],
                cast(func.sum(func.count()).over(), Integer),
                func.count().over(),
                func.min(func.min(n.at)).over(),
            )
            .group_by(n.visit)
            .order_by(n.visit.desc())
            .limit(MAX_VISITS)
        )
    ).all()
    if not rows:  # the last photo went between the two statements
        return PlacePhotos(Stats(), None, [], 0)
    visits = [Visit(r[0], r[1], int(r[2]), r[3]) for r in rows]
    total, visit_count, first = rows[0][4], rows[0][5], rows[0][6]
    return PlacePhotos(
        Stats(total, first, visits[0].last, visits[0].cover),
        Bounds(west, south, east, north),
        visits,
        visit_count,
    )


def nearby(
    nodes: dict[int, PlaceNode], lat: float, lon: float, exclude: int | None
) -> list[tuple[float, PlaceNode]]:
    """The nearest cities with photos of the viewer, as (km, place)."""
    near = [
        (km, node)
        for node in nodes.values()
        if node.info.kind == "city"
        and node.info.id != exclude
        and (km := distance_km(lat, lon, node.info.lat, node.info.lon)) <= NEARBY_KM
    ]
    near.sort(key=lambda item: (item[0], item[1].info.id))
    return near[:MAX_NEARBY]
