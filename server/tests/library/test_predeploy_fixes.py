"""Pre-deploy fixes: the change feed follows re-made thumbnails and the albums that hold an asset,
the album cover must be in the album, malformed page cursors are 400 and a retried video leaves
the failed state. Needs a database (required in CI)."""

import base64
import json
import uuid
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import delete, select, update

from openphotos.db.models import Asset, AssetVideo, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue

T0 = datetime(2024, 5, 1, 9, 0, 0)


def b64(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


async def remake_thumb(app: FastAPI, asset: uuid.UUID, role: str = "thumb256") -> None:
    """What a re-run thumbnail job does: new object, old one gone, the asset row untouched."""
    async with app.state.sessionmaker() as db:
        old = (
            await db.execute(
                select(StoredObject).where(
                    StoredObject.asset_id == asset, StoredObject.role == role
                )
            )
        ).scalar_one()
        new_id = uuid7()
        await db.execute(delete(StoredObject).where(StoredObject.id == old.id))
        db.add(
            StoredObject(
                id=new_id,
                library_id=old.library_id,
                asset_id=asset,
                role=role,
                key=f"d/{new_id.hex[-2:]}/{new_id}",
                bytes=100,
                crypto_header=b"\0" * 108,
                plaintext_bytes=50,
                library_key_version=1,
                format_version=1,
            )
        )
        await db.commit()


async def changes(api: httpx.AsyncClient, since: str) -> dict:
    r = await api.get("/api/changes", params={"since": since})
    assert r.status_code == 200, r.text
    return r.json()


# --- change feed -----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_remade_thumbnail_reaches_the_feed_with_its_album(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0, roles=("thumb256",))
    album = (await api.post("/api/albums", json={"name": "Trip", "assetIds": [str(asset)]})).json()
    before = (await api.get(f"/api/assets/{asset}")).json()["row"]["variants"]["thumb"]
    token = (await api.get("/api/library")).json()["syncToken"]
    assert (await changes(api, token))["assets"] == []

    await remake_thumb(app, asset)

    got = await changes(api, token)
    assert [row["id"] for row in got["assets"]] == [str(asset)]
    assert got["assets"][0]["variants"]["thumb"] != before  # clients drop the stale version
    # The album's cover thumbnail version changed with it.
    assert [a["id"] for a in got["albums"]] == [album["id"]]
    assert got["albums"][0]["cover"]["thumb"] == got["assets"][0]["variants"]["thumb"]


@pytest.mark.anyio
async def test_a_video_status_change_touches_the_albums_of_the_asset(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    video = await add_asset(app, lib, taken=T0, kind="video", mime="video/mp4")
    album = (await api.post("/api/albums", json={"name": "V", "assetIds": [str(video)]})).json()
    async with app.state.sessionmaker() as db:
        db.add(AssetVideo(asset_id=video, library_id=lib, proxy_status="pending"))
        await db.commit()
    token = (await api.get("/api/library")).json()["syncToken"]
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssetVideo).where(AssetVideo.asset_id == video).values(proxy_status="failed")
        )
        await db.commit()
    got = await changes(api, token)
    assert [row["id"] for row in got["assets"]] == [str(video)]
    assert got["assets"][0]["videoStatus"] == "failed"
    assert [a["id"] for a in got["albums"]] == [album["id"]]


@pytest.mark.anyio
async def test_a_favorite_does_not_touch_albums(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    asset = await add_asset(app, who.library(), taken=T0)
    await api.post("/api/albums", json={"name": "Trip", "assetIds": [str(asset)]})
    token = (await api.get("/api/library")).json()["syncToken"]
    assert (await api.put(f"/api/assets/{asset}/favorite")).status_code == 200
    got = await changes(api, token)
    assert [row["id"] for row in got["assets"]] == [str(asset)]
    assert got["albums"] == []  # nothing an album shows changed


@pytest.mark.anyio
async def test_the_pair_partners_album_follows_a_remade_thumbnail(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """An album holds the displayed file of a RAW+JPEG pair; the RAW's change is the album's."""
    lib = who.library()
    jpeg = await add_asset(app, lib, taken=T0, roles=("thumb256",))
    raw = await add_asset(app, lib, taken=T0, file_name="IMG.dng", roles=("thumb256",))
    album = (await api.post("/api/albums", json={"name": "Pairs", "assetIds": [str(jpeg)]})).json()
    # Pair them as the pairing stage does.
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg, is_raw=True))
        await db.commit()
    token = (await api.get("/api/library")).json()["syncToken"]
    await remake_thumb(app, raw)
    got = await changes(api, token)
    assert album["id"] in [a["id"] for a in got["albums"]]


# --- album cover -----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_cover_must_be_in_the_album(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    inside = await add_asset(app, lib, taken=T0)
    outside = await add_asset(app, lib, taken=T0 + timedelta(days=1))
    album = (await api.post("/api/albums", json={"name": "A", "assetIds": [str(inside)]})).json()
    url = f"/api/albums/{album['id']}"

    refused = await api.patch(url, json={"coverAssetId": str(outside)})
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "cover_not_in_album"
    # The album is unchanged by the refused request.
    assert (await api.get(url)).json()["coverAssetId"] is None
    # In the album: accepted. Taking it out of the trash is not needed; trashed ones are refused.
    ok = await api.patch(url, json={"coverAssetId": str(inside)})
    assert ok.status_code == 200 and ok.json()["coverAssetId"] == str(inside)
    await api.post("/api/assets/trash", json={"assetIds": [str(inside)]})
    trashed = await api.patch(url, json={"coverAssetId": str(inside)})
    assert trashed.status_code == 422
    assert trashed.json()["detail"]["code"] == "cover_not_in_album"
    # Unknown ids stay 404, and the cover can still be cleared.
    assert (await api.patch(url, json={"coverAssetId": str(uuid.uuid4())})).status_code == 404
    cleared = await api.patch(url, json={"coverAssetId": None})
    assert cleared.status_code == 200 and cleared.json()["coverAssetId"] is None


# --- page cursors ----------------------------------------------------------------------------

BAD_CURSORS = [
    "not-base64!!",
    "A",
    "é",
    b64("null"),
    b64('"text"'),
    b64("[]"),
    b64("[1,2]"),
    b64('{"a":1,"b":2}'),
    b64('["2024-01-01T00:00:00", 5]'),  # an id that is not text
    b64('["2024-01-01T00:00:00", ["x"]]'),
    b64('["2024-01-01T00:00:00", "not-a-uuid"]'),
    b64('[["x"], "00000000-0000-0000-0000-000000000000"]'),
    b64('["yesterday", "00000000-0000-0000-0000-000000000000"]'),
]


ZONE = "00000000-0000-0000-0000-000000000000"
# The timeline's key is a wall clock without a zone; the trash's is a moment with one.
ZONED = b64(f'["2024-01-01T00:00:00+00:00", "{ZONE}"]')
ZONED_EXTREME = b64(f'["9999-12-31T23:59:59.999999+23:59", "{ZONE}"]')
NAIVE = b64(f'["2024-01-01T00:00:00", "{ZONE}"]')


@pytest.mark.anyio
@pytest.mark.parametrize("cursor", [ZONED, ZONED_EXTREME])
async def test_the_timeline_refuses_a_cursor_with_a_time_zone(
    app: FastAPI, who: Who, api: httpx.AsyncClient, cursor: str
) -> None:
    await add_asset(app, who.library(), taken=T0)
    for reply in (
        await api.get("/api/assets", params={"cursor": cursor}),
        await api.post("/api/assets/query", json={"cursor": cursor}),
    ):
        assert reply.status_code == 400 and reply.json()["detail"]["code"] == "bad_cursor"
    # ... and the trash, whose cursor has one, refuses the one without.
    trash = await api.get("/api/trash", params={"cursor": NAIVE})
    assert trash.status_code == 400 and trash.json()["detail"]["code"] == "bad_cursor"


@pytest.mark.anyio
@pytest.mark.parametrize("cursor", BAD_CURSORS)
async def test_a_malformed_cursor_is_a_400_everywhere(
    app: FastAPI, who: Who, api: httpx.AsyncClient, cursor: str
) -> None:
    lib = who.library()
    await add_asset(app, lib, taken=T0)
    album = (await api.post("/api/albums", json={"name": "A"})).json()["id"]
    replies = [
        await api.get("/api/assets", params={"cursor": cursor}),
        await api.get("/api/assets", params={"cursor": cursor, "album": album}),
        await api.post("/api/assets/query", json={"cursor": cursor}),
        await api.post("/api/assets/query", json={"cursor": cursor, "q": "IMG"}),
        await api.get("/api/trash", params={"cursor": cursor}),
    ]
    for reply in replies:
        assert reply.status_code == 400, (cursor, reply.request.url, reply.text)
        assert reply.json()["detail"]["code"] == "bad_cursor"


@pytest.mark.anyio
async def test_a_valid_cursor_still_pages(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    ids = [await add_asset(app, lib, taken=T0 + timedelta(hours=i)) for i in range(3)]
    first = (await api.get("/api/assets", params={"limit": 2})).json()
    assert first["nextCursor"]
    second = await api.post("/api/assets/query", json={"limit": 2, "cursor": first["nextCursor"]})
    assert second.status_code == 200
    assert [r["id"] for r in second.json()["items"]] == [str(ids[0])]


# --- retry -----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_retrying_a_video_clears_its_failed_proxy(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    video = await add_asset(
        app, lib, taken=T0, kind="video", mime="video/mp4", roles=("original", "thumb256")
    )
    async with app.state.sessionmaker() as db:
        db.add(
            AssetVideo(
                asset_id=video, library_id=lib, proxy_status="failed", proxy_reason="transcode"
            )
        )
        job = await queue.enqueue(
            db, library_id=lib, stage="video", asset_id=video, version="v", max_attempts=1
        )
        await db.execute(update(Job).where(Job.id == job.id).values(status="dead"))
        await db.commit()
    row = (await api.get(f"/api/assets/{video}")).json()["row"]
    assert row["videoStatus"] == "failed"

    retried = await api.post(f"/api/assets/{video}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["videoStatus"] == "pending"  # not "failed" while the job waits
    async with app.state.sessionmaker() as db:
        status, reason = (
            await db.execute(
                select(AssetVideo.proxy_status, AssetVideo.proxy_reason).where(
                    AssetVideo.asset_id == video
                )
            )
        ).one()
        job_status = await db.scalar(select(Job.status).where(Job.asset_id == video))
    assert (status, reason) == ("pending", None)
    assert job_status == "queued"


@pytest.mark.anyio
async def test_retry_leaves_a_ready_proxy_alone(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    video = await add_asset(
        app, lib, taken=T0, kind="video", mime="video/mp4", preview_status="failed"
    )
    async with app.state.sessionmaker() as db:
        db.add(AssetVideo(asset_id=video, library_id=lib, proxy_status="direct"))
        job = await queue.enqueue(
            db, library_id=lib, stage="video", asset_id=video, version="v", max_attempts=1
        )
        await db.execute(update(Job).where(Job.id == job.id).values(status="dead"))
        await db.commit()
    assert (await api.post(f"/api/assets/{video}/retry")).status_code == 200
    async with app.state.sessionmaker() as db:
        assert (
            await db.scalar(select(AssetVideo.proxy_status).where(AssetVideo.asset_id == video))
            == "direct"
        )


def test_the_cursor_helpers_agree() -> None:
    """encode and decode stay inverse, so valid cursors are not caught by the stricter decode."""
    from openphotos.library.listing import decode_cursor, encode_cursor

    key, ident = T0, uuid.UUID(int=7)
    assert decode_cursor(encode_cursor(key, ident)) == (key, ident)
    assert json.loads(base64.urlsafe_b64decode(encode_cursor(key, ident) + "==")) == [
        "2024-05-01T09:00:00.000000",
        str(ident),
    ]
