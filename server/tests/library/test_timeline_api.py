"""The timeline index and rows by id against Postgres (OP-034): order and fields, the SQL
quantisation against the Python reference, trash, purge and RAW twins, filters, shared albums,
the ETag and 304, gzip, and a 100 000-item library."""

import time
import uuid
import warnings
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError
from timelinekit import Decoded, decode

from openphotos.db.models import AlbumShare, Asset
from openphotos.ids import uuid7
from openphotos.library import timeline
from openphotos.library.filters import Filter
from openphotos.library.timeline import (
    FLAG_FAVORITE,
    FLAG_FOREIGN,
    FLAG_PAIR,
    FLAG_RAW,
    FLAG_VIDEO,
)

T0 = datetime(2024, 5, 1, 9, 0, 0)
EPOCH = datetime(1970, 1, 1)


def key_us(sort_key: str) -> int:
    return (datetime.fromisoformat(sort_key) - EPOCH) // timedelta(microseconds=1)


async def index(
    api: httpx.AsyncClient, body: Mapping[str, object] | None = None, **headers: str
) -> httpx.Response:
    return await api.post("/api/timeline/index", json=body or {}, headers=headers)


async def decoded(api: httpx.AsyncClient, **body: object) -> Decoded:
    r = await index(api, body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == timeline.MEDIA_TYPE
    return decode(r.content)


async def listing(api: httpx.AsyncClient, **params: str) -> list[dict[str, object]]:
    r = await api.get("/api/assets", params={"limit": "500", **params})
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def set_columns(app: FastAPI, asset_id: uuid.UUID, **values: object) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == asset_id).values(**values))
        await db.commit()


async def pair(app: FastAPI, lib: uuid.UUID, taken: datetime) -> tuple[uuid.UUID, uuid.UUID]:
    jpeg = await add_asset(app, lib, taken=taken, file_name="DSC_0001.JPG")
    raw = await add_asset(
        app,
        lib,
        taken=taken,
        file_name="DSC_0001.NEF",
        mime="image/x-nikon-nef",
        is_raw=True,
        paired_with=jpeg,
    )
    await set_columns(app, jpeg, paired_with=raw)
    return jpeg, raw


@pytest.mark.anyio
async def test_the_index_is_the_listing_in_the_same_order(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    for i in range(40):  # enough for the payload to be gzipped
        await add_asset(app, lib, taken=T0 - timedelta(minutes=7 * i), width=6000, height=4000)
    await add_asset(app, lib, taken=T0)  # same second as the first: ties break on id
    await add_asset(app, lib, taken=None, uploaded=datetime(2024, 4, 30, 12, tzinfo=UTC))
    await add_asset(app, lib, taken=datetime(1890, 6, 1, 12, 0, 0, 250))  # a scan, before 1970

    rows = await listing(api)
    r = await index(api)
    assert r.status_code == 200, r.text
    assert r.headers["content-encoding"] == "gzip"  # httpx sends Accept-Encoding: gzip
    assert r.headers["cache-control"] == "private, no-cache"
    assert r.headers["etag"].endswith('-gzip"')
    out = decode(r.content)
    assert out.count == len(rows) == 43
    assert [str(i) for i in out.ids] == [row["id"] for row in rows]
    assert out.keys_us == [key_us(str(row["sortKey"])) for row in rows]
    sync = (await api.get("/api/library")).json()["syncToken"]
    assert str(out.sync_token) == sync == r.headers["x-openphotos-sync-token"]
    assert out.aspects[1] == timeline.quantize_aspect(3, 2)
    assert out.videos == {}


@pytest.mark.anyio
async def test_sql_quantisation_matches_the_python_reference(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    cases: list[dict[str, Any]] = [
        {"width": 6000, "height": 4000, "dominant_color": b"\x80\x40\x20"},
        {"width": 4000, "height": 6000, "dominant_color": b"\0\0\0"},
        {"width": 12000, "height": 1000, "preview_status": "ready"},
        {"width": 1, "height": 1000, "preview_status": "failed"},
        {"width": 100_000, "height": 1, "preview_status": "unsupported"},
        {"width": 37, "height": 11, "dominant_color": b"\xff\xff\xff", "favorite": True},
        {"width": None, "height": None, "dominant_color": b"\x01\x02"},
        {"width": 1920, "height": 1080, "kind": "video", "duration_ms": 61_500},
        {"width": 1080, "height": 1920, "kind": "video", "duration_ms": None},
        {"width": 6000, "height": 4000, "is_raw": True, "mime": "image/x-canon-cr3"},
    ]
    made: list[uuid.UUID] = []
    for i, values in enumerate(cases):
        made.append(await add_asset(app, lib, taken=T0 - timedelta(hours=i), **values))
    out = await decoded(api)
    assert out.ids == made
    for i, values in enumerate(cases):
        color = values.get("dominant_color")
        expected = timeline.make_row(
            made[i].bytes,
            out.keys_us[i],
            width=values.get("width"),
            height=values.get("height"),
            kind=str(values.get("kind", "photo")),
            color=color if isinstance(color, bytes) else None,
            duration_ms=values.get("duration_ms"),
            is_raw=bool(values.get("is_raw")),
            favorite=bool(values.get("favorite")),
            preview_status=values.get("preview_status"),
        )
        assert (out.aspects[i], out.colors[i], out.flags[i]) == (
            expected.aspect,
            expected.color,
            expected.flags,
        ), values
    assert out.videos == {7: 61_500, 8: 0}


@pytest.mark.anyio
async def test_trash_purge_and_raw_twins(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    keep = await add_asset(app, lib, taken=T0)
    trashed = await add_asset(app, lib, taken=T0 - timedelta(hours=1))
    purging = await add_asset(app, lib, taken=T0 - timedelta(hours=2))
    jpeg, raw = await pair(app, lib, T0 - timedelta(hours=3))
    lone_raw = await add_asset(
        app, lib, taken=T0 - timedelta(hours=4), is_raw=True, mime="image/x-sony-arw"
    )
    now = datetime.now(UTC)
    await set_columns(app, trashed, trashed_at=now)
    await set_columns(app, purging, trashed_at=now, purge_requested_at=now)

    out = await decoded(api)
    assert out.ids == [keep, jpeg, lone_raw]
    assert out.flags[1] & FLAG_PAIR and not out.flags[1] & FLAG_RAW
    assert out.flags[2] & FLAG_RAW and not out.flags[2] & FLAG_PAIR

    both = await decoded(api, includeRawPairs=True)
    assert set(both.ids) == {keep, jpeg, raw, lone_raw}
    at = both.ids.index(raw)
    assert both.flags[at] & FLAG_RAW and both.flags[at] & FLAG_PAIR

    # The JPEG alone in the trash: the RAW shows by itself, without the pair flag.
    await set_columns(app, jpeg, trashed_at=now)
    alone = await decoded(api)
    assert alone.ids == [keep, raw, lone_raw]
    assert alone.flags[1] & FLAG_RAW and not alone.flags[1] & FLAG_PAIR


@pytest.mark.anyio
async def test_filters(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    a = await add_asset(app, lib, taken=datetime(2024, 12, 31, 23, 30), file_name="IMG_1.JPG")
    b = await add_asset(app, lib, taken=datetime(2025, 1, 1, 0, 0), favorite=True)
    c = await add_asset(
        app, lib, taken=datetime(2025, 1, 2), kind="video", mime="video/mp4", duration_ms=5000
    )
    assert (await decoded(api)).ids == [c, b, a]
    favorites = await decoded(api, favorite=True)
    assert favorites.ids == [b]
    assert favorites.flags[0] & FLAG_FAVORITE
    videos = await decoded(api, kind="video")
    assert videos.ids == [c]
    assert videos.flags[0] & FLAG_VIDEO
    assert videos.videos == {0: 5000}
    assert (await decoded(api, kind="photo")).ids == [b, a]
    # The range is on the wall clock as written: 2024-12-31 23:30 is in 2024 wherever it was.
    assert (await decoded(api, takenTo="2025-01-01")).ids == [a]
    assert (await decoded(api, takenFrom="2025-01-01", takenTo="2025-01-02")).ids == [b]
    assert (await decoded(api, takenFrom="2025-01-01T00:00:01")).ids == [c]
    assert (await decoded(api, q="img_1")).ids == [a]

    bad_bodies: list[dict[str, object]] = [
        {"takenFrom": "2025-01-02", "takenTo": "2025-01-01"},
        {"takenFrom": "2025-01-01T00:00:00+05:30"},  # the key has no zone
        {"kind": "raw"},
        {"limit": 10},
    ]
    for bad in bad_bodies:
        r = await index(api, bad)
        assert r.status_code == 422, bad


@pytest.mark.anyio
async def test_albums_own_and_shared(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    in_album = await add_asset(app, alice, taken=T0, favorite=True)
    also = await add_asset(app, alice, taken=T0 - timedelta(hours=1))
    await add_asset(app, alice, taken=T0 - timedelta(hours=2))  # not in the album
    r = await api.post("/api/albums", json={"name": "Goa", "assetIds": [str(in_album), str(also)]})
    assert r.status_code == 201, r.text
    album = r.json()["id"]
    assert (await decoded(api, albumId=album)).ids == [in_album, also]

    # Bob cannot see it until it is shared with him, as a contributor.
    who.be("bob")
    assert (await index(api, {"albumId": album})).status_code == 404
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=uuid.UUID(album),
                library_id=alice,
                email="bob@example.test",
                user_id=who.users["bob"][0],
                role="contributor",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()
    shared = await decoded(api, albumId=album)
    assert shared.ids == [in_album, also]
    assert all(f & FLAG_FOREIGN for f in shared.flags)
    assert not any(f & FLAG_FAVORITE for f in shared.flags)  # Alice's favorites stay hers
    assert (await decoded(api)).ids == []  # his own library is still empty
    assert (await decoded(api, albumId=album, favorite=True)).ids == []

    # He adds a photo of his own library; for Alice it is foreign, and its changes (in Bob's
    # library) move the album's ETag.
    mine = await add_asset(app, bob, taken=T0 + timedelta(hours=1))
    r = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(mine)]})
    assert r.status_code == 200, r.text
    mine_in_album = await decoded(api, albumId=album)
    assert mine_in_album.ids == [mine, in_album, also]
    assert not mine_in_album.flags[0] & FLAG_FOREIGN

    who.be("alice")
    first = await index(api, {"albumId": album})
    for_alice = decode(first.content)
    assert for_alice.ids == [mine, in_album, also]
    assert for_alice.flags[0] & FLAG_FOREIGN
    assert for_alice.flags[1] & FLAG_FAVORITE and not for_alice.flags[1] & FLAG_FOREIGN
    etag = first.headers["etag"]
    assert (await index(api, {"albumId": album}, **{"If-None-Match": etag})).status_code == 304
    await set_columns(app, mine, trashed_at=datetime.now(UTC))
    after = await index(api, {"albumId": album}, **{"If-None-Match": etag})
    assert after.status_code == 200
    assert decode(after.content).ids == [in_album, also]

    assert (await index(api, {"albumId": str(uuid7())})).status_code == 404


@pytest.mark.anyio
async def test_etag_304_and_content_encoding(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)
    plain = await index(api, None, **{"Accept-Encoding": "identity"})
    assert plain.status_code == 200
    assert "content-encoding" not in plain.headers
    assert plain.headers["vary"] == "Accept-Encoding"
    tag = plain.headers["etag"]
    assert tag.startswith('"tl1-') and not tag.endswith('-gzip"')

    again = await index(api, None, **{"If-None-Match": tag})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == tag
    # The gzip form of the tag names the same content.
    gz_tag = tag[:-1] + '-gzip"'
    assert (await index(api, None, **{"If-None-Match": gz_tag})).status_code == 304
    # Another filter is another resource.
    assert (await index(api, {"favorite": True}, **{"If-None-Match": tag})).status_code == 200

    r = await api.put(f"/api/assets/{asset}/favorite")
    assert r.status_code == 200
    changed = await index(api, None, **{"If-None-Match": tag})
    assert changed.status_code == 200
    assert changed.headers["etag"] != tag
    assert decode(changed.content).flags[0] & FLAG_FAVORITE


@pytest.mark.anyio
async def test_rows_by_id(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    a = await add_asset(app, alice, taken=T0, roles=("thumb_s",))
    b = await add_asset(app, alice, taken=T0 - timedelta(hours=1))
    trashed = await add_asset(app, alice, taken=T0)
    await set_columns(app, trashed, trashed_at=datetime.now(UTC))
    bobs = await add_asset(app, bob, taken=T0)
    unknown = uuid7()

    r = await api.post(
        "/api/assets/rows",
        json={"ids": [str(b), str(a), str(trashed), str(bobs), str(unknown), str(b)]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert [row["id"] for row in body["items"]] == [str(b), str(a)]
    assert body["items"][1]["variants"].get("thumb_s")
    assert body["missing"] == [str(trashed), str(bobs), str(unknown)]
    assert body["syncToken"]

    # Rows of an album shared with Bob are readable for him, without Alice's favorites.
    await set_columns(app, a, favorite=True)
    created = await api.post("/api/albums", json={"name": "x", "assetIds": [str(a)]})
    album = uuid.UUID(created.json()["id"])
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
    who.be("bob")
    r = await api.post("/api/assets/rows", json={"ids": [str(a), str(b), str(bobs)]})
    body = r.json()
    assert [row["id"] for row in body["items"]] == [str(a), str(bobs)]
    assert body["items"][0]["favorite"] is False
    assert body["missing"] == [str(b)]

    too_many = [str(uuid7()) for _ in range(501)]
    assert (await api.post("/api/assets/rows", json={"ids": too_many})).status_code == 422
    assert (await api.post("/api/assets/rows", json={"ids": []})).status_code == 422


class TimingReport(UserWarning):
    """Measurements printed in the warnings summary."""


BULK_INSERT = """
INSERT INTO assets (
    id, library_id, sha256, file_name, mime, kind, bytes, taken_at_local, taken_at_sort,
    width, height, dominant_color, preview_status, favorite, duration_ms
)
SELECT
    gen_random_uuid(), :lib, md5(g::text) || md5((g + 1000000)::text), 'IMG_' || g || '.JPG',
    CASE WHEN g % 20 = 0 THEN 'video/mp4' ELSE 'image/jpeg' END,
    CASE WHEN g % 20 = 0 THEN 'video' ELSE 'photo' END,
    25000000,
    timestamp '2026-12-01' - g * interval '37 minutes',
    timestamp '2026-12-01' - g * interval '37 minutes',
    CASE WHEN g % 3 = 0 THEN 4000 ELSE 6000 END,
    CASE WHEN g % 3 = 0 THEN 6000 ELSE 4000 END,
    decode(lpad(to_hex(g % 16777216), 6, '0'), 'hex'),
    'ready', g % 33 = 0,
    CASE WHEN g % 20 = 0 THEN 30000 END
FROM generate_series(1, :n) AS g
"""


async def bulk_insert(app: FastAPI, lib: uuid.UUID, n: int) -> str:
    """``n`` assets in one statement. With the triggers off (replica role, a superuser setting,
    as in CI) it takes a second or two; otherwise the change log is written for every row."""
    async with app.state.engine.begin() as conn:
        mode = "triggers off"
        try:
            async with conn.begin_nested():
                await conn.execute(text("SET LOCAL session_replication_role = replica"))
        except DBAPIError:
            mode = "triggers on"
        await conn.execute(text(BULK_INSERT), {"lib": lib, "n": n})
    async with app.state.engine.begin() as conn:
        await conn.execute(text("ANALYZE assets"))
    return mode


async def plan(app: FastAPI, lib: uuid.UUID, analyze: bool = False) -> list[str]:
    stmt = timeline.index_select(lib, Filter())
    async with app.state.engine.connect() as conn:
        compiled = stmt.compile(dialect=conn.dialect)
        prefix = "EXPLAIN (ANALYZE, BUFFERS) " if analyze else "EXPLAIN "
        result = await conn.exec_driver_sql(prefix + str(compiled), compiled.params)
        return [str(line) for line in result.scalars()]


@pytest.mark.anyio
async def test_a_100k_library(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    n = 100_000
    started = time.perf_counter()
    mode = await bulk_insert(app, alice, n)
    insert_s = time.perf_counter() - started
    for i in range(10):
        await add_asset(app, bob, taken=T0 - timedelta(hours=i))

    timings: dict[str, float] = {}
    sizes: dict[str, int] = {}
    etag = ""
    for encoding in ("identity", "gzip"):
        best = float("inf")
        for _ in range(3):
            started = time.perf_counter()
            r = await index(api, None, **{"Accept-Encoding": encoding})
            best = min(best, time.perf_counter() - started)
            assert r.status_code == 200
            timings[encoding] = best
            sizes[encoding] = int(r.headers["content-length"])
            etag = r.headers["etag"]
            out = decode(r.content)
            assert out.count == n
            assert len(out.videos) == n // 20
    raw_size = timeline.encoded_size(n, n // 20)
    assert sizes["identity"] == raw_size
    assert raw_size < 3_000_000
    assert sizes["gzip"] < raw_size

    started = time.perf_counter()
    unchanged = await index(api, None, **{"If-None-Match": etag})
    revalidate_s = time.perf_counter() - started
    assert unchanged.status_code == 304

    analyzed = await plan(app, alice, analyze=True)
    # A warning, so the figures show in the CI log's summary although the test passes.
    warnings.warn(
        TimingReport(
            f"100k timeline index ({mode}, insert {insert_s:.1f} s): "
            f"identity {sizes['identity']} B in {timings['identity'] * 1000:.0f} ms, "
            f"gzip {sizes['gzip']} B in "
            f"{timings['gzip'] * 1000:.0f} ms, 304 in {revalidate_s * 1000:.0f} ms. Plan: "
            + " | ".join(line.strip() for line in analyzed[:8])
        ),
        stacklevel=1,
    )
    # Server time on a CI runner, request to last byte through ASGI (no network). About 0.5 s.
    assert timings["identity"] < 4.0
    assert timings["gzip"] < 4.0
    assert revalidate_s < 0.5

    # A small library next to the big one reads only its own rows, through an index.
    small = await plan(app, bob)
    assert not any("Seq Scan on assets" in line for line in small), "\n".join(small)
    who.be("bob")
    assert (await decoded(api)).count == 10
