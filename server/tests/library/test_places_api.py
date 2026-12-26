"""Places against Postgres (OP-025, OP-046): the ``place`` stage and its backfill, the places API,
the place filter and facet, and what other users may learn (nothing).

A 100 000-asset library is measured at the end; the figures are in the CI log's warnings summary.
"""

import time
import uuid
import warnings
from datetime import datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset, run_stage
from speedkit import Yardstick, too_slow
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from test_facets_api import (
    TimingReport,
    add_album,
    bulk_library,
    facets,
    index_ids,
    p95,
    post,
    set_columns,
    share,
    timed,
)

from openphotos.config import DEFAULT_PLACES_DIR
from openphotos.db.models import AlbumShare, Asset, Place
from openphotos.ids import uuid7
from openphotos.jobs.places import BACKFILL_LIMIT, BackfillResult, backfill, queue_place
from openphotos.library.place_assign import assign_places
from openphotos.places.gazetteer import PLACE_VERSION, load_gazetteer

pytestmark = pytest.mark.anyio

G = load_gazetteer(DEFAULT_PLACES_DIR)

PARIS = (48.8584, 2.2945)
VERSAILLES = (48.8049, 2.1204)
PALOLEM = (15.0100, 74.0230)
OFF_GOA = (15.2, 73.25)  # the sea: India, no city
SYDNEY = (-33.8908, 151.2743)
FIJI_WEST = (-16.80, 179.99)
FIJI_EAST = (-16.80, -179.99)
OPEN_SEA = (30.0, -40.0)


def pid(query: str) -> str:
    return str(G.search(query)[0].id)


def at(position: tuple[float, float]) -> dict[str, Any]:
    return {"gps_lat": position[0], "gps_lon": position[1]}


async def place_all(app: FastAPI, *libraries: uuid.UUID) -> int:
    placed = 0
    for library in libraries:
        async with app.state.sessionmaker() as db:
            placed += (await backfill(db, G, library)).placed
    return placed


async def place_of(app: FastAPI, asset_id: uuid.UUID) -> tuple[str | None, str | None]:
    """The name of the asset's place in the database, and the version that set it."""
    async with app.state.sessionmaker() as db:
        row = await db.execute(
            select(Place.name, Asset.place_version)
            .select_from(Asset)
            .outerjoin(Place, Place.id == Asset.place_id)
            .where(Asset.id == asset_id)
        )
        name, version = row.one()
        return name, version


async def get(api: httpx.AsyncClient, path: str, **params: Any) -> Any:
    r = await api.get(path, params=params)
    assert r.status_code == 200, (path, r.text)
    return r.json()


# --- The stage and the backfill ---------------------------------------------------------------


async def test_the_stage_places_an_asset(app: FastAPI, who: Who) -> None:
    alice = who.library("alice")
    paris = await add_asset(app, alice, **at(PARIS))
    bogus = await add_asset(app, alice, gps_lat=0.0, gps_lon=0.0)
    async with app.state.sessionmaker() as db:
        for asset_id in (paris, bogus):
            asset = await db.get(Asset, asset_id)
            assert asset is not None
            await queue_place(db, asset)
        await db.commit()
    assert await run_stage(app, "place") == 2
    assert await place_of(app, paris) == ("Paris", PLACE_VERSION)
    assert await place_of(app, bogus) == (None, PLACE_VERSION)  # asked, and nothing there
    async with app.state.sessionmaker() as db:  # with what contains it, and nothing else
        names = {(p.kind, p.name) for p in await db.scalars(select(Place))}
    assert names == {("city", "Paris"), ("region", "Île-de-France"), ("country", "France")}


async def test_a_changed_position_is_never_shown_with_the_old_place(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    photo = await add_asset(app, alice, **at(PARIS))
    await place_all(app, alice)
    assert (await get(api, f"/api/assets/{photo}"))["place"]["name"] == "Paris"
    # Any writer, without knowing about places.
    await set_columns(app, photo, **at(PALOLEM))
    assert await place_of(app, photo) == (None, None)
    assert (await get(api, f"/api/assets/{photo}"))["place"] is None
    assert await place_all(app, alice) == 1
    assert (await place_of(app, photo))[0] == "Kānkon"
    # A writer that assigns in the same transaction (OP-047).
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == photo).values(**at(SYDNEY)))
        assert await assign_places(db, G, [photo]) == 1
        await db.commit()
    assert await place_of(app, photo) == ("Sydney", PLACE_VERSION)
    # The position goes: so does the place, and there is nothing left to do.
    await set_columns(app, photo, gps_lat=None, gps_lon=None)
    assert await place_of(app, photo) == (None, None)
    assert await place_all(app, alice) == 0


async def test_the_files_of_a_pair_agree(app: FastAPI, who: Who) -> None:
    alice = who.library("alice")

    async def pair(jpeg_at: Any, raw_at: Any) -> tuple[uuid.UUID, uuid.UUID]:
        jpeg = await add_asset(app, alice, file_name="a.jpg", **jpeg_at)
        raw = await add_asset(
            app, alice, file_name="a.nef", is_raw=True, paired_with=jpeg, **raw_at
        )
        await set_columns(app, jpeg, paired_with=raw)
        return jpeg, raw

    apart = await pair(at(PARIS), at(VERSAILLES))
    only_raw = await pair({}, at(PALOLEM))
    # Only one file of each pair is asked for: the other follows.
    async with app.state.sessionmaker() as db:
        await assign_places(db, G, [apart[1], only_raw[1]])
        await db.commit()
    assert [(await place_of(app, i))[0] for i in apart] == ["Paris", "Paris"]
    assert [(await place_of(app, i))[0] for i in only_raw] == [None, "Kānkon"]


async def test_a_pair_waits_when_one_of_its_files_is_locked(app: FastAPI, who: Who) -> None:
    """The backfill must not give the RAW a place of its own because it cannot see the JPEG."""
    alice = who.library("alice")
    jpeg = await add_asset(app, alice, **at(PARIS))
    raw = await add_asset(app, alice, is_raw=True, paired_with=jpeg, **at(VERSAILLES))
    await set_columns(app, jpeg, paired_with=raw)
    async with app.state.sessionmaker() as other:
        await other.execute(select(Asset.id).where(Asset.id == jpeg).with_for_update())
        assert await place_all(app, alice) == 0
        await other.rollback()
    assert await place_of(app, raw) == (None, None)
    assert await place_all(app, alice) > 0
    assert [(await place_of(app, i))[0] for i in (jpeg, raw)] == ["Paris", "Paris"]


async def test_the_backfill_is_bounded_and_goes_on(app: FastAPI, who: Who) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    photos = [await add_asset(app, alice, **at(PARIS)) for _ in range(7)]
    trashed = await add_asset(app, alice, trashed_at=datetime.now().astimezone(), **at(PARIS))
    await add_asset(app, alice)
    theirs = await add_asset(app, bob, **at(PARIS))

    async def run(limit: int, chunk: int = 2) -> BackfillResult:
        async with app.state.sessionmaker() as db:
            return await backfill(db, G, alice, limit=limit, chunk=chunk)

    assert await run(5) == BackfillResult(5, True)
    done = [(await place_of(app, i))[0] == "Paris" for i in photos]
    assert done == [False, False, True, True, True, True, True]  # the newest uploads first
    assert await run(5) == BackfillResult(2, False)
    assert await run(5) == BackfillResult(0, False)
    assert await place_of(app, trashed) == (None, None)
    assert await place_of(app, theirs) == (None, None)

    # New rules or data: everything again, places with nothing there included.
    await set_columns(app, photos[0], place_version="0:2000-01-01")
    assert await run(5) == BackfillResult(1, False)

    # A row someone is working on is left for the next run, not waited for.
    for photo in photos[:3]:
        await set_columns(app, photo, place_version=None)
    async with app.state.sessionmaker() as other:
        await other.execute(select(Asset.id).where(Asset.id == photos[1]).with_for_update())
        assert await run(5) == BackfillResult(2, False)
        await other.rollback()
    assert await run(5) == BackfillResult(1, False)


# --- Reading ----------------------------------------------------------------------------------


async def small_world(app: FastAPI, who: Who) -> dict[str, uuid.UUID]:
    alice = who.library("alice")
    ids = {
        "p1": await add_asset(app, alice, taken=datetime(2024, 5, 1, 9), **at(PARIS)),
        "p2": await add_asset(app, alice, taken=datetime(2024, 5, 3, 9), **at(PARIS)),
        "p3": await add_asset(app, alice, taken=datetime(2024, 8, 1, 9), **at(PARIS)),
        "v1": await add_asset(app, alice, taken=datetime(2024, 5, 2, 9), **at(VERSAILLES)),
        "g1": await add_asset(app, alice, taken=datetime(2025, 1, 5, 9), **at(PALOLEM)),
        "sea": await add_asset(app, alice, taken=datetime(2025, 1, 6, 9), **at(OFF_GOA)),
        "s1": await add_asset(app, alice, taken=datetime(2023, 1, 1, 9), **at(SYDNEY)),
        "atlantic": await add_asset(app, alice, taken=datetime(2022, 1, 1), **at(OPEN_SEA)),
        "plain": await add_asset(app, alice, taken=datetime(2022, 2, 1)),
        "plain2": await add_asset(app, alice, taken=datetime(2022, 2, 2)),
        "gone": await add_asset(app, alice, trashed_at=datetime.now().astimezone(), **at(PARIS)),
    }
    raw = await add_asset(
        app, alice, file_name="p1.nef", is_raw=True, paired_with=ids["p1"], **at(PARIS)
    )
    await set_columns(app, ids["p1"], paired_with=raw)
    await place_all(app, alice)
    return ids


async def test_the_list(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await small_world(app, who)
    body = await get(api, "/api/places")
    assert body["attribution"] == {
        "text": "Place names from GeoNames",
        "url": "https://www.geonames.org/",
        "license": "CC-BY-4.0",
        "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
    }
    assert (body["noLocation"], body["unnamed"], body["personal"]) == (2, 1, [])
    assert [(c["name"], c["countryCode"], c["count"]) for c in body["countries"]] == [
        ("France", "FR", 4),  # not the trashed photo, and the pair once
        ("India", "IN", 2),
        ("Australia", "AU", 1),
    ]
    france = body["countries"][0]
    assert france["id"] == pid("france")
    assert (france["firstTakenAt"], france["lastTakenAt"]) == (
        "2024-05-01T09:00:00",
        "2024-08-01T09:00:00",
    )
    assert france["cover"] == {"assetId": str(ids["p3"]), "thumb": None}
    [region] = france["regions"]
    assert (region["name"], region["count"]) == ("Île-de-France", 4)
    assert [(c["name"], c["count"], c["kind"]) for c in region["cities"]] == [
        ("Paris", 3, "city"),
        ("Versailles", 1, "city"),
    ]
    india = body["countries"][1]
    # The photo at sea counts for India, and for no region or city.
    assert [(r["name"], r["count"]) for r in india["regions"]] == [("Goa", 1)]
    assert india["cover"]["assetId"] == str(ids["sea"])

    async def order(sort: str) -> list[str]:
        return [c["name"] for c in (await get(api, "/api/places", sort=sort))["countries"]]

    assert await order("name") == ["Australia", "France", "India"]
    assert await order("recent") == ["India", "France", "Australia"]
    assert (await api.get("/api/places", params={"sort": "x"})).status_code == 422


async def test_a_place(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await small_world(app, who)
    body = await get(api, f"/api/places/{pid('paris')}")
    place = body["place"]
    assert (place["name"], place["kind"], place["countryCode"]) == ("Paris", "city", "FR")
    assert (place["region"]["name"], place["country"]["name"]) == ("Île-de-France", "France")
    assert (body["count"], body["visitCount"]) == (3, 2)
    # More than 7 days between two photos: another visit. Newest first.
    assert [(v["firstTakenAt"], v["lastTakenAt"], v["count"]) for v in body["visits"]] == [
        ("2024-08-01T09:00:00", "2024-08-01T09:00:00", 1),
        ("2024-05-01T09:00:00", "2024-05-03T09:00:00", 2),
    ]
    assert body["visits"][1]["cover"]["assetId"] == str(ids["p2"])
    assert body["cover"]["assetId"] == str(ids["p3"])
    assert body["bounds"] == {
        "west": PARIS[1], "south": PARIS[0], "east": PARIS[1], "north": PARIS[0]
    }  # fmt: skip
    [near] = body["nearby"]
    assert (near["name"], near["count"]) == ("Versailles", 1)
    assert 10 < near["distanceKm"] < 25
    assert body["children"] == []

    france = await get(api, f"/api/places/{pid('france')}")
    assert (france["count"], france["nearby"]) == (4, [])
    assert [c["name"] for c in france["children"]] == ["Île-de-France"]
    assert france["visitCount"] == 2

    # A place without photos has its name from the gazetteer, and nothing else.
    empty = await get(api, f"/api/places/{pid('reykjavik')}")
    assert (empty["place"]["name"], empty["count"]) == ("Reykjavík", 0)
    assert (empty["bounds"], empty["visits"], empty["cover"]) == (None, [], None)
    for missing in ("1", "abc", "-5", "99999999999", str(uuid7())):
        assert (await api.get(f"/api/places/{missing}")).status_code == 404, missing


async def test_bounds_across_the_antimeridian(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    for position in (FIJI_WEST, FIJI_EAST):
        await add_asset(app, alice, taken=datetime(2024, 1, 1), **at(position))
    await place_all(app, alice)
    [fiji] = (await get(api, "/api/places"))["countries"]
    assert (fiji["name"], fiji["count"]) == ("Fiji", 2)
    body = await get(api, f"/api/places/{fiji['id']}")
    assert (body["bounds"]["west"], body["bounds"]["east"]) == (179.99, -179.99)
    # The same convention as the bbox filter, which finds both.
    r = await post(api, "/api/assets/query", bbox=body["bounds"])
    assert len(r.json()["items"]) == 2
    # And a personal place that reaches across it.
    r = await api.post(
        "/api/places/personal",
        json={"name": "Boat", "lat": -16.8, "lon": 180, "radiusM": 5000},
    )
    assert len(await index_ids(api, placeIds=[r.json()["id"]])) == 2


# --- The filter and the facet -----------------------------------------------------------------


async def test_the_filter_on_every_route(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await small_world(app, who)

    async def names(*places: str, **more: Any) -> set[str]:
        body: dict[str, Any] = {"placeIds": list(places), **more}
        found = set(await index_ids(api, **body))
        r = await post(api, "/api/assets/query", **body)
        assert {uuid.UUID(row["id"]) for row in r.json()["items"]} == found
        if not more:
            r = await api.get("/api/assets", params={"placeIds": list(places)})
            assert {uuid.UUID(row["id"]) for row in r.json()["items"]} == found
        assert (await facets(api, **body))["total"] == len(found)
        return {k for k, v in ids.items() if v in found}

    assert await names(pid("paris")) == {"p1", "p2", "p3"}
    assert await names(pid("france")) == {"p1", "p2", "p3", "v1"}
    assert await names(pid("goa, india")) == {"g1"}
    assert await names(pid("india")) == {"g1", "sea"}
    assert await names(pid("versailles"), pid("sydney")) == {"v1", "s1"}  # OR within the facet
    assert await names("none") == {"plain", "plain2"}
    assert await names("unnamed") == {"atlantic"}
    assert await names("none", "unnamed", pid("india")) == {
        "plain", "plain2", "atlantic", "g1", "sea"}  # fmt: skip
    assert await names(pid("france"), months=["2024-05"]) == {"p1", "p2", "v1"}  # AND across
    assert await names(pid("reykjavik")) == set()
    assert await names("5") == set()  # no such place
    assert await names(str(uuid7())) == set()  # no such personal place
    assert await names(str(uuid7()), pid("sydney")) == {"s1"}

    for path in ("/api/facets", "/api/timeline/index", "/api/assets/query"):
        for bad in ("paris", "", "-1", None, 1.5):
            r = await post(api, path, placeIds=[bad])
            assert r.status_code == 422, (path, bad)
        r = await post(api, path, placeIds=["paris"])
        assert r.json()["detail"][0]["type"] == "invalid_place"
        assert (await post(api, path, placeIds=[int(pid("paris"))])).status_code == 200


async def test_the_facet(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    await small_world(app, who)
    place = (await facets(api))["facets"]["place"]
    assert (place["none"], place["unnamed"], place["personal"]) == (2, 1, [])
    assert [(c["name"], c["count"]) for c in place["countries"]] == [
        ("France", 4),
        ("India", 2),
        ("Australia", 1),
    ]
    france = place["countries"][0]
    assert france["countryCode"] == "FR"
    assert france["regions"][0]["cities"] == [
        {"id": pid("paris"), "name": "Paris", "customName": None, "count": 3},
        {"id": pid("versailles"), "name": "Versailles", "customName": None, "count": 1},
    ]
    # Its own selection is left out; the others are not.
    body = await facets(api, placeIds=[pid("paris")])
    assert body["total"] == 3
    assert body["facets"]["place"] == place
    assert [y["year"] for y in body["facets"]["date"]["years"]] == [2024]
    body = await facets(api, years=[2024])
    assert [c["name"] for c in body["facets"]["place"]["countries"]] == ["France"]
    # A selected place with nothing is still there, with 0.
    body = await facets(api, years=[2024], placeIds=[pid("reykjavik")])
    iceland = body["facets"]["place"]["countries"][-1]
    assert (iceland["name"], iceland["count"]) == ("Iceland", 0)
    assert iceland["regions"][0]["cities"][0]["name"] == "Reykjavík"


# --- Names, personal places, search -----------------------------------------------------------


async def test_own_names(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await small_world(app, who)
    bobs = await add_asset(app, who.library("bob"), **at(PARIS))
    await place_all(app, who.library("bob"))
    paris = pid("paris")
    r = await api.put(f"/api/places/{paris}/name", json={"name": "  Omi Town "})
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["customName"]) == ("Paris", "Omi Town")
    await api.put(f"/api/places/{pid('france')}/name", json={"name": "Hexagone"})

    place = (await get(api, f"/api/assets/{ids['p1']}"))["place"]
    assert (place["customName"], place["country"]["customName"]) == ("Omi Town", "Hexagone")
    assert (await get(api, f"/api/places/{paris}"))["place"]["customName"] == "Omi Town"
    france = (await get(api, "/api/places"))["countries"][0]
    assert france["customName"] == "Hexagone"
    assert france["regions"][0]["cities"][0]["customName"] == "Omi Town"
    france = (await facets(api))["facets"]["place"]["countries"][0]
    assert france["regions"][0]["cities"][0]["customName"] == "Omi Town"
    found = (await get(api, "/api/places/search", q="omi town"))["results"]
    assert found[0]["id"] == paris

    who.be("bob")  # who has a photo there too
    assert (await get(api, f"/api/assets/{bobs}"))["place"]["customName"] is None
    assert "Omi Town" not in (await api.get("/api/places")).text
    assert "Omi Town" not in (await api.get(f"/api/places/{paris}")).text
    assert "Omi Town" not in (await api.get("/api/places/search", params={"q": "omi town"})).text
    assert "Omi Town" not in (await post(api, "/api/facets")).text
    assert (await api.delete(f"/api/places/{paris}/name")).status_code == 200  # his: no name

    who.be("alice")
    assert (await get(api, f"/api/places/{paris}"))["place"]["customName"] == "Omi Town"
    r = await api.delete(f"/api/places/{paris}/name")
    assert r.json()["customName"] is None
    for bad in ("", "  ", "x" * 201):
        r = await api.put(f"/api/places/{paris}/name", json={"name": bad})
        assert r.status_code == 422
    for missing in ("1", "x", str(uuid7())):
        r = await api.put(f"/api/places/{missing}/name", json={"name": "a"})
        assert r.status_code == 404


async def test_personal_places(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await small_world(app, who)
    r = await api.post(
        "/api/places/personal",
        json={"name": "Home", "lat": PARIS[0], "lon": PARIS[1] + 0.001, "radiusM": 300},
    )
    assert r.status_code == 201, r.text
    home = r.json()
    assert (home["kind"], home["name"], home["radiusM"]) == ("personal", "Home", 300)
    assert await index_ids(api, placeIds=[home["id"]]) == [ids["p3"], ids["p2"], ids["p1"]]
    [entry] = (await get(api, "/api/places"))["personal"]
    assert (entry["name"], entry["count"]) == ("Home", 3)
    assert entry["cover"]["assetId"] == str(ids["p3"])
    body = await facets(api, months=["2024-05"])
    assert body["facets"]["place"]["personal"] == [{"id": home["id"], "name": "Home", "count": 2}]
    detail = await get(api, f"/api/assets/{ids['p1']}")
    assert detail["personalPlaces"] == [{"id": home["id"], "name": "Home"}]
    detail = await get(api, f"/api/places/{home['id']}")
    assert (detail["place"]["name"], detail["count"], detail["visitCount"]) == ("Home", 3, 2)
    assert {n["name"] for n in detail["nearby"]} == {"Paris", "Versailles"}
    found = (await get(api, "/api/places/search", q="hom"))["results"]
    assert found[0]["id"] == home["id"]

    # Moving it moves what it holds, and an index that names it is not "not modified".
    old = await post(api, "/api/timeline/index", placeIds=[home["id"]])
    r = await api.patch(
        f"/api/places/personal/{home['id']}", json={"lat": SYDNEY[0], "lon": SYDNEY[1]}
    )
    assert (r.status_code, r.json()["name"]) == (200, "Home")
    new = await post(api, "/api/timeline/index", placeIds=[home["id"]])
    assert old.headers["etag"] != new.headers["etag"]
    assert await index_ids(api, placeIds=[home["id"]]) == [ids["s1"]]

    # Nobody else's.
    who.be("bob")
    await add_asset(app, who.library("bob"), **at(SYDNEY))
    assert await index_ids(api, placeIds=[home["id"]]) == []
    assert await get(api, "/api/places/personal") == []
    assert "Home" not in (await api.get("/api/places")).text
    assert (await get(api, "/api/places/search", q="home"))["results"] != []
    assert home["id"] not in (await api.get("/api/places/search", params={"q": "home"})).text
    path = f"/api/places/personal/{home['id']}"
    assert (await api.get(f"/api/places/{home['id']}")).status_code == 404
    assert (await api.patch(path, json={"name": "Mine"})).status_code == 404
    assert (await api.delete(path)).status_code == 404

    who.be("alice")
    assert (await api.delete(path)).status_code == 204
    assert await get(api, "/api/places/personal") == []
    for bad in ({"lat": 91}, {"lon": 181}, {"radiusM": 1}, {"name": " "}, {"colour": "red"}):
        body = {"name": "x", "lat": 0, "lon": 0, **bad}
        assert (await api.post("/api/places/personal", json=body)).status_code == 422, bad
    for i in range(50):
        r = await api.post("/api/places/personal", json={"name": f"p{i}", "lat": 0, "lon": 0})
        assert r.status_code == 201
    r = await api.post("/api/places/personal", json={"name": "more", "lat": 0, "lon": 0})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "too_many_places")


async def test_search(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    body = await get(api, "/api/places/search", q="sao paulo", limit=2)
    assert body["attribution"]["license"] == "CC-BY-4.0"
    assert {r["name"] for r in body["results"]} == {"São Paulo"}
    [paris] = (await get(api, "/api/places/search", q="Paris, France", limit=1))["results"]
    assert paris["id"] == pid("paris")
    assert (paris["region"]["name"], paris["country"]["name"]) == ("Île-de-France", "France")
    assert (paris["lat"], paris["lon"]) == (
        pytest.approx(48.85, abs=0.1),
        pytest.approx(2.35, abs=0.1),
    )
    assert (await get(api, "/api/places/search", q="!!"))["results"] == []
    for bad in ({"q": ""}, {}, {"q": "a", "limit": 51}, {"q": "x" * 101}):
        assert (await api.get("/api/places/search", params=bad)).status_code == 422


async def test_without_a_gazetteer(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path
) -> None:  # noqa: ANN001
    """An installation without the file keeps its counts and the names already stored."""
    ids = await small_world(app, who)
    app.state.settings.places_dir = tmp_path
    assert (await api.get("/api/places/search", params={"q": "goa"})).status_code == 503
    assert [c["name"] for c in (await get(api, "/api/places"))["countries"]][0] == "France"
    assert (await facets(api))["facets"]["place"]["countries"][0]["name"] == "France"
    place = (await get(api, f"/api/assets/{ids['p1']}"))["place"]
    assert (place["name"], place["region"]["name"]) == ("Paris", "Île-de-France")


# --- Shared albums ----------------------------------------------------------------------------


async def test_other_peoples_places_stay_theirs(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """In a shared album, and in both directions: nothing about where another person's photo was
    taken, nor whether it has a location. ``located``, ``at_sea`` and ``plain`` differ only in
    that, so no answer may differ for them: all three have none, as with ``hasLocation``."""
    alice, bob = who.library("alice"), who.library("bob")
    taken: dict[str, Any] = {"taken": datetime(2025, 1, 1)}
    located = await add_asset(app, bob, **at(PARIS), **taken)
    at_sea = await add_asset(app, bob, **at(OPEN_SEA), **taken)
    plain = await add_asset(app, bob, **taken)
    mine = await add_asset(app, alice, **at(PALOLEM), **taken)
    mine_plain = await add_asset(app, alice, **taken)
    theirs = [located, at_sea, plain]
    album = await add_album(app, bob, "shared", [*theirs, mine, mine_plain])
    await share(app, album, bob, who.users["alice"][0])
    await place_all(app, alice, bob)
    scope: dict[str, Any] = {"albumIds": [str(album)]}
    everything = {*theirs, mine, mine_plain}
    r = await api.post(
        "/api/places/personal",
        json={"name": "Tower", "lat": PARIS[0], "lon": PARIS[1], "radiusM": 1000},
    )
    tower = r.json()["id"]

    async def found(*places: str, **more: Any) -> set[uuid.UUID]:
        ids = set(await index_ids(api, **scope, placeIds=list(places), **more))
        r = await post(api, "/api/assets/query", **scope, placeIds=list(places), **more)
        assert {uuid.UUID(row["id"]) for row in r.json()["items"]} == ids
        return ids

    assert set(await index_ids(api, **scope)) == everything
    for places in ([pid("paris")], [pid("ile-de-france")], [pid("france")], [tower], ["unnamed"]):
        assert await found(*places) == set(), places
    assert await found("none") == {mine_plain, *theirs}
    assert set(await index_ids(api, **scope, hasLocation=False)) == {mine_plain, *theirs}
    assert await found(pid("india")) == {mine}
    assert await found(pid("france"), "unnamed", tower) == set()
    assert await found(pid("france"), pid("india"), "none", "unnamed", tower) == everything

    body = await facets(api, **scope)
    assert body["total"] == 5
    place = body["facets"]["place"]
    assert [(c["name"], c["count"]) for c in place["countries"]] == [("India", 1)]
    assert (place["none"], place["unnamed"]) == (4, 0)
    assert place["none"] == body["facets"]["location"]["withoutLocation"]
    assert [(p["name"], p["count"]) for p in place["personal"]] == [("Tower", 0)]
    assert "France" not in str(body)
    # Selected, it shows with 0, as it would if nobody had ever been there.
    body = await facets(api, **scope, placeIds=[pid("paris")])
    assert body["total"] == 0
    assert {c["name"]: c["count"] for c in body["facets"]["place"]["countries"]} == {
        "India": 1, "France": 0}  # fmt: skip
    assert [a["count"] for a in body["facets"]["album"]] == [0]

    listed = await get(api, "/api/places")
    assert [(c["name"], c["count"]) for c in listed["countries"]] == [("India", 1)]
    assert (listed["noLocation"], listed["unnamed"]) == (1, 0)
    assert [p["count"] for p in listed["personal"]] == [0]
    for place_id in (pid("paris"), pid("france"), tower):
        body = await get(api, f"/api/places/{place_id}")
        assert (body["count"], body["visits"], body["nearby"], body["children"]) == (0, [], [], [])

    details = [await get(api, f"/api/assets/{i}") for i in theirs]
    assert [(d["place"], d["personalPlaces"]) for d in details] == [(None, [])] * 3
    assert (await get(api, f"/api/assets/{mine}"))["place"]["name"] == "Kānkon"

    who.be("bob")  # the album's owner learns nothing about what Alice added
    assert await found(pid("india")) == set()
    assert await found(pid("france")) == {located}
    assert await found("none") == {plain, mine, mine_plain}
    assert await found("unnamed") == {at_sea}
    assert (await get(api, f"/api/assets/{mine}"))["place"] is None
    assert (await get(api, f"/api/assets/{located}"))["place"]["name"] == "Paris"
    assert [c["name"] for c in (await get(api, "/api/places"))["countries"]] == ["France"]


async def test_places_of_photos_shared_with_their_location(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """With locations included, the album's place filter, facet and details have the owner's
    photos. What the owner calls places stays theirs, and so does everyone's list of places."""
    alice, bob = who.library("alice"), who.library("bob")
    taken: dict[str, Any] = {"taken": datetime(2025, 1, 1)}
    located = await add_asset(app, bob, **at(PARIS), **taken)
    at_sea = await add_asset(app, bob, **at(OPEN_SEA), **taken)
    plain = await add_asset(app, bob, **taken)
    mine = await add_asset(app, alice, **at(PALOLEM), **taken)
    unshared = await add_asset(app, bob, **at(SYDNEY), **taken)
    album = await add_album(app, bob, "shared", [located, at_sea, plain, mine])
    await share(app, album, bob, who.users["alice"][0])
    await place_all(app, alice, bob)
    paris, france = pid("paris"), pid("france")
    spot = {"lat": PARIS[0], "lon": PARIS[1], "radiusM": 1000}

    who.be("bob")
    await api.put(f"/api/places/{paris}/name", json={"name": "Secret den"})
    r = await api.post("/api/places/personal", json={"name": "Bob's home", **spot})
    bobs_home = r.json()["id"]
    who.be("alice")
    await api.put(f"/api/places/{france}/name", json={"name": "Hexagone"})
    r = await api.post("/api/places/personal", json={"name": "Tower", **spot})
    tower = r.json()["id"]

    async def include(column: str, on: bool) -> None:
        async with app.state.sessionmaker() as db:
            await db.execute(
                update(AlbumShare).where(AlbumShare.album_id == album).values({column: on})
            )
            await db.commit()

    scope: dict[str, Any] = {"albumIds": [str(album)]}

    async def found(*places: str) -> set[uuid.UUID]:
        return set(await index_ids(api, **scope, placeIds=list(places)))

    for on in (True, False):  # and back again
        await include("include_location", on)
        assert await found(paris) == await found(france) == ({located} if on else set())
        assert await found(tower) == ({located} if on else set())
        assert await found(bobs_home) == set()  # not a place Alice can name, on or off
        assert await found("unnamed") == ({at_sea} if on else set())
        assert await found("none") == ({plain} if on else {located, at_sea, plain})
        body = await facets(api, **scope)
        place = body["facets"]["place"]
        countries = [(c["name"], c["customName"], c["count"]) for c in place["countries"]]
        india, hexagone = ("India", None, 1), ("France", "Hexagone", 1)
        assert sorted(countries) == ([hexagone, india] if on else [india])
        assert (place["none"], place["unnamed"]) == ((1, 1) if on else (3, 0))
        assert [(p["name"], p["count"]) for p in place["personal"]] == [("Tower", int(on))]

        detail = await get(api, f"/api/assets/{located}")
        if on:
            assert (detail["place"]["name"], detail["place"]["customName"]) == ("Paris", None)
            assert detail["place"]["country"]["customName"] == "Hexagone"
            assert [p["name"] for p in detail["personalPlaces"]] == ["Tower"]
        else:
            assert (detail["place"], detail["personalPlaces"]) == (None, [])
        # The list, visits and nearby places are Alice's own photos, on or off.
        listed = await get(api, "/api/places")
        assert [(c["name"], c["count"]) for c in listed["countries"]] == [("India", 1)]
        assert [p["count"] for p in listed["personal"]] == [0]
        page = await get(api, f"/api/places/{paris}")
        assert (page["count"], page["visits"], page["nearby"]) == (0, [], [])
        for answer in (body, detail, listed, page):
            assert "Secret den" not in str(answer) and "Bob's home" not in str(answer)
            assert "Australia" not in str(answer)
        assert (await api.get(f"/api/assets/{unshared}")).status_code == 404

    # A contributor's choice is about their own photos, for the album's owner too.
    who.be("bob")
    assert await found(pid("india")) == set()
    assert (await get(api, f"/api/assets/{mine}"))["place"] is None
    await include("own_location", True)
    assert await found(pid("india")) == {mine}
    assert (await get(api, f"/api/assets/{mine}"))["place"]["name"] == "Kānkon"
    assert [c["name"] for c in (await get(api, "/api/places"))["countries"]] == [
        "Australia", "France"]  # fmt: skip
    text = str(await facets(api, **scope))
    assert "Hexagone" not in text and "Tower" not in text


# --- A 100 000-asset library -------------------------------------------------------------------

BULK_PLACES = 500

BULK_LOCATE = """
WITH spots AS (
    SELECT * FROM unnest(
        CAST(:lats AS float8[]), CAST(:lons AS float8[]), CAST(:places AS integer[])
    ) WITH ORDINALITY AS t(lat, lon, place, n)
), numbered AS (
    SELECT id, row_number() OVER (ORDER BY id) AS g FROM assets WHERE library_id = :lib
)
UPDATE assets SET {columns}
FROM numbered LEFT JOIN spots ON spots.n = numbered.g % :count + 1 AND numbered.g % 5 <> 0
WHERE assets.id = numbered.id
"""


# What each takes on a CI runner, in yardsticks (speedkit).
USUAL = {
    "facets": 2.9,
    "facets, a country": 2.6,
    "facets, a city + year": 2.1,
    "index, a country": 0.9,
    "index, a city": 0.15,
    "listing, a city": 0.15,
    "places": 1.45,
    "a country": 1.4,
    "a city": 0.9,
    "search": 0.17,
}


async def test_a_100k_library(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    """80 000 photos with a location, in 500 cities."""
    alice = who.library("alice")
    await bulk_library(app, who, 100_000)
    cities = [n for n in (G.node(i) for i in range(4000)) if n.kind == "city"][:BULK_PLACES]
    places = [node.id for c in cities if (node := G.locate(c.lat, c.lon)) is not None]
    assert len(places) == BULK_PLACES
    spots = {
        "lats": [c.lat for c in cities],
        "lons": [c.lon for c in cities],
        "places": places,
        "lib": alice,
        "count": BULK_PLACES,
    }

    async def bulk(columns: str, **more: Any) -> None:
        async with app.state.engine.begin() as conn:
            try:
                async with conn.begin_nested():
                    await conn.execute(text("SET LOCAL session_replication_role = replica"))
            except DBAPIError:
                pass  # not a superuser: slower, with the triggers
            await conn.execute(text(BULK_LOCATE.format(columns=columns)), {**spots, **more})
        async with app.state.engine.begin() as conn:
            await conn.execute(text("ANALYZE assets"))

    # One photo in five has no location (``bulk_library`` gave some of them one).
    await bulk("gps_lat = spots.lat, gps_lon = spots.lon")
    async with app.state.sessionmaker() as db:
        started = time.perf_counter()
        result = await backfill(db, G, alice)
        backfill_s = time.perf_counter() - started
    assert result == BackfillResult(BACKFILL_LIMIT, True)
    await bulk("place_id = spots.place, place_version = :version", version=PLACE_VERSION)
    async with app.state.sessionmaker() as db:
        started = time.perf_counter()
        assert await backfill(db, G, alice) == BackfillResult(0, False)
        idle_ms = (time.perf_counter() - started) * 1000

    for i in range(3):
        r = await api.post(
            "/api/places/personal",
            json={"name": f"p{i}", "lat": cities[i].lat, "lon": cities[i].lon},
        )
        assert r.status_code == 201
    listed = await get(api, "/api/places")
    assert sum(c["count"] for c in listed["countries"]) == 80_000
    assert listed["noLocation"] == 20_000
    biggest = listed["countries"][0]
    body = await facets(api, placeIds=[biggest["id"]])
    assert body["total"] == biggest["count"]

    calls: dict[str, tuple[str, dict[str, Any] | None]] = {
        "facets": ("/api/facets", {}),
        "facets, a country": ("/api/facets", {"placeIds": [biggest["id"]]}),
        "facets, a city + year": ("/api/facets", {"placeIds": [str(places[0])], "years": [2025]}),
        "index, a country": ("/api/timeline/index", {"placeIds": [biggest["id"]]}),
        "index, a city": ("/api/timeline/index", {"placeIds": [str(places[0])]}),
        "listing, a city": ("/api/assets/query", {"placeIds": [str(places[0])]}),
        "places": ("/api/places", None),
        "a country": (f"/api/places/{biggest['id']}", None),
        "a city": (f"/api/places/{places[0]}", None),
        "search": ("/api/places/search?q=zzzz", None),
    }
    # As in test_facets_api: rounds of calls, the best round's p95 is asserted.
    rounds: dict[str, list[float]] = {name: [] for name in calls}
    relative: dict[str, list[float]] = {name: [] for name in calls}
    yardstick = Yardstick(app)
    for round_no in range(3):
        before = await yardstick.measure()
        for name, (path, body) in calls.items():
            took = p95(await timed(api, path, body, warm=round_no == 0, runs=15))
            after = await yardstick.measure()
            rounds[name].append(took)
            relative[name].append(took / ((before + after) / 2))
            before = after
    figures = ", ".join(
        f"{k} {min(v):.0f} ({'/'.join(f'{x:.0f}' for x in v)})" for k, v in rounds.items()
    )
    warnings.warn(
        TimingReport(
            f"100k places: backfill {BACKFILL_LIMIT / backfill_s:.0f} photos/s, idle run "
            f"{idle_ms:.0f} ms; p95 of the best round (all rounds), ms: {figures}; "
            f"{yardstick.report(relative)}"
        ),
        stacklevel=1,
    )
    # Guards against a plan that goes wrong, not targets (see test_facets_api).
    assert backfill_s < 120
    assert too_slow(relative, USUAL) == {}
