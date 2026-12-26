"""The shared filter model, facet counts and sort orders against Postgres (OP-036).

* exact counts on a small library, the shapes of the answers, access, trash, purge and RAW twins;
* every facet count equals the result count after selecting that value (200 random filters);
* the sort orders page without gaps or repeats, and the index follows them;
* strict validation on all four routes;
* a 100 000-asset library: the figures are in the CI log's warnings summary.
"""

import random
import time
import uuid
import warnings
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from speedkit import Yardstick, no_collecting, too_slow
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from timelinekit import decode

from openphotos.config import DEFAULT_PLACES_DIR
from openphotos.db.models import (
    Album,
    AlbumAsset,
    AlbumShare,
    Asset,
    AssetTag,
    Camera,
    PersonalPlace,
    Tag,
)
from openphotos.ids import uuid7
from openphotos.jobs.places import backfill
from openphotos.library import filters
from openphotos.library.facets import facet_counts
from openphotos.library.filters import BBox, Filter
from openphotos.library.listing import count_of
from openphotos.library.places import resolve_circles
from openphotos.places.gazetteer import load_gazetteer


class TimingReport(UserWarning):
    """Measurements printed in the warnings summary."""


async def set_columns(app: FastAPI, asset_id: uuid.UUID, **values: object) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == asset_id).values(**values))
        await db.commit()


async def add_camera(
    app: FastAPI, library: uuid.UUID, make: str, model: str, lens: str = ""
) -> uuid.UUID:
    camera = Camera(id=uuid7(), library_id=library, make=make, model=model, lens=lens)
    async with app.state.sessionmaker() as db:
        db.add(camera)
        await db.commit()
    return camera.id


async def add_album(
    app: FastAPI, library: uuid.UUID, name: str, members: list[uuid.UUID]
) -> uuid.UUID:
    album = Album(id=uuid7(), library_id=library, name=name)
    async with app.state.sessionmaker() as db:
        db.add(album)
        await db.flush()
        db.add_all(AlbumAsset(album_id=album.id, asset_id=a, library_id=library) for a in members)
        await db.commit()
    return album.id


async def share(app: FastAPI, album: uuid.UUID, owner: uuid.UUID, user: uuid.UUID) -> None:
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=album,
                library_id=owner,
                email=f"{user}@example.test",
                user_id=user,
                role="contributor",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()


async def post(api: httpx.AsyncClient, path: str, **body: object) -> httpx.Response:
    return await api.post(path, json=body)


async def facets(api: httpx.AsyncClient, **body: object) -> dict[str, Any]:
    r = await post(api, "/api/facets", **body)
    assert r.status_code == 200, r.text
    return r.json()


def by_value(entries: list[dict[str, Any]]) -> dict[str, int]:
    return {e["value"]: e["count"] for e in entries}


async def index_ids(api: httpx.AsyncClient, **body: object) -> list[uuid.UUID]:
    r = await post(api, "/api/timeline/index", **body)
    assert r.status_code == 200, r.text
    return decode(r.content).ids


# --- A small library with exact numbers --------------------------------------------------------


async def small_library(app: FastAPI, who: Who) -> dict[str, uuid.UUID]:
    alice = who.library("alice")
    me = who.users["alice"][0]
    canon = await add_camera(app, alice, "Canon", "EOS R5", "RF24-70mm")
    sony = await add_camera(app, alice, "Sony", "A7 IV", "FE 35mm")
    ids: dict[str, uuid.UUID] = {}
    common: dict[str, Any] = {"uploaded_by": me, "width": 6000, "height": 4000}

    async def put(name: str, taken: datetime, **cols: Any) -> None:
        ids[name] = await add_asset(app, alice, taken=taken, **{**common, **cols})

    await put("a1", datetime(2024, 6, 10, 9), file_name="IMG_1.jpg", camera_id=canon,
              gps_lat=48.85, gps_lon=2.35, favorite=True, bytes=3000)  # fmt: skip
    await put("a2", datetime(2024, 6, 11, 9), file_name="IMG_2.jpg", camera_id=canon,
              width=4000, height=6000, bytes=2000)  # fmt: skip
    await put("a3", datetime(2024, 7, 1, 9), file_name="Screenshot_1.png", mime="image/png",
              width=1000, height=1000, bytes=500)  # fmt: skip
    await put("a4", datetime(2023, 12, 25, 9), file_name="MOV_1.mp4", mime="video/mp4",
              kind="video", width=1920, height=1080, camera_id=sony, gps_lat=-33.9, gps_lon=151.2,
              duration_ms=5000, bytes=90000)  # fmt: skip
    ids["a5"] = await add_asset(app, alice, taken=datetime(2023, 6, 10, 9), file_name="DSC_1.JPG",
                                camera_id=canon, **common)  # fmt: skip
    ids["a5raw"] = await add_asset(
        app, alice, taken=datetime(2023, 6, 10, 9), file_name="DSC_1.NEF",
        mime="image/x-nikon-nef", is_raw=True, paired_with=ids["a5"], camera_id=canon,
        **common,
    )  # fmt: skip
    await set_columns(app, ids["a5"], paired_with=ids["a5raw"])
    await put("a6", datetime(2022, 1, 1, 9), file_name="PANO_1.jpg", width=12000, height=3000)
    await put("gone", datetime(2024, 6, 10, 10), file_name="trashed.jpg",
              trashed_at=datetime.now(UTC))  # fmt: skip
    await put("purged", datetime(2024, 6, 10, 11), file_name="purged.jpg",
              trashed_at=datetime.now(UTC), purge_requested_at=datetime.now(UTC))  # fmt: skip
    return ids


@pytest.mark.anyio
async def test_exact_counts(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await small_library(app, who)
    body = await facets(api)
    assert body["total"] == 6  # the RAW twin, the trashed and the purge-marked are not counted
    f = body["facets"]
    assert f["date"]["years"] == [
        {"year": 2024, "count": 3, "months": [
            {"month": "2024-07", "count": 1}, {"month": "2024-06", "count": 2}]},
        {"year": 2023, "count": 2, "months": [
            {"month": "2023-12", "count": 1}, {"month": "2023-06", "count": 1}]},
        {"year": 2022, "count": 1, "months": [{"month": "2022-01", "count": 1}]},
    ]  # fmt: skip
    assert by_value(f["kind"]) == {"photo": 5, "video": 1, "raw": 1, "screenshot": 1}
    assert by_value(f["cameraMake"]) == {"Canon": 3, "Sony": 1}
    assert f["cameraModel"] == [
        {"make": "Canon", "value": "EOS R5", "count": 3},
        {"make": "Sony", "value": "A7 IV", "count": 1},
    ]
    assert by_value(f["lens"]) == {"RF24-70mm": 3, "FE 35mm": 1}
    assert f["location"] == {"withLocation": 2, "withoutLocation": 4}
    assert by_value(f["fileType"]) == {"image/jpeg": 4, "image/png": 1, "video/mp4": 1}
    assert by_value(f["orientation"]) == {"landscape": 4, "portrait": 1, "square": 1, "panorama": 1}
    assert f["favorite"] == 1
    assert f["album"] == []
    assert [(u["name"], u["count"]) for u in f["uploadedBy"]] == [("alice", 6)]
    assert body["syncToken"]

    # Selecting a value of one facet leaves that facet's own counts alone, and narrows the others.
    body = await facets(api, kinds=["video"])
    assert body["total"] == 1
    f = body["facets"]
    assert by_value(f["kind"]) == {"photo": 5, "video": 1, "raw": 1, "screenshot": 1}
    assert by_value(f["cameraMake"]) == {"Sony": 1}
    assert by_value(f["fileType"]) == {"video/mp4": 1}
    assert [y["year"] for y in f["date"]["years"]] == [2023]

    body = await facets(api, cameraMakes=["Canon"], kinds=["raw"])
    assert body["total"] == 1  # the JPEG of the pair stands for it
    f = body["facets"]
    assert by_value(f["cameraMake"]) == {"Canon": 1}
    assert by_value(f["kind"])["photo"] == 3  # Canon: a1, a2 and the pair
    assert by_value(f["kind"])["raw"] == 1

    # The date facet leaves the whole date selection out, so the histogram still shows every year.
    body = await facets(api, years=[2024], kinds=["photo"])
    assert [y["year"] for y in body["facets"]["date"]["years"]] == [2024, 2023, 2022]
    assert body["total"] == 3

    # Selected values nobody has are listed with 0.
    body = await facets(api, cameraMakes=["Leica"], fileTypes=["image/tiff"])
    assert body["total"] == 0
    assert by_value(body["facets"]["cameraMake"])["Leica"] == 0
    assert by_value(body["facets"]["fileType"])["image/tiff"] == 0
    assert ids  # keep the names for the failure messages


@pytest.mark.anyio
async def test_every_filter_selects_what_it_says(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    ids = await small_library(app, who)
    me = who.users["alice"][0]

    async def names(**body: object) -> set[str]:
        found = set(await index_ids(api, **body))
        return {k for k, v in ids.items() if v in found}

    assert await names() == {"a1", "a2", "a3", "a4", "a5", "a6"}
    assert await names(years=[2023]) == {"a4", "a5"}
    assert await names(months=["2024-06", "2023-12"]) == {"a1", "a2", "a4"}
    assert await names(years=[2022], months=["2024-07"]) == {"a3", "a6"}  # OR within the facet
    assert await names(takenFrom="2024-06-11", takenTo="2024-07-01") == {"a2"}  # to is exclusive
    assert await names(takenFrom="2024-06-11T09:00:00") == {"a2", "a3"}
    assert await names(onThisDay="06-10") == {"a1", "a5"}
    assert await names(onThisDay="02-29") == set()
    assert await names(kinds=["raw"]) == {"a5"}
    assert await names(kinds=["screenshot"]) == {"a3"}
    assert await names(kinds=["video", "screenshot"]) == {"a3", "a4"}
    assert await names(kind="video") == {"a4"}
    assert await names(cameraMakes=["Sony"]) == {"a4"}
    assert await names(cameraModels=["EOS R5"]) == {"a1", "a2", "a5"}
    assert await names(lenses=["FE 35mm"]) == {"a4"}
    assert await names(cameraMakes=["Canon"], lenses=["FE 35mm"]) == set()  # AND across facets
    assert await names(hasLocation=True) == {"a1", "a4"}
    assert await names(hasLocation=False) == {"a2", "a3", "a5", "a6"}
    assert await names(bbox={"west": 0, "south": 40, "east": 10, "north": 50}) == {"a1"}
    assert await names(bbox={"west": 100, "south": -50, "east": -170, "north": 0}) == {"a4"}
    assert await names(fileTypes=["image/png", "video/mp4"]) == {"a3", "a4"}
    assert await names(orientations=["square"]) == {"a3"}
    assert await names(orientations=["panorama"]) == {"a6"}
    assert await names(orientations=["portrait", "square"]) == {"a2", "a3"}
    assert await names(favorite=True) == {"a1"}
    assert await names(uploadedBy=[str(me)]) == {"a1", "a2", "a3", "a4", "a5", "a6"}
    assert await names(uploadedBy=[str(uuid7())]) == set()
    assert await names(q="img_") == {"a1", "a2"}  # a substring, and "_" is not a wildcard
    assert await names(q="DSC") == {"a5"}
    assert await names(includeRawPairs=True) >= {"a5", "a5raw"}
    assert await names(includeRawPairs=True, kinds=["raw"]) == {"a5", "a5raw"}


@pytest.mark.anyio
async def test_rows_carry_the_location_for_the_map(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """OP-045: the map places rows by their `location`; a shared album's foreign rows carry none."""
    ids = await small_library(app, who)
    r = await post(api, "/api/assets/query", hasLocation=True, limit=10)
    assert r.status_code == 200, r.text
    located = {row["id"]: row["location"] for row in r.json()["items"]}
    assert located == {
        str(ids["a1"]): {"lat": 48.85, "lon": 2.35},
        str(ids["a4"]): {"lat": -33.9, "lon": 151.2},
    }
    r = await post(api, "/api/assets/query", hasLocation=False, limit=10)
    assert {row["location"] for row in r.json()["items"]} == {None}

    bob, b_user = who.library("bob"), who.users["bob"][0]
    theirs = await add_asset(
        app, bob, taken=datetime(2025, 1, 1), uploaded_by=b_user, gps_lat=1.0, gps_lon=2.0
    )
    shared = await add_album(app, bob, "shared", [theirs])
    await share(app, shared, bob, who.users["alice"][0])
    r = await post(api, "/api/assets/query", albumIds=[str(shared)])
    assert r.status_code == 200, r.text
    [row] = r.json()["items"]
    assert (row["mine"], row["location"]) == (False, None)


EVERYWHERE = {"west": -180, "south": -90, "east": 180, "north": 90}


@pytest.mark.anyio
async def test_no_filter_tells_where_another_persons_photo_was_taken(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """OP-063: to every location filter, facet, count and index, another person's photo in a
    shared album has no location, whether it has one or not. `located` and `plain` differ only in
    that, so no request may answer differently for the two."""
    alice, bob = who.library("alice"), who.library("bob")
    a_user, b_user = who.users["alice"][0], who.users["bob"][0]
    common: dict[str, Any] = {"taken": datetime(2025, 1, 1), "width": 6000, "height": 4000}
    located = await add_asset(app, bob, uploaded_by=b_user, gps_lat=48.85, gps_lon=2.35, **common)
    plain = await add_asset(app, bob, uploaded_by=b_user, **common)
    mine = await add_asset(app, alice, uploaded_by=a_user, gps_lat=48.86, gps_lon=2.36, **common)
    mine_plain = await add_asset(app, alice, uploaded_by=a_user, **common)
    shared = await add_album(app, bob, "shared", [located, plain, mine, mine_plain])
    await share(app, shared, bob, a_user)

    async def answers(**body: Any) -> tuple[set[uuid.UUID], dict[str, Any]]:
        """The ids found (both listing routes and the index must agree) and the facets."""
        scope: dict[str, Any] = {"albumIds": [str(shared)], **body}
        r = await post(api, "/api/assets/query", **scope)
        assert r.status_code == 200, r.text
        found = {uuid.UUID(row["id"]) for row in r.json()["items"]}
        assert set(await index_ids(api, **scope)) == found, body
        params = dict(scope)
        if box := params.pop("bbox", None):
            params["bbox"] = ",".join(str(box[k]) for k in ("west", "south", "east", "north"))
        r = await api.get("/api/assets", params=params)
        assert r.status_code == 200, r.text
        assert {uuid.UUID(row["id"]) for row in r.json()["items"]} == found, body
        counts = await facets(api, **scope)
        assert counts["total"] == len(found), body
        return found, counts["facets"]

    near = {"west": 2, "south": 48, "east": 3, "north": 49}
    wrapped = {"west": 170, "south": -90, "east": 100, "north": 90}  # over the antimeridian
    located_filters: list[dict[str, Any]] = [
        {"hasLocation": True},
        {"bbox": near},
        {"bbox": EVERYWHERE},
        {"bbox": wrapped},
        {"hasLocation": True, "bbox": near},
    ]
    combined: list[dict[str, Any]] = [
        {},
        {"years": [2025]},
        {"kinds": ["photo"], "orientations": ["landscape"]},
        {"uploadedBy": [str(b_user)]},
        {"uploadedBy": [str(a_user), str(b_user)], "fileTypes": ["image/jpeg"], "q": "img"},
    ]
    for other in combined:
        theirs_only = other.get("uploadedBy") == [str(b_user)]
        own = set() if theirs_only else {mine}
        own_plain = set() if theirs_only else {mine_plain}
        for body in located_filters:
            found, f = await answers(**body, **other)
            assert found == own, (body, other)
            # Counts under a location selection leave them out; `location` ignores its own.
            assert sum(u["count"] for u in f["uploadedBy"] if u["id"] == str(b_user)) == 0
            assert [a["count"] for a in f["album"]] == [len(own)]
            assert f["location"] == {
                "withLocation": len(own),
                "withoutLocation": len(own_plain) + 2,
            }
        found, _ = await answers(hasLocation=False, **other)
        assert found == own_plain | {located, plain}, other
        assert (await answers(hasLocation=False, bbox=EVERYWHERE, **other))[0] == set()
        assert (await answers(**other))[0] == own | own_plain | {located, plain}

    # Bob, whose album and photos these are, searches his own as before, and not Alice's.
    who.be("bob")
    assert (await answers(hasLocation=True))[0] == {located}
    assert (await answers(bbox=near))[0] == {located}
    found, f = await answers(hasLocation=False)
    assert found == {plain, mine, mine_plain}
    assert f["location"] == {"withLocation": 1, "withoutLocation": 3}
    assert await index_ids(api, hasLocation=True) == [located]
    assert await index_ids(api, hasLocation=False) == [plain]


# --- Access ------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_access_and_albums(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    a_user, b_user = who.users["alice"][0], who.users["bob"][0]
    mine = [
        await add_asset(
            app,
            alice,
            taken=datetime(2024, 1, d + 1),
            uploaded_by=a_user,
            width=10,
            height=5,
            file_name=f"a{d}.jpg",
        )  # fmt: skip
        for d in range(4)
    ]
    theirs = [
        await add_asset(
            app,
            bob,
            taken=datetime(2025, 1, d + 1),
            uploaded_by=b_user,
            width=5,
            height=10,
            file_name=f"b{d}.jpg",
        )  # fmt: skip
        for d in range(3)
    ]
    private = await add_album(app, bob, "private", theirs[:1])
    shared = await add_album(app, bob, "shared", [theirs[1], theirs[2], mine[0]])
    own = await add_album(app, alice, "own", mine[1:3])
    await share(app, shared, bob, a_user)

    # Alice sees her library; the facets know nothing of Bob's.
    body = await facets(api)
    assert body["total"] == 4
    assert by_value(body["facets"]["orientation"]) == {
        "landscape": 4, "portrait": 0, "square": 0, "panorama": 0}  # fmt: skip
    # Albums: her own and the one shared with her; not Bob's private one. Counts come from the
    # album's members that match the rest of the filter, whoever's library they are in.
    albums = {a["name"]: a for a in body["facets"]["album"]}
    assert set(albums) == {"own", "shared"}
    assert (albums["own"]["count"], albums["own"]["own"]) == (2, True)
    assert (albums["shared"]["count"], albums["shared"]["own"]) == (3, False)

    body = await facets(api, albumIds=[str(shared)])
    assert body["total"] == 3
    assert [y["year"] for y in body["facets"]["date"]["years"]] == [2025, 2024]
    assert {u["name"]: u["count"] for u in body["facets"]["uploadedBy"]} == {"alice": 1, "bob": 2}
    assert set(await index_ids(api, albumIds=[str(shared)])) == {theirs[1], theirs[2], mine[0]}
    r = await api.get("/api/assets", params={"album": str(shared), "limit": "50"})
    assert {row["id"] for row in r.json()["items"]} == {
        str(theirs[1]), str(theirs[2]), str(mine[0])}  # fmt: skip

    # Two albums: OR within the facet.
    both = await index_ids(api, albumIds=[str(shared), str(own)])
    assert set(both) == {theirs[1], theirs[2], mine[0], mine[1], mine[2]}
    # Uploaded by is a facet in a shared album.
    assert set(await index_ids(api, albumIds=[str(shared)], uploadedBy=[str(b_user)])) == {
        theirs[1], theirs[2]}  # fmt: skip

    # An album Alice cannot read is the same 404 as one that does not exist.
    for path in ("/api/facets", "/api/timeline/index", "/api/assets/query"):
        for missing in (private, uuid7()):
            r = await post(api, path, albumIds=[str(missing)])
            assert r.status_code == 404, (path, r.text)
            assert r.json()["detail"]["code"] == "not_found"
        r = await post(api, path, albumId=str(private))
        assert r.status_code == 404
    assert (await api.get("/api/assets", params={"album": str(private)})).status_code == 404

    # Bob sees his library, and Alice's favorites do not leak into the shared album's counts.
    await set_columns(app, mine[0], favorite=True)
    who.be("bob")
    body = await facets(api)
    assert body["total"] == 3
    body = await facets(api, albumIds=[str(shared)], favorite=True)
    assert body["total"] == 0  # a favorite is the viewer's own
    body = await facets(api, albumIds=[str(shared)])
    assert body["facets"]["favorite"] == 0
    assert {a["name"] for a in body["facets"]["album"]} == {"private", "shared"}


@pytest.mark.anyio
async def test_trash_purge_and_pairs_are_never_counted(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    ids = await small_library(app, who)
    album = await add_album(app, who.library("alice"), "x", [ids["a5raw"], ids["gone"], ids["a1"]])
    body = await facets(api, albumIds=[str(album)])
    # The album holds the RAW of the pair, and the pair counts once, as its JPEG.
    assert body["total"] == 2
    assert {a["name"]: a["count"] for a in body["facets"]["album"]} == {"x": 2}
    assert set(await index_ids(api, albumIds=[str(album)])) == {ids["a1"], ids["a5"]}
    # Both files with includeRawPairs.
    body = await facets(api, albumIds=[str(album)], includeRawPairs=True)
    assert body["total"] == 3
    # The JPEG in the trash: the RAW shows on its own again.
    await set_columns(app, ids["a5"], trashed_at=datetime.now(UTC))
    body = await facets(api)
    assert body["total"] == 6
    assert by_value(body["facets"]["kind"])["raw"] == 1


# --- Every count is what selecting it gives ----------------------------------------------------

MAKES = ("Canon", "Sony", "Apple")
NAMES = (
    ("IMG_%04d.jpg", "image/jpeg"),
    ("Screenshot_%04d.png", "image/png"),
    ("DSC_%04d.jpg", "image/jpeg"),
    ("MOV_%04d.mp4", "video/mp4"),
    ("Photo %04d.heic", "image/heic"),
)
MIMES = ("image/jpeg", "image/png", "video/mp4", "image/heic")
SHAPES = ((6000, 4000), (4000, 6000), (3000, 3000), (12000, 3000), (1920, 1080), (None, None))


# Two cities of one region, another region, another country, no region, open sea, anywhere.
SPOTS = (
    (48.86, 2.35),
    (48.80, 2.12),
    (43.30, 5.37),
    (15.01, 74.02),
    (1.28, 103.86),
    (30.0, -40.0),
    (-16.8, 179.7),
)


async def random_library(app: FastAPI, who: Who) -> dict[str, Any]:
    rng = random.Random(36)
    alice, bob = who.library("alice"), who.library("bob")
    a_user, b_user = who.users["alice"][0], who.users["bob"][0]
    cameras: dict[uuid.UUID, list[uuid.UUID | None]] = {alice: [None], bob: [None]}
    for lib in (alice, bob):
        for make, model, lens in (
            ("Canon", "EOS R5", "RF24-70mm"),
            ("Canon", "EOS R5", "RF50mm"),
            ("Sony", "A7 IV", "FE 35mm"),
            ("Apple", "iPhone 15", ""),
        ):
            cameras[lib].append(await add_camera(app, lib, make, model, lens))
    assets: list[Asset] = []

    def build(lib: uuid.UUID, user: uuid.UUID, n: int) -> Asset:
        i = len(assets)
        pattern, mime = rng.choice(NAMES)
        width, height = rng.choice(SHAPES)
        gps = rng.random() < 0.4
        spot = rng.choice(SPOTS)
        taken = datetime(2022, 1, 1) + timedelta(seconds=rng.randrange(3 * 365 * 86400))
        asset_id = uuid7()
        return Asset(
            id=asset_id,
            library_id=lib,
            sha256=f"{i:064x}",
            file_name=pattern % n,
            mime=mime,
            kind="video" if mime == "video/mp4" else "photo",
            bytes=rng.randrange(1000, 90000),
            width=width,
            height=height,
            taken_at_local=taken,
            uploaded_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=i),
            uploaded_by=user,
            favorite=rng.random() < 0.15,
            gps_lat=spot[0] + rng.uniform(-0.2, 0.2) if gps else None,
            gps_lon=spot[1] + rng.uniform(-0.2, 0.2) if gps else None,
            camera_id=rng.choice(cameras[lib]),
        )

    for n in range(260):
        assets.append(build(alice, a_user, n))
    for n in range(40):
        assets.append(build(bob, b_user, n))
    # RAW+JPEG pairs, a trashed and a purge-marked asset among them.
    raws: list[Asset] = []
    for jpeg in assets[:20]:
        raws.append(
            Asset(
                id=uuid7(), library_id=jpeg.library_id, sha256=f"{len(assets) + len(raws):064x}",
                file_name=jpeg.file_name.rsplit(".", 1)[0] + ".NEF", mime="image/x-nikon-nef",
                kind="photo", is_raw=True, bytes=50000, width=jpeg.width, height=jpeg.height,
                taken_at_local=jpeg.taken_at_local, uploaded_by=jpeg.uploaded_by,
                camera_id=jpeg.camera_id, paired_with=jpeg.id,
            )
        )  # fmt: skip
    lone_raws = [
        Asset(
            id=uuid7(), library_id=alice, sha256=f"{900 + i:064x}", file_name=f"LONE_{i}.CR3",
            mime="image/x-canon-cr3", kind="photo", is_raw=True, bytes=70000, width=6000,
            height=4000, taken_at_local=datetime(2023, 5, 1 + i), uploaded_by=a_user,
        )
        for i in range(3)
    ]  # fmt: skip
    for asset in assets[20:26]:
        asset.trashed_at = datetime.now(UTC)
    for asset in assets[26:29]:
        asset.trashed_at = datetime.now(UTC)
        asset.purge_requested_at = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        db.add_all(assets)
        await db.flush()
        db.add_all([*raws, *lone_raws])
        await db.flush()
        for raw in raws:
            await db.execute(
                update(Asset).where(Asset.id == raw.paired_with).values(paired_with=raw.id)
            )
        await db.commit()
    # Tags on some photos, for a pair on one of its files or on both, and Bob's in his library.
    words = [Tag(id=uuid7(), library_id=alice, name=n) for n in ("Beach", "beach hut", "img", "-")]
    his = Tag(id=uuid7(), library_id=bob, name="Beach")
    draw = random.Random(30)
    async with app.state.sessionmaker() as db:
        db.add_all([*words, his])
        await db.flush()
        for asset in (*assets, *raws):
            tags = [t for t in words if draw.random() < 0.2] if asset.library_id == alice else [his]
            db.add_all(
                AssetTag(asset_id=asset.id, tag_id=t.id, library_id=asset.library_id) for t in tags
            )
        await db.commit()
    gazetteer = load_gazetteer(DEFAULT_PLACES_DIR)
    homes = (
        PersonalPlace(library_id=alice, name="Home", lat=48.86, lon=2.35, radius_m=12_000),
        PersonalPlace(library_id=alice, name="Boat", lat=-16.8, lon=179.95, radius_m=30_000),
        PersonalPlace(library_id=bob, name="Bob's", lat=48.86, lon=2.35, radius_m=50_000),
    )
    async with app.state.sessionmaker() as db:
        for lib in (alice, bob):
            await backfill(db, gazetteer, lib)
        db.add_all(homes)
        await db.commit()
    live = [a for a in assets if a.trashed_at is None]
    alice_live = [a.id for a in live if a.library_id == alice]
    bob_live = [a.id for a in live if a.library_id == bob]
    # The album holds some RAWs rather than their JPEGs.
    in_a = alice_live[:40] + [r.id for r in raws[3:8]]
    own_a = await add_album(app, alice, "A", in_a)
    own_b = await add_album(app, alice, "B", alice_live[30:90])
    shared = await add_album(app, bob, "C", [*bob_live[:20], *alice_live[100:110]])
    await share(app, shared, bob, a_user)
    return {
        "albums": [own_a, own_b, shared],
        "uploaders": [a_user, b_user],
        "places": [
            gazetteer.search(q)[0].id
            for q in ("france", "ile-de-france", "paris", "goa", "singapore")
        ],
        "personal": [h.id for h in homes],
        "tags": [t.id for t in (*words, his)],
        "gazetteer": gazetteer,
        "alice": alice,
        "user": a_user,
    }


def selecting(flt: Filter, facet: str, value: str) -> Filter:
    """``flt`` with the selection of ``facet`` replaced by ``value`` alone."""
    if facet == "kind":
        return replace(flt, kinds=(value,))
    if facet == "cameraMake":
        return replace(flt, camera_makes=(value,))
    if facet == "cameraModel":
        return replace(flt, camera_models=(value,))
    if facet == "lens":
        return replace(flt, lenses=(value,))
    if facet == "location":
        return replace(flt, has_location=(value == "with"), bbox=None)
    if facet == "place":
        only: dict[str, Any] = {
            "none": {"place_none": True},
            "unnamed": {"place_unnamed": True},
        }.get(value, {"places": (int(value),)} if value.isdecimal() else {})
        return replace(flt, **{**NO_PLACE, **only})
    if facet == "personal":
        return replace(flt, **{**NO_PLACE, "personal_places": (uuid.UUID(value),)})
    if facet == "fileType":
        return replace(flt, file_types=(value,))
    if facet == "orientation":
        return replace(flt, orientations=(value,))
    if facet == "favorite":
        return replace(flt, favorite=True)
    if facet == "album":
        return replace(flt, albums=(uuid.UUID(value),))
    if facet == "uploadedBy":
        return replace(flt, uploaded_by=(uuid.UUID(value),))
    if facet == "tags":
        return replace(flt, tags=(uuid.UUID(value),))
    if facet == "year":
        return replace(flt, **{**NO_DATE, "years": (int(value),)})
    if facet == "month":
        return replace(flt, **{**NO_DATE, "months": (value,)})
    raise AssertionError(facet)


NO_PLACE: dict[str, Any] = {
    "places": (),
    "personal_places": (),
    "place_none": False,
    "place_unnamed": False,
    "circles": (),
}
NO_DATE: dict[str, Any] = {
    "taken_from": None,
    "taken_to": None,
    "years": (),
    "months": (),
    "on_this_day": None,
}


def random_filter(rng: random.Random, world: dict[str, Any]) -> Filter:
    def some(pool: tuple[Any, ...] | list[Any], p: float = 0.3) -> tuple[Any, ...]:
        return tuple(rng.sample(list(pool), rng.randint(1, 2))) if rng.random() < p else ()

    flt = Filter(
        favorite=rng.random() < 0.1,
        albums=some(world["albums"], 0.15),
        q=rng.choice(["img", "dsc", "photo", "_0", "beach"]) if rng.random() < 0.1 else None,
        include_raw_pairs=rng.random() < 0.15,
        kinds=some(filters.MEDIA_KINDS),
        camera_makes=some(MAKES),
        camera_models=some(("EOS R5", "A7 IV", "iPhone 15")),
        lenses=some(("RF24-70mm", "RF50mm", "FE 35mm", "")),
        has_location=rng.choice([None, None, True, False]),
        bbox=BBox(-90, -30, 90, 30) if rng.random() < 0.1 else None,
        file_types=some(MIMES + ("image/x-canon-cr3",)),
        orientations=some(filters.ORIENTATIONS),
        uploaded_by=some(world["uploaders"], 0.1),
        places=some(world["places"], 0.15),
        personal_places=some(world["personal"], 0.05),
        place_none=rng.random() < 0.05,
        place_unnamed=rng.random() < 0.05,
        tags=some(world["tags"], 0.2),
        tags_all=rng.random() < 0.5,
    )
    date = rng.random()
    if date < 0.1:
        flt = replace(flt, years=some((2022, 2023, 2024), 1.0))
    elif date < 0.2:
        flt = replace(flt, months=some(("2022-03", "2023-07", "2024-11", "2024-12"), 1.0))
    elif date < 0.3:
        flt = replace(flt, taken_from=datetime(2023, 1, 1), taken_to=datetime(2023, 9, 1))
    elif date < 0.35:
        flt = replace(flt, on_this_day=rng.choice(["01-01", "06-15", "12-31"]))
    return flt


@pytest.mark.anyio
async def test_each_count_equals_selecting_it(app: FastAPI, who: Who) -> None:
    world = await random_library(app, who)
    alice, user = world["alice"], world["user"]
    rng = random.Random(2036)
    checked = 0
    nonzero = 0
    for i in range(200):
        flt = random_filter(rng, world)
        if i == 130:  # the rest with the locations of the photos shared with Alice (OP-063)
            async with app.state.sessionmaker() as db:
                await db.execute(update(AlbumShare).values(include_location=True))
                await db.commit()
        async with app.state.sessionmaker() as db:
            flt = await resolve_circles(db, alice, flt)
            result = await facet_counts(db, alice, user, flt, world["gazetteer"])
            c = result.counts
            assert result.total == await db.scalar(select(count_of(alice, flt))), flt
            expected: list[tuple[str, str, int, Filter]] = []

            def add(
                facet: str,
                value: str,
                count: int,
                flt: Filter = flt,
                into: list[tuple[str, str, int, Filter]] = expected,
            ) -> None:
                into.append((facet, value, count, selecting(flt, facet, value)))

            for k in c.kind:
                add("kind", k.value, k.count)
            for m in c.camera_make:
                add("cameraMake", m.value, m.count)
            for cm in c.camera_model:
                add("cameraModel", cm.value, cm.count)
            for lens in c.lens:
                add("lens", lens.value, lens.count)
            add("location", "with", c.location.with_location)
            add("location", "without", c.location.without_location)
            add("place", "none", c.place.none)
            add("place", "unnamed", c.place.unnamed)
            for country in c.place.countries:
                add("place", country.id, country.count)
                for region in country.regions:
                    add("place", region.id, region.count)
                for city in (*country.cities, *(x for r in country.regions for x in r.cities)):
                    add("place", city.id, city.count)
            assert [p.name for p in c.place.personal] == ["Boat", "Home"]  # not Bob's
            for p in c.place.personal:
                add("personal", p.id, p.count)
            for ft in c.file_type:
                add("fileType", ft.value, ft.count)
            for o in c.orientation:
                add("orientation", o.value, o.count)
            add("favorite", "", c.favorite)
            for a in c.album:
                add("album", str(a.id), a.count)
            for u in c.uploaded_by:
                add("uploadedBy", str(u.id), u.count)
            assert not [t for t in c.tags if t.id == world["tags"][-1]]  # Bob's
            for tag in c.tags:
                add("tags", str(tag.id), tag.count)
            months = [(m.month, m.count) for y in c.date.years for m in y.months]
            for month, count in rng.sample(months, min(5, len(months))):
                add("month", month, count)
            for y in c.date.years:
                add("year", str(y.year), y.count)
            assert sum(y.count for y in c.date.years) == sum(m[1] for m in months)
            for facet, value, count, selected in expected:
                selected = await resolve_circles(db, alice, selected)
                got = await db.scalar(select(count_of(alice, selected)))
                assert got == count, (facet, value, count, got, flt)
                checked += 1
                nonzero += count > 0
    assert checked > 3000
    assert nonzero > 1000  # the filters leave something to count


@pytest.mark.anyio
async def test_the_date_histogram_counts_every_bucket_once(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    await random_library(app, who)
    body = await facets(api)
    years = body["facets"]["date"]["years"]
    assert [y["year"] for y in years] == sorted((y["year"] for y in years), reverse=True)
    assert sum(y["count"] for y in years) == body["total"]
    for y in years:
        assert y["count"] == sum(m["count"] for m in y["months"])
        assert all(m["month"].startswith(f"{y['year']:04d}-") for m in y["months"])
        keys = [m["month"] for m in y["months"]]
        assert keys == sorted(keys, reverse=True)


# --- Sort orders -------------------------------------------------------------------------------


async def paged(api: httpx.AsyncClient, sort: str, limit: int = 4, **body: object) -> list[str]:
    out: list[str] = []
    cursor = None
    for _ in range(100):
        r = await post(api, "/api/assets/query", sort=sort, limit=limit, cursor=cursor, **body)
        assert r.status_code == 200, r.text
        page = r.json()
        out += [row["id"] for row in page["items"]]
        cursor = page["nextCursor"]
        if cursor is None:
            return out
    raise AssertionError("did not end")


@pytest.mark.anyio
async def test_sort_orders_page_without_gaps_and_the_index_follows(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    names = [
        "banana",
        "Apple",
        "cherry",
        "applesauce",
        "Date",
        "elder",
        "fig",
        "Grape",
        "honey",
        "ice",
    ]
    rows: dict[uuid.UUID, tuple[str, int, datetime, datetime]] = {}
    for i, name in enumerate(names):
        taken = datetime(2024, 1, 1) + timedelta(days=(i * 7) % 10)
        uploaded = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=(i * 3) % 7)
        size = [500, 100, 500, 300, 100, 900, 300, 500, 100, 700][i]  # ties on purpose
        asset = await add_asset(
            app, alice, taken=taken, uploaded=uploaded, file_name=f"{name}.jpg", bytes=size
        )
        rows[asset] = (name.lower(), size, taken, uploaded)
    ids = list(rows)

    def expect(key: Any, reverse: bool) -> list[str]:
        # ``id`` breaks every tie in the direction of the order.
        return [str(i) for i in sorted(ids, key=lambda i: (key(rows[i]), i), reverse=reverse)]

    orders = {
        "taken-desc": expect(lambda r: r[2], True),
        "taken-asc": expect(lambda r: r[2], False),
        "uploaded-desc": expect(lambda r: r[3], True),
        "uploaded-asc": expect(lambda r: r[3], False),
        "name-asc": expect(lambda r: r[0], False),
        "name-desc": expect(lambda r: r[0], True),
        "size-desc": expect(lambda r: r[1], True),
        "size-asc": expect(lambda r: r[1], False),
    }
    for sort, want in orders.items():
        assert await paged(api, sort) == want, sort
        listed = await api.get("/api/assets", params={"sort": sort, "limit": "50"})
        assert [r["id"] for r in listed.json()["items"]] == want, sort
        r = await post(api, "/api/timeline/index", sort=sort)
        assert r.status_code == 200
        assert [str(i) for i in decode(r.content).ids] == want, sort
        key = "uploaded" if sort.startswith("uploaded") else "taken"
        assert r.headers["x-openphotos-index-key"] == key
    # A page after the first, over GET, in an order that is not the default.
    first = (await api.get("/api/assets", params={"sort": "size-desc", "limit": "3"})).json()
    second = (
        await api.get(
            "/api/assets",
            params={"sort": "size-desc", "limit": "3", "cursor": first["nextCursor"]},
        )
    ).json()
    assert [r["id"] for r in first["items"] + second["items"]] == orders["size-desc"][:6]
    # Filtered, and the keys of the uploaded order are the upload times.
    r = await post(api, "/api/timeline/index", sort="uploaded-asc", years=[2024])
    out = decode(r.content)
    first_row = rows[out.ids[0]]
    assert out.keys_us[0] == int(first_row[3].timestamp() * 1_000_000)
    # The sort is part of the ETag.
    a = await post(api, "/api/timeline/index", sort="name-asc")
    b = await post(api, "/api/timeline/index", sort="name-desc")
    assert a.headers["etag"] != b.headers["etag"]
    # A cursor of another order is refused, not misread.
    r = await post(api, "/api/assets/query", sort="size-desc", cursor=first["nextCursor"])
    assert r.status_code == 200
    r = await post(api, "/api/assets/query", sort="name-asc", cursor=first["nextCursor"])
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "bad_cursor"


@pytest.mark.anyio
async def test_the_listing_filters_like_the_index(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    await random_library(app, who)
    rng = random.Random(5)
    for body in (
        {"kinds": ["video", "raw"], "hasLocation": True},
        {"orientations": ["portrait"], "years": [2023]},
        {"cameraMakes": ["Canon"], "lenses": ["RF50mm", "FE 35mm"], "favorite": True},
        {"fileTypes": ["image/png"], "includeRawPairs": True},
        {"onThisDay": "06-15", "bbox": {"west": -180, "south": -90, "east": 180, "north": 90}},
        {"q": "dsc", "months": ["2022-03", "2023-07"]},
    ):
        for sort in rng.sample(filters.SORTS, 3):
            listed = await paged(api, sort, 100, **body)
            r = await post(api, "/api/timeline/index", sort=sort, **body)
            assert [str(i) for i in decode(r.content).ids] == listed, (body, sort)
            if "bbox" not in body and "onThisDay" not in body:
                assert (await facets(api, **body))["total"] == len(listed), body


# --- Validation --------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_strict_validation_on_every_route(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    for path in ("/api/facets", "/api/timeline/index", "/api/assets/query"):
        r = await post(api, path, colour="red")
        assert r.status_code == 422, path
        assert r.json()["detail"][0]["type"] == "extra_forbidden"
        for body, code in (
            ({"months": ["2024-1"]}, "invalid_month"),
            ({"onThisDay": "13-01"}, "invalid_on_this_day"),
            ({"takenFrom": "2024-02-01", "takenTo": "2024-01-01"}, "date_range_inverted"),
            ({"bbox": {"west": 0, "south": 5, "east": 1, "north": 1}}, "invalid_bbox"),
            ({"kinds": ["burst"]}, "literal_error"),
            ({"orientations": ["tall"]}, "literal_error"),
        ):
            r = await post(api, path, **body)
            assert r.status_code == 422, (path, body)
            assert code in {e["type"] for e in r.json()["detail"]}, (path, r.text)
    for path in ("/api/timeline/index", "/api/assets/query"):
        r = await post(api, path, sort="random")
        assert r.status_code == 422
    r = await api.get("/api/assets", params={"colour": "red", "limit": "1"})
    assert r.status_code == 200  # a GET ignores parameters it does not know
    r = await api.get("/api/assets", params={"bbox": "1,2"})
    assert r.status_code == 422
    # The earlier parameters of the listing still work.
    r = await api.get(
        "/api/assets", params={"favorite": "true", "includeRawPairs": "true", "limit": "10"}
    )
    assert r.status_code == 200


# --- A 100 000-asset library -------------------------------------------------------------------

BULK_CAMERAS = 6

BULK_INSERT = """
INSERT INTO assets (
    id, library_id, sha256, file_name, mime, kind, bytes, taken_at_local, taken_at_sort,
    uploaded_at, uploaded_by, width, height, favorite, duration_ms, camera_id, gps_lat, gps_lon,
    is_raw, preview_status
)
SELECT
    gen_random_uuid(), :lib, md5(g::text) || md5((g + 1000000)::text),
    CASE WHEN g % 40 = 1 THEN 'Screenshot_' || g || '.png' ELSE 'IMG_' || g || '.JPG' END,
    CASE WHEN g % 20 = 0 THEN 'video/mp4' WHEN g % 7 = 0 THEN 'image/heic'
         WHEN g % 40 = 1 THEN 'image/png' ELSE 'image/jpeg' END,
    CASE WHEN g % 20 = 0 THEN 'video' ELSE 'photo' END,
    1000 + (g * 7919) % 90000000,
    timestamp '2026-12-01' - g * interval '37 minutes',
    timestamp '2026-12-01' - g * interval '37 minutes',
    timestamptz '2026-12-01 12:00+00' - ((g * 13) % 5000) * interval '1 minute',
    :user,
    CASE g % 6 WHEN 0 THEN 4000 WHEN 1 THEN 6000 WHEN 2 THEN 3000 WHEN 3 THEN 12000 ELSE 5000 END,
    CASE g % 6 WHEN 0 THEN 6000 WHEN 1 THEN 4000 WHEN 2 THEN 3000 WHEN 3 THEN 3000 ELSE 3500 END,
    g % 33 = 0,
    CASE WHEN g % 20 = 0 THEN 30000 END,
    (SELECT id FROM cameras WHERE library_id = :lib ORDER BY id OFFSET g % :cameras LIMIT 1),
    CASE WHEN g % 3 = 0 THEN ((g * 37) % 12000) / 100.0 - 60 END,
    CASE WHEN g % 3 = 0 THEN ((g * 53) % 36000) / 100.0 - 180 END,
    g % 50 = 0,
    'ready'
FROM generate_series(1, :n) AS g
"""


async def bulk_library(app: FastAPI, who: Who, n: int) -> tuple[str, list[uuid.UUID]]:
    alice = who.library("alice")
    for i in range(BULK_CAMERAS):
        await add_camera(
            app,
            alice,
            ("Canon", "Sony", "Apple")[i % 3],
            f"Model {i // 2}",
            ("RF24-70mm", "RF50mm", "FE 35mm", "")[i % 4],
        )
    async with app.state.engine.begin() as conn:
        mode = "triggers off"
        try:
            async with conn.begin_nested():
                await conn.execute(text("SET LOCAL session_replication_role = replica"))
        except DBAPIError:
            mode = "triggers on"
        await conn.execute(
            text(BULK_INSERT),
            {"lib": alice, "user": who.users["alice"][0], "n": n, "cameras": BULK_CAMERAS},
        )
        album_ids: list[uuid.UUID] = []
        for i in range(20):
            album = uuid7()
            album_ids.append(album)
            await conn.execute(
                text("INSERT INTO albums (id, library_id, name) VALUES (:id, :lib, :name)"),
                {"id": album, "lib": alice, "name": f"Album {i}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO album_assets (album_id, asset_id, library_id) "
                    "SELECT :album, id, :lib FROM assets WHERE library_id = :lib "
                    "ORDER BY id OFFSET :skip LIMIT 2000"
                ),
                {"album": album, "lib": alice, "skip": i * 4000},
            )
    async with app.state.engine.begin() as conn:
        await conn.execute(text("ANALYZE assets"))
        await conn.execute(text("ANALYZE album_assets"))
    return mode, album_ids


def p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]


# What each takes on a CI runner, in yardsticks (speedkit).
USUAL = {
    "facets": 2.6,
    "year": 0.45,
    "camera+year": 0.4,
    "video": 0.4,
    "location": 1.0,
    "uploaded-desc": 0.3,
    "album": 0.2,
}


@pytest.mark.anyio
async def test_a_100k_library(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    n = 100_000
    started = time.perf_counter()
    mode, albums = await bulk_library(app, who, n)
    insert_s = time.perf_counter() - started

    body = await facets(api)
    assert body["total"] == n
    assert sum(y["count"] for y in body["facets"]["date"]["years"]) == body["total"]

    filters_: list[dict[str, Any]] = [
        {},
        {"kinds": ["video"]},
        {"cameraMakes": ["Canon"], "hasLocation": True},
        {"favorite": True},
        {"years": [2025, 2026], "orientations": ["landscape"]},
        {"albumIds": [str(albums[3])]},
        {"fileTypes": ["image/heic", "image/png"], "q": "img"},
        {"bbox": {"west": -60, "south": -20, "east": 60, "north": 20}},
    ]
    index_filters: dict[str, dict[str, Any]] = {
        "all": {},
        "year": {"years": [2025]},
        "camera+year": {"cameraMakes": ["Canon"], "years": [2024, 2025]},
        "video": {"kinds": ["video"]},
        "location": {"hasLocation": True},
        "uploaded-desc": {"sort": "uploaded-desc", "kinds": ["photo"], "favorite": True},
        "album": {"albumIds": [str(albums[3])]},
    }
    # A shared CI runner has bad moments (one call in thirty can take ten times as long), so
    # each figure is the p95 of a round of 30 calls; the best of three rounds is asserted, and
    # all of them are printed.
    facet_rounds: list[float] = []
    facet_all: list[float] = []
    index_rounds: dict[str, list[float]] = {name: [] for name in index_filters}
    relative: dict[str, list[float]] = {name: [] for name in USUAL}
    yardstick = Yardstick(app)
    for round_no in range(3):
        before = await yardstick.measure()
        samples: list[float] = []
        for body_filter in filters_:
            samples += await timed(api, "/api/facets", body_filter, warm=round_no == 0, runs=15)
        facet_rounds.append(p95(samples))
        facet_all += samples
        after = await yardstick.measure()
        relative["facets"].append(facet_rounds[-1] / ((before + after) / 2))
        for name, body_filter in index_filters.items():
            before = after
            index_rounds[name].append(
                p95(
                    await timed(
                        api,
                        "/api/timeline/index",
                        body_filter,
                        warm=round_no == 0,
                        runs=8 if name == "all" else 30,
                    )
                )
            )
            after = await yardstick.measure()
            if name != "all":
                relative[name].append(index_rounds[name][-1] / ((before + after) / 2))

    explain = await explain_facets(app, who.library("alice"))
    plans = await explain_indexes(app, who.library("alice"))
    figures = ", ".join(
        f"{k} {min(v):.0f} ({'/'.join(f'{x:.0f}' for x in v)})" for k, v in index_rounds.items()
    )
    warnings.warn(
        TimingReport(
            f"100k facets ({mode}, insert {insert_s:.1f} s): p95 by round "
            f"{'/'.join(f'{x:.0f}' for x in facet_rounds)} ms, max {max(facet_all):.0f} ms over "
            f"{len(facet_all)} calls; filtered timeline index p95, best round (all rounds), ms: "
            f"{figures}; {yardstick.report(relative)}. Facets plan (jit off): "
            + " | ".join(explain)
            + " ## Index plans: "
            + " ## ".join(plans)
            + " ## Phases: "
            + await phases(app, who.library("alice"), api)
        ),
        stacklevel=1,
    )
    # The targets (facets p95 300 ms, filtered index p95 150 ms) are measured, not asserted at
    # the millisecond: the shared CI runner changes speed by a factor of two between runs (the
    # same plan: 234 ms in one run, 415 ms in another), so a hard 300 would fail runs for the
    # runner's sake. This guards against a regression to something clearly slower (a missing
    # index, a plan that goes wrong), against fixed work that is timed in between (speedkit); the
    # figures are in the report above and in the README.
    assert too_slow(relative, USUAL) == {}
    # The unfiltered timeline index, 100 000 rows, is OP-034's figure.
    assert min(index_rounds["all"]) < 4000


async def timed(
    api: httpx.AsyncClient, path: str, body: dict[str, Any] | None, *, warm: bool, runs: int = 30
) -> list[float]:
    """Milliseconds of each call: a POST, or a GET without a ``body``."""

    async def call() -> httpx.Response:
        return await (api.get(path) if body is None else post(api, path, **body))

    if warm:  # the first calls warm the caches and the plans
        for _ in range(3):
            assert (await call()).status_code == 200
    out: list[float] = []
    with no_collecting():
        for _ in range(runs):
            started = time.perf_counter()
            r = await call()
            out.append((time.perf_counter() - started) * 1000)
            assert r.status_code == 200, r.text
    return out


async def phases(app: FastAPI, library: uuid.UUID, api: httpx.AsyncClient) -> str:
    """Where the time of a filtered index goes: the query, the encoding, the compression."""
    from openphotos.library import timeline

    out = []
    flt = Filter(years=(2025,))
    for label, prepare in (("prepared", 5), ("not prepared", None)):
        runs = []
        for _ in range(10):
            async with app.state.sessionmaker() as db:
                raw = await (await db.connection()).get_raw_connection()
                raw.driver_connection.prepare_threshold = prepare  # pyright: ignore
                started = time.perf_counter()
                await timeline.index_rows(db, library, flt)
                runs.append(f"{(time.perf_counter() - started) * 1000:.0f}")
        out.append(f"year query x10 {label}: " + "/".join(runs))
    for years in ([2025], [2024, 2025], [2025]):
        started = time.perf_counter()
        r = await post(api, "/api/timeline/index", years=years)
        out.append(
            f"http {years}: {(time.perf_counter() - started) * 1000:.0f} ms, "
            f"{len(r.content)} B decoded, {r.headers.get('content-length')} B sent, "
            f"{r.headers.get('content-encoding')}"
        )
    for name, flt in (
        ("year", Filter(years=(2025,))),
        ("camera+year", Filter(camera_makes=("Canon",), years=(2024, 2025))),
        ("location", Filter(has_location=True)),
    ):
        async with app.state.sessionmaker() as db:
            started = time.perf_counter()
            rows = await timeline.index_rows(db, library, flt)
            query_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        payload = timeline.encode_index(rows, 0)
        encode_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        timeline.gzip_payload(payload)
        gzip_ms = (time.perf_counter() - started) * 1000
        out.append(
            f"{name}: {len(rows)} rows, query {query_ms:.0f} ms, encode {encode_ms:.0f} ms, "
            f"gzip {gzip_ms:.0f} ms"
        )
    return "; ".join(out)


async def explain(app: FastAPI, stmt: Any) -> list[str]:
    """The plan with timings, JIT off as the queries run, trimmed to the lines that matter."""
    async with app.state.engine.connect() as conn:
        await conn.exec_driver_sql("SET jit = off")
        compiled = stmt.compile(dialect=conn.dialect, compile_kwargs={"render_postcompile": True})
        result = await conn.exec_driver_sql(
            "EXPLAIN (ANALYZE, BUFFERS) " + str(compiled), compiled.params
        )
        lines = [str(line).strip()[:170] for line in result.scalars()]
    keep = ("Scan", "Sort", "Aggregate", "Execution", "Planning", "Filter", "Index Cond")
    return [line for line in lines if any(k in line for k in keep)][:14]


async def explain_facets(app: FastAPI, library: uuid.UUID) -> list[str]:
    from openphotos.library import facets as facets_module

    stmt = facets_module._statement(library, Filter())  # pyright: ignore[reportPrivateUsage]
    return await explain(app, stmt)


async def explain_indexes(app: FastAPI, library: uuid.UUID) -> list[str]:
    from openphotos.library import timeline

    out = []
    for name, flt in (
        ("year", Filter(years=(2025,))),
        ("location", Filter(has_location=True)),
    ):
        lines = await explain(app, timeline.index_select(library, flt))
        out.append(f"{name}: " + " | ".join(lines))
    return out
