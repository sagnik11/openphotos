"""Including locations in a shared album, and downloads without them (OP-063): who may choose, what
each choice shows, and the bytes a recipient gets. The formats: ``media/test_scrub.py``."""

import io
import struct
import uuid
import zipfile
from datetime import datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, code, make_album, run_stage, share
from sqlalchemy import select, update

from openphotos.db.models import (
    AlbumShare,
    Asset,
    AssetLocationPlan,
    AssetMetadata,
    AssetVideo,
    Job,
)
from openphotos.media.extract import extract_metadata
from openphotos.media.scrub import SCRUB_VERSION
from openphotos.sharing import cleaning

pytestmark = pytest.mark.anyio
T0 = datetime(2024, 5, 1, 9, 0, 0)
GPS: dict[str, Any] = {"gps_lat": 48.5, "gps_lon": 2.25, "gps_alt": 35.0, "gps_source": "exif"}
MKV = b"\x1a\x45\xdf\xa3 damaged, so nobody can say what is in it " * 40
BOB, CAROL = "bob@example.test", "carol@example.test"


def picture(seed: int, size: int = 150_000) -> bytes:
    """A JPEG (three OPHE chunks) taken at 48.5 N, 2.25 E, with recognisable picture data."""

    def rational(*parts: tuple[int, int]) -> bytes:
        return b"".join(struct.pack("<II", *p) for p in parts)

    entry = struct.Struct("<HHI4s")
    ifd0 = struct.pack("<H", 2) + entry.pack(0x010F, 2, 4, b"Cam\x00")
    ifd0 += entry.pack(0x8825, 4, 1, struct.pack("<I", 38)) + bytes(4)
    gps = struct.pack("<H", 4)
    gps += entry.pack(1, 2, 2, b"N\x00\x00\x00") + entry.pack(2, 5, 3, struct.pack("<I", 92))
    gps += entry.pack(3, 2, 2, b"E\x00\x00\x00") + entry.pack(4, 5, 3, struct.pack("<I", 116))
    gps += bytes(4) + rational((48, 1), (30, 1), (0, 1)) + rational((2, 1), (15, 1), (0, 1))
    exif = b"Exif\x00\x00II*\x00\x08\x00\x00\x00" + ifd0 + gps
    out = b"\xff\xd8\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
    out += b"\xff\xc0\x00\x0b\x08\x00\x30\x00\x40\x01\x01\x11\x00"
    out += b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    return out + bytes((i * 31 + seed) % 255 for i in range(size)) + b"\xff\xd9"


async def has_position(data: bytes) -> bool:
    async def read(offset: int, length: int) -> bytes:
        return data[offset : offset + length]

    return (await extract_metadata(read, len(data))).gps is not None


async def get(api: httpx.AsyncClient, asset: object, **kwargs: Any) -> httpx.Response:
    return await api.get(f"/api/assets/{asset}/original", **kwargs)


async def choose(api: httpx.AsyncClient, album: str, share_id: str, **body: Any) -> dict[str, Any]:
    r = await api.patch(f"/api/albums/{album}/shares/{share_id}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def shared_album(
    api: httpx.AsyncClient, assets: list[uuid.UUID], role: str = "contributor"
) -> tuple[str, str]:
    album = await make_album(api, "Paris", assets)
    r = await share(api, album, BOB, role)
    assert r.json()["share"]["includeLocation"] is False
    assert r.json()["share"]["sendUncleaned"] is False
    return album, r.json()["share"]["id"]


async def test_a_recipients_download_has_no_location_and_the_same_picture(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    data = picture(1)
    assert await has_position(data)
    photo = await add_asset(
        app, who.library("alice"), file_name="IMG.jpg", data=data, checked=False, taken=T0, **GPS
    )
    album, share_id = await shared_album(api, [photo])
    owner = await get(api, photo)
    assert owner.content == data

    who.be("bob")
    r = await get(api, photo, params={"download": "1"})  # checked on demand: no job has run
    assert r.status_code == 200, r.text
    cleaned = r.content
    assert len(cleaned) == len(data) and cleaned != data
    assert not await has_position(cleaned)
    scan = data.index(b"\xff\xc0")
    assert cleaned[scan:] == data[scan:]  # the compressed picture, byte for byte
    assert r.headers["content-length"] == str(len(data))
    assert r.headers["etag"] != owner.headers["etag"]
    async with app.state.sessionmaker() as db:
        plan = await db.get(AssetLocationPlan, photo)
        assert plan is not None and (plan.verdict, plan.version) == ("patched", SCRUB_VERSION)

    # Ranges, and validators that belong to this version of the file.
    for start, end in ((0, 9), (20, 150), (65_530, 131_100), (len(data) - 5, len(data) - 1)):
        part = await get(api, photo, headers={"Range": f"bytes={start}-{end}"})
        assert part.status_code == 206 and part.content == cleaned[start : end + 1]
    same = await get(api, photo, headers={"If-None-Match": r.headers["etag"]})
    assert same.status_code == 304
    stale = {"Range": "bytes=0-9", "If-Range": owner.headers["etag"]}
    assert (await get(api, photo, headers=stale)).status_code == 200
    head = await api.head(f"/api/assets/{photo}/original")
    assert head.headers["content-length"] == str(len(data))

    # The owner includes locations: the file as it is, the coordinates, the row and the filters.
    who.be("alice")
    assert (await choose(api, album, share_id, includeLocation=True))["includeLocation"] is True
    who.be("bob")
    r = await get(api, photo)
    assert r.content == data and r.headers["etag"] == owner.headers["etag"]
    detail = (await api.get(f"/api/assets/{photo}")).json()
    assert (detail["metadata"]["latitude"], detail["metadata"]["longitude"]) == (48.5, 2.25)
    assert detail["row"]["location"] == {"lat": 48.5, "lon": 2.25}
    where = {"album": album, "hasLocation": "true"}
    assert len((await api.get("/api/assets", params=where)).json()["items"]) == 1
    # And takes it back.
    who.be("alice")
    await choose(api, album, share_id, includeLocation=False)
    who.be("bob")
    assert (await get(api, photo)).content == cleaned
    assert (await api.get("/api/assets", params=where)).json()["items"] == []
    # The original was never touched.
    who.be("alice")
    assert (await get(api, photo)).content == data


async def test_the_index_is_new_when_a_choice_changes(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await add_asset(app, who.library("alice"), taken=T0, **GPS)
    first, _ = await shared_album(api, [photo])
    second, share_id = await shared_album(api, [photo])

    async def index(tag: str | None = None) -> httpx.Response:
        return await api.post(
            "/api/timeline/index",
            json={"albumIds": [first], "hasLocation": True},
            headers={"If-None-Match": tag} if tag else {},
        )

    who.be("bob")
    before = await index()
    assert (await index(before.headers["etag"])).status_code == 304
    who.be("alice")  # a choice in one album counts for the photo wherever Bob sees it
    await choose(api, second, share_id, includeLocation=True)
    who.be("bob")
    after = await index(before.headers["etag"])
    assert after.status_code == 200 and len(after.content) > len(before.content)


async def test_each_person_decides_about_their_own_photos(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alices = await add_asset(
        app, who.library("alice"), data=picture(1), checked=False, taken=T0, **GPS
    )
    album, share_id = await shared_album(api, [alices])
    carols = (await share(api, album, CAROL)).json()["share"]["id"]
    who.be("bob")
    bobs = await add_asset(app, who.library("bob"), data=picture(2), checked=False, taken=T0, **GPS)
    unrelated = await add_asset(app, who.library("bob"), data=picture(3), checked=False, **GPS)
    assert (
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})
    ).status_code == 200

    async def seen(name: str) -> dict[uuid.UUID, bool]:
        """Does this person get the position: in the row, the detail and the file alike?"""
        who.be(name)
        rows = (await api.get("/api/assets", params={"album": album})).json()["items"]
        out = {uuid.UUID(r["id"]): r["location"] is not None for r in rows}
        for asset, located in out.items():
            detail = (await api.get(f"/api/assets/{asset}")).json()
            assert (detail["metadata"]["latitude"] is not None) == located
            assert await has_position((await get(api, asset)).content) == located
        params = {"album": album, "hasLocation": "true"}
        found = (await api.get("/api/assets", params=params)).json()["items"]
        assert {uuid.UUID(r["id"]) for r in found} == {a for a, yes in out.items() if yes}
        facets = await api.post("/api/facets", json={"albumIds": [album]})
        assert facets.json()["facets"]["location"]["withLocation"] == sum(out.values())
        return out

    assert await seen("alice") == {alices: True, bobs: False}
    assert await seen("bob") == {alices: False, bobs: True}
    assert await seen("carol") == {alices: False, bobs: False}
    # Alice includes locations for Carol: Alice's own photos only, and only for Carol.
    who.be("alice")
    await choose(api, album, carols, includeLocation=True)
    assert await seen("carol") == {alices: True, bobs: False}
    assert await seen("bob") == {alices: False, bobs: True}
    # Bob includes his, for everyone in the album, and nothing outside it.
    who.be("bob")
    r = await api.patch(f"/api/shared-albums/{album}", json={"includeLocation": True})
    assert r.status_code == 200 and r.json() == {
        "files": 1, "notRemovable": 0, "unchecked": 0, "includeLocation": True,
        "sendUncleaned": False,
    }  # fmt: skip
    assert await seen("alice") == {alices: True, bobs: True}
    assert await seen("carol") == {alices: True, bobs: True}
    assert (await get(api, unrelated)).status_code == 404

    # Nobody decides for someone else.
    who.be("alice")
    r = await api.patch(f"/api/shared-albums/{album}", json={"includeLocation": False})
    assert r.status_code == 404
    who.be("bob")
    r = await api.patch(f"/api/albums/{album}/shares/{share_id}", json={"includeLocation": True})
    assert r.status_code == 403
    who.be("dave")
    assert (await api.get(f"/api/albums/{album}/location")).status_code == 404
    # A new share starts without, whatever the last one said.
    who.be("alice")
    await api.delete(f"/api/albums/{album}/shares/{carols}")
    again = await share(api, album, CAROL)
    assert again.json()["share"]["includeLocation"] is False
    assert await seen("carol") == {alices: False, bobs: True}


async def test_sharing_again_keeps_the_choice(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Paris", [await add_asset(app, who.library("alice"))])
    body = {"email": "new@example.test", "includeLocation": True, "sendUncleaned": True}
    r = await api.post(f"/api/albums/{album}/shares", json=body)
    assert r.status_code == 201 and r.json()["status"] == "invited"
    assert r.json()["share"]["includeLocation"] and r.json()["share"]["sendUncleaned"]
    again = (await share(api, album, "new@example.test")).json()["share"]
    assert again["includeLocation"] and again["sendUncleaned"]
    changed = await choose(api, album, again["id"], role="contributor", sendUncleaned=False)
    assert (changed["role"], changed["includeLocation"], changed["sendUncleaned"]) == (
        "contributor", True, False,
    )  # fmt: skip


async def test_files_that_cannot_be_cleaned_need_their_owners_choice(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    photo = await add_asset(app, alice, file_name="a.jpg", data=picture(1), checked=False, taken=T0)
    film = await add_asset(
        app, alice, file_name="b.mkv", mime="video/x-matroska", data=MKV, checked=False, taken=T0
    )
    async with app.state.sessionmaker() as db:  # it plays as it is: `video` is the original
        await db.execute(update(Asset).where(Asset.id == film).values(kind="video"))
        db.add(AssetVideo(asset_id=film, library_id=alice, proxy_status="direct"))
        await db.commit()
    album, share_id = await shared_album(api, [photo, film])
    assert await run_stage(app, "location-check") == 1

    # The person who may decide is told how many there are; the recipient cannot decide.
    told = (await api.get(f"/api/albums/{album}/location")).json()
    assert told == {
        "files": 2, "notRemovable": 1, "unchecked": 0, "includeLocation": None,
        "sendUncleaned": None,
    }  # fmt: skip
    who.be("bob")
    assert (await api.get(f"/api/albums/{album}/location")).json()["files"] == 0
    for variant in ("original", "video"):
        r = await api.get(f"/api/assets/{film}/{variant}")
        assert r.status_code == 403 and code(r) == "location_not_removable", variant
    link = await api.post("/api/downloads/links", json={"albumId": album})
    assert link.status_code == 201 and link.json()["leftOut"] == 1
    r = await api.get(link.json()["url"])
    assert r.headers["x-openphotos-left-out"] == "1"
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == ["a.jpg"]
    only = await api.post("/api/downloads/links", json={"assetIds": [str(film)]})
    assert only.status_code == 403 and code(only) == "location_not_removable"

    who.be("alice")  # her own files are not affected
    assert (await api.get(f"/api/assets/{film}/video")).content == MKV
    await choose(api, album, share_id, sendUncleaned=True)
    who.be("bob")
    assert (await api.get(f"/api/assets/{film}/video")).content == MKV
    r = await api.post("/api/downloads", json={"albumId": album})
    assert r.headers["x-openphotos-left-out"] == "0"
    files = zipfile.ZipFile(io.BytesIO(r.content))
    assert files.read("b.mkv") == MKV
    assert not await has_position(files.read("a.jpg"))  # what can be cleaned still is
    assert (await api.get(f"/api/assets/{photo}")).json()["row"]["location"] is None


async def test_a_video_that_plays_as_the_original_is_cleaned(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    def box(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", 8 + len(body)) + kind + body

    text = b"+48.5000+002.2500/"
    place = box(b"\xa9xyz", struct.pack(">HH", len(text), 0) + text)
    clip = box(b"ftyp", b"isom\x00\x00\x02\x00isom") + box(b"mdat", bytes(range(250)) * 400)
    clip += box(b"moov", box(b"mvhd", bytes(100)) + box(b"udta", place))
    alice = who.library("alice")
    film = await add_asset(
        app, alice, file_name="b.mp4", mime="video/mp4", data=clip, checked=False, **GPS
    )
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == film).values(kind="video"))
        db.add(AssetVideo(asset_id=film, library_id=alice, proxy_status="skipped"))
        await db.commit()
    await shared_album(api, [film])
    who.be("bob")
    version = (await api.get(f"/api/assets/{film}")).json()["variants"]["video"]["version"]
    r = await api.get(f"/api/assets/{film}/video", params={"v": version})
    assert r.status_code == 200 and len(r.content) == len(clip)
    assert text not in r.content and bytes(range(250)) * 400 in r.content
    assert r.headers["cache-control"] == "private, no-cache"  # a later choice shows at once


async def test_cinema_raw_is_never_sent_as_cleaned(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """It is built like an MP4, but nobody can say what the camera wrote between the frames."""

    def box(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", 8 + len(body)) + kind + body

    clip = box(b"wide", b"") + box(b"mdat", bytes(2000)) + box(b"moov", box(b"mvhd", bytes(100)))
    alice = who.library("alice")
    mp4, braw = [
        await add_asset(app, alice, file_name=name, mime=mime, data=clip, checked=False, taken=T0)
        for name, mime in (("a.mov", "video/quicktime"), ("a.braw", "video/x-braw"))
    ]
    await shared_album(api, [mp4, braw])
    assert await run_stage(app, "location-check") == 1
    assert (await get(api, braw)).content == clip  # the owner's own
    who.be("bob")
    assert (await get(api, mp4)).status_code == 200
    r = await get(api, braw)
    assert (r.status_code, code(r)) == (403, "location_not_removable")


async def test_zip_with_pairs_and_contributors(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    jpeg = await add_asset(app, alice, file_name="1.JPG", data=picture(1), checked=False, taken=T0)
    raw = await add_asset(
        app, alice, file_name="1.NEF", mime="image/x-nikon-nef", is_raw=True, data=picture(2),
        checked=False, taken=T0,
    )  # fmt: skip
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.commit()
    album, share_id = await shared_album(api, [jpeg])
    who.be("bob")
    bobs = await add_asset(
        app, who.library("bob"), file_name="bob.jpg", data=picture(3), checked=False, taken=T0
    )
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})

    async def located() -> dict[str, bool]:
        r = await api.post("/api/downloads", json={"albumId": album})
        assert r.status_code == 200, r.text
        assert r.headers["content-length"] == str(len(r.content))
        archive = zipfile.ZipFile(io.BytesIO(r.content))
        assert archive.testzip() is None
        return {n: await has_position(archive.read(n)) for n in sorted(archive.namelist())}

    assert await located() == {"1.JPG": False, "1.NEF": False, "bob.jpg": True}
    who.be("alice")
    assert await located() == {"1.JPG": True, "1.NEF": True, "bob.jpg": False}
    await choose(api, album, share_id, includeLocation=True)
    who.be("bob")  # the RAW follows its JPEG, which is what the album holds
    assert await located() == {"1.JPG": True, "1.NEF": True, "bob.jpg": True}


async def test_the_job_checks_shared_photos_only(
    app: FastAPI, who: Who, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = who.library("alice")
    first = await add_asset(app, alice, data=picture(1), checked=False)
    private = await add_asset(app, alice, data=picture(2), checked=False)

    async def plans() -> dict[uuid.UUID, tuple[str, int]]:
        async with app.state.sessionmaker() as db:
            rows = await db.scalars(select(AssetLocationPlan))
            return {p.asset_id: (p.verdict, p.version) for p in rows}

    async def queued() -> int:
        async with app.state.sessionmaker() as db:
            jobs = select(Job.id).where(Job.stage == "location-check", Job.status == "queued")
            return len(list(await db.scalars(jobs)))

    album = await make_album(api, "Paris", [first])
    assert await queued() == 0  # not shared: nothing to do
    await share(api, album, BOB)
    assert await queued() == 1
    assert await run_stage(app, "location-check") == 1
    assert await plans() == {first: ("patched", SCRUB_VERSION)}
    more = [await add_asset(app, alice, data=picture(i), checked=False) for i in (4, 5)]
    monkeypatch.setattr(cleaning, "ON_DEMAND", 1)
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(i) for i in more]})
    # Too many to look at while the download waits: say so, never send them unchecked.
    who.be("bob")
    r = await api.post("/api/downloads/links", json={"albumId": album})
    assert r.status_code == 503 and code(r) == "location_check_pending"
    assert r.headers["retry-after"]
    assert await queued() == 1  # the same row, used again
    assert await run_stage(app, "location-check") == 1
    assert (await api.post("/api/downloads/links", json={"albumId": album})).status_code == 201
    assert private not in await plans()

    # A plan of an older scrubber is made again.
    async with app.state.sessionmaker() as db:
        await db.execute(update(AssetLocationPlan).values(version=0))
        await cleaning.enqueue_check(db, alice)
        await db.commit()
    await run_stage(app, "location-check")
    assert {v for _, v in (await plans()).values()} == {SCRUB_VERSION}


async def test_existing_shares_do_not_include_locations(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    await shared_album(api, [await add_asset(app, who.library("alice"))])
    async with app.state.sessionmaker() as db:
        columns = AlbumShare.__table__.c
        for name in ("include_location", "send_uncleaned", "own_location", "own_uncleaned"):
            assert str(columns[name].server_default.arg) == "false"  # type: ignore[union-attr]
        row = (await db.scalars(select(AlbumShare))).one()
        assert not (row.include_location or row.send_uncleaned)
        assert not (row.own_location or row.own_uncleaned)


async def test_an_owners_edit_shows_only_where_the_location_is_included(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """Setting, removing and resetting a location (OP-047): Bob's share includes locations,
    Carol's of the same album does not."""
    data = picture(7)
    photo = await add_asset(
        app, who.library("alice"), file_name="IMG.jpg", data=data, checked=False, taken=T0, **GPS
    )
    album, bobs = await shared_album(api, [photo])
    await share(api, album, CAROL, "contributor")
    await choose(api, album, bobs, includeLocation=True)

    async def edit(**body: Any) -> None:
        who.be("alice")
        r = await api.patch(f"/api/assets/{photo}/location", json=body)
        assert r.status_code == 200, r.text

    async def seen_by(name: str) -> tuple[Any, dict[str, Any], bytes]:
        who.be(name)
        rows = await api.post("/api/assets/query", json={"albumId": album})
        (row,) = rows.json()["items"]
        detail = (await api.get(f"/api/assets/{photo}")).json()
        assert detail["locationEdit"] is None  # that it was edited is the owner's to know
        assert detail["row"] == row
        assert (detail["metadata"]["latitude"] is None) == (row["location"] is None)
        r = await get(api, photo)
        assert r.status_code == 200, r.text
        # The revision counts every edit, a favorite too, and does not say of what.
        kept = {k: v for k, v in detail.items() if k != "row"}
        kept["row"] = {k: v for k, v in row.items() if k != "rev"}
        return row["location"], kept, r.content

    before = await seen_by("carol")
    assert before[0] is None and not await has_position(before[2])
    assert (await seen_by("bob"))[::2] == ({"lat": 48.5, "lon": 2.25}, data)
    await edit(mode="set", lat=15.01, lon=74.02)
    assert await seen_by("carol") == before
    where, _, file = await seen_by("bob")
    assert where == {"lat": 15.01, "lon": 74.02}
    # The file has the place the owner replaced, which is not what they included.
    assert not await has_position(file) and file == before[2]
    await edit(mode="remove")
    assert await seen_by("carol") == before
    where, _, file = await seen_by("bob")
    assert where is None and file == before[2]
    await edit(mode="reset")
    assert await seen_by("carol") == before
    assert (await seen_by("bob"))[::2] == ({"lat": 48.5, "lon": 2.25}, data)
    who.be("alice")
    assert (await get(api, photo)).content == data


async def test_a_file_without_a_location_is_sent_as_it_is_after_one_was_set(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """Nobody can say what is in this file, but nothing in it was taken back either."""
    alice = who.library("alice")
    video = await add_asset(
        app, alice, file_name="c.mkv", mime="video/x-matroska", data=MKV, checked=False, taken=T0
    )
    album, bobs = await shared_album(api, [video])
    await choose(api, album, bobs, includeLocation=True)
    r = await api.patch(
        f"/api/assets/{video}/location", json={"mode": "set", "lat": 15.01, "lon": 74.02}
    )
    assert r.status_code == 200, r.text
    who.be("bob")
    r = await get(api, video)  # its metadata was not read yet, so it may say something else
    assert (r.status_code, code(r)) == (403, "location_not_removable")
    async with app.state.sessionmaker() as db:
        db.add(AssetMetadata(asset_id=video, library_id=alice, raw={}, parser_version="1"))
        await db.commit()
    assert (await get(api, video)).content == MKV


async def test_a_location_set_by_hand_is_in_no_download(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """It is in the library only: not in the file, a header or the ZIP, for anyone."""
    data = b"\xff\xd8" + picture(9)[picture(9).index(b"\xff\xc0") :]  # without EXIF
    assert not await has_position(data)
    photo = await add_asset(
        app, who.library("alice"), file_name="IMG.jpg", data=data, checked=False, taken=T0
    )
    album, bobs = await shared_album(api, [photo])
    await share(api, album, CAROL)
    await choose(api, album, bobs, includeLocation=True)
    r = await api.patch(
        f"/api/assets/{photo}/location", json={"mode": "set", "lat": 15.0123, "lon": 74.0234}
    )
    assert r.status_code == 200, r.text
    for name in ("alice", "bob", "carol"):
        who.be(name)
        file = await get(api, photo, params={"download": "1"})
        archive = await api.post("/api/downloads", json={"albumId": album})
        assert (file.status_code, archive.status_code) == (200, 200)
        assert file.content == data
        packed = zipfile.ZipFile(io.BytesIO(archive.content))
        assert packed.namelist() == ["IMG.jpg"] and packed.read("IMG.jpg") == data
        for said in (str(file.headers), str(archive.headers)):
            assert "15.01" not in said and "74.02" not in said
        assert b"15.01" not in archive.content and packed.comment == b""
