"""The shared library (``openphotos.sharing.library``): who sees whose photos in every state of the
switches, on every way there is to a photo, and that nobody changes a photo of somebody else.

Alice is the owner, Dave an admin, Bob and Carol members. Bob gets the whole library, Carol only has
albums. Needs Postgres."""

import io
import json
import re
import uuid
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from sharekit import Who, add_asset, add_object, code, make_album, run_stage, share
from sqlalchemy import select, update
from test_location_sharing import MKV, has_position, picture
from test_sharing_events import events_for, open_stream
from test_timeline_api import bulk_insert
from timelinekit import decode

from agentkit import LOOK, ORGANISE, Mcp, connect, no_cookies, token
from openphotos.auth.deps import current_principal
from openphotos.db.models import Asset, AssetTag, AuditLog, Library, Setting, Tag, User
from openphotos.ids import uuid7
from openphotos.library import listing
from openphotos.sharing.library import S_LOCATIONS, S_SHARED

pytestmark = pytest.mark.anyio
T0 = datetime(2024, 5, 1, 9, 0, 0)
GPS: dict[str, Any] = {
    "gps_lat": 48.51234,
    "gps_lon": 2.25678,
    "gps_alt": 35.0,
    "gps_source": "exif",
}
BOB, CAROL = "bob@example.test", "carol@example.test"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"auth_secret": "s" * 40}


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with no_cookies(app) as client:
        yield client


async def run(app: FastAPI, *statements: Any) -> None:
    async with app.state.sessionmaker() as db:
        for one in statements:
            await db.execute(one)
        await db.commit()


async def switch(api: httpx.AsyncClient, who: Who, **body: Any) -> dict[str, Any]:
    """As the owner, on the Users page."""
    before = who.current
    who.be("alice")
    r = await api.put("/api/admin/shared-library", json=body)
    who.be(before)
    assert r.status_code == 200, r.text
    return r.json()


async def allow(api: httpx.AsyncClient, who: Who, name: str, access: str) -> None:
    before = who.current
    who.be("alice")
    url = f"/api/admin/users/{who.user(name)}/library-access"
    r = await api.put(url, json={"access": access})
    who.be(before)
    assert r.status_code == 200, r.text


async def with_bob(api: httpx.AsyncClient, who: Who, *, locations: bool = False) -> None:
    access = [{"userId": str(who.user("bob")), "access": "all"}]
    await switch(api, who, on=True, locations=locations, access=access)


@dataclass
class Seen:
    """What the current person gets of one photo, by every way there is."""

    ways: dict[str, bool]
    text: str  # every answer as text

    @property
    def hidden(self) -> list[str]:
        return [way for way, seen in self.ways.items() if not seen]

    @property
    def anywhere(self) -> bool:
        return any(self.ways.values())


async def look(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient, photo: uuid.UUID
) -> Seen:
    """``photo`` is called ``wanted.jpg`` and is the only one of the server with that name."""
    ways: dict[str, bool] = {}
    said: list[str] = []
    one = str(photo)

    async def ask(method: str, url: str, **kwargs: Any) -> httpx.Response:
        r = await api.request(method, url, **kwargs)
        assert r.status_code in (200, 201, 404), f"{url}: {r.status_code} {r.text[:300]}"
        if r.headers.get("content-type", "").startswith("application/json"):
            said.append(r.text)
        return r

    for variant in ("original", "thumb"):
        ways[variant] = (await ask("GET", f"/api/assets/{one}/{variant}")).status_code == 200
        head = await ask("HEAD", f"/api/assets/{one}/{variant}")
        assert (head.status_code == 200) is ways[variant]
    ways["details"] = (await ask("GET", f"/api/assets/{one}")).status_code == 200
    rows = (await ask("POST", "/api/assets/rows", json={"ids": [one]})).json()
    ways["rows"] = [r["id"] for r in rows["items"]] == [one]
    assert (rows["missing"] == [one]) is not ways["rows"]
    listed = (await ask("GET", "/api/assets")).json()["items"]
    ways["listing"] = one in [r["id"] for r in listed]
    named = (await ask("POST", "/api/assets/query", json={"q": "wanted"})).json()["items"]
    ways["name"] = one in [r["id"] for r in named]
    index = await ask("POST", "/api/timeline/index", json={})
    ways["index"] = photo in decode(index.content).ids
    facets = (await ask("POST", "/api/facets", json={"q": "wanted"})).json()
    ways["facets"] = facets["total"] == 1
    summary = (await ask("GET", "/api/library")).json()
    ways["count"] = summary["assets"] > 0 and summary["assets"] == len(listed) and one in str(named)
    zipped = await ask("POST", "/api/downloads/links", json={"assetIds": [one]})
    ways["zip"] = zipped.status_code == 201
    if ways["zip"]:
        archive = await api.get(zipped.json()["url"])
        assert archive.status_code == 200
        assert len(zipfile.ZipFile(io.BytesIO(archive.content)).namelist()) == 1
    mcp = await app_of(app, who, http)
    found = await mcp.call("search_photos", text="wanted")
    ways["mcp search"] = [p["id"] for p in found["photos"]] == [one]
    detail = await mcp.result("get_photo_details", id=one)
    ways["mcp details"] = detail["isError"] is False
    link = await mcp.result("get_download_link", id=one)
    ways["mcp link"] = link["isError"] is False
    said += [json.dumps(found), json.dumps(detail)]
    return Seen(ways, "\n".join(said))


async def app_of(app: FastAPI, who: Who, http: httpx.AsyncClient, *scopes: str) -> Mcp:
    scopes = scopes or (LOOK,)
    async with app.state.sessionmaker() as db:
        await db.execute(sa.text("DELETE FROM oauth_consents"))
        await db.commit()
    await connect(app, who.user(), scopes=(*scopes, "offline_access"))
    return Mcp(http, token(who.user(), scope=" ".join((*scopes, "offline_access"))))


async def wanted(app: FastAPI, who: Who, name: str = "alice", **columns: Any) -> uuid.UUID:
    return await add_asset(
        app, who.library(name), taken=T0, file_name="wanted.jpg", thumb=b"small", **columns
    )


# --- Every way to a photo, in every state -------------------------------------------------------


async def test_the_switch_and_the_access_decide_on_every_way(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    photo = await wanted(app, who)

    async def seen_by(name: str) -> Seen:
        who.be(name)
        return await look(app, who, api, http, photo)

    # Off: as ever, also for an admin and for somebody with access to the whole library.
    await run(app, update(User).where(User.id == who.user("bob")).values(library_access="all"))
    for name in ("bob", "carol", "dave"):
        assert not (await seen_by(name)).anywhere, name

    await switch(api, who, on=True)
    for name in ("alice", "bob", "dave"):  # an admin whatever their column says
        assert (await seen_by(name)).hidden == [], name
    carol = await seen_by("carol")
    assert not carol.anywhere, carol.ways

    # Access goes both ways and counts from the next request on.
    await allow(api, who, "bob", "albums")
    assert not (await seen_by("bob")).anywhere
    await allow(api, who, "bob", "all")
    assert (await seen_by("bob")).hidden == []

    await switch(api, who, on=False)
    for name in ("bob", "dave"):
        assert not (await seen_by(name)).anywhere, name


async def test_what_is_in_the_trash_or_failed_is_never_shown(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    photo = await wanted(app, who)
    await with_bob(api, who, locations=True)
    who.be("bob")
    now = datetime.now(UTC)
    for hidden in (
        {"trashed_at": now},
        {"trashed_at": now, "purge_requested_at": now},
        {"preview_status": "failed"},
    ):
        before = {"trashed_at": None, "purge_requested_at": None, "preview_status": None}
        await run(app, update(Asset).where(Asset.id == photo).values(**{**before, **hidden}))
        seen = await look(app, who, api, http, photo)
        assert not seen.anywhere, (hidden, seen.ways)
        assert "wanted.jpg" not in seen.text
        assert (await api.get("/api/trash")).json()["items"] == []
        await run(app, update(Asset).where(Asset.id == photo).values(**before))
        assert (await look(app, who, api, http, photo)).hidden == []


async def test_uploads_of_somebody_who_only_has_albums_are_seen_by_nobody(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    private = await wanted(app, who, "carol")
    await with_bob(api, who)
    for name in ("alice", "bob", "dave"):
        who.be(name)
        assert not (await look(app, who, api, http, private)).anywhere, name
    who.be("carol")
    assert (await look(app, who, api, http, private)).hidden == []


async def test_an_album_shows_just_the_album(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    shown = await add_asset(app, alice, taken=T0, file_name="shown.jpg")
    other = await add_asset(app, alice, taken=T0, file_name="other.jpg")
    album = await make_album(api, "Goa", [shown])
    await with_bob(api, who)
    assert (await share(api, album, CAROL, "contributor")).status_code == 201
    async with app.state.sessionmaker() as db:  # sharing changes nothing about the account
        carol = await db.get(User, who.user("carol"))
        assert carol is not None and carol.library_access == "albums"

    who.be("carol")
    assert (await api.get(f"/api/assets/{shown}/original")).status_code == 200
    assert (await api.get(f"/api/assets/{other}/original")).status_code == 404
    items = (await api.get("/api/assets", params={"album": album})).json()["items"]
    assert [r["id"] for r in items] == [str(shown)]
    assert (await api.get("/api/assets")).json()["items"] == []
    # What she adds is seen in the album, and what she does not add nowhere.
    hers = await add_asset(app, who.library("carol"), taken=T0)
    kept = await add_asset(app, who.library("carol"), taken=T0)
    r = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(hers)]})
    assert r.status_code == 200, r.text
    who.be("alice")
    assert (await api.get(f"/api/assets/{hers}")).status_code == 200
    assert (await api.get(f"/api/assets/{kept}")).status_code == 404
    everything = [r["id"] for r in (await api.get("/api/assets")).json()["items"]]
    assert str(hers) not in everything and str(shown) in everything
    who.be("bob")  # not in the album: her photo is not in the shared library either
    assert (await api.get(f"/api/assets/{hers}")).status_code == 404


async def test_a_disabled_account_sees_nothing_and_its_photos_stay(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    photo = await wanted(app, who, "bob")
    await with_bob(api, who)
    who.be("bob")
    mcp = await app_of(app, who, http)
    await run(app, update(User).where(User.id == who.user("bob")).values(banned=True))
    r = await mcp.post("tools/call", {"name": "search_photos", "arguments": {}})
    assert r.status_code == 401
    who.be("alice")
    assert (await look(app, who, api, http, photo)).hidden == []


async def test_signed_out_nothing_answers(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    photo = await wanted(app, who)
    await with_bob(api, who, locations=True)
    del app.dependency_overrides[current_principal]
    for method, url, body in (
        ("GET", f"/api/assets/{photo}", None),
        ("GET", f"/api/assets/{photo}/original", None),
        ("GET", f"/api/assets/{photo}/thumb", None),
        ("GET", "/api/assets", None),
        ("GET", "/api/shared-library", None),
        ("GET", "/api/admin/shared-library", None),
        ("GET", "/api/changes?since=0", None),
        ("GET", "/api/events", None),
        ("POST", "/api/assets/rows", {"ids": [str(photo)]}),
        ("POST", "/api/timeline/index", {}),
        ("POST", "/api/facets", {}),
        ("POST", "/api/downloads/links", {"assetIds": [str(photo)]}),
        ("PUT", "/api/admin/shared-library", {"on": False}),
    ):
        r = await api.request(method, url, json=body)
        assert r.status_code == 401, (url, r.status_code)


# --- Nobody changes a photo of somebody else ----------------------------------------------------


async def test_photos_of_others_can_be_looked_at_and_nothing_else(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    photo = await wanted(app, who, **GPS)
    await with_bob(api, who, locations=True)

    async def state() -> list[Any]:
        async with app.state.sessionmaker() as db:
            asset = await db.scalar(sa.text("SELECT to_jsonb(a) FROM assets a"))
            others = [
                await db.scalar(sa.text(f"SELECT count(*) FROM {table}"))  # noqa: S608
                for table in ("assets", "asset_tags", "album_assets", "stored_objects")
            ]
        return [asset, *others]

    who.be("bob")
    album = await make_album(api, "Bob's", [])
    before = await state()
    one, some = str(photo), {"assetIds": [str(photo)]}
    for method, url, body in (
        ("PUT", f"/api/assets/{one}/favorite", None),
        ("DELETE", f"/api/assets/{one}/favorite", None),
        ("POST", "/api/assets/trash", some),
        ("POST", "/api/assets/restore", some),
        ("POST", "/api/trash/purge", some),
        ("POST", f"/api/assets/{one}/retry", None),
        ("PATCH", f"/api/assets/{one}", {"takenAt": {"local": "2020-01-01T00:00:00"}}),
        ("PATCH", f"/api/assets/{one}/location", {"mode": "set", "lat": 1, "lon": 2}),
        ("PATCH", f"/api/assets/{one}/location", {"mode": "remove"}),
        ("POST", "/api/assets/location", {**some, "mode": "set", "lat": 1, "lon": 2}),
        ("POST", "/api/assets/dates", {**some, "takenAt": {"local": "2020-01-01T00:00:00"}}),
        ("POST", "/api/tags/apply", {**some, "add": ["mine now"]}),
        ("POST", f"/api/albums/{album}/assets", some),
        ("PATCH", f"/api/albums/{album}", {"coverAssetId": one}),
        ("POST", "/api/duplicates/resolve", {"keep": [str(uuid.uuid4())], "trash": [one]}),
    ):
        r = await api.request(method, url, json=body)
        assert await state() == before, (method, url, r.status_code, r.text)
        assert r.status_code != 500, (method, url, r.text)
    # Ids that are not one's own are skipped, and the answer says that nothing moved.
    r = await api.post("/api/assets/trash", json=some)
    assert r.status_code == 200 and r.json() == {"count": 0}

    # An app that may organise: the same.
    mcp = await app_of(app, who, http, LOOK, ORGANISE)
    photos = {"photo_ids": [one]}
    for tool, arguments in (
        ("create_album", {"name": "Taken", **photos}),
        ("add_to_album", {"album_id": album, "shared_with_others_ok": True, **photos}),
        ("remove_from_album", {"album_id": album, "shared_with_others_ok": True, **photos}),
        ("set_favorite", {"favorite": True, **photos}),
        ("add_tags", {"tags": ["mine now"], **photos}),
        ("remove_tags", {"tags": ["mine now"], **photos}),
    ):
        said = await mcp.result(tool, **arguments)
        assert await state() == before, (tool, said)
    # The app knows these tools, so the answers above were about the photo.
    own = await add_asset(app, who.library("bob"))
    assert (await mcp.call("set_favorite", photo_ids=[str(own)], favorite=True))["changed"]


async def test_what_is_private_stays_private(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await wanted(app, who, favorite=True)
    alice = who.library("alice")
    tag = Tag(id=uuid7(), library_id=alice, name="alices-word")
    async with app.state.sessionmaker() as db:
        db.add(tag)
        await db.flush()
        db.add(AssetTag(asset_id=photo, tag_id=tag.id, library_id=alice))
        await db.commit()
    await make_album(api, "Birthday surprise", [photo])
    await with_bob(api, who, locations=True)
    who.be("bob")
    (row,) = (await api.get("/api/assets")).json()["items"]
    assert row["mine"] is False and row["ownerName"] == "Alice" and row["favorite"] is False
    assert (await api.get("/api/assets", params={"favorite": "true"})).json()["items"] == []
    said = [
        (await api.get(url)).text
        for url in ("/api/tags", "/api/albums", "/api/shared-albums", f"/api/assets/{photo}")
    ]
    said.append((await api.post("/api/facets", json={})).text)
    said.append((await api.get("/api/changes", params={"since": 0})).text)
    assert not any("alices-word" in s or "Birthday" in s for s in said)
    found = await api.post("/api/assets/query", json={"q": "alices-word"})
    assert found.json()["items"] == []
    tagged = await api.post("/api/assets/query", json={"tagIds": [str(tag.id)]})
    assert tagged.status_code >= 400 or tagged.json()["items"] == []
    assert json.loads(said[-1])["assets"] == []  # the change feed is his own
    # "Add photos" of an album lists only what can be added.
    assert (await api.get("/api/assets", params={"mine": "true"})).json()["items"] == []


# --- Locations ----------------------------------------------------------------------------------


async def test_locations_are_a_switch_of_their_own(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    data = picture(1)
    photo = await wanted(app, who, data=data, checked=False, **GPS)

    async def file() -> bytes:
        r = await api.get(f"/api/assets/{photo}/original")
        assert r.status_code == 200, r.text
        return r.content

    async def located() -> int:
        found = await api.post("/api/assets/query", json={"hasLocation": True})
        box = {"bbox": {"west": 2, "south": 48, "east": 3, "north": 49}}
        near = await api.post("/api/assets/query", json=box)
        assert near.status_code in (200, 422)
        if near.status_code == 200:
            assert len(near.json()["items"]) == len(found.json()["items"])
        return len(found.json()["items"])

    await with_bob(api, who)
    who.be("bob")
    seen = await look(app, who, api, http, photo)
    assert seen.hidden == []
    assert "48.512" not in seen.text and "2.256" not in seen.text
    assert not await has_position(await file()) and await located() == 0
    places = (await api.get("/api/places")).json()
    assert (places["countries"], places["noLocation"], places["unnamed"]) == ([], 1, 0)

    await switch(api, who, locations=True)
    assert await file() == data and await located() == 1
    detail = (await api.get(f"/api/assets/{photo}")).json()
    assert (detail["metadata"]["latitude"], detail["metadata"]["longitude"]) == (48.51234, 2.25678)
    # What Alice took back stays with her, also in the file.
    await run(app, update(Asset).where(Asset.id == photo).values(gps_source="user"))
    assert not await has_position(await file())
    await run(app, update(Asset).where(Asset.id == photo).values(gps_source="exif"))

    await switch(api, who, locations=False)
    assert not await has_position(await file()) and await located() == 0
    who.be("alice")
    assert await file() == data


async def test_an_album_that_includes_locations_still_does(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    data = picture(2)
    photo = await wanted(app, who, data=data, checked=False, **GPS)
    album = await make_album(api, "Goa", [photo])
    for email in (BOB, CAROL):
        made = (await share(api, album, email)).json()["share"]["id"]
        url = f"/api/albums/{album}/shares/{made}"
        assert (await api.patch(url, json={"includeLocation": True})).status_code == 200
    await with_bob(api, who)
    for name in ("bob", "carol"):
        who.be(name)
        assert (await api.get(f"/api/assets/{photo}/original")).content == data


async def test_a_file_that_cannot_be_cleaned_is_refused(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    video = await add_asset(
        app, who.library("alice"), file_name="a.mkv", mime="video/x-matroska", data=MKV,
        checked=False,
    )  # fmt: skip
    await with_bob(api, who)
    # Switching on has queued the check, so that the first download need not wait for it.
    assert await run_stage(app, "location-check") > 0
    who.be("bob")
    r = await api.get(f"/api/assets/{video}/original")
    assert r.status_code >= 400 and r.content != MKV


# --- The timeline, its ETag, and live updates ---------------------------------------------------


async def test_the_index_follows_everybody_and_every_switch(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    async def index(name: str, tag: str | None = None, **flt: Any) -> httpx.Response:
        who.be(name)
        headers = {"If-None-Match": tag} if tag else {}
        return await api.post("/api/timeline/index", json=flt, headers=headers)

    times = [T0 + timedelta(days=n) for n in range(6)]
    photos = [
        await add_asset(app, who.library(name), taken=t, uploaded_by=who.user(name), **GPS)
        for name, t in zip(("bob", "alice") * 3, times, strict=True)
    ]
    own = await index("bob")
    assert set(decode(own.content).ids) == set(photos[::2])
    await with_bob(api, who)
    both = await index("bob", own.headers["etag"])
    assert both.status_code == 200
    assert decode(both.content).ids == photos[::-1]
    assert (await index("bob", both.headers["etag"])).status_code == 304

    # The same order in pages, across the libraries, without a gap or a photo twice.
    paged: list[str] = []
    cursor: str | None = None
    while True:
        params = {"limit": "2", **({"cursor": cursor} if cursor else {})}
        page = (await api.get("/api/assets", params=params)).json()
        paged += [r["id"] for r in page["items"]]
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert paged == [str(p) for p in photos[::-1]]
    one_person: dict[str, Any] = {"uploadedBy": [str(who.user("alice"))]}
    assert set(decode((await index("bob", **one_person)).content).ids) == set(photos[1::2])

    # A new photo of Alice, the locations, and the end of it: each is a new index.
    new = await add_asset(app, who.library("alice"), taken=T0 + timedelta(days=9))
    after = await index("bob", both.headers["etag"])
    assert after.status_code == 200 and decode(after.content).ids[0] == new
    where = await index("bob", hasLocation=True)
    await switch(api, who, locations=True)
    now = await index("bob", where.headers["etag"], hasLocation=True)
    assert now.status_code == 200 and decode(now.content).count == 6
    latest = await index("bob")
    await allow(api, who, "bob", "albums")
    end = await index("bob", latest.headers["etag"])
    assert end.status_code == 200 and set(decode(end.content).ids) == set(photos[::2])


async def test_streams_hear_that_something_is_different_and_nothing_about_what(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    def others(events: list[dict[str, str]]) -> list[str]:
        return [e["data"] for e in events if e["event"] == "others"]

    bob, carol = await open_stream(app, who, "bob"), await open_stream(app, who, "carol")
    try:
        await add_asset(app, who.library("alice"))
        assert others(await events_for(bob, 1)) == []
        await with_bob(api, who)
        assert set(others(await events_for(bob, 4))) == {"{}"}
        for _ in range(5):
            await add_asset(app, who.library("alice"))
        assert 1 <= len(others(await events_for(bob, 5))) <= 3
        await switch(api, who, on=False)
        assert set(others(await events_for(bob, 5))) == {"{}"}
        await add_asset(app, who.library("alice"))
        assert others(await events_for(bob, 4)) == []
        # Carol never learns that there is anything.
        assert await events_for(carol, 3) == []
    finally:
        await bob.aclose()
        await carol.aclose()


# --- The switches, the access and the notice ----------------------------------------------------


async def test_only_the_owner_decides(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    person = f"/api/admin/users/{who.user('carol')}/library-access"
    for name in ("bob", "carol", "dave"):
        who.be(name)
        for r in (
            await api.get("/api/admin/shared-library"),
            await api.put("/api/admin/shared-library", json={"on": True}),
            await api.put(person, json={"access": "all"}),
        ):
            assert r.status_code == 403, (name, r.text)
    who.be("alice")
    # A session from long ago has to sign in again.
    who.session_created_at = datetime.now(UTC) - timedelta(days=2)
    r = await api.put("/api/admin/shared-library", json={"on": True})
    assert r.status_code == 403 and code(r) == "reauth_required"
    who.session_created_at = datetime.now(UTC)
    state = (await api.get("/api/admin/shared-library")).json()
    assert (state["on"], state["locations"]) == (False, False)
    members = {m["name"]: (m["access"], m["fixed"]) for m in state["members"]}
    # A row that was made without a word about it is one that has only albums.
    assert members == {
        "Alice": ("all", True),
        "Bob": ("albums", False),
        "Carol": ("albums", False),
        "Dave": ("all", True),
    }
    for name in ("alice", "dave"):
        r = await api.put(
            f"/api/admin/users/{who.user(name)}/library-access", json={"access": "albums"}
        )
        assert r.status_code == 409 and code(r) == "access_fixed"
    url = f"/api/admin/users/{uuid.uuid4()}/library-access"
    assert (await api.put(url, json={"access": "all"})).status_code == 404
    assert (await api.put(person, json={"access": "owner"})).status_code == 422


async def test_switching_on_widens_nobody_who_was_not_named(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    state = await switch(api, who, on=True)
    assert {m["name"]: m["access"] for m in state["members"]}["Bob"] == "albums"
    # One wrong name, and nothing of it happens.
    await switch(api, who, on=False)
    bad = [
        {"userId": str(who.user("bob")), "access": "all"},
        {"userId": str(uuid.uuid4()), "access": "all"},
    ]
    r = await api.put("/api/admin/shared-library", json={"on": True, "access": bad})
    assert r.status_code == 404
    state = (await api.get("/api/admin/shared-library")).json()
    assert state["on"] is False
    assert {m["name"]: m["access"] for m in state["members"]}["Bob"] == "albums"
    # Off takes the locations with it.
    await with_bob(api, who, locations=True)
    await switch(api, who, on=False)
    assert (await switch(api, who, on=True))["locations"] is False
    async with app.state.sessionmaker() as db:
        actions = set(await db.scalars(select(AuditLog.action)))
        assert {"library.shared", "library.shared_locations", "user.library_access"} <= actions


async def test_anything_but_true_is_off(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    photo = await add_asset(app, who.library("alice"))
    await with_bob(api, who, locations=True)
    who.be("bob")
    url = f"/api/assets/{photo}"
    assert (await api.get(url)).status_code == 200
    for value in (False, None, "true", 1, {"on": True}):
        await run(app, update(Setting).where(Setting.key == S_SHARED).values(value=value))
        assert (await api.get(url)).status_code == 404, value
    await run(app, sa.delete(Setting).where(Setting.key.in_([S_SHARED, S_LOCATIONS])))
    assert (await api.get(url)).status_code == 404


async def test_members_are_told_and_the_others_do_not_learn_of_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    async def asked(name: str) -> tuple[bool, bool, bool]:
        who.be(name)
        said = (await api.get("/api/shared-library")).json()
        return said["on"], said["locations"], said["notice"]

    nothing = (False, False, False)
    for name in ("alice", "bob", "carol"):
        assert await asked(name) == nothing
    await with_bob(api, who)
    assert await asked("alice") == (True, False, False)  # she switched it on herself
    assert await asked("dave") == (True, False, True)
    assert await asked("bob") == (True, False, True)
    assert (await api.post("/api/shared-library/notice")).status_code == 200
    assert await asked("bob") == (True, False, False)
    await switch(api, who, locations=True)
    assert await asked("bob") == (True, True, True)
    await api.post("/api/shared-library/notice")
    # Taken out and let in again: told again.
    await allow(api, who, "bob", "albums")
    assert await asked("bob") == nothing
    await allow(api, who, "bob", "all")
    assert await asked("bob") == (True, True, True)
    assert await asked("carol") == nothing


async def test_a_library_that_does_not_exist_yet_is_no_hole(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """Somebody who was just invited and never opened the app has no library."""
    async with app.state.sessionmaker() as db:
        db.add(User(id=uuid7(), email="new@example.test", display_name="New", library_access="all"))
        await db.commit()
        assert await db.scalar(select(sa.func.count()).select_from(Library)) == 4
    photo = await wanted(app, who)
    await with_bob(api, who)
    who.be("bob")
    assert (await api.get(f"/api/assets/{photo}")).status_code == 200


# --- The plan -----------------------------------------------------------------------------------


async def test_a_page_of_several_libraries_comes_from_their_indexes(
    app: FastAPI, who: Who, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """100,000 photos: a page must not read and sort all of them."""
    await with_bob(api, who)
    for name in ("alice", "bob"):
        await bulk_insert(app, who.library(name), 20_000)
    asked: list[Any] = []
    read = listing.rows_and_seq

    async def keep(db: Any, library_id: uuid.UUID, statement: Any) -> Any:
        asked.append(statement)
        return await read(db, library_id, statement)

    monkeypatch.setattr(listing, "rows_and_seq", keep)
    who.be("bob")
    r = await api.get("/api/assets")
    assert r.status_code == 200 and {row["mine"] for row in r.json()["items"]} == {True, False}
    (statement,) = asked
    async with app.state.engine.connect() as conn:
        compiled = statement.compile(
            dialect=conn.dialect, compile_kwargs={"render_postcompile": True}
        )
        found = await conn.exec_driver_sql("EXPLAIN " + str(compiled), compiled.params)
        plan = "\n".join(str(line) for line in found.scalars())
    # The other file of a RAW+JPEG pair is looked up as in one library: it may read ``partner``.
    assert not re.search(r"Seq Scan on assets(?! partner)", plan), plan
    assert plan.count("Index Scan using ix_assets_timeline") >= 2, plan


async def test_previews_of_others_are_served(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await wanted(app, who)
    await add_object(app, who.library("alice"), photo, "preview2048", b"large")
    await with_bob(api, who)
    who.be("bob")
    r = await api.get(f"/api/assets/{photo}/preview")
    assert r.status_code == 200 and r.content == b"large"
    who.be("carol")
    assert (await api.get(f"/api/assets/{photo}/preview")).status_code == 404
