"""Pre-deploy fixes on shared albums: a contributor's photo can be the cover, and a change to it
(a thumbnail made again) reaches the owner's change feed through the album. Needs a database."""

from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, code, make_album, share
from sqlalchemy import delete, select

from openphotos.db.models import StoredObject
from openphotos.ids import uuid7

T0 = datetime(2024, 5, 1, 9, 0, 0)


@pytest.mark.anyio
async def test_a_contributors_photo_can_be_the_cover(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    owners = await add_asset(app, who.library("alice"), taken=T0)
    album = await make_album(api, "Trip", [owners])
    await share(api, album, "bob@example.test", "contributor")
    await share(api, album, "carol@example.test", "viewer")
    who.be("bob")
    bobs = await add_asset(app, who.library("bob"), taken=T0 + timedelta(hours=1), thumb=b"t" * 90)
    outside = await add_asset(app, who.library("bob"), taken=T0)
    assert (
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})
    ).status_code == 200
    # Only the owner sets the cover.
    refused = await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(bobs)})
    assert refused.status_code == 403 and code(refused) == "owner_only"

    who.be("alice")
    ok = await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(bobs)})
    assert ok.status_code == 200, ok.text
    assert ok.json()["coverAssetId"] == str(bobs) and ok.json()["cover"]["assetId"] == str(bobs)
    # A photo of the contributor that is not in the album, or of someone else, is not a cover.
    assert (
        await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(outside)})
    ).status_code == 404  # the owner cannot see it at all
    carols = await add_asset(app, who.library("carol"), taken=T0)
    assert (
        await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(carols)})
    ).status_code == 404
    own_outside = await add_asset(app, who.library("alice"), taken=T0)
    refused = await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(own_outside)})
    assert refused.status_code == 422 and code(refused) == "cover_not_in_album"


@pytest.mark.anyio
async def test_a_contributors_remade_thumbnail_reaches_the_owners_feed(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    owners = await add_asset(app, who.library("alice"), taken=T0)
    album = await make_album(api, "Trip", [owners])
    await share(api, album, "bob@example.test", "contributor")
    who.be("bob")
    bobs = await add_asset(app, who.library("bob"), taken=T0 + timedelta(hours=1), thumb=b"t" * 90)
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})

    who.be("alice")
    token = (await api.get("/api/library")).json()["syncToken"]
    before = (await api.get("/api/albums")).json()[0]["cover"]
    assert before["assetId"] == str(bobs)  # the newest photo, Bob's

    async with app.state.sessionmaker() as db:  # Bob's thumbnail is made again
        old = (
            await db.execute(
                select(StoredObject).where(
                    StoredObject.asset_id == bobs, StoredObject.role == "thumb256"
                )
            )
        ).scalar_one()
        new_id = uuid7()
        await db.execute(delete(StoredObject).where(StoredObject.id == old.id))
        db.add(
            StoredObject(
                id=new_id,
                library_id=old.library_id,
                asset_id=bobs,
                role="thumb256",
                key=f"d/{new_id.hex[-2:]}/{new_id}",
                bytes=100,
                crypto_header=b"\0" * 108,
                plaintext_bytes=50,
                library_key_version=1,
                format_version=1,
            )
        )
        await db.commit()

    feed = (await api.get("/api/changes", params={"since": token})).json()
    assert [a["id"] for a in feed["albums"]] == [album]  # the owner's album, not Bob's library
    assert feed["albums"][0]["cover"]["thumb"] != before["thumb"]
    assert feed["assets"] == []  # Bob's asset is in Bob's feed
    who.be("bob")
    bobs_feed = (await api.get("/api/changes", params={"since": 0})).json()
    assert str(bobs) in [a["id"] for a in bobs_feed["assets"]]
