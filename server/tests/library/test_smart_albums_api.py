"""Smart albums (OP-066): a saved filter gives what the same filter gives anywhere else, it is the
business of its owner alone, and it survives what it names going away."""

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from pydantic import ValidationError
from sqlalchemy import delete, update

from openphotos.api import smart_albums
from openphotos.api.smart_albums import SavedFilter
from openphotos.db.models import Album, AlbumAsset, AlbumShare
from openphotos.ids import uuid7

ALBUM = "018f0000-0000-7000-8000-000000000001"


@pytest.mark.parametrize(
    "filter_",
    [
        {"years": [2024, 2023], "kinds": ["raw"]},
        {"favorite": True},
        {"hasLocation": False, "lenses": [""]},
        {"takenFrom": "2024-06-01T00:00:00", "takenTo": "2024-09-01T00:00:00", "q": "beach"},
        {"onThisDay": "02-29", "placeIds": ["1271157", "none"], "albumIds": [ALBUM]},
    ],
)
def test_what_is_stored_is_what_was_sent(filter_: dict[str, Any]) -> None:
    assert SavedFilter.model_validate(filter_).stored() == filter_


@pytest.mark.parametrize(
    ("filter_", "error"),
    [
        ({}, "empty_filter"),
        ({"q": "  ", "years": [], "favorite": False}, "empty_filter"),
        # The page could not show these, so the album would hold less than it says.
        ({"bbox": {"west": 0, "south": 0, "east": 1, "north": 1}}, "filter_not_savable"),
        ({"years": [2024], "includeRawPairs": True}, "filter_not_savable"),
        ({"albumId": ALBUM}, "filter_not_savable"),
        ({"kind": "photo"}, "filter_not_savable"),
        ({"takenFrom": "2024-06-01T12:00:00"}, "filter_not_savable"),
        ({"months": ["2024-13"]}, "invalid_month"),
        ({"smart": 1}, "extra_forbidden"),
    ],
)
def test_what_cannot_be_stored(filter_: dict[str, Any], error: str) -> None:
    with pytest.raises(ValidationError) as caught:
        SavedFilter.model_validate(filter_)
    assert [e["type"] for e in caught.value.errors()] == [error]


async def save(api: httpx.AsyncClient, name: str, **filter_: Any) -> dict[str, Any]:
    r = await api.post("/api/smart-albums", json={"name": name, "filter": filter_})
    assert r.status_code == 201, r.text
    return r.json()


async def listed(api: httpx.AsyncClient) -> list[dict[str, Any]]:
    r = await api.get("/api/smart-albums")
    assert r.status_code == 200, r.text
    return r.json()


async def photos(api: httpx.AsyncClient, smart: dict[str, Any]) -> set[str]:
    """What the page shows: the saved filter, sent as any other."""
    r = await api.post("/api/assets/query", json={**smart["filter"], "sort": smart["sort"]})
    assert r.status_code == 200, r.text
    return {a["id"] for a in r.json()["items"]}


@pytest.mark.anyio
async def test_new_matching_photos_are_in_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    first = await add_asset(app, lib, taken=datetime(2024, 6, 1, 9))
    await add_asset(app, lib, taken=datetime(2023, 6, 1, 9))
    smart = await save(api, "2024", years=[2024])
    assert await photos(api, smart) == {str(first)}
    later = await add_asset(app, lib, taken=datetime(2024, 12, 24, 18))
    assert await photos(api, smart) == {str(first), str(later)}


@pytest.mark.anyio
async def test_save_rename_change_and_delete(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await add_asset(app, who.library(), taken=datetime(2024, 6, 1, 9))
    raw = await save(api, "RAW", kinds=["raw"])
    trip = await save(api, " alps ", years=[2024])
    assert (trip["name"], trip["sort"], trip["missingAlbums"]) == ("alps", "taken-desc", [])
    assert [s["name"] for s in await listed(api)] == ["alps", "RAW"]

    url = f"/api/smart-albums/{trip['id']}"
    r = await api.patch(url, json={"name": "Alps"})
    assert (r.json()["name"], r.json()["filter"]) == ("Alps", {"years": [2024]})
    r = await api.patch(url, json={"filter": {"years": [2023]}, "sort": "size-desc"})
    assert (r.json()["name"], r.json()["filter"], r.json()["sort"]) == (
        "Alps",
        {"years": [2023]},
        "size-desc",
    )
    assert (await api.patch(url, json={"filter": {}})).status_code == 422
    assert (await api.patch(url, json={"name": " "})).status_code == 422
    assert next(s for s in await listed(api) if s["id"] == trip["id"])["filter"] == {
        "years": [2023]
    }

    assert (await api.delete(url)).status_code == 204
    assert (await api.delete(url)).status_code == 404
    assert (await api.patch(url, json={"name": "x"})).status_code == 404
    assert [s["id"] for s in await listed(api)] == [raw["id"]]
    assert await photos(api, {"filter": {}, "sort": "taken-desc"}) == {str(photo)}  # photos stay


@pytest.mark.anyio
async def test_it_is_its_owners_alone(who: Who, api: httpx.AsyncClient) -> None:
    mine = await save(api, "Mine", years=[2024])
    before = (await api.get("/api/albums")).json()
    who.be("bob")
    url = f"/api/smart-albums/{mine['id']}"
    assert await listed(api) == []
    assert (await api.patch(url, json={"name": "x"})).status_code == 404
    assert (await api.delete(url)).status_code == 404
    who.be("alice")
    assert await listed(api) == [mine]
    # It is no album: nothing that shares or lists albums knows its id.
    assert before == []
    assert (await api.get(f"/api/albums/{mine['id']}")).status_code == 404
    r = await api.post(
        f"/api/albums/{mine['id']}/shares", json={"email": "bob@example.test", "role": "viewer"}
    )
    assert r.status_code == 404


@pytest.mark.anyio
async def test_a_library_has_a_limit(
    who: Who, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smart_albums, "MAX_SMART_ALBUMS", 1)
    await save(api, "One", favorite=True)
    r = await api.post("/api/smart-albums", json={"name": "Two", "filter": {"favorite": True}})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "too_many_smart_albums")


@pytest.mark.anyio
async def test_a_shared_album_in_the_filter(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    """Bob's smart album names an album Alice shares with him: where her photo was taken stays
    hidden until she includes locations, and the smart album ends with the share."""
    alice = who.library()
    photo = await add_asset(app, alice, gps_lat=47.0, gps_lon=8.0)
    album = uuid7()
    async with app.state.sessionmaker() as db:
        db.add(Album(id=album, library_id=alice, name="Trip"))
        await db.flush()
        db.add(AlbumAsset(album_id=album, asset_id=photo, library_id=alice))
        await db.commit()

    who.be("bob")
    body = {"name": "Located", "filter": {"albumIds": [str(album)], "hasLocation": True}}
    assert (await api.post("/api/smart-albums", json=body)).status_code == 404  # not shared yet
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=album,
                library_id=alice,
                email="bob@example.test",
                user_id=who.users["bob"][0],
                role="viewer",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()
    located = await save(api, "Located", albumIds=[str(album)], hasLocation=True)
    await save(api, "Own", years=[2024])
    assert await photos(api, located) == set()

    async def shares(statement: Any) -> None:
        async with app.state.sessionmaker() as db:
            await db.execute(statement)
            await db.commit()

    await shares(update(AlbumShare).values(include_location=True))
    assert await photos(api, located) == {str(photo)}

    await shares(delete(AlbumShare))
    assert {s["name"]: s["missingAlbums"] for s in await listed(api)} == {
        "Located": [str(album)],
        "Own": [],
    }
    r = await api.post("/api/assets/query", json=located["filter"])
    assert r.status_code == 404
    # It can still be renamed, changed and deleted.
    url = f"/api/smart-albums/{located['id']}"
    assert (await api.patch(url, json={"name": "Old"})).json()["missingAlbums"] == [str(album)]
    r = await api.patch(url, json={"filter": located["filter"]})
    assert r.status_code == 404
    r = await api.patch(url, json={"filter": {"hasLocation": True}})
    assert r.json()["missingAlbums"] == []


@pytest.mark.anyio
async def test_a_personal_place_that_is_gone_matches_nothing(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    await add_asset(app, who.library(), gps_lat=47.0, gps_lon=8.0)
    smart = await save(api, "Home", placeIds=[str(uuid.uuid4())])
    assert await photos(api, smart) == set()
