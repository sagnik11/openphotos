"""Setting locations against Postgres (OP-047): set, remove and reset, one photo and many, RAW+JPEG
pairs, If-Match conflicts, that the metadata stage keeps an edit (media/test_media_handler.py has
the stage itself), suggestions, and that nobody else's photos are changed, used or told about."""

import uuid
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import select
from test_facets_api import add_album, set_columns, share
from test_places_api import OPEN_SEA, PALOLEM, PARIS, SYDNEY, VERSAILLES, at, get, place_all

from openphotos.db.models import Asset, AssetMetadata
from openphotos.ids import uuid7
from openphotos.library.locations import (
    Located,
    LocationEdit,
    Position,
    Target,
    edit_asset,
    merged,
    nearest,
    one_place,
)
from openphotos.places.gazetteer import PLACE_VERSION

pytestmark = pytest.mark.anyio

T0 = datetime(2023, 7, 14, 10, 0, 0)
DATED = {"taken_at_source": "exif", "taken_at_confidence": "high"}


def exif(position: tuple[float, float], alt: float | None = 35.0) -> dict[str, Any]:
    return {**at(position), "gps_alt": alt, "gps_source": "exif"}


async def photo(app: FastAPI, lib: uuid.UUID, minutes: float = 0, **columns: Any) -> uuid.UUID:
    taken = T0 + timedelta(minutes=minutes)
    return await add_asset(app, lib, taken=taken, **{**DATED, **columns})


async def patch(
    api: httpx.AsyncClient, asset: uuid.UUID, headers: dict[str, str] | None = None, **body: object
) -> httpx.Response:
    return await api.patch(f"/api/assets/{asset}/location", json=body, headers=headers)


async def put(
    api: httpx.AsyncClient, asset: uuid.UUID, position: tuple[float, float]
) -> dict[str, Any]:
    r = await patch(api, asset, mode="set", lat=position[0], lon=position[1])
    assert r.status_code == 200, r.text
    return r.json()


async def send(api: httpx.AsyncClient, path: str, body: dict[str, Any]) -> Any:
    r = await api.post(path, json=body)
    assert r.status_code == 200, (path, r.text)
    return r.json()


async def bulk(api: httpx.AsyncClient, ids: list[uuid.UUID], **body: Any) -> Any:
    return await send(api, "/api/assets/location", {"assetIds": [str(i) for i in ids], **body})


async def near(api: httpx.AsyncClient, *ids: uuid.UUID) -> list[dict[str, Any]]:
    body = {"assetIds": [str(i) for i in ids]}
    return (await send(api, "/api/assets/location/suggestions", body))["suggestions"]


async def days(api: httpx.AsyncClient, *asked: date) -> list[dict[str, Any]]:
    body = {"days": [d.isoformat() for d in asked]}
    return (await send(api, "/api/assets/location/days", body))["days"]


async def stored(app: FastAPI, asset_id: uuid.UUID) -> tuple[Any, ...]:
    async with app.state.sessionmaker() as db:
        a = (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()
        return a.gps_lat, a.gps_lon, a.gps_alt, a.gps_source


async def pair(
    app: FastAPI, lib: uuid.UUID, jpeg: dict[str, Any], raw: dict[str, Any]
) -> tuple[uuid.UUID, uuid.UUID]:
    a = await photo(app, lib, file_name="DSC_1.JPG", **jpeg)
    b = await photo(
        app, lib, file_name="DSC_1.NEF", mime="image/x-nikon-nef", is_raw=True, paired_with=a, **raw
    )
    await set_columns(app, a, paired_with=b)
    return a, b


# --- One photo --------------------------------------------------------------------------------


async def test_set_remove_and_reset(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    a = await photo(app, lib, **exif(PARIS))
    await place_all(app, lib)
    before = await get(api, f"/api/assets/{a}")
    assert before["locationEdit"] is None and before["place"]["name"] == "Paris"
    token = (await get(api, "/api/library"))["syncToken"]

    r = await patch(api, a, mode="set", lat=PALOLEM[0], lon=PALOLEM[1])
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["location"] == {"lat": PALOLEM[0], "lon": PALOLEM[1]}
    assert row["rev"] > before["row"]["rev"] and r.headers["etag"] == f'"{row["rev"]}"'
    assert await stored(app, a) == (*PALOLEM, None, "user")  # the old altitude is not of here
    body = await get(api, f"/api/assets/{a}")  # the place too, without waiting for a job
    assert body["place"]["name"] == "Kānkon"
    assert body["locationEdit"] == {"original": {"lat": PARIS[0], "lon": PARIS[1]}}
    changes = await get(api, "/api/changes", since=token)
    assert [x["id"] for x in changes["assets"]] == [str(a)]

    await put(api, a, SYDNEY)  # a second edit keeps what the file says, not the first edit
    body = await get(api, f"/api/assets/{a}")
    assert body["locationEdit"] == {"original": {"lat": PARIS[0], "lon": PARIS[1]}}

    row = (await patch(api, a, mode="remove")).json()
    assert row["location"] is None
    assert await stored(app, a) == (None, None, None, "user")
    body = await get(api, f"/api/assets/{a}")
    assert body["place"] is None and body["locationEdit"]["original"] is not None

    row = (await patch(api, a, mode="reset")).json()
    assert row["location"] == {"lat": PARIS[0], "lon": PARIS[1]}
    assert await stored(app, a) == (*PARIS, 35.0, "exif")
    body = await get(api, f"/api/assets/{a}")
    assert body["place"]["name"] == "Paris" and body["locationEdit"] is None


async def test_a_photo_without_a_location(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    a = await photo(app, who.library())
    for mode in ("remove", "reset"):  # nothing to do
        r = await patch(api, a, mode=mode)
        assert (r.status_code, r.json()["rev"]) == (200, 1)
    for mode in ("remove", "reset"):  # both bring back what it was before
        await put(api, a, PARIS)
        assert (await get(api, f"/api/assets/{a}"))["locationEdit"] == {"original": None}
        assert (await patch(api, a, mode=mode)).json()["location"] is None
        assert await stored(app, a) == (None, None, None, None)
        assert (await get(api, f"/api/assets/{a}"))["locationEdit"] is None


async def test_confirming_the_position_of_the_file(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await photo(app, who.library(), **exif(PARIS, alt=None))
    row = await put(api, a, PARIS)
    assert row["rev"] == 2 and (await stored(app, a))[3] == "user"
    assert (await put(api, a, PARIS))["rev"] == 2  # the same again
    assert (await patch(api, a, mode="reset")).json()["rev"] == 3
    assert (await stored(app, a))[3] == "exif"


async def test_the_original_of_a_photo_read_before_the_column_existed(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await photo(app, who.library(), **exif(PARIS))
    async with app.state.sessionmaker() as db:
        db.add(
            AssetMetadata(
                asset_id=a, library_id=who.library(), raw={"kept": 1}, parser_version="1", iso=200
            )
        )
        await db.commit()
    await put(api, a, SYDNEY)
    async with app.state.sessionmaker() as db:
        meta = await db.get(AssetMetadata, a)
        assert meta is not None
        assert meta.gps_original == {"lat": PARIS[0], "lon": PARIS[1], "alt": 35.0}
        assert (meta.raw, meta.parser_version, meta.iso) == ({"kept": 1}, "1", 200)


async def test_validation_and_unknown_photos(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await photo(app, who.library(), **exif(PARIS))
    bodies: list[dict[str, Any]] = [
        {},
        {"mode": "guess"},
        {"mode": "set"},
        {"mode": "set", "lat": 91, "lon": 0},
        {"mode": "set", "lat": 0, "lon": 181},
        {"mode": "set", "lat": "NaN", "lon": 0},
        {"mode": "remove", "lat": 1, "lon": 1},
    ]
    for bad in bodies:
        assert (await patch(api, a, **bad)).status_code == 422, bad
    assert (await patch(api, uuid.uuid4(), mode="remove")).status_code == 404
    r = await api.patch("/api/assets/nope/location", json={"mode": "remove"})
    assert r.status_code == 404
    assert await stored(app, a) == (*PARIS, 35.0, "exif")


async def test_a_stale_revision_is_412_with_the_current_row(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await photo(app, who.library())
    rev = (await put(api, a, PARIS))["rev"]
    stale = await patch(api, a, {"If-Match": f'"{rev - 1}"'}, mode="remove")
    assert stale.status_code == 412
    detail = stale.json()["detail"]
    assert (detail["code"], detail["asset"]["rev"]) == ("conflict", rev)
    assert detail["asset"]["location"] == {"lat": PARIS[0], "lon": PARIS[1]}
    assert (await stored(app, a))[:2] == PARIS
    assert (await patch(api, a, {"If-Match": f'"{rev}"'}, mode="remove")).status_code == 200


async def test_a_pair_changes_together_and_each_file_gets_its_own_back(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    jpeg, raw = await pair(app, lib, exif(PARIS), {})  # a camera that tags only the JPEG
    await put(api, raw, PALOLEM)  # through either file
    assert (await stored(app, jpeg))[:2] == (await stored(app, raw))[:2] == PALOLEM
    async with app.state.sessionmaker() as db:
        rows = await db.execute(select(Asset.place_id, Asset.place_version))
        places = set(rows.tuples())
    assert len(places) == 1 and places.pop()[1] == PLACE_VERSION
    await patch(api, jpeg, mode="reset")
    assert await stored(app, jpeg) == (*PARIS, 35.0, "exif")
    assert await stored(app, raw) == (None, None, None, None)
    answer = await bulk(api, [jpeg], mode="set", lat=SYDNEY[0], lon=SYDNEY[1])
    assert (answer["count"], answer["skipped"]) == (1, [])
    assert (await stored(app, raw))[:2] == SYDNEY


# --- Many photos ------------------------------------------------------------------------------


async def test_bulk(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    located = await photo(app, lib, 0, **exif(PARIS))
    plain = await photo(app, lib, 1)
    trashed = await photo(app, lib, 2)
    await api.post("/api/assets/trash", json={"assetIds": [str(trashed)]})
    unknown = uuid7()
    every = [located, plain, trashed, unknown, plain]
    answer = await bulk(api, every, mode="set", lat=PALOLEM[0], lon=PALOLEM[1])
    assert answer["count"] == 2
    assert answer["skipped"] == [{"id": str(i), "reason": "not_found"} for i in (trashed, unknown)]
    changes = await get(api, "/api/changes", since=answer["syncToken"])
    assert changes["assets"] == []  # the token is after the edit
    assert await stored(app, trashed) == (None, None, None, None)
    for a in (located, plain):
        assert (await get(api, f"/api/assets/{a}"))["place"]["name"] == "Kānkon"
    # Only what is different counts.
    assert (await bulk(api, every, mode="reset"))["count"] == 2
    assert (await bulk(api, every, mode="reset"))["count"] == 0
    assert (await bulk(api, every, mode="remove"))["count"] == 1
    assert (await stored(app, located))[3] == "user"

    for ids in ([], [str(uuid7()) for _ in range(1001)]):
        r = await api.post("/api/assets/location", json={"assetIds": ids, "mode": "remove"})
        assert r.status_code == 422


# --- Suggestions ------------------------------------------------------------------------------


async def test_same_as_photos_taken_around_the_same_time(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    a = await photo(app, lib)
    await photo(app, lib, -90, **exif(PARIS))
    closest = await photo(app, lib, -20, **exif(PARIS))
    versailles = await photo(app, lib, 110, **exif(VERSAILLES))
    await photo(app, lib, 121, **exif(SYDNEY))  # over two hours later
    await photo(app, lib, 1, **exif(SYDNEY), taken_at_source="upload-time")  # not when it was taken
    trashed = await photo(app, lib, 2, **exif(SYDNEY))
    await api.post("/api/assets/trash", json={"assetIds": [str(trashed)]})
    await place_all(app, lib)
    found = await near(api, a)
    assert [(s["assetId"], s["seconds"], s["place"]["name"]) for s in found] == [
        (str(closest), -20 * 60, "Paris"),
        (str(versailles), 110 * 60, "Versailles"),
    ]
    assert (found[0]["lat"], found[0]["lon"]) == PARIS
    assert await stored(app, a) == (None, None, None, None)  # asking assigns nothing

    # A photo is no suggestion for itself, nor is the other file of its pair.
    alone, _raw = await pair(app, lib, exif(OPEN_SEA), exif(OPEN_SEA))
    assert str(alone) not in {s["assetId"] for s in await near(api, alone)}
    # A photo whose date is only when it was uploaded has no "same time".
    await set_columns(app, a, taken_at_source="upload-time")
    assert await near(api, a) == []


async def test_a_personal_place_is_named_in_a_suggestion(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    a = await photo(app, lib)
    await photo(app, lib, 5, **exif(OPEN_SEA))
    r = await api.post(
        "/api/places/personal",
        json={"name": "The boat", "lat": OPEN_SEA[0], "lon": OPEN_SEA[1], "radiusM": 200},
    )
    assert r.status_code == 201, r.text
    await place_all(app, lib)
    (only,) = await near(api, a)
    assert only["place"] is None
    assert [p["name"] for p in only["personalPlaces"]] == ["The boat"]


async def test_one_place_per_day(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    day = timedelta(days=1) / timedelta(minutes=1)
    await photo(app, lib)
    for minute in (10, 20, 30):
        await photo(app, lib, minute, **exif(PARIS))
    await photo(app, lib, 40, **exif(VERSAILLES))  # 14 km away: still one place
    await photo(app, lib, day, **exif(PARIS))
    await photo(app, lib, day + 60, **exif(SYDNEY))  # two places in a day: no telling
    await photo(app, lib, 2 * day)  # nothing located
    await photo(app, lib, 3 * day, **exif(PALOLEM), taken_at_source="file-mtime")
    await place_all(app, lib)
    asked = [T0.date() + timedelta(days=n) for n in range(5)]
    (only,) = await days(api, *asked)
    assert (only["day"], only["count"], only["place"]["name"]) == ("2023-07-14", 4, "Paris")
    assert (only["lat"], only["lon"]) == PARIS
    for bad in ([], ["2023-02-30"], ["0001-01-01"], ["2023-01-01"] * 101):
        r = await api.post("/api/assets/location/days", json={"days": bad})
        assert r.status_code == 422, bad


# --- Other people -----------------------------------------------------------------------------


async def test_other_peoples_photos_are_out_of_reach(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    hers = await photo(app, alice, 0, **exif(PARIS))
    plain = await photo(app, alice, 1)
    his = await photo(app, bob, 2)
    album = await add_album(app, alice, "Trip", [hers, plain, his])
    await share(app, album, alice, who.users["bob"][0])
    await place_all(app, alice, bob)

    who.be("bob")
    asked = {"assetIds": [str(his)]}
    alone = await send(api, "/api/assets/location/suggestions", asked)
    assert alone["suggestions"] == []  # her photo was taken two minutes before, and is in Paris
    assert await days(api, T0.date()) == []
    for a in (hers, plain):  # with a location or without: the same answers
        assert await near(api, a) == []
        bodies: list[dict[str, Any]] = [
            {"mode": "set", "lat": 1, "lon": 1},
            {"mode": "remove"},
            {"mode": "reset"},
        ]
        for body in bodies:
            assert (await patch(api, a, **body)).status_code == 404
            answer = await bulk(api, [a, his], **body)
            assert answer["skipped"] == [{"id": str(a), "reason": "not_found"}]
        assert (await get(api, f"/api/assets/{a}"))["locationEdit"] is None
    assert await stored(app, hers) == (*PARIS, 35.0, "exif")
    assert await stored(app, plain) == (None, None, None, None)

    # What he sets on his own photo stays with him, also for the album's owner.
    await put(api, his, SYDNEY)
    who.be("alice")
    assert {s["place"]["name"] for s in await near(api, plain)} == {"Paris"}
    assert [d["count"] for d in await days(api, T0.date())] == [1]
    seen = await get(api, f"/api/assets/{his}")
    assert (seen["row"]["location"], seen["place"], seen["locationEdit"]) == (None, None, None)
    # Nor does he learn that she edited hers.
    await put(api, hers, PALOLEM)
    who.be("bob")
    seen = await get(api, f"/api/assets/{hers}")
    assert (seen["row"]["location"], seen["place"], seen["locationEdit"]) == (None, None, None)


# --- Without a database -----------------------------------------------------------------------


def loaded(position: Position | None, source: str | None) -> Asset:
    return Asset(
        gps_lat=position.lat if position else None,
        gps_lon=position.lon if position else None,
        gps_alt=position.alt if position else None,
        gps_source=source,
        rev=1,
    )


async def test_removing_keeps_the_position_of_the_file_out() -> None:
    here, there = Position(1.0, 2.0, 3.0), Position(4.0, 5.0)
    remove = LocationEdit("remove")
    for source, original, after in (
        ("exif", None, "user"),  # read before 0022: the position in the row is the file's
        ("exif", here, "user"),
        ("user", here, "user"),
        ("user", None, None),  # the file has none
    ):
        asset = loaded(there, source)
        assert edit_asset(asset, original, remove)
        assert (asset.gps_lat, asset.gps_source) == (None, after)
        assert not edit_asset(asset, original, remove)


def spot(minutes: float, position: tuple[float, float], place: int | None = None) -> Located:
    return Located(uuid7(), T0 + timedelta(minutes=minutes), *position, place)


async def test_the_closest_photo_of_each_spot_is_suggested() -> None:
    target = Target(uuid7(), None, T0)
    later = Target(uuid7(), None, T0 + timedelta(minutes=100))
    a, b = spot(-30, PARIS, 1), spot(-10, PARIS, 1)
    c, d = spot(60, VERSAILLES, 2), spot(90, OPEN_SEA)
    candidates = [a, b, c, d]
    assert [s.photo for s in nearest([target], candidates)] == [b, c, d]
    assert [s.photo for s in nearest([target, later], candidates)] == [b, d, c]
    assert nearest([Target(b.id, a.id, T0)], [a, b]) == []
    assert nearest([], candidates) == [] and nearest([target], []) == []
    four = [spot(n, (n, n), n) for n in range(1, 5)]
    assert [s.photo for s in nearest([target], four)] == four[:3]


async def test_windows_and_a_single_place() -> None:
    def h(hour: int) -> datetime:
        return T0.replace(hour=hour)

    assert merged([(h(5), h(7)), (h(1), h(3)), (h(3), h(4)), (h(6), h(6))]) == [
        (h(1), h(4)),
        (h(5), h(7)),
    ]
    assert one_place([]) is None
    many = [spot(n, PARIS, 1) for n in range(200)]
    middle = one_place([*many, spot(1, VERSAILLES, 2)])
    assert middle is not None and (middle.lat, middle.lon) == PARIS
    assert one_place([*many, spot(1, SYDNEY, 3)]) is None
