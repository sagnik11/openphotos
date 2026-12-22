"""Manual order inside an album (OP-041): the move route, the index in album order, pairs, who may
reorder, two moves at once, and the cover falling back. Needs a database."""

import asyncio
import uuid
from datetime import datetime, timedelta

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from sharekit import Who, add_asset, code, make_album, share

from openphotos.db.models import AlbumAsset, Asset

T0 = datetime(2024, 5, 1, 9, 0, 0)


async def _photos(app: FastAPI, library: uuid.UUID, count: int, start: int = 0) -> list[uuid.UUID]:
    return [
        await add_asset(app, library, taken=T0 + timedelta(minutes=start + i), thumb=b"t" * 90)
        for i in range(count)
    ]


async def _order(api: httpx.AsyncClient, album: str) -> list[uuid.UUID]:
    """The ids of the timeline index in album order (header 32 bytes, then 16 per id)."""
    r = await api.post("/api/timeline/index", json={"albumId": album, "sort": "album"})
    assert r.status_code == 200, r.text
    data = r.content
    count = int.from_bytes(data[8:12], "little")
    return [uuid.UUID(bytes=data[32 + 16 * i : 48 + 16 * i]) for i in range(count)]


async def _move(
    api: httpx.AsyncClient, album: str, ids: list[uuid.UUID], before: uuid.UUID | None
) -> httpx.Response:
    return await api.post(
        f"/api/albums/{album}/order",
        json={"assetIds": [str(i) for i in ids], "beforeId": str(before) if before else None},
    )


async def _positions(app: FastAPI, album: str) -> dict[uuid.UUID, object]:
    async with app.state.sessionmaker() as db:
        rows = await db.execute(
            sa.select(AlbumAsset.asset_id, AlbumAsset.position).where(
                AlbumAsset.album_id == uuid.UUID(album)
            )
        )
        return dict(rows.tuples().all())


@pytest.mark.anyio
async def test_reorder_and_new_photos_go_to_the_end(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library("alice")
    a, b, c, d, e = await _photos(app, lib, 5)
    album = await make_album(api, "Trip", [e, d, c, b, a])
    # Added together and never moved: by capture time.
    assert await _order(api, album) == [a, b, c, d, e]

    r = await api.post("/api/timeline/index", json={"albumId": album, "sort": "album"})
    tag = r.headers["ETag"]
    token = (await api.get("/api/library")).json()["syncToken"]
    assert (await _move(api, album, [d], b)).json() == {"count": 1}
    assert await _order(api, album) == [a, d, b, c, e]
    # Only what is in front of the target got a position.
    assert {k for k, v in (await _positions(app, album)).items() if v is not None} == {a, d}
    # The change is visible: a new ETag, and the album in the change feed.
    again = await api.post(
        "/api/timeline/index",
        json={"albumId": album, "sort": "album"},
        headers={"If-None-Match": tag},
    )
    assert again.status_code == 200
    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert [x["id"] for x in changes["albums"]] == [album]

    # Several at once keep their order among themselves; to the end with no anchor.
    assert (await _move(api, album, [b, a], None)).json() == {"count": 2}
    assert await _order(api, album) == [d, c, e, a, b]

    # Once positioned, a move writes the moved row only.
    before = await _positions(app, album)
    assert (await _move(api, album, [b], d)).json() == {"count": 1}
    after = await _positions(app, album)
    assert [k for k in after if after[k] != before[k]] == [b]

    # A new photo goes to the end, even when it is the oldest.
    old = await add_asset(app, lib, taken=T0 - timedelta(days=30))
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(old)]})
    assert await _order(api, album) == [b, d, c, e, a, old]

    # Other orders are untouched.
    r = await api.get("/api/assets", params={"album": album, "sort": "taken-asc"})
    assert [x["id"] for x in r.json()["items"]][0] == str(old)

    # A trashed photo keeps its place and comes back to it.
    await api.post("/api/assets/trash", json={"assetIds": [str(c)]})
    assert await _order(api, album) == [b, d, e, a, old]
    await api.post("/api/assets/restore", json={"assetIds": [str(c)]})
    assert await _order(api, album) == [b, d, c, e, a, old]


@pytest.mark.anyio
async def test_bad_moves(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    a, b, c = await _photos(app, who.library("alice"), 3)
    album = await make_album(api, "Trip", [a, b])
    gone = await _move(api, album, [a], c)
    assert gone.status_code == 409 and code(gone) == "anchor_gone"
    anchored = await _move(api, album, [a], a)
    assert anchored.status_code == 422 and code(anchored) == "anchor_moved"
    assert (await _move(api, album, [c], a)).json() == {"count": 0}
    assert (await _move(api, str(uuid.uuid4()), [a], None)).status_code == 404
    for body in ({"sort": "album"}, {"sort": "album", "albumIds": [album, album + "x"]}):
        assert (await api.post("/api/timeline/index", json=body)).status_code == 422
    # The listing has no album order.
    r = await api.get("/api/assets", params={"album": album, "sort": "album"})
    assert r.status_code == 422


@pytest.mark.anyio
async def test_a_raw_and_jpeg_pair_moves_as_one(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library("alice")
    a, jpeg, b = await _photos(app, lib, 3)
    raw = await add_asset(app, lib, taken=T0, file_name="x.cr2", is_raw=True)
    async with app.state.sessionmaker() as db:
        await db.execute(sa.update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.execute(sa.update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    album = await make_album(api, "Trip", [a, jpeg, b])
    async with app.state.sessionmaker() as db:  # the album was given the RAW too, before pairing
        db.add(AlbumAsset(album_id=uuid.UUID(album), asset_id=raw, library_id=lib))
        await db.commit()
    assert await _order(api, album) == [a, jpeg, b]
    # Naming the hidden RAW moves the pair.
    assert (await _move(api, album, [raw], a)).json() == {"count": 1}
    assert await _order(api, album) == [jpeg, a, b]
    positions = await _positions(app, album)
    assert positions[raw] == positions[jpeg] is not None


@pytest.mark.anyio
async def test_who_may_reorder(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    a, b = await _photos(app, who.library("alice"), 2)
    album = await make_album(api, "Trip", [a, b])
    await share(api, album, "bob@example.test", "contributor")
    await share(api, album, "carol@example.test", "viewer")

    who.be("bob")
    mine = await add_asset(app, who.library("bob"), taken=T0 + timedelta(hours=1))
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(mine)]})
    assert await _order(api, album) == [a, b, mine]
    # A contributor moves any photo of the album, the owner's too.
    assert (await _move(api, album, [b], a)).json() == {"count": 1}

    who.be("carol")
    refused = await _move(api, album, [mine], b)
    assert refused.status_code == 403 and code(refused) == "read_only"
    assert await _order(api, album) == [b, a, mine]  # a viewer sees the order

    who.be("alice")
    assert await _order(api, album) == [b, a, mine]


@pytest.mark.anyio
async def test_two_moves_at_once_both_apply(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    ids = await _photos(app, who.library("alice"), 6)
    a, b, c, d, e, f = ids
    album = await make_album(api, "Trip", ids)
    one, two = await asyncio.gather(_move(api, album, [e], a), _move(api, album, [b], None))
    assert one.status_code == 200 and two.status_code == 200
    assert await _order(api, album) == [e, a, c, d, f, b]
    positions = [v for v in (await _positions(app, album)).values() if v is not None]
    assert len(positions) == len(set(positions))


@pytest.mark.anyio
async def test_the_cover_falls_back(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    old, new = await _photos(app, who.library("alice"), 2)
    album = await make_album(api, "Trip", [old, new])
    shared = await share(api, album, "bob@example.test", "contributor")
    who.be("bob")
    bobs = await add_asset(app, who.library("bob"), taken=T0 - timedelta(days=1), thumb=b"t" * 90)
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})

    async def cover() -> str:
        return (await api.get(f"/api/albums/{album}")).json()["cover"]["assetId"]

    who.be("alice")
    assert await cover() == str(new)  # none chosen: the newest
    for gone in ("remove", "trash"):
        await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(old)})
        assert await cover() == str(old)
        if gone == "remove":
            await api.post(f"/api/albums/{album}/assets/remove", json={"assetIds": [str(old)]})
        else:
            await api.post("/api/assets/trash", json={"assetIds": [str(old)]})
        assert await cover() == str(new)
        if gone == "remove":
            await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(old)]})

    # A contributor's photo as the cover leaves with the share.
    await api.patch(f"/api/albums/{album}", json={"coverAssetId": str(bobs)})
    assert await cover() == str(bobs)
    revoked = await api.delete(f"/api/albums/{album}/shares/{shared.json()['share']['id']}")
    assert revoked.status_code == 204
    assert await cover() == str(new)
