"""Places (OP-046): where the viewer's photos were taken, place search, own names.

* ``GET /api/places``: countries, regions and cities with photos, each with its count, dates and
  cover; the personal places; and how many photos have no location or no named place.
* ``GET /api/places/{id}``: one place with its visits, bounds, nearby places and what is in it.
* ``GET /api/places/search?q=``: any place of the gazetteer by name, with or without accents, and
  the viewer's own names. For "Set location" and the place filter.
* ``PUT`` / ``DELETE /api/places/{id}/name``: what the viewer calls a place.
* ``GET`` / ``POST /api/places/personal``, ``PATCH`` / ``DELETE /api/places/personal/{id}``: a
  named point with a radius ("Home").

Ids are strings: a GeoNames number, or the UUID of a personal place. The same ids are what the
filter field ``placeIds`` takes (``openphotos.api.filters``).

All of it is the viewer's own library, as the timeline and the map are: photos others shared with
them are never in a count, a date or a visit, also when they come with their location (the place
filter and facet of the album find those). Names and personal places are never shown to anyone
else. A place of the gazetteer that has none of their
photos answers with count 0, which says nothing about anyone else's.

``attribution`` in the answers is the credit the CC BY 4.0 data needs; show it with the names.
"""

import logging
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Annotated, Literal, TypeVar

import anyio
from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field, StringConstraints
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib, LibraryRef
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db
from openphotos.db.models import Asset, Library, PersonalPlace, PlaceName
from openphotos.library import places as service
from openphotos.library.albums import AlbumCover
from openphotos.library.filters import no_jit
from openphotos.library.listing import last_seq
from openphotos.library.places import PlaceInfo, PlaceNode, Stats
from openphotos.library.rows import variant_versions
from openphotos.places.gazetteer import (
    ATTRIBUTION,
    Gazetteer,
    GazetteerError,
    load_gazetteer,
    normalize,
)

log = logging.getLogger("openphotos.api.places")

router = APIRouter(
    prefix="/places",
    tags=["places"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

MAX_RESULTS = 50
DEFAULT_RADIUS_M = 200


def get_gazetteer(settings: AppSettings) -> Gazetteer | None:
    """The bundled gazetteer, or None when this installation has none: counts and the names of
    places already stored still work, search does not."""
    try:
        return load_gazetteer(settings.places_dir)
    except GazetteerError as exc:
        log.warning("no gazetteer: %s", exc)
        return None


Places = Annotated[Gazetteer | None, Depends(get_gazetteer)]


# --- Bodies -----------------------------------------------------------------------------------


class PlaceAttribution(ApiModel):
    text: str
    url: str
    license: str
    license_url: str


class PlaceRef(ApiModel):
    id: str
    name: str
    custom_name: str | None  # what the viewer calls it; show it instead of ``name``


class PersonalPlaceRef(ApiModel):
    id: str
    name: str


PlaceKind = Literal["country", "region", "city", "personal"]


class PlaceOut(PlaceRef):
    """A place and what contains it."""

    kind: PlaceKind
    country_code: str | None  # ISO 3166-1 alpha-2; null for a personal place
    region: PlaceRef | None  # of a city
    country: PlaceRef | None  # of a city or a region
    lat: float
    lon: float
    radius_m: int | None = None  # personal places only


class PlaceEntry(PlaceRef):
    """A place with the viewer's photos in it. Dates are wall-clock times, as ``takenAt.local``."""

    kind: PlaceKind
    count: int
    first_taken_at: str | None
    last_taken_at: str | None
    cover: AlbumCover | None  # the newest photo


class RegionEntry(PlaceEntry):
    cities: list[PlaceEntry]


class CountryEntry(PlaceEntry):
    country_code: str
    regions: list[RegionEntry]
    cities: list[PlaceEntry]  # those in no region


class PlacesOut(ApiModel):
    # Everything in a country or region counts, so the cities of one can add up to less.
    countries: list[CountryEntry]
    personal: list[PlaceEntry]
    no_location: int  # filter: placeIds ["none"]
    unnamed: int  # a location without a named place there; filter: placeIds ["unnamed"]
    attribution: PlaceAttribution
    sync_token: str


class BoundsOut(ApiModel):
    west: float  # greater than ``east`` across the antimeridian, as in the ``bbox`` filter
    south: float
    east: float
    north: float


class VisitOut(ApiModel):
    first_taken_at: str
    last_taken_at: str
    count: int
    cover: AlbumCover


class NearbyOut(PlaceEntry):
    distance_km: float


class PlaceDetailOut(ApiModel):
    place: PlaceOut
    count: int
    first_taken_at: str | None
    last_taken_at: str | None
    cover: AlbumCover | None
    bounds: BoundsOut | None  # of the photos
    visits: list[VisitOut]  # newest first, at most 100; a gap of over 7 days starts another
    visit_count: int
    nearby: list[NearbyOut]  # up to 6 other cities with photos within 50 km (not for areas)
    children: list[PlaceEntry]  # directly in a country or region, most photos first
    attribution: PlaceAttribution
    sync_token: str


class PlaceSearchOut(ApiModel):
    results: list[PlaceOut]
    attribution: PlaceAttribution


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]
Radius = Annotated[int, Field(ge=25, le=50_000)]


class NameIn(RequestModel):
    name: Name


class PersonalPlaceIn(RequestModel):
    name: Name
    lat: Latitude
    lon: Longitude
    radius_m: Radius = DEFAULT_RADIUS_M


class PersonalPlacePatch(RequestModel):
    name: Name | None = None
    lat: Latitude | None = None
    lon: Longitude | None = None
    radius_m: Radius | None = None


# --- Building answers -------------------------------------------------------------------------

CREDIT = PlaceAttribution(
    text=ATTRIBUTION.text,
    url=ATTRIBUTION.url,
    license=ATTRIBUTION.license,
    license_url=ATTRIBUTION.license_url,
)


def _not_found() -> Exception:
    return api_error(404, "not_found", "No such place.")


def _personal_id(raw: str) -> uuid.UUID:
    parsed = service.parse_place_id(raw)
    if not isinstance(parsed, uuid.UUID):
        raise _not_found()
    return parsed


def _wall(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value is not None else None


def _place_out(info: PlaceInfo, infos: dict[int, PlaceInfo], names: dict[int, str]) -> PlaceOut:
    def ref(place_id: int | None) -> PlaceRef | None:
        found = infos.get(place_id) if place_id is not None else None
        if found is None:
            return None
        return PlaceRef(id=str(found.id), name=found.name, custom_name=names.get(found.id))

    return PlaceOut(
        id=str(info.id),
        kind=info.kind,  # type: ignore[arg-type]  # a CHECK constraint and the file format
        name=info.name,
        custom_name=names.get(info.id),
        country_code=info.country_code,
        region=ref(info.region_id),
        country=ref(info.country_id),
        lat=info.lat,
        lon=info.lon,
    )


def _personal_out(place: PersonalPlace) -> PlaceOut:
    return PlaceOut(
        id=str(place.id),
        kind="personal",
        name=place.name,
        custom_name=None,
        country_code=None,
        region=None,
        country=None,
        lat=place.lat,
        lon=place.lon,
        radius_m=place.radius_m,
    )


class _Covers:
    """Cover photos with the version of their thumbnail, read in one query."""

    def __init__(self, versions: dict[uuid.UUID, dict[str, str]]) -> None:
        self._versions = versions

    @classmethod
    async def load(cls, db: AsyncSession, ids: Iterable[uuid.UUID | None]) -> "_Covers":
        return cls(await variant_versions(db, list({i for i in ids if i is not None})))

    def __getitem__(self, asset_id: uuid.UUID) -> AlbumCover:
        return AlbumCover(asset_id=asset_id, thumb=self._versions.get(asset_id, {}).get("thumb"))

    def of(self, stats: Stats) -> AlbumCover | None:
        return self[stats.cover] if stats.cover is not None else None


def _entry(node: PlaceNode, names: dict[int, str], covers: _Covers) -> PlaceEntry:
    return PlaceEntry(
        id=str(node.info.id),
        kind=node.info.kind,  # type: ignore[arg-type]
        name=node.info.name,
        custom_name=names.get(node.info.id),
        count=node.stats.count,
        first_taken_at=_wall(node.stats.first),
        last_taken_at=_wall(node.stats.last),
        cover=covers.of(node.stats),
    )


PlaceSort = Literal["count", "name", "recent"]
Entry = TypeVar("Entry", bound=PlaceEntry)


def _sorted(entries: Iterable[Entry], sort: PlaceSort) -> list[Entry]:
    by_name = sorted(entries, key=lambda e: (normalize(e.custom_name or e.name), e.id))
    if sort == "count":
        return sorted(by_name, key=lambda e: -e.count)
    if sort == "recent":
        return sorted(by_name, key=lambda e: e.last_taken_at or "", reverse=True)
    return by_name


async def _tree(
    db: AsyncSession, lib: LibraryRef, gazetteer: Gazetteer | None
) -> dict[int, PlaceNode]:
    stats = await service.place_stats(db, lib.library_id, lib.others)
    infos = await service.known_places(db, gazetteer, (), own=stats)
    return service.build_tree(infos, stats)


async def asset_place(
    db: AsyncSession, library_id: uuid.UUID, gazetteer: Gazetteer | None, asset: Asset
) -> tuple[PlaceOut | None, list[PersonalPlaceRef]]:
    """For ``GET /api/assets/{id}``. Only for a photo whose location the viewer may know: the
    caller checks. ``library_id`` is the viewer's: the names and personal places are theirs, also
    on another person's photo, and never that person's."""
    if asset.gps_lat is None or asset.gps_lon is None:
        return None, []
    mine = await service.personal_places(db, library_id)
    personal = [
        PersonalPlaceRef(id=str(p.id), name=p.name)
        for p in service.holding(mine, asset.gps_lat, asset.gps_lon)
    ]
    if asset.place_id is None:
        return None, personal
    infos = await service.known_places(db, gazetteer, (), own=[asset.place_id])
    info = infos.get(asset.place_id)
    if info is None:
        return None, personal
    return _place_out(info, infos, await service.custom_names(db, library_id)), personal


async def describe_positions(
    db: AsyncSession,
    library_id: uuid.UUID,
    gazetteer: Gazetteer | None,
    positions: Sequence[tuple[float, float, int | None]],
) -> list[tuple[PlaceOut | None, list[PersonalPlaceRef]]]:
    """For each ``(lat, lon, place_id)`` of the library's own photos: its place and the personal
    places it is in."""
    if not positions:
        return []
    infos = await service.known_places(
        db, gazetteer, (), own=[p for _, _, p in positions if p is not None]
    )
    names = await service.custom_names(db, library_id)
    mine = await service.personal_places(db, library_id)
    out: list[tuple[PlaceOut | None, list[PersonalPlaceRef]]] = []
    for lat, lon, place_id in positions:
        info = infos.get(place_id) if place_id is not None else None
        personal = [
            PersonalPlaceRef(id=str(p.id), name=p.name) for p in service.holding(mine, lat, lon)
        ]
        out.append((_place_out(info, infos, names) if info else None, personal))
    return out


# --- Reading ----------------------------------------------------------------------------------


@router.get("", response_model=PlacesOut)
async def list_places(lib: Lib, db: Db, gazetteer: Places, sort: PlaceSort = "count") -> PlacesOut:
    """Every place the viewer has photos in. ``sort`` orders each level: ``count`` (most photos
    first), ``name``, or ``recent`` (last photographed first)."""
    token = await last_seq(db, lib.library_id)
    await no_jit(db)
    nodes = await _tree(db, lib, gazetteer)
    names = await service.custom_names(db, lib.library_id)
    mine = await service.personal_places(db, lib.library_id)
    mine_stats = await service.personal_stats(db, lib.library_id, mine, lib.others)
    rest = await service.unplaced(db, lib.library_id, lib.others)
    covers = await _Covers.load(
        db, [s.cover for s in (*(n.stats for n in nodes.values()), *mine_stats.values())]
    )

    def entries(found: Iterable[PlaceNode], kind: str) -> list[tuple[PlaceNode, PlaceEntry]]:
        return [(n, _entry(n, names, covers)) for n in found if n.info.kind == kind]

    def cities(node: PlaceNode) -> list[PlaceEntry]:
        return _sorted((e for _, e in entries(node.children, "city")), sort)

    def regions(node: PlaceNode) -> list[RegionEntry]:
        found = entries(node.children, "region")
        return _sorted((RegionEntry(**dict(e), cities=cities(n)) for n, e in found), sort)

    return PlacesOut(
        countries=_sorted(
            (
                CountryEntry(
                    **dict(e),
                    country_code=n.info.country_code,
                    regions=regions(n),
                    cities=cities(n),
                )
                for n, e in entries(nodes.values(), "country")
            ),
            sort,
        ),
        personal=_sorted(
            (
                PlaceEntry(
                    id=str(p.id),
                    kind="personal",
                    name=p.name,
                    custom_name=None,
                    count=mine_stats[p.id].count,
                    first_taken_at=_wall(mine_stats[p.id].first),
                    last_taken_at=_wall(mine_stats[p.id].last),
                    cover=covers.of(mine_stats[p.id]),
                )
                for p in mine
            ),
            sort,
        ),
        no_location=rest.no_location,
        unnamed=rest.unnamed,
        attribution=CREDIT,
        sync_token=str(token),
    )


@router.get("/search", response_model=PlaceSearchOut, responses=error_responses(503))
async def search_places(
    lib: Lib,
    db: Db,
    gazetteer: Places,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=MAX_RESULTS)] = 10,
) -> PlaceSearchOut:
    """Places by name, in any case, with or without accents, in many languages: the viewer's own
    names first, then exact names, then the larger place first. ``goa, india`` narrows by region
    or country."""
    if gazetteer is None:
        raise api_error(503, "places_unavailable", "The place names are missing here.")
    wanted = normalize(q)
    if not wanted:
        return PlaceSearchOut(results=[], attribution=CREDIT)

    def called(name: str) -> bool:
        return f" {wanted}" in f" {normalize(name)}"

    names = await service.custom_names(db, lib.library_id)
    mine = [p for p in await service.personal_places(db, lib.library_id) if called(p.name)]
    found = await anyio.to_thread.run_sync(gazetteer.search, q, limit)
    ids = [i for i, name in sorted(names.items(), key=lambda kv: kv[1].lower()) if called(name)]
    ids = list(dict.fromkeys([*ids, *(n.id for n in found)]))
    infos = await service.known_places(db, gazetteer, ids)
    results = [_personal_out(p) for p in mine]
    results += [_place_out(infos[i], infos, names) for i in ids if i in infos]
    return PlaceSearchOut(results=results[:limit], attribution=CREDIT)


# --- Personal places --------------------------------------------------------------------------


@router.get("/personal", response_model=list[PlaceOut])
async def list_personal(lib: Lib, db: Db) -> list[PlaceOut]:
    return [_personal_out(p) for p in await service.personal_places(db, lib.library_id)]


@router.post("/personal", response_model=PlaceOut, status_code=201)
async def create_personal(body: PersonalPlaceIn, lib: Lib, db: Db) -> PlaceOut:
    """Names a point: every photo of the viewer within ``radiusM`` of it is in the place, now and
    later."""
    # One at a time per library, so two requests cannot both take the last place.
    await db.execute(
        select(Library.id).where(Library.id == lib.library_id).with_for_update(key_share=True)
    )
    count = await db.scalar(
        select(func.count())
        .select_from(PersonalPlace)
        .where(PersonalPlace.library_id == lib.library_id)
    )
    if (count or 0) >= service.MAX_PERSONAL_PLACES:
        raise api_error(
            409,
            "too_many_places",
            f"There can be at most {service.MAX_PERSONAL_PLACES} personal places.",
        )
    place = PersonalPlace(library_id=lib.library_id, **body.model_dump())
    db.add(place)
    await db.flush()
    out = _personal_out(place)
    await db.commit()
    return out


@router.patch("/personal/{place_id}", response_model=PlaceOut)
async def edit_personal(place_id: str, body: PersonalPlacePatch, lib: Lib, db: Db) -> PlaceOut:
    place = await service.personal_place(db, lib.library_id, _personal_id(place_id))
    if place is None:
        raise _not_found()
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(place, field, value)
    await db.flush()
    out = _personal_out(place)
    await db.commit()
    return out


@router.delete("/personal/{place_id}", status_code=204, response_class=Response)
async def delete_personal(place_id: str, lib: Lib, db: Db) -> Response:
    place = await service.personal_place(db, lib.library_id, _personal_id(place_id))
    if place is None:
        raise _not_found()
    await db.delete(place)
    await db.commit()
    return Response(status_code=204)


# --- One place --------------------------------------------------------------------------------


@router.get("/{place_id}", response_model=PlaceDetailOut)
async def place_detail(place_id: str, lib: Lib, db: Db, gazetteer: Places) -> PlaceDetailOut:
    """A place with the viewer's photos in it. Its photos are the listing with ``placeIds``."""
    parsed = service.parse_place_id(place_id)
    if parsed is None:
        raise _not_found()
    token = await last_seq(db, lib.library_id)
    await no_jit(db)
    names = await service.custom_names(db, lib.library_id)
    nodes = await _tree(db, lib, gazetteer)
    node: PlaceNode | None = None
    if isinstance(parsed, uuid.UUID):
        personal = await service.personal_place(db, lib.library_id, parsed)
        if personal is None:
            raise _not_found()
        place = _personal_out(personal)
        photos = await service.place_photos(
            db, lib.library_id, service.circle_of(personal), lib.others
        )
    else:
        node = nodes.get(parsed)
        infos = {i: n.info for i, n in nodes.items()}
        if node is None:
            infos = await service.known_places(db, gazetteer, [parsed])
        if parsed not in infos:
            raise _not_found()
        place = _place_out(infos[parsed], infos, names)
        photos = await service.place_photos(db, lib.library_id, parsed, lib.others)
    near = (
        service.nearby(nodes, place.lat, place.lon, node.info.id if node else None)
        if place.kind in ("city", "personal")
        else []
    )
    children = node.children if node is not None else []
    covers = await _Covers.load(
        db,
        [
            photos.stats.cover,
            *(v.cover for v in photos.visits),
            *(n.stats.cover for _, n in near),
            *(n.stats.cover for n in children),
        ],
    )
    box = photos.bounds
    return PlaceDetailOut(
        place=place,
        count=photos.stats.count,
        first_taken_at=_wall(photos.stats.first),
        last_taken_at=_wall(photos.stats.last),
        cover=covers.of(photos.stats),
        bounds=BoundsOut(west=box.west, south=box.south, east=box.east, north=box.north)
        if box is not None
        else None,
        visits=[
            VisitOut(
                first_taken_at=v.first.isoformat(timespec="seconds"),
                last_taken_at=v.last.isoformat(timespec="seconds"),
                count=v.count,
                cover=covers[v.cover],
            )
            for v in photos.visits
        ],
        visit_count=photos.visit_count,
        nearby=[
            NearbyOut(**dict(_entry(n, names, covers)), distance_km=round(km, 1)) for km, n in near
        ],
        children=_sorted((_entry(n, names, covers) for n in children), "count"),
        attribution=CREDIT,
        sync_token=str(token),
    )


async def _named(
    db: AsyncSession, gazetteer: Gazetteer | None, raw: str
) -> tuple[PlaceInfo, dict[int, PlaceInfo]]:
    """The gazetteer place an own name is for (a personal place is renamed with PATCH)."""
    place_id = service.parse_place_id(raw)
    if not isinstance(place_id, int):
        raise _not_found()
    infos = await service.known_places(db, gazetteer, [place_id])
    if place_id not in infos:
        raise _not_found()
    return infos[place_id], infos


@router.put("/{place_id}/name", response_model=PlaceOut)
async def rename_place(
    place_id: str, body: NameIn, lib: Lib, db: Db, gazetteer: Places
) -> PlaceOut:
    """What the viewer calls the place, shown to nobody else."""
    info, infos = await _named(db, gazetteer, place_id)
    insert = pg_insert(PlaceName).values(
        library_id=lib.library_id, place_id=info.id, name=body.name
    )
    await db.execute(
        insert.on_conflict_do_update(
            index_elements=["library_id", "place_id"], set_={"name": insert.excluded.name}
        )
    )
    await db.commit()
    return _place_out(info, infos, await service.custom_names(db, lib.library_id))


@router.delete("/{place_id}/name", response_model=PlaceOut)
async def reset_place_name(place_id: str, lib: Lib, db: Db, gazetteer: Places) -> PlaceOut:
    """Back to the name in the gazetteer."""
    info, infos = await _named(db, gazetteer, place_id)
    await db.execute(
        delete(PlaceName).where(
            PlaceName.library_id == lib.library_id, PlaceName.place_id == info.id
        )
    )
    await db.commit()
    return _place_out(info, infos, await service.custom_names(db, lib.library_id))
