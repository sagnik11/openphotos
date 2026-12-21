"""The library API against Postgres (OP-030): order and cursors, search, delta sync with
tombstones, favorites with If-Match, trash, albums, and that nothing crosses libraries."""

import base64
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import delete, select, update

from openphotos.db.models import Asset, AssetVideo, Job, LibraryChange, User

T0 = datetime(2024, 5, 1, 9, 0, 0)


async def all_pages(api: httpx.AsyncClient, limit: int, **params: str) -> list[str]:
    ids: list[str] = []
    cursor: str | None = None
    for _ in range(100):
        query: dict[str, str | int] = {"limit": limit, **params}
        if cursor:
            query["cursor"] = cursor
        r = await api.get("/api/assets", params=query)
        assert r.status_code == 200, r.text
        page = r.json()
        assert len(page["items"]) <= limit
        ids += [row["id"] for row in page["items"]]
        cursor = page["nextCursor"]
        if cursor is None:
            return ids
    raise AssertionError("too many pages")


@pytest.mark.anyio
async def test_order_ties_and_missing_dates_across_pages(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    # (taken_at_local, uploaded_at): equal capture times tie-break on id (UUIDv7, later first);
    # an asset without a capture date sorts by its upload time (as a UTC wall clock).
    a = await add_asset(app, lib, taken=T0)
    b = await add_asset(app, lib, taken=T0)  # same second as a
    c = await add_asset(app, lib, taken=T0 + timedelta(days=1))
    d = await add_asset(app, lib, taken=None, uploaded=datetime(2024, 5, 1, 12, tzinfo=UTC))
    e = await add_asset(app, lib, taken=None, uploaded=datetime(2020, 1, 1, tzinfo=UTC))
    f = await add_asset(app, lib, taken=T0 - timedelta(seconds=1))
    tie = [str(x) for x in sorted((a, b), reverse=True)]  # same capture time: id descending
    expected = [str(c), str(d), *tie, str(f), str(e)]
    for limit in (1, 2, 4, 100):
        assert await all_pages(api, limit) == expected

    first = (await api.get("/api/assets", params={"limit": 1})).json()
    row = first["items"][0]
    assert row["id"] == str(c)
    assert row["takenAt"] == {"local": "2024-05-02T09:00:00", "tzOffsetMin": None, "source": None}
    assert row["sortKey"] == "2024-05-02T09:00:00.000000"
    assert row["previewStatus"] == "pending"
    assert row["variants"] == {}
    assert row["videoStatus"] is None
    assert row["favorite"] is False and row["rev"] == 1
    undated = (await api.get("/api/assets", params={"limit": 2})).json()["items"][1]
    assert undated["takenAt"]["local"] is None
    assert undated["sortKey"] == "2024-05-01T12:00:00.000000"


@pytest.mark.anyio
async def test_a_cursor_survives_inserts_before_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    ids = [await add_asset(app, lib, taken=T0 - timedelta(hours=i)) for i in range(5)]
    page = (await api.get("/api/assets", params={"limit": 2})).json()
    assert [r["id"] for r in page["items"]] == [str(ids[0]), str(ids[1])]
    await add_asset(app, lib, taken=T0 + timedelta(hours=1))  # lands before the cursor
    rest = (await api.get("/api/assets", params={"limit": 10, "cursor": page["nextCursor"]})).json()
    assert [r["id"] for r in rest["items"]] == [str(i) for i in ids[2:]]
    assert rest["nextCursor"] is None


@pytest.mark.anyio
async def test_bad_cursor_and_limits(who: Who, api: httpx.AsyncClient) -> None:
    r = await api.get("/api/assets", params={"cursor": "not-a-cursor"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_cursor"
    junk = base64.urlsafe_b64encode(b'["x", 1]').decode()
    assert (await api.get("/api/assets", params={"cursor": junk})).status_code == 400
    assert (await api.get("/api/assets", params={"limit": 0})).status_code == 422
    assert (await api.get("/api/assets", params={"limit": 501})).status_code == 422


@pytest.mark.anyio
async def test_rows_carry_placeholders_variants_and_video_status(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    photo = await add_asset(
        app,
        lib,
        taken=T0,
        roles=("original", "thumb256", "thumb_s", "thumb_m", "preview2048"),
        width=4000,
        height=3000,
        thumbhash=b"\x01\x02\x03",
        dominant_color=b"\x10\x20\xff",
        preview_status="ready",
    )
    video = await add_asset(
        app,
        lib,
        taken=T0 - timedelta(days=1),
        kind="video",
        mime="video/mp4",
        file_name="clip.mp4",
        roles=("original", "poster", "thumb256"),
        duration_ms=4200,
        preview_status="ready",
    )
    rows = {r["id"]: r for r in (await api.get("/api/assets")).json()["items"]}
    p = rows[str(photo)]
    assert (p["width"], p["height"]) == (4000, 3000)
    assert p["thumbhash"] == base64.b64encode(b"\x01\x02\x03").decode()
    assert p["color"] == "#1020ff"
    assert set(p["variants"]) == {"original", "thumb", "thumb_s", "thumb_m", "preview"}
    assert p["previewStatus"] == "ready"
    v = rows[str(video)]
    assert v["kind"] == "video" and v["durationMs"] == 4200
    assert v["videoStatus"] == "pending"  # not probed yet
    assert "video" not in v["variants"]

    async def proxy(status: str) -> dict:
        async with app.state.sessionmaker() as db:
            await db.execute(delete(AssetVideo).where(AssetVideo.asset_id == video))
            db.add(AssetVideo(asset_id=video, library_id=lib, proxy_status=status))
            await db.commit()
        return (await api.get(f"/api/assets/{video}")).json()["row"]

    assert (await proxy("pending"))["videoStatus"] == "pending"
    direct = await proxy("direct")  # the original plays as it is
    assert direct["videoStatus"] == "ready"
    assert direct["variants"]["video"] == direct["variants"]["original"]
    assert (await proxy("failed"))["videoStatus"] == "failed"


@pytest.mark.anyio
async def test_search_by_file_name(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    beach = await add_asset(app, lib, taken=T0, file_name="Beach_2024.JPG")
    await add_asset(app, lib, taken=T0, file_name="forest.jpg")
    pct = await add_asset(app, lib, taken=T0, file_name="100%_done.png")

    async def search(q: str) -> list[str]:
        r = await api.post("/api/assets/query", json={"q": q})
        assert r.status_code == 200, r.text
        return [row["id"] for row in r.json()["items"]]

    assert await search("beach") == [str(beach)]
    assert await search("%") == [str(pct)]  # a literal percent sign, not a wildcard
    assert await search("_2024") == [str(beach)]
    assert await search("nothing") == []
    assert (await api.post("/api/assets/query", json={"q": "x", "extra": 1})).status_code == 422


@pytest.mark.anyio
async def test_delta_sync_reports_changes_and_tombstones(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    keep = await add_asset(app, lib, taken=T0)
    gone = await add_asset(app, lib, taken=T0)
    trashed = await add_asset(app, lib, taken=T0)
    token = (await api.get("/api/assets")).json()["syncToken"]
    assert int(token) >= 3

    assert (await api.put(f"/api/assets/{keep}/favorite")).status_code == 200
    r = await api.post("/api/assets/trash", json={"assetIds": [str(trashed)]})
    assert r.json() == {"count": 1}
    async with app.state.sessionmaker() as db:
        await db.execute(delete(Asset).where(Asset.id == gone))
        await db.commit()
    new = await add_asset(app, lib, taken=T0 + timedelta(days=3))

    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert {row["id"] for row in changes["assets"]} == {str(keep), str(new)}
    assert next(r for r in changes["assets"] if r["id"] == str(keep))["favorite"] is True
    assert set(changes["removedAssets"]) == {str(gone), str(trashed)}
    assert changes["more"] is False
    after = (await api.get("/api/changes", params={"since": changes["next"]})).json()
    assert after == {
        "assets": [],
        "removedAssets": [],
        "albums": [],
        "removedAlbums": [],
        "next": changes["next"],
        "more": False,
    }
    # Paging through the feed: a limit of one walks every record once.
    seen: list[str] = []
    cursor = token
    while True:
        page = (await api.get("/api/changes", params={"since": cursor, "limit": 1})).json()
        seen += [r["id"] for r in page["assets"]] + page["removedAssets"]
        cursor = page["next"]
        if not page["more"]:
            break
    assert sorted(seen) == sorted([str(keep), str(new), str(gone), str(trashed)])
    # The listing no longer has the trashed or deleted assets.
    assert set(await all_pages(api, 10)) == {str(keep), str(new)}
    ahead = await api.get("/api/changes", params={"since": int(changes["next"]) + 100})
    assert ahead.status_code == 410 and ahead.json()["detail"]["code"] == "sync_reset"


@pytest.mark.anyio
async def test_change_numbers_follow_commit_order_and_compact(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)
    for _ in range(3):
        await api.put(f"/api/assets/{asset}/favorite")
        await api.delete(f"/api/assets/{asset}/favorite")
    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(select(LibraryChange).where(LibraryChange.library_id == lib))
        ).scalars()
        records = list(rows)
    assert len(records) == 1  # one row per asset: the latest change
    assert records[0].seq == 7 and records[0].op == "upsert"
    assert (await api.get("/api/library")).json()["syncToken"] == "7"


@pytest.mark.anyio
async def test_favorite_with_if_match(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    asset = await add_asset(app, who.library(), taken=T0)
    r = await api.put(f"/api/assets/{asset}/favorite", headers={"If-Match": '"1"'})
    assert r.status_code == 200
    assert r.json()["favorite"] is True and r.json()["rev"] == 2
    assert r.headers["etag"] == '"2"'
    stale = await api.delete(f"/api/assets/{asset}/favorite", headers={"If-Match": '"1"'})
    assert stale.status_code == 412
    assert stale.json()["detail"]["code"] == "conflict"
    assert stale.json()["detail"]["asset"]["rev"] == 2
    assert stale.json()["detail"]["asset"]["favorite"] is True
    ok = await api.delete(f"/api/assets/{asset}/favorite", headers={"If-Match": 'W/"2"'})
    assert ok.status_code == 200 and ok.json()["favorite"] is False
    # Without If-Match the write always applies; favoriting twice is idempotent.
    await api.put(f"/api/assets/{asset}/favorite")
    again = await api.put(f"/api/assets/{asset}/favorite")
    assert again.json()["favorite"] is True and again.json()["rev"] == 4
    summary = (await api.get("/api/library")).json()
    assert summary["assets"] == 1 and summary["favorites"] == 1
    favs = (await api.get("/api/assets", params={"favorite": "true"})).json()["items"]
    assert [row["id"] for row in favs] == [str(asset)]


@pytest.mark.anyio
async def test_rev_counts_user_edits_only(app: FastAPI, who: Who) -> None:
    asset = await add_asset(app, who.library(), taken=T0)
    async with app.state.sessionmaker() as db:
        before = await db.scalar(select(Asset.updated_at).where(Asset.id == asset))
        await db.execute(update(Asset).where(Asset.id == asset).values(width=10, height=20))
        await db.commit()
        rev, updated = (
            await db.execute(select(Asset.rev, Asset.updated_at).where(Asset.id == asset))
        ).one()
        assert rev == 1  # processing results do not count as edits
        assert before is not None and updated > before
        await db.execute(
            update(Asset).where(Asset.id == asset).values(taken_at_local=T0 + timedelta(days=9))
        )
        await db.commit()
        rev, key = (
            await db.execute(select(Asset.rev, Asset.taken_at_sort).where(Asset.id == asset))
        ).one()
        assert rev == 2
        assert key == T0 + timedelta(days=9)


@pytest.mark.anyio
async def test_album_counts_and_covers_are_per_album(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    photo = await add_asset(app, lib, taken=T0, roles=("thumb256",))
    full = (await api.post("/api/albums", json={"name": "Full", "assetIds": [str(photo)]})).json()
    empty = (await api.post("/api/albums", json={"name": "Empty"})).json()
    albums = {a["id"]: a for a in (await api.get("/api/albums")).json()}
    assert albums[full["id"]]["count"] == 1 and albums[full["id"]]["cover"]
    assert albums[empty["id"]]["count"] == 0 and albums[empty["id"]]["cover"] is None


@pytest.mark.anyio
async def test_albums(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    old = await add_asset(app, lib, taken=T0, roles=("thumb256",))
    new = await add_asset(app, lib, taken=T0 + timedelta(days=1), roles=("thumb256",))
    other = await add_asset(app, lib, taken=T0 - timedelta(days=1))
    token = (await api.get("/api/library")).json()["syncToken"]

    r = await api.post("/api/albums", json={"name": "  Goa 2024 ", "assetIds": [str(old)]})
    assert r.status_code == 201, r.text
    album = r.json()
    assert album["name"] == "Goa 2024" and album["count"] == 1
    assert album["cover"]["assetId"] == str(old) and album["cover"]["thumb"]
    album_id = album["id"]

    added = await api.post(
        f"/api/albums/{album_id}/assets", json={"assetIds": [str(new), str(old)]}
    )
    assert added.json() == {"count": 1}
    listed = (await api.get("/api/albums")).json()
    assert [(a["name"], a["count"]) for a in listed] == [("Goa 2024", 2)]
    assert listed[0]["cover"]["assetId"] == str(new)  # the newest photo when none is chosen
    in_album = (await api.get("/api/assets", params={"album": album_id})).json()["items"]
    assert [row["id"] for row in in_album] == [str(new), str(old)]

    patched = await api.patch(
        f"/api/albums/{album_id}", json={"name": "Goa", "coverAssetId": str(old)}
    )
    assert patched.json()["name"] == "Goa"
    assert patched.json()["cover"]["assetId"] == str(old)
    assert patched.json()["coverAssetId"] == str(old)
    reset = await api.patch(f"/api/albums/{album_id}", json={"coverAssetId": None})
    assert reset.json()["cover"]["assetId"] == str(new) and reset.json()["coverAssetId"] is None
    assert (await api.patch(f"/api/albums/{album_id}", json={"name": ""})).status_code == 422

    removed = await api.post(
        f"/api/albums/{album_id}/assets/remove", json={"assetIds": [str(new), str(other)]}
    )
    assert removed.json() == {"count": 1}
    # A trashed photo leaves the album's count and listing.
    await api.post("/api/assets/trash", json={"assetIds": [str(old)]})
    assert (await api.get(f"/api/albums/{album_id}")).json()["count"] == 0

    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert [a["id"] for a in changes["albums"]] == [album_id]
    assert (await api.delete(f"/api/albums/{album_id}")).status_code == 204
    assert (await api.get("/api/albums")).json() == []
    later = (await api.get("/api/changes", params={"since": changes["next"]})).json()
    assert later["removedAlbums"] == [album_id]
    assert later["albums"] == []
    # The photos stay in the library.
    assert str(new) in await all_pages(api, 10)


@pytest.mark.anyio
async def test_other_libraries_answer_404(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    mine = await add_asset(app, who.library("alice"), taken=T0)
    theirs = await add_asset(app, who.library("bob"), taken=T0)
    who.be("bob")
    bob_album = (await api.post("/api/albums", json={"name": "Bob's"})).json()["id"]
    who.be("alice")

    assert [r["id"] for r in (await api.get("/api/assets")).json()["items"]] == [str(mine)]
    for method in ("put", "delete"):
        r = await getattr(api, method)(f"/api/assets/{theirs}/favorite")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    assert (await api.put(f"/api/assets/{uuid.uuid4()}/favorite")).status_code == 404
    assert (await api.put("/api/assets/not-a-uuid/favorite")).status_code == 404
    assert (await api.post(f"/api/assets/{theirs}/retry")).status_code == 404
    trash = await api.post("/api/assets/trash", json={"assetIds": [str(theirs)]})
    assert trash.json() == {"count": 0}

    assert (await api.get(f"/api/albums/{bob_album}")).status_code == 404
    assert (await api.patch(f"/api/albums/{bob_album}", json={"name": "x"})).status_code == 404
    assert (await api.delete(f"/api/albums/{bob_album}")).status_code == 404
    assert (
        await api.post(f"/api/albums/{bob_album}/assets", json={"assetIds": [str(mine)]})
    ).status_code == 404
    assert (await api.get("/api/assets", params={"album": bob_album})).status_code == 404
    assert (await api.get("/api/albums")).json() == []
    # Bob's asset cannot go into Alice's album, nor be its cover.
    mine_album = (await api.post("/api/albums", json={"name": "Mine"})).json()["id"]
    add = await api.post(f"/api/albums/{mine_album}/assets", json={"assetIds": [str(theirs)]})
    assert add.status_code == 404
    cover = await api.patch(f"/api/albums/{mine_album}", json={"coverAssetId": str(theirs)})
    assert cover.status_code == 404
    create = await api.post("/api/albums", json={"name": "x", "assetIds": [str(theirs)]})
    assert create.status_code == 404
    # Bob's changes are not in Alice's feed.
    assert (await api.get("/api/changes", params={"since": 0})).json()["removedAlbums"] == []
    who.be("bob")
    still = (await api.get(f"/api/assets/{theirs}")).json()["row"]
    assert still["favorite"] is False


@pytest.mark.anyio
async def test_retry_requeues_failed_processing(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    from openphotos.jobs import queue

    lib = who.library()
    asset = await add_asset(app, lib, taken=T0, preview_status="failed", preview_error="corrupt")
    assert (await api.post(f"/api/assets/{asset}/retry")).json()["detail"]["code"] == (
        "nothing_to_retry"
    )
    async with app.state.sessionmaker() as db:
        job = await queue.enqueue(
            db, library_id=lib, stage="thumb", asset_id=asset, version="t", max_attempts=1
        )
        await db.execute(update(Job).where(Job.id == job.id).values(status="dead"))
        await db.commit()
    r = await api.post(f"/api/assets/{asset}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["previewStatus"] == "pending"


@pytest.mark.anyio
async def test_deleting_a_user_with_a_library_still_commits(app: FastAPI, who: Who) -> None:
    await add_asset(app, who.library("bob"), taken=T0)
    async with app.state.sessionmaker() as db:
        await db.execute(delete(User).where(User.id == who.users["bob"][0]))
        await db.commit()  # the deferred change triggers skip a library that is gone
