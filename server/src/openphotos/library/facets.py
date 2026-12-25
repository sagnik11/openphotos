"""Facet counts (OP-036): for the current filter, how many items each value of each facet would
give, with that facet's own selection left out (disjunctive faceting). Selecting any listed value
yields exactly its count: that is what the tests check against the listing.

How it is computed, in one statement and one pass over the viewer's rows (the database may be far
away, so the names of cameras, uploaders and places and the sync token come with the counts):

1. A materialised CTE ``r`` holds one narrow row per listed item (the scope and the never-listed
   rules of ``filters.base_conditions`` applied) with its facet values (year, month, kind,
   camera, MIME type, orientation, ...) and ``miss``, a bit set naming the facets whose selection
   the item does not satisfy. A facet that has no selection never sets its bit.
2. A facet's counts are taken over the rows with ``miss`` 0 or only that facet's bit: every other
   facet is satisfied, the facet's own is ignored. The total is ``miss = 0``.
3. Counts that are plain flags (kind, orientation, location, favorite) come from one aggregate
   row; the grouped ones (months, MIME types, cameras, uploaders) are ``GROUP BY`` branches of a
   ``UNION ALL`` over ``r``.

The place facet is a tree (country, region, city) built from the counts per place. Items whose
location the viewer may not know (another person's file in a shared album,
``filters.location_visible``) count under ``none``, with those that have no location, and nowhere
else. Personal places are circles, counted by a statement of their own when the viewer has any.

People are counted by a join of ``r`` with the viewer's own faces; if there are any, one more
statement reads who they are. Tags are counted by a join with what the viewer has tagged.

The albums facet is a membership join of its own (an item is in an album through itself or its
RAW+JPEG partner), over the other facets' conditions.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Integer,
    Text,
    and_,
    case,
    cast,
    func,
    literal,
    null,
    select,
    union,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.schemas import ApiModel
from openphotos.db.models import (
    Album,
    AlbumAsset,
    Asset,
    Camera,
    Face,
    Person,
    PersonalPlace,
    PlaceName,
    Tag,
    User,
)
from openphotos.library import filters
from openphotos.library.filters import Filter
from openphotos.library.listing import seq_of
from openphotos.library.people import people as listed_people
from openphotos.library.places import (
    PlaceInfo,
    PlaceNode,
    Stats,
    build_tree,
    known_places,
    personal_counts,
    personal_places,
)
from openphotos.library.tags import tagged
from openphotos.ml import features
from openphotos.places.gazetteer import Gazetteer
from openphotos.sharing.access import visible_album_ids

# The facets that live in the row CTE, each with a bit in ``miss``.
_CTE_FACETS = tuple(f for f in filters.FACETS if f != "album")
BIT = {name: 1 << i for i, name in enumerate(_CTE_FACETS)}


class CountedValue(ApiModel):
    value: str
    count: int


class ModelCount(ApiModel):
    make: str
    value: str  # the model
    count: int


class MonthCount(ApiModel):
    month: str  # YYYY-MM
    count: int


class YearCount(ApiModel):
    year: int
    count: int
    months: list[MonthCount]


class LocationCounts(ApiModel):
    with_location: int
    without_location: int


class CityCount(ApiModel):
    id: str  # what ``placeIds`` takes
    name: str
    custom_name: str | None  # what the viewer calls it
    count: int


class RegionCount(CityCount):
    cities: list[CityCount]


class CountryCount(CityCount):
    country_code: str
    regions: list[RegionCount]
    cities: list[CityCount]  # those in no region (Singapore)


class PersonalPlaceCount(ApiModel):
    id: str
    name: str
    count: int


class PlaceFacet(ApiModel):
    # A region or a country counts everything in it, also photos without a city or a region.
    countries: list[CountryCount]
    personal: list[PersonalPlaceCount]
    none: int  # ``placeIds: ["none"]``: no location
    unnamed: int  # ``placeIds: ["unnamed"]``: a location, but no named place there


class AlbumCount(ApiModel):
    id: uuid.UUID
    name: str
    count: int
    own: bool  # in the viewer's library; false for an album shared with them


class UserCount(ApiModel):
    id: uuid.UUID
    name: str
    count: int


class PersonCount(ApiModel):
    id: uuid.UUID
    name: str | None  # null: a group nobody has named
    count: int
    cover_face_id: uuid.UUID | None


class TagCount(ApiModel):
    id: uuid.UUID
    name: str
    count: int


class DateFacet(ApiModel):
    years: list[YearCount]  # newest year first, months newest first


class FacetCounts(ApiModel):
    date: DateFacet
    kind: list[CountedValue]
    camera_make: list[CountedValue]
    camera_model: list[ModelCount]
    lens: list[CountedValue]
    location: LocationCounts
    place: PlaceFacet
    file_type: list[CountedValue]
    orientation: list[CountedValue]
    favorite: int
    album: list[AlbumCount]
    uploaded_by: list[UserCount]
    # The viewer's own, without hidden ones; empty in somebody else's album, or when it is off.
    people: list[PersonCount]
    # The viewer's own that have items; empty in somebody else's album.
    tags: list[TagCount]


@dataclass
class Facets:
    total: int
    counts: FacetCounts
    sync_token: int


def _miss(viewer: uuid.UUID, flt: Filter) -> tuple[ColumnElement[int], set[str]]:
    selected = filters.facet_conditions(viewer, flt)
    parts = [case((cond, 0), else_=BIT[name]) for name, cond in selected.items()]
    if not parts:
        return literal(0, Integer), set()
    total = parts[0]
    for part in parts[1:]:
        total = total + part
    return cast(total, Integer), set(selected)


def _statement(viewer: uuid.UUID, flt: Filter):
    miss, _ = _miss(viewer, flt)
    taken = Asset.taken_at_sort
    r = (
        select(
            miss.label("miss"),
            func.date_trunc("month", taken).label("ym"),  # year and month of the groups, later
            (Asset.kind == "video").label("video"),  # a kind is photo or video
            filters.has_raw().label("raw"),
            filters.is_screenshot().label("shot"),
            Asset.camera_id.label("camera"),
            filters.has_gps(viewer).label("gps"),
            # Of rows whose location the viewer may know; the others are ``nowhere``.
            case((filters.location_visible(viewer), Asset.place_id)).label("place"),
            filters.no_place(viewer).label("nowhere"),
            filters.unnamed_place(viewer).label("unnamed"),
            Asset.mime.label("mime"),
            filters.orientation_test("landscape").label("landscape"),
            filters.orientation_test("portrait").label("portrait"),
            filters.orientation_test("square").label("square"),
            filters.orientation_test("panorama").label("panorama"),
            and_(Asset.favorite.is_(True), Asset.library_id == viewer).label("fav"),
            Asset.uploaded_by.label("uploader"),
            *([Asset.id.label("id")] if flt.people_here or flt.tags_here else []),
        )
        .where(filters.scope_condition(viewer, flt), *filters.base_conditions(viewer, flt))
        .cte("r")
    )
    c = r.c
    # The flag counts are taken from a few hundred groups, not from 100 000 rows: one hash
    # aggregate over the flag columns, then sums of those counts.
    flag_cols = [
        c.miss, c.video, c.raw, c.shot, c.landscape, c.portrait, c.square, c.panorama,
        c.gps, c.nowhere, c.unnamed, c.fav,
    ]  # fmt: skip
    g = select(*flag_cols, func.count().label("n")).group_by(*flag_cols).cte("g")
    k = g.c

    def counted(facet: str, *extra: ColumnElement[bool]):
        """Rows that satisfy every facet but ``facet`` (and ``extra``)."""
        return cast(
            func.coalesce(func.sum(k.n).filter(and_(k.miss.in_((0, BIT[facet])), *extra)), 0),
            Integer,
        )

    flags: dict[tuple[str, str], ColumnElement[int]] = {
        ("kind", "photo"): counted("kind", k.video.is_(False)),
        ("kind", "video"): counted("kind", k.video.is_(True)),
        ("kind", "raw"): counted("kind", k.raw.is_(True)),
        ("kind", "screenshot"): counted("kind", k.shot.is_(True)),
        ("orientation", "landscape"): counted("orientation", k.landscape.is_(True)),
        ("orientation", "portrait"): counted("orientation", k.portrait.is_(True)),
        ("orientation", "square"): counted("orientation", k.square.is_(True)),
        ("orientation", "panorama"): counted("orientation", k.panorama.is_(True)),
        ("location", "with"): counted("location", k.gps.is_(True)),
        ("location", "without"): counted("location", k.gps.is_(False)),
        ("place", "none"): counted("place", k.nowhere.is_(True)),
        ("place", "unnamed"): counted("place", k.unnamed.is_(True)),
        ("favorite", ""): counted("favorite", k.fav.is_(True)),
        ("total", ""): cast(func.coalesce(func.sum(k.n).filter(k.miss == 0), 0), Integer),
    }
    names = list(flags)
    s = select(*(expr.label(f"f{i}") for i, expr in enumerate(flags.values()))).cte("s")

    nothing = cast(null(), Text)
    branches = [
        select(literal(facet), literal(value), nothing, s.c[f"f{i}"])
        for i, (facet, value) in enumerate(names)
    ]
    # Each grouped facet is one pass over ``r`` into a small table; the text casts for the union
    # are done on the few groups, not on 100 000 rows.
    month = (
        select(c.ym, func.count().label("n"))
        .where(c.miss.in_((0, BIT["date"])))
        .group_by(c.ym)
        .cte("month")
    )
    branches.append(
        select(
            literal("month"),
            cast(cast(func.date_part("year", month.c.ym), Integer), Text),
            cast(cast(func.date_part("month", month.c.ym), Integer), Text),
            month.c.n,
        )
    )
    branches.append(
        select(literal("fileType"), c.mime, nothing, func.count())
        .where(c.miss.in_((0, BIT["fileType"])))
        .group_by(c.mime)
    )
    place = (
        select(c.place, func.count().label("n"))
        .where(c.miss.in_((0, BIT["place"])), c.place.is_not(None))
        .group_by(c.place)
        .cte("place")
    )
    branches.append(select(literal("placeId"), cast(place.c.place, Text), nothing, place.c.n))
    # The three camera facets share one pass: a count per camera for each of them.
    cam = (
        select(
            c.camera,
            *(
                func.count().filter(c.miss.in_((0, BIT[f]))).label(f"n_{f}")
                for f in ("cameraMake", "cameraModel", "lens")
            ),
        )
        .where(c.camera.is_not(None))
        .group_by(c.camera)
        .cte("cam")
    )
    for facet, value, more in (
        ("cameraMake", Camera.make, nothing),
        ("cameraModel", Camera.make, Camera.model),
        ("lens", Camera.lens, nothing),
    ):
        n = cam.c[f"n_{facet}"]
        branches.append(
            select(literal(facet), value, more, n)
            .join_from(cam, Camera, Camera.id == cam.c.camera)
            .where(n > 0)
        )
    uploader = (
        select(c.uploader, func.count().label("n"))
        .where(c.miss.in_((0, BIT["uploadedBy"])), c.uploader.is_not(None))
        .group_by(c.uploader)
        .cte("uploader")
    )
    branches.append(
        select(
            literal("uploadedBy"),
            cast(uploader.c.uploader, Text),
            User.display_name,
            uploader.c.n,
        ).join_from(uploader, User, User.id == uploader.c.uploader)
    )
    if flt.people_here:
        branches.append(
            select(literal("people"), cast(Person.id, Text), nothing, func.count(c.id.distinct()))
            .select_from(Face)
            .join(r, r.c.id == Face.asset_id)
            .join(Person, Person.id == Face.person_id)
            .where(
                c.miss.in_((0, BIT["people"])),
                Face.library_id == viewer,
                Face.forgotten_at.is_(None),
                Person.library_id == viewer,
                Person.hidden.is_(False),
                features.switched_on(features.PEOPLE, viewer),
            )
            .group_by(Person.id)
        )
    if flt.tags_here:
        on = tagged(viewer)
        branches.append(
            select(literal("tags"), cast(Tag.id, Text), Tag.name, func.count())
            .select_from(on)
            .join(r, r.c.id == on.c.asset_id)
            .join(Tag, Tag.id == on.c.tag_id)
            .where(c.miss.in_((0, BIT["tags"])))
            .group_by(Tag.id)
        )
        if flt.tags:  # a selected one that no item has now still appears
            branches.append(
                select(literal("tags"), cast(Tag.id, Text), Tag.name, literal(0)).where(
                    Tag.library_id == viewer, Tag.id.in_(flt.tags)
                )
            )
    # What the answer needs besides counts, all as of the same moment.
    branches.append(
        select(
            literal("placeName"), cast(PlaceName.place_id, Text), PlaceName.name, literal(0)
        ).where(PlaceName.library_id == viewer)
    )
    branches.append(
        select(literal("personalPlaces"), nothing, nothing, func.count())
        .select_from(PersonalPlace)
        .where(PersonalPlace.library_id == viewer)
    )
    branches.append(select(literal("seq"), nothing, nothing, func.coalesce(seq_of(viewer), 0)))
    return union_all(*branches)


def _album_statement(viewer: uuid.UUID, user_id: uuid.UUID, flt: Filter):
    """Per visible album, its members that satisfy every other facet (and the search text)."""
    where = [
        *filters.base_conditions(viewer, flt),
        *filters.facet_conditions(viewer, flt).values(),
    ]
    visible = visible_album_ids(user_id)
    direct = (
        select(AlbumAsset.album_id.label("album_id"), Asset.id.label("id"))
        .join(Asset, Asset.id == AlbumAsset.asset_id)
        .where(AlbumAsset.album_id.in_(visible), *where)
    )
    # The album holds the other file of the item's RAW+JPEG pair.
    via_partner = (
        select(AlbumAsset.album_id.label("album_id"), Asset.id.label("id"))
        .join(Asset, Asset.paired_with == AlbumAsset.asset_id)
        .where(AlbumAsset.album_id.in_(visible), *where)
    )
    members = union(direct, via_partner).subquery("members")
    return (
        select(Album.id, Album.name, Album.library_id, func.count(members.c.id))
        .outerjoin(members, members.c.album_id == Album.id)
        .where(Album.id.in_(visible))
        .group_by(Album.id, Album.name, Album.library_id)
        .order_by(func.lower(Album.name), Album.id)
    )


def _sorted(counts: dict[str, int]) -> list[CountedValue]:
    return [CountedValue(value=v, count=n) for v, n in sorted(counts.items(), key=_by_count)]


def _by_count(item: tuple[str, int]) -> tuple[int, str]:
    return (-item[1], item[0].lower())


def _place_facet(
    infos: dict[int, PlaceInfo],
    names: dict[int, str],
    stats: dict[int, Stats],
    personal: list[PersonalPlaceCount],
    none: int,
    unnamed: int,
) -> PlaceFacet:
    nodes = build_tree(infos, stats)

    def fields(node: PlaceNode) -> dict[str, Any]:
        return {
            "id": str(node.info.id),
            "name": node.info.name,
            "custom_name": names.get(node.info.id),
            "count": node.stats.count,
        }

    def ordered(found: Iterable[PlaceNode], kind: str) -> list[PlaceNode]:
        return sorted(
            (n for n in found if n.info.kind == kind),
            key=lambda n: (-n.stats.count, names.get(n.info.id, n.info.name).lower()),
        )

    def cities(node: PlaceNode) -> list[CityCount]:
        return [CityCount(**fields(n)) for n in ordered(node.children, "city")]

    def regions(node: PlaceNode) -> list[RegionCount]:
        return [
            RegionCount(**fields(n), cities=cities(n)) for n in ordered(node.children, "region")
        ]

    return PlaceFacet(
        countries=[
            CountryCount(
                **fields(n),
                country_code=n.info.country_code,
                regions=regions(n),
                cities=cities(n),
            )
            for n in ordered(nodes.values(), "country")
        ],
        personal=personal,
        none=none,
        unnamed=unnamed,
    )


async def facet_counts(
    db: AsyncSession,
    viewer_library: uuid.UUID,
    user_id: uuid.UUID,
    flt: Filter,
    gazetteer: Gazetteer | None = None,
) -> Facets:
    await filters.no_jit(db)
    flat: dict[tuple[str, str | None], int] = {}
    months: dict[tuple[int, int], int] = {}
    mimes: dict[str, int] = {}
    makes: dict[str, int] = defaultdict(int)
    models: dict[tuple[str, str], int] = defaultdict(int)
    lenses: dict[str, int] = defaultdict(int)
    uploaders: dict[uuid.UUID, int] = {}
    names: dict[uuid.UUID, str] = {}
    people: dict[uuid.UUID, int] = {}
    tags: dict[tuple[str, str], int] = defaultdict(int)
    placed: dict[int, Stats] = {}
    place_names: dict[int, str] = {}
    for facet, a, b, n in (await db.execute(_statement(viewer_library, flt))).tuples():
        count = int(n)
        if facet == "month":
            months[(int(a), int(b))] = count
        elif facet == "fileType":
            mimes[a] = count
        elif facet == "cameraMake":  # a row per camera: several have the same make
            makes[a] += count
        elif facet == "cameraModel":
            models[a, b] += count
        elif facet == "lens":
            lenses[a] += count
        elif facet == "uploadedBy":
            uploaders[uuid.UUID(a)] = count
            names[uuid.UUID(a)] = b
        elif facet == "people":
            people[uuid.UUID(a)] = count
        elif facet == "tags":
            tags[a, b] += count
        elif facet == "placeName":
            place_names[int(a)] = b
        elif facet == "placeId":
            placed[int(a)] = Stats(count)
        else:
            flat[(facet, a)] = count

    # A selected value that no item has now still appears, with 0, so a control can show it.
    for value in flt.camera_makes:
        makes.setdefault(value, 0)
    for value in flt.lenses:
        lenses.setdefault(value, 0)
    for value in flt.file_types:
        mimes.setdefault(value, 0)

    years: dict[int, list[MonthCount]] = defaultdict(list)
    year_totals: dict[int, int] = defaultdict(int)
    for (year, month), n in sorted(months.items(), reverse=True):
        years[year].append(MonthCount(month=f"{year:04d}-{month:02d}", count=n))
        year_totals[year] += n

    album_rows = (await db.execute(_album_statement(viewer_library, user_id, flt))).tuples()
    albums = [
        AlbumCount(id=i, name=name, count=int(n), own=library == viewer_library)
        for i, name, library, n in album_rows
    ]
    for user in flt.uploaded_by:
        uploaders.setdefault(user, 0)
    missing = [u for u in uploaders if u not in names]
    if missing:
        rows = await db.execute(select(User.id, User.display_name).where(User.id.in_(missing)))
        names.update({i: name for i, name in rows.tuples()})

    infos = await known_places(db, gazetteer, flt.places, own=placed)
    for selected in flt.places:  # shown with 0 when nothing matches, as in the other facets
        placed.setdefault(selected, Stats())
    has_places = flat["personalPlaces", None] > 0
    own_places = await personal_places(db, viewer_library) if has_places else []
    own_counts = await personal_counts(db, viewer_library, flt, own_places)
    place = _place_facet(
        infos,
        place_names,
        placed,
        [PersonalPlaceCount(id=str(p.id), name=p.name, count=own_counts[p.id]) for p in own_places],
        none=flat.get(("place", "none"), 0),
        unnamed=flat.get(("place", "unnamed"), 0),
    )

    # A selected person that no item has now still appears, unless they are hidden.
    here = bool(flt.people) and flt.people_here
    known = await listed_people(db, viewer_library, hidden=False) if people or here else []

    def flag(facet: str, values: tuple[str, ...]) -> list[CountedValue]:
        return [CountedValue(value=v, count=flat.get((facet, v), 0)) for v in values]

    counts = FacetCounts(
        date=DateFacet(
            years=[
                YearCount(year=y, count=year_totals[y], months=years[y])
                for y in sorted(years, reverse=True)
            ]
        ),
        kind=flag("kind", filters.MEDIA_KINDS),
        camera_make=_sorted(makes),
        camera_model=[
            ModelCount(make=make, value=model, count=n)
            for (make, model), n in sorted(
                models.items(), key=lambda kv: (-kv[1], kv[0][0].lower(), kv[0][1].lower())
            )
        ],
        lens=_sorted(lenses),
        location=LocationCounts(
            with_location=flat.get(("location", "with"), 0),
            without_location=flat.get(("location", "without"), 0),
        ),
        place=place,
        file_type=_sorted(mimes),
        orientation=flag("orientation", filters.ORIENTATIONS),
        favorite=flat.get(("favorite", ""), 0),
        album=albums,
        uploaded_by=[
            UserCount(id=u, name=names.get(u, ""), count=n)
            for u, n in sorted(uploaders.items(), key=lambda kv: (-kv[1], names.get(kv[0], "")))
        ],
        people=[
            PersonCount(id=p.id, name=p.name, count=n, cover_face_id=p.cover_face_id)
            for p in known
            if ((n := people.get(p.id, 0)) and p.shown) or p.id in flt.people
        ],
        tags=[
            TagCount(id=uuid.UUID(i), name=name, count=n)
            for (i, name), n in sorted(tags.items(), key=lambda kv: (-kv[1], kv[0][1].lower()))
        ],
    )
    return Facets(total=flat.get(("total", ""), 0), counts=counts, sync_token=flat["seq", None])
