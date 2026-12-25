"""Export, erase, import (OP-064), over the HTTP API with real uploads, encryption, metadata jobs
and purge: the same counts, albums, order, cover, favorites, dates and locations come back. And what
an import may and may not change in a library that is not empty."""

import hashlib
import io
import json
import logging
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import pyvips
from fastapi import FastAPI
from sqlalchemy import func, select
from uploadkit import Actor, TestStore, complete, create, send_all

from openphotos.db.models import (
    Album,
    AlbumAsset,
    Asset,
    AssetTag,
    Face,
    Person,
    StoredObject,
    Tag,
)
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers

pytestmark = pytest.mark.anyio


async def run_jobs(app: FastAPI, store: TestStore, stage: str) -> int:
    """Runs every due job of a stage the way the worker does."""
    spec, ran = load_handlers()[stage], 0
    while True:
        async with app.state.sessionmaker() as db:
            later = datetime.now(UTC) + timedelta(days=1)
            jobs = await queue.claim(db, worker_id="test", stages=[stage], now=later, batch=1)
            await db.commit()
        if not jobs:
            return ran
        async with app.state.sessionmaker() as db:
            ctx = JobContext(
                job=jobs[0],
                session=db,
                settings=app.state.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: store,
            )
            await spec.handler(ctx)
            await queue.complete(db, jobs[0].id, "test")
            await db.commit()
        ran += 1


def _dms(value: float) -> str:
    seconds = round(value * 3600)
    return f"{seconds // 3600}/1 {seconds // 60 % 60}/1 {seconds % 60}/1"


def picture(n: int, *, taken: str | None = None, gps: tuple[float, float] | None = None) -> bytes:
    """A small JPEG of its own, with or without a date and a (north, east) position in its EXIF."""
    red, green = n % 256, n // 256
    image = (pyvips.Image.black(64, 48, bands=3) + [red, green, 9]).cast("uchar")
    image = image.copy(interpretation="srgb")
    fields = {"exif-ifd0-Model": "Camera"}
    if taken:
        fields["exif-ifd2-DateTimeOriginal"] = taken
        fields["exif-ifd2-OffsetTimeOriginal"] = "+05:30"
    if gps:
        fields |= {
            "exif-ifd3-GPSLatitude": _dms(gps[0]), "exif-ifd3-GPSLatitudeRef": "N",
            "exif-ifd3-GPSLongitude": _dms(gps[1]), "exif-ifd3-GPSLongitudeRef": "E",
        }  # fmt: skip
    for name, value in fields.items():
        image.set_type(pyvips.GValue.gstr_type, name, value)
    # Bytes after the picture make each file its own, whatever the encoder does with the color.
    return image.jpegsave_buffer(Q=95) + n.to_bytes(4, "big")


async def ok(r: httpx.Response, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json() if r.content else None


async def send(api: httpx.AsyncClient, name: str, data: bytes, modified: datetime) -> str:
    r = await create(api, data, name=name, lastModified=modified.isoformat())
    if r.status_code == 200:  # already there, or back out of the trash
        return r.json()["assetId"]
    upload = (await ok(r, 201))["upload"]["id"]
    await send_all(api, upload, data)
    return (await ok(await complete(api, upload)))["assetId"]


async def export(
    api: httpx.AsyncClient, part_bytes: int = 1_000_000, *, people: bool = False
) -> list[zipfile.ZipFile]:
    plan = await ok(await api.post("/api/exports/plan", json={"partBytes": part_bytes}))
    out = []
    for p in plan["parts"]:
        body = {
            "exportId": plan["exportId"], "started": plan["started"], "part": p["part"],
            "parts": len(plan["parts"]), "firstId": p["firstId"], "lastId": p["lastId"],
            "includePeople": people,
        }  # fmt: skip
        link = await ok(await api.post("/api/exports/links", json=body), 201)
        r = await api.get(link["url"])
        assert r.status_code == 200
        out.append(zipfile.ZipFile(io.BytesIO(r.content)))
    return out


WEAK = ("file-mtime", "upload-time")


async def import_part(api: httpx.AsyncClient, archive: zipfile.ZipFile) -> None:
    """What the web client does with one part (``src/import/``)."""
    names = archive.namelist()
    root = names[0].split("/")[0]
    manifest = json.loads(archive.read(f"{root}/openphotos-export.json"))
    ids: dict[str, str] = {}
    photos = []
    for listed in manifest["photos"]:
        data = archive.read(f"{root}/{listed['path']}")
        assert hashlib.sha256(data).hexdigest() == listed["sha256"]
        about = json.loads(archive.read(f"{root}/{listed['path']}.json"))
        known = await ok(await api.post("/api/uploads/check", json={"sha256": [about["sha256"]]}))
        asset_id = known["known"].get(about["sha256"])
        if asset_id is None:
            own = about["takenAtOriginal"] or about["takenAt"] or {}
            weak = own.get("source") in WEAK and own["utc"]
            modified = datetime.fromisoformat(own["utc"]) if weak else datetime.now(UTC)
            asset_id = await send(api, about["fileName"], data, modified)
        ids[about["sha256"]] = asset_id
        item: dict[str, Any] = {
            "assetId": asset_id, "favorite": about["favorite"], "tags": about["tags"],
        }  # fmt: skip
        if about["takenAt"] and about["takenAt"]["source"] == "user":
            item["takenAt"] = {k: about["takenAt"][k] for k in ("local", "tzOffsetMin", "utc")}
        if about["locationRemoved"]:
            item["locationRemoved"] = True
        elif about["location"] and about["location"]["source"] == "user":
            item["location"] = {k: about["location"][k] for k in ("lat", "lon", "alt")}
        photos.append(item)
    if photos:
        done = await ok(await api.post("/api/imports/photos", json={"photos": photos}))
        assert done["found"] == len(photos)
    for name in names:
        if name.startswith(f"{root}/albums/"):
            album = json.loads(archive.read(name))
            body = {
                "exportedId": album["id"],
                "name": album["name"],
                "createdAt": album["createdAt"],
                "cover": ids.get(album["cover"]),
                "photos": [
                    {
                        "assetId": ids[p["sha256"]],
                        "position": p["position"],
                        "addedAt": p["addedAt"],
                        "tie": p["tie"],
                    }
                    for p in album["photos"]
                ],
            }
            await ok(await api.post("/api/imports/albums", json=body))


async def order(api: httpx.AsyncClient, album: str) -> list[str]:
    """The ids of an album in its own order (the index: 32 bytes, then 16 per id)."""
    r = await api.post("/api/timeline/index", json={"albumId": album, "sort": "album"})
    assert r.status_code == 200, r.text
    count = int.from_bytes(r.content[8:12], "little")
    return [str(uuid.UUID(bytes=r.content[32 + 16 * i : 48 + 16 * i])) for i in range(count)]


async def describe(app: FastAPI, api: httpx.AsyncClient, library_id: uuid.UUID) -> dict[str, Any]:
    """Everything an import has to bring back, without ids."""
    async with app.state.sessionmaker() as db:
        assets = list(
            await db.scalars(
                select(Asset).where(Asset.library_id == library_id, Asset.trashed_at.is_(None))
            )
        )
    sha = {str(a.id): a.sha256 for a in assets}
    albums = {}
    for album in await ok(await api.get("/api/albums")):
        albums[album["name"]] = {
            "order": [sha[i] for i in await order(api, album["id"])],
            "count": album["count"],
            "cover": sha.get(album["coverAssetId"] or ""),
            "created": album["createdAt"],
        }
    tags = {
        str(a.id): [
            t["name"] for t in (await ok(await api.get(f"/api/assets/{a.id}/tags")))["items"]
        ]
        for a in assets
    }
    photos = {
        a.sha256: {
            "tags": tags[str(a.id)],
            "name": a.file_name,
            "favorite": a.favorite,
            "date": (a.taken_at_local, a.tz_offset_min, a.taken_at_utc),
            "from": "a weak source" if a.taken_at_source in WEAK else a.taken_at_source,
            "file's date": (a.taken_at_original or {}).get("local"),
            "place": (a.gps_lat, a.gps_lon, a.gps_alt, a.gps_source),
            "camera": a.camera_id is not None,
        }
        for a in assets
    }
    summary = await ok(await api.get("/api/library"))
    counts = {k: summary[k] for k in ("assets", "favorites", "albums")}
    return {"photos": photos, "albums": albums, "counts": counts}


async def test_export_erase_import(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, actor: Actor
) -> None:
    mtime = datetime(2019, 3, 4, 5, 6, 7, tzinfo=UTC)
    exif = "2023:12:24 18:15:00"
    filler = b"\0" * 400_000  # so that the export has several parts
    files = {
        "IMG_1.jpg": picture(1, taken=exif, gps=(15.49, 73.82)) + filler,
        "img_1.JPG": picture(2, taken="2024:01:02 03:04:05") + filler,
        "scan.jpg": picture(3) + filler,
        "old scan.jpg": picture(4) + filler,
        "home.jpg": picture(5, taken=exif, gps=(15.5, 73.8)) + filler,
        "day: 1?.jpg": picture(6, taken=exif, gps=(1.5, 2.5)) + filler,
    }
    ids = {name: await send(api, name, data, mtime) for name, data in files.items()}
    assert await run_jobs(app, store, "metadata") == len(files)

    await ok(await api.put(f"/api/assets/{ids['IMG_1.jpg']}/favorite"))
    dated = {"takenAt": {"local": "1987-06-05T04:03:02", "tzOffsetMin": 120}}
    await ok(await api.patch(f"/api/assets/{ids['old scan.jpg']}", json=dated))
    no_zone = {"takenAt": {"local": "2023-12-25T00:00:00", "tzOffsetMin": None}}
    await ok(await api.patch(f"/api/assets/{ids['img_1.JPG']}", json=no_zone))
    placed = {"mode": "set", "lat": 48.8584, "lon": 2.2945}
    await ok(await api.patch(f"/api/assets/{ids['scan.jpg']}/location", json=placed))
    await ok(await api.patch(f"/api/assets/{ids['day: 1?.jpg']}/location", json=placed))
    hidden = {"mode": "remove"}
    await ok(await api.patch(f"/api/assets/{ids['home.jpg']}/location", json=hidden))

    words = ["Beach", "Zoë & Tom", "süd, 海"]
    for name, some in (("IMG_1.jpg", words), ("scan.jpg", words[1:]), ("home.jpg", words[:1])):
        tagging = {"assetIds": [ids[name]], "add": some}
        await ok(await api.post("/api/tags/apply", json=tagging))

    everything = {"name": "Goa: day 1/2", "assetIds": list(ids.values())}
    goa = (await ok(await api.post("/api/albums", json=everything), 201))["id"]
    move = {"assetIds": [ids["home.jpg"], ids["scan.jpg"]], "beforeId": ids["IMG_1.jpg"]}
    await ok(await api.post(f"/api/albums/{goa}/order", json=move))
    await ok(await api.patch(f"/api/albums/{goa}", json={"coverAssetId": ids["scan.jpg"]}))
    plain = {"name": "Unsorted", "assetIds": [ids["scan.jpg"], ids["IMG_1.jpg"]]}
    await ok(await api.post("/api/albums", json=plain), 201)
    await ok(await api.post("/api/albums", json={"name": "Empty", "assetIds": []}), 201)

    library_id = actor.library("alice")
    before = await describe(app, api, library_id)
    assert before["counts"] == {"assets": len(files), "favorites": 1, "albums": 3}
    # With the names of people ticked: they are in the files next to the tags, and an import, which
    # makes no people, takes the tags and not the names.
    app.state.settings.faces = "on"
    async with app.state.sessionmaker() as db:
        ann = Person(library_id=library_id, name="Ann Zebra")
        db.add(ann)
        await db.flush()
        face = {"box": [0.1, 0.2, 0.3, 0.4], "score": 0.9, "quality": 0.8, "assigned_by": "user"}
        asset_id = uuid.UUID(ids["IMG_1.jpg"])
        db.add(Face(library_id=library_id, asset_id=asset_id, person_id=ann.id, **face))
        await db.commit()
    parts = await export(api, people=True)
    assert len(parts) >= 3
    said = [json.loads(z.read(n)) for z in parts for n in z.namelist() if n.endswith("g.json")]
    ((names, tags),) = [(p["people"], p["tags"]) for p in said if p["people"]]
    assert names == ["Ann Zebra"] and set(tags) == set(words)
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get_one(Person, ann.id))
        await db.commit()

    # Erase: the photos for good, bucket included, and the albums.
    await ok(await api.post("/api/assets/trash", json={"assetIds": list(ids.values())}))
    await ok(await api.post("/api/trash/empty"), 202)
    await run_jobs(app, store, "trash-purge")
    for album in await ok(await api.get("/api/albums")):
        await ok(await api.delete(f"/api/albums/{album['id']}"), 204)
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(AssetTag)) == 0
    for tag in (await ok(await api.get("/api/tags")))["items"]:
        assert tag["count"] == 0
        await ok(await api.delete(f"/api/tags/{tag['id']}"), 204)
    async with app.state.sessionmaker() as db:
        for table in (Asset, Album, StoredObject, Tag):
            assert await db.scalar(select(func.count()).select_from(table)) == 0
    empty = await describe(app, api, library_id)
    assert empty == {
        "photos": {},
        "albums": {},
        "counts": {"assets": 0, "favorites": 0, "albums": 0},
    }

    # The last part first, and one of them twice: their order does not matter.
    for part in [*reversed(parts), parts[0]]:
        await import_part(api, part)
    await run_jobs(app, store, "metadata")
    assert await describe(app, api, library_id) == before

    # Once more, now that the files have been read: nothing changes and nothing is added.
    for part in parts:
        await import_part(api, part)
    assert await describe(app, api, library_id) == before
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Asset)) == len(files)
        assert await db.scalar(select(func.count()).select_from(Album)) == 3
        assert set(await db.scalars(select(Tag.name))) == set(words)
        assert await db.scalar(select(func.count()).select_from(Person)) == 0


async def test_an_import_only_adds(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, actor: Actor
) -> None:
    now = datetime(2024, 1, 1, tzinfo=UTC)
    names = ["a.jpg", "b.jpg", "c.jpg"]
    ids = [await send(api, n, picture(20 + i), now) for i, n in enumerate(names)]
    await run_jobs(app, store, "metadata")
    a, b, c = ids
    album = (await ok(await api.post("/api/albums", json={"name": "Old", "assetIds": ids}), 201))[
        "id"
    ]
    early = {"takenAt": {"local": "2001-01-01T00:00:00", "tzOffsetMin": 0}}
    await ok(await api.patch(f"/api/assets/{a}", json=early))
    await ok(await api.put(f"/api/assets/{b}/favorite"))
    tagging = {"assetIds": [a, b], "add": ["Beach"]}
    ((beach),) = (await ok(await api.post("/api/tags/apply", json=tagging)))["added"]
    placed = await order(api, album)
    (part,) = await export(api, 1_000_000_000)

    # Since then: another date, another name, a photo taken out for good and one in the trash.
    later = {"takenAt": {"local": "2002-02-02T00:00:00", "tzOffsetMin": 0}}
    await ok(await api.patch(f"/api/assets/{a}", json=later))
    await ok(await api.patch(f"/api/albums/{album}", json={"name": "New"}))
    other = {"assetIds": [a], "add": ["Sand"], "remove": [beach["id"]]}
    await ok(await api.post("/api/tags/apply", json=other))
    await ok(await api.patch(f"/api/tags/{beach['id']}", json={"name": "BEACH"}))
    await ok(await api.put(f"/api/assets/{c}/favorite"))
    await ok(await api.post(f"/api/albums/{album}/assets/remove", json={"assetIds": [b]}))
    await ok(await api.post("/api/assets/trash", json={"assetIds": [c]}))

    await import_part(api, part)
    albums = await ok(await api.get("/api/albums"))
    assert [(x["id"], x["name"], x["count"]) for x in albums] == [(album, "New", 3)]
    assert await order(api, album) == placed
    tags = (await ok(await api.get("/api/tags")))["items"]
    assert [(t["name"], t["count"]) for t in tags] == [("BEACH", 2), ("Sand", 1)]
    async with app.state.sessionmaker() as db:
        rows = {str(x.id): x for x in await db.scalars(select(Asset))}
    assert rows[a].taken_at_local == datetime(2002, 2, 2)
    assert rows[b].favorite and rows[c].favorite and rows[c].trashed_at is None


async def test_ids_of_others_are_skipped_and_never_told_apart(
    app: FastAPI, api: httpx.AsyncClient, actor: Actor
) -> None:
    hers = await send(api, "a.jpg", picture(30), datetime(2024, 1, 1, tzinfo=UTC))
    album = (
        await ok(await api.post("/api/albums", json={"name": "Hers", "assetIds": [hers]}), 201)
    )["id"]  # noqa: E501
    actor.be("bob")
    fact = {"assetId": hers, "favorite": True, "locationRemoved": True, "tags": ["Mine"]}
    done = await ok(await api.post("/api/imports/photos", json={"photos": [fact]}))
    assert done == {"found": 0}
    body = {"exportedId": album, "name": "Mine", "cover": hers, "photos": [{"assetId": hers}]}
    mine = await ok(await api.post("/api/imports/albums", json=body))
    assert mine["added"] == 0 and mine["albumId"] != album
    free = body | {"exportedId": str(uuid.uuid4())}
    assert (await ok(await api.post("/api/imports/albums", json=free))).keys() == mine.keys()
    async with app.state.sessionmaker() as db:
        asset = await db.get(Asset, uuid.UUID(hers))
        assert asset is not None and not asset.favorite and asset.gps_source is None
        assert await db.scalar(select(func.count()).select_from(AlbumAsset)) == 1
        assert await db.scalar(select(func.count()).select_from(Tag)) == 0


async def test_a_batch_is_checked(api: httpx.AsyncClient) -> None:
    asset = await send(api, "a.jpg", picture(40), datetime(2024, 1, 1, tzinfo=UTC))
    for bad in (
        {"location": {"lat": 91, "lon": 0}},
        {"takenAt": {"local": "2020-01-01T00:00:00Z"}},
        {"takenAt": {"local": "2020-01-01T00:00:00", "tzOffsetMin": 5000}},
        {"rating": 5},
        {"tags": [" "]},
        {"tags": ["x" * 201]},
        {"tags": ["x"] * 201},
    ):
        r = await api.post("/api/imports/photos", json={"photos": [{"assetId": asset, **bad}]})
        assert r.status_code == 422, bad
    # A date that the library does not take is left out; the rest of the photo is not.
    odd = {"assetId": asset, "favorite": True, "takenAt": {"local": "1066-10-14T09:00:00"}}
    assert (await ok(await api.post("/api/imports/photos", json={"photos": [odd]})))["found"] == 1
    album = {"exportedId": str(uuid.uuid4()), "name": "A"}
    for position in ("NaN", "1e9", "", "1.", "Infinity"):
        photos = [{"assetId": asset, "position": position}]
        r = await api.post("/api/imports/albums", json={**album, "photos": photos})
        assert r.status_code == 422, position
    photos = [{"assetId": asset, "position": "-3.25"}]
    done = await ok(await api.post("/api/imports/albums", json={**album, "photos": photos}))
    assert done["added"] == 1
    assert Decimal("-3.25") == Decimal(photos[0]["position"])
