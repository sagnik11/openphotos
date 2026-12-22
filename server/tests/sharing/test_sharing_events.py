"""Live updates for shared albums (SHR-5) against Postgres LISTEN/NOTIFY: recipients hear about
their album, stop hearing at revoke, and owners hear about contributors' assets."""

import asyncio
import json
from collections.abc import AsyncGenerator

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, make_album, share
from sqlalchemy import update

from openphotos.db.models import Asset
from openphotos.library.events import event_stream


def parse(chunk: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in chunk.strip().splitlines():
        name, _, value = line.partition(": ")
        fields[name] = value
    return fields


async def events_for(stream: AsyncGenerator[str, None], seconds: float) -> list[dict[str, str]]:
    """Every event (keep-alives skipped) the stream sends within about ``seconds``. Keep-alives
    come every 0.2 s, so each read returns quickly; a read is never cancelled (cancelling
    ``anext`` would close the generator)."""
    out: list[dict[str, str]] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        chunk = await asyncio.wait_for(anext(stream), 15)
        if not chunk.startswith((":", "retry:")):
            out.append(parse(chunk))
    return out


def album_events(events: list[dict[str, str]]) -> list[dict[str, str]]:
    return [json.loads(e["data"]) for e in events if e["event"] == "album"]


async def open_stream(app: FastAPI, who: Who, name: str) -> AsyncGenerator[str, None]:
    stream = event_stream(
        app.state.sessionmaker,
        app.state.events,
        who.library(name),
        user_id=who.user(name),
        heartbeat=0.2,
    )
    first = await events_for(stream, 2)
    assert first and first[0]["event"] == "hello"
    await asyncio.wait_for(app.state.events.listening.wait(), 15)
    await events_for(stream, 0.5)  # the catch-up after the listener connects
    return stream


@pytest.mark.anyio
async def test_recipient_stream_follows_the_shared_album_until_revoke(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    first = await add_asset(app, alice)
    album = await make_album(api, "Goa", [first])
    bob = await open_stream(app, who, "bob")
    try:
        share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
        got = album_events(await events_for(bob, 3))
        assert {"album": album, "entity": "share", "id": share_id, "op": "upsert"} in got

        second = await add_asset(app, alice)
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(second)]})
        await api.patch(f"/api/albums/{album}", json={"name": "Goa 2024"})
        got = album_events(await events_for(bob, 3))
        assert {"album": album, "entity": "asset", "id": str(second), "op": "upsert"} in got
        assert {"album": album, "entity": "album", "id": album, "op": "upsert"} in got
        # Album events carry no id: Last-Event-ID stays the recipient's own library number.
        # Trash and restore change the album's count: the asset and the album are reported.
        await api.post("/api/assets/trash", json={"assetIds": [str(first)]})
        got = album_events(await events_for(bob, 3))
        assert {"album": album, "entity": "asset", "id": str(first), "op": "delete"} in got
        assert {"album": album, "entity": "album", "id": album, "op": "upsert"} in got
        await api.post("/api/assets/restore", json={"assetIds": [str(first)]})
        got = album_events(await events_for(bob, 3))
        assert {"album": album, "entity": "asset", "id": str(first), "op": "upsert"} in got
        assert {"album": album, "entity": "album", "id": album, "op": "upsert"} in got

        assert (await api.delete(f"/api/albums/{album}/shares/{share_id}")).status_code == 204
        got = album_events(await events_for(bob, 3))
        assert {"album": album, "entity": "share", "id": share_id, "op": "delete"} in got
        third = await add_asset(app, alice)
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(third)]})
        await api.patch(f"/api/albums/{album}", json={"name": "Secret"})
        assert album_events(await events_for(bob, 2)) == []
    finally:
        await bob.aclose()


@pytest.mark.anyio
async def test_a_location_change_is_the_owners_news_only(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """A recipient may not know that a photo has a location, so an event for a change of nothing
    else would be a hint."""
    photo = await add_asset(app, who.library("alice"))
    album = await make_album(api, "Goa", [photo])
    await share(api, album, "bob@example.test")

    async def change(**values: object) -> None:
        async with app.state.sessionmaker() as db:
            await db.execute(update(Asset).where(Asset.id == photo).values(**values))
            await db.commit()

    bob = await open_stream(app, who, "bob")
    owner = await open_stream(app, who, "alice")
    try:
        await change(gps_lat=15.01, gps_lon=74.023, gps_source="exif")
        await change(place_version="1:x")
        got = [json.loads(e["data"]) for e in await events_for(owner, 2) if e["event"] == "change"]
        assert any(c["entity"] == "asset" and c["id"] == str(photo) for c in got), got
        assert album_events(await events_for(bob, 2)) == []
        await change(caption="Palolem", gps_lat=15.02)
        got = album_events(await events_for(bob, 3))
        assert {"album": album, "entity": "asset", "id": str(photo), "op": "upsert"} in got
    finally:
        await bob.aclose()
        await owner.aclose()


@pytest.mark.anyio
async def test_a_location_change_is_news_for_those_who_may_know_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """Bob's share includes locations, Carol's of the same album does not (OP-063)."""
    photo = await add_asset(app, who.library("alice"))
    album = await make_album(api, "Goa", [photo])
    other = await make_album(api, "Without Bob", [photo])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    await share(api, album, "carol@example.test", "contributor")
    await share(api, other, "carol@example.test")
    url = f"/api/albums/{album}/shares"
    await api.patch(f"{url}/{share_id}", json={"includeLocation": True})

    async def change(asset: object, **values: object) -> None:
        async with app.state.sessionmaker() as db:
            await db.execute(update(Asset).where(Asset.id == asset).values(**values))
            await db.commit()

    streams = {name: await open_stream(app, who, name) for name in ("alice", "bob", "carol")}

    async def heard(asset: object) -> dict[str, list[str]]:
        """The albums each person is told about, for this photo."""
        await asyncio.sleep(1)
        got: dict[str, list[str]] = {}
        for name, stream in streams.items():
            events = album_events(await events_for(stream, 1))
            got[name] = [e["album"] for e in events if e["id"] == str(asset)]
        return got

    try:
        await change(photo, gps_lat=15.01, gps_lon=74.023, gps_source="exif")
        assert await heard(photo) == {"alice": [], "bob": [album], "carol": []}
        await change(photo, place_version="1:x")  # nothing anybody can see
        assert await heard(photo) == {"alice": [], "bob": [], "carol": []}
        await change(photo, caption="Palolem", gps_lat=15.02)  # everyone's news, once
        got = await heard(photo)
        assert got["bob"] == [album] and sorted(got["carol"]) == sorted([album, other])
        await api.patch(f"{url}/{share_id}", json={"includeLocation": False})
        await heard(photo)
        await change(photo, gps_lat=15.03)
        assert await heard(photo) == {"alice": [], "bob": [], "carol": []}

        # Carol includes hers: news for the others in the album, its owner too.
        hers = await add_asset(app, who.library("carol"))
        who.be("carol")
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(hers)]})
        await heard(hers)
        await change(hers, gps_lat=15.01, gps_lon=74.023)
        assert await heard(hers) == {"alice": [], "bob": [], "carol": []}
        r = await api.patch(f"/api/shared-albums/{album}", json={"includeLocation": True})
        assert r.status_code == 200
        await heard(hers)
        await change(hers, gps_lat=15.02)
        assert await heard(hers) == {"alice": [album], "bob": [album], "carol": []}
    finally:
        for stream in streams.values():
            await stream.aclose()


@pytest.mark.anyio
async def test_unrelated_users_hear_nothing_and_owner_hears_contributions(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Trip", [])
    await share(api, album, "bob@example.test", "contributor")
    carol = await open_stream(app, who, "carol")
    owner = await open_stream(app, who, "alice")
    try:
        who.be("bob")
        bobs = await add_asset(app, who.library("bob"))
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})
        # Bob's photo changes in Bob's library (here: moved to the trash).
        await api.post("/api/assets/trash", json={"assetIds": [str(bobs)]})
        events = await events_for(owner, 3)
        got = album_events(events)
        assert {"album": album, "entity": "asset", "id": str(bobs), "op": "delete"} in got
        # Bob's trash touches Alice's album too (its count changed): her own library feed says so.
        changes = [json.loads(e["data"]) for e in events if e["event"] == "change"]
        assert any(c["entity"] == "album" and c["id"] == album for c in changes), changes
        assert album_events(await events_for(carol, 1)) == []
    finally:
        await carol.aclose()
        await owner.aclose()


@pytest.mark.anyio
async def test_setting_a_location_is_news_only_for_those_who_may_know_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """Through the routes of OP-047, single and bulk; Bob's share includes locations."""
    photo = await add_asset(app, who.library("alice"))
    album = await make_album(api, "Goa", [photo])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    await share(api, album, "carol@example.test")
    await api.patch(f"/api/albums/{album}/shares/{share_id}", json={"includeLocation": True})
    bob = await open_stream(app, who, "bob")
    carol = await open_stream(app, who, "carol")
    try:
        who.be("alice")
        at = {"mode": "set", "lat": 15.01, "lon": 74.023}
        for request in (
            api.patch(f"/api/assets/{photo}/location", json=at),
            api.post("/api/assets/location", json={"assetIds": [str(photo)], "mode": "remove"}),
        ):
            assert (await request).status_code == 200
            await asyncio.sleep(1)
            news = {"album": album, "entity": "asset", "id": str(photo), "op": "upsert"}
            assert news in album_events(await events_for(bob, 1))
            assert album_events(await events_for(carol, 1)) == []
    finally:
        await bob.aclose()
        await carol.aclose()
