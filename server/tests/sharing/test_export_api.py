"""Exports against Postgres (OP-064): what is in an archive and what never is, whose photos, parts
that do not depend on each other, a damaged file, and no work for the background worker."""

import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, code, data_of, make_album, share
from sqlalchemy import func, select, update

from openphotos.db.models import (
    Asset,
    AssetText,
    DownloadLink,
    Face,
    Job,
    LibraryKey,
    Person,
    StoredObject,
)
from openphotos.ids import uuid7
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import photo_text, vectors

T0 = datetime(2024, 5, 1, 9, 0, 0)


async def plan(api: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    r = await api.post("/api/exports/plan", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def link_body(planned: dict[str, Any], part: int, **scope: Any) -> dict[str, Any]:
    p = planned["parts"][part - 1]
    return {
        "exportId": planned["exportId"],
        "started": planned["started"],
        "part": part,
        "parts": len(planned["parts"]),
        "firstId": p["firstId"],
        "lastId": p["lastId"],
        **scope,
    }


async def link(
    api: httpx.AsyncClient, planned: dict[str, Any], part: int = 1, **scope: Any
) -> dict[str, Any]:
    r = await api.post("/api/exports/links", json=link_body(planned, part, **scope))
    assert r.status_code == 201, r.text
    return r.json()


async def fetch(
    api: httpx.AsyncClient, planned: dict[str, Any], part: int = 1, **scope: Any
) -> dict[str, bytes]:
    """The files of a part, without the archive's top folder."""
    made = await link(api, planned, part, **scope)
    r = await api.get(made["url"])
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["cache-control"] == "no-store"
    assert int(r.headers["content-length"]) == len(r.content) == made["bytes"]
    progress = (await api.get(made["url"].split("?")[0] + "/progress")).json()
    assert progress == {
        "state": "sent", "sent": made["bytes"], "total": made["bytes"], "problem": None,
    }  # fmt: skip
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    assert archive.testzip() is None
    folders = {name.split("/", 1)[0] for name in archive.namelist()}
    assert len(folders) == 1
    return {name.split("/", 1)[1]: archive.read(name) for name in archive.namelist()}


def album_file(files: dict[str, bytes], name: str) -> dict[str, Any]:
    return json.loads(files[f"albums/{name}.json"])


@pytest.mark.anyio
async def test_everything_with_sidecars_and_albums(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    a = await add_asset(app, alice, taken=T0, file_name="IMG_0001.jpg", data=data_of(1))
    b = await add_asset(app, alice, taken=T0, file_name="img_0001.JPG", data=data_of(2))
    await add_asset(app, alice, file_name="nul.jpg", data=data_of(3))
    jpeg = await add_asset(app, alice, taken=T0, file_name="P7.JPG", data=data_of(4))
    raw = await add_asset(
        app, alice, taken=T0, file_name="P7.CR3", mime="image/x-canon-cr3", is_raw=True,
        data=data_of(5),
    )  # fmt: skip
    gone = await add_asset(app, alice, taken=T0, file_name="gone.jpg")
    who.be("bob")
    await add_asset(app, who.library("bob"), file_name="bobs.jpg")
    who.be("alice")
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.commit()
    goa = await make_album(api, "Goa: 2024/25", [a, b, jpeg, gone])
    await make_album(api, "Empty", [])
    assert (
        await api.post(f"/api/albums/{goa}/order", json={"assetIds": [str(b)], "beforeId": str(a)})
    ).status_code == 200  # noqa: E501
    assert (await api.patch(f"/api/albums/{goa}", json={"coverAssetId": str(b)})).status_code == 200
    assert (await api.put(f"/api/assets/{a}/favorite")).status_code == 200
    taken = {"takenAt": {"local": "2020-02-03T04:05:06", "tzOffsetMin": 330}}
    assert (await api.patch(f"/api/assets/{a}", json=taken)).status_code == 200
    where = {"mode": "set", "lat": 15.5, "lon": 73.8}
    assert (await api.patch(f"/api/assets/{a}/location", json=where)).status_code == 200
    for photo, words in ((a, ["Beach", "Tom & Jerry"]), (raw, ["Pair"]), (gone, ["Gone"])):
        body = {"assetIds": [str(photo)], "add": words}
        assert (await api.post("/api/tags/apply", json=body)).status_code == 200
    await api.post("/api/assets/trash", json={"assetIds": [str(gone)]})
    async with app.state.sessionmaker() as db:
        jobs = await db.scalar(select(func.count()).select_from(Job))

    planned = await plan(api)
    assert (planned["files"], planned["albums"]) == (5, 2)
    assert (planned["leftOut"], planned["missing"]) == (0, 0)
    assert planned["bytes"] == sum(len(data_of(i)) for i in range(1, 6))
    assert len(planned["parts"]) == 1
    files = await fetch(api, planned)

    originals = {n: d for n, d in files.items() if not n.endswith((".json", ".xmp", ".txt"))}
    assert originals == {
        "photos/2020-02/IMG_0001.jpg": data_of(1),
        "photos/2024-05/img_0001.JPG": data_of(2),
        "photos/no date/_nul.jpg": data_of(3),
        "photos/2024-05/P7.JPG": data_of(4),
        "photos/2024-05/P7.CR3": data_of(5),
    }
    for name in originals:
        assert f"{name}.json" in files and f"{name}.xmp" in files
    about = json.loads(files["photos/2020-02/IMG_0001.jpg.json"])
    assert about["id"] == str(a) and about["favorite"] is True
    assert about["takenAt"]["local"] == "2020-02-03T04:05:06"
    assert about["takenAt"]["tzOffsetMin"] == 330 and about["takenAt"]["source"] == "user"
    assert (about["location"]["lat"], about["location"]["lon"]) == (15.5, 73.8)
    assert about["location"]["source"] == "user"
    assert about["albums"] == [{"id": goa, "name": "Goa: 2024/25"}]
    assert b"2020-02-03T04:05:06+05:30" in files["photos/2020-02/IMG_0001.jpg.xmp"]
    assert about["tags"] == ["Beach", "Tom & Jerry"]
    assert b"<rdf:li>Tom &amp; Jerry</rdf:li>" in files["photos/2020-02/IMG_0001.jpg.xmp"]
    for name in ("P7.JPG", "P7.CR3"):  # both files of a pair
        assert json.loads(files[f"photos/2024-05/{name}.json"])["tags"] == ["Pair"]
    assert json.loads(files["photos/2024-05/img_0001.JPG.json"])["tags"] == []
    assert json.loads(files["photos/no date/_nul.jpg.json"])["fileName"] == "nul.jpg"
    pair = json.loads(files["photos/2024-05/P7.JPG.json"])["pairedWith"]
    assert pair == {"fileName": "P7.CR3", "sha256": hashlib.sha256(raw.bytes).hexdigest()}

    album = album_file(files, "Goa_ 2024_25")
    assert album["name"] == "Goa: 2024/25" and album["id"] == goa
    order = [p["path"] for p in album["photos"]]
    assert order[:2] == ["photos/2024-05/img_0001.JPG", "photos/2020-02/IMG_0001.jpg"]
    assert album["cover"] == hashlib.sha256(b.bytes).hexdigest()
    assert album["photosOfOthers"] == 0
    assert album_file(files, "Empty")["photos"] == []
    manifest = json.loads(files["openphotos-export.json"])
    assert manifest["format"] == "openphotos-export" and len(manifest["photos"]) == 5
    assert b"Goa" not in files["README.txt"] and b"not encrypted" in files["README.txt"]

    # Nothing for the worker to do, or to be woken for.
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Job)) == jobs


@pytest.mark.anyio
async def test_nothing_about_storage_or_keys_is_in_an_export(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await add_asset(app, who.library("alice"), taken=T0, data=data_of(1), thumb=b"thumb")
    await make_album(api, "Goa", [photo])
    files = await fetch(api, await plan(api))
    text = b"\n".join(d for n, d in files.items() if n.endswith((".json", ".xmp", ".txt")))
    async with app.state.sessionmaker() as db:
        for row in await db.scalars(select(StoredObject)):
            assert row.key.encode() not in text and str(row.id).encode() not in text
            assert bytes(row.crypto_header).hex().encode() not in text
        for key in await db.scalars(select(LibraryKey)):
            assert str(key.library_id).encode() not in text
    for word in (b"crypto", b"token", b"secret", b"key", b"@example.test", b"bucket"):
        assert word not in text.lower(), word


@pytest.mark.anyio
async def test_names_of_people(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    app.state.settings.faces = "on"
    alice = who.library("alice")
    jpeg, raw, other = [
        await add_asset(
            app, alice, taken=T0, file_name=name, data=data_of(n), is_raw=name == "a.CR3"
        )
        for n, name in enumerate(("a.JPG", "a.CR3", "b.JPG"))
    ]
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        ann, hidden, nobody = [
            Person(id=uuid7(), library_id=alice, name=name, hidden=name == "Hidden Hal")
            for name in ("Ann Zebra", "Hidden Hal", None)
        ]
        db.add_all([ann, hidden, nobody])
        await db.flush()
        for asset, person, forgotten in (
            (jpeg, ann, None),
            (jpeg, ann, None),  # twice, as in a mirror
            (jpeg, hidden, None),
            (jpeg, nobody, None),
            (other, None, T0.replace(tzinfo=UTC)),
        ):
            db.add(
                Face(
                    library_id=alice,
                    asset_id=asset,
                    person_id=person.id if person else None,
                    assigned_by="user",
                    box=[0.111111, 0.222222, 0.333333, 0.444444],
                    score=0.9,
                    quality=0.8,
                    forgotten_at=forgotten,
                )
            )
        await db.commit()

    tagging = {"assetIds": [str(jpeg)], "add": ["Beach"]}
    assert (await api.post("/api/tags/apply", json=tagging)).status_code == 200

    planned = await plan(api)
    plain = await fetch(api, planned)
    assert json.loads(plain["photos/2024-05/a.JPG.json"])["tags"] == ["Beach"]
    assert not [n for n, data in plain.items() if b"Zebra" in data or b"PersonInImage" in data]
    assert "people" not in json.loads(plain["photos/2024-05/a.JPG.json"])

    files = await fetch(api, planned, includePeople=True)
    for name in ("a.JPG", "a.CR3"):  # only the JPEG was looked at, and the RAW shows the same
        assert json.loads(files[f"photos/2024-05/{name}.json"])["people"] == ["Ann Zebra"]
        assert files[f"photos/2024-05/{name}.xmp"].count(b"<rdf:li>Ann Zebra</rdf:li>") == 1
        # Each in its own field, next to the tags.
        assert json.loads(files[f"photos/2024-05/{name}.json"])["tags"] == ["Beach"]
        assert files[f"photos/2024-05/{name}.xmp"].count(b"<rdf:li>Beach</rdf:li>") == 1
    assert json.loads(files["photos/2024-05/b.JPG.json"])["people"] == []
    text = b"\n".join(d for n, d in files.items() if n.endswith((".json", ".xmp", ".txt")))
    for never in (b"Hal", b"0.1111", b"0.4444", b"vector", b"quality", str(ann.id).encode()):
        assert never not in text, never
    assert b"who is in your photos" in files["README.txt"]

    # Switched off, their names are nowhere, however the link is asked for.
    made = await link(api, planned, includePeople=True)
    async with app.state.sessionmaker() as db:
        await SqlKeyRepository(db).set_setting(f"ml.people.{alice}", False)
        await db.commit()
    archive = zipfile.ZipFile(io.BytesIO((await api.get(made["url"])).content))
    assert not [n for n in archive.namelist() if b"Zebra" in archive.read(n)]


@pytest.mark.anyio
async def test_text_in_photos(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    app.state.settings.text = "on"
    alice = who.library("alice")
    jpeg, raw, _ = [
        await add_asset(
            app, alice, taken=T0, file_name=name, data=data_of(n), is_raw=name == "a.CR3"
        )
        for n, name in enumerate(("a.JPG", "a.CR3", "b.JPG"))
    ]
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        keys = SqlKeyRepository(db)
        await keys.set_setting("ml.text", True)
        sealer = await vectors.sealer(app.state.keyring, keys, alice)
        sealed = photo_text.seal(sealer, jpeg, "m.1", ["IBAN 4711", "Müller"])
        db.add(AssetText(asset_id=jpeg, library_id=alice, model="m.1", text_enc=sealed))
        await db.commit()

    planned = await plan(api)
    for asked in ({}, {"includePeople": True}):
        plain = await fetch(api, planned, **asked)
        assert not [n for n, data in plain.items() if b"IBAN" in data]
        assert "text" not in json.loads(plain["photos/2024-05/a.JPG.json"])

    files = await fetch(api, planned, includeText=True)
    for name in ("a.JPG", "a.CR3"):  # only the JPEG was looked at, and the RAW shows the same
        assert json.loads(files[f"photos/2024-05/{name}.json"])["text"] == "IBAN 4711\nMüller"
    assert json.loads(files["photos/2024-05/b.JPG.json"])["text"] is None
    assert {n for n, data in files.items() if b"IBAN" in data} == {
        "photos/2024-05/a.JPG.json",
        "photos/2024-05/a.CR3.json",
    }

    # Switched off, it is nowhere, however the link is asked for.
    made = await link(api, planned, includeText=True)
    async with app.state.sessionmaker() as db:
        await SqlKeyRepository(db).set_setting("ml.text", False)
        await db.commit()
    archive = zipfile.ZipFile(io.BytesIO((await api.get(made["url"])).content))
    assert not [n for n in archive.namelist() if b"IBAN" in archive.read(n)]


@pytest.mark.anyio
async def test_photos_of_others_stay_out(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    hers = await add_asset(app, who.library("alice"), taken=T0, file_name="a.jpg", data=data_of(1))
    his = await add_asset(app, who.library("bob"), taken=T0, file_name="b.jpg", data=data_of(2))
    album = await make_album(api, "Ours", [hers])
    await share(api, album, "bob@example.test", "contributor")
    who.be("bob")
    r = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(his)]})
    assert r.status_code == 200, r.text

    # Bob sees the album, but it is Alice's to export; his own photo is in his export.
    r = await api.post("/api/exports/plan", json={"albumId": album})
    assert r.status_code == 404 and code(r) == "not_found"
    files = await fetch(api, await plan(api))
    assert files["photos/2024-05/b.jpg"] == data_of(2)
    assert not [n for n in files if "a.jpg" in n or n.startswith("albums/")]
    selection: dict[str, Any] = {"assetIds": [str(hers), str(his)]}
    planned = await plan(api, **selection)
    assert (planned["files"], planned["leftOut"]) == (1, 1)
    files = await fetch(api, planned, **selection)
    assert "photos/2024-05/b.jpg" in files and "photos/2024-05/a.jpg" not in files
    # A range over everything does not reach into another library either.
    wide = link_body(planned, 1) | {"firstId": str(uuid.UUID(int=0)), "lastId": "f" * 32}
    r = await api.get((await api.post("/api/exports/links", json=wide)).json()["url"])
    assert b"a.jpg" not in r.content
    only_hers = {"assetIds": [str(hers)]}
    assert (await plan(api, **only_hers))["parts"] == []

    who.be("alice")
    planned = await plan(api, albumId=album)
    assert (planned["files"], planned["leftOut"], planned["albums"]) == (1, 1, 1)
    made = await link(api, planned, albumId=album)
    assert made["fileName"].startswith("Ours export ")
    files = await fetch(api, planned, albumId=album)
    assert "photos/2024-05/a.jpg" in files and "photos/2024-05/b.jpg" not in files
    about = album_file(files, "Ours")
    assert (about["photosInAlbum"], about["photosOfOthers"]) == (1, 1)
    assert hashlib.sha256(his.bytes).hexdigest().encode() not in b"".join(files.values())


@pytest.mark.anyio
async def test_parts_do_not_depend_on_each_other(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    photos = [
        await add_asset(app, alice, taken=T0, file_name=f"{i}.jpg", data=data_of(i, 600_000))
        for i in range(3)
    ]
    album = await make_album(api, "Goa", photos)
    order = {"assetIds": [str(photos[2])], "beforeId": str(photos[0])}
    assert (await api.post(f"/api/albums/{album}/order", json=order)).status_code == 200
    planned = await plan(api, partBytes=1_000_000)
    assert [p["files"] for p in planned["parts"]] == [1, 1, 1]

    second = await fetch(api, planned, 2)
    assert second["photos/2024-05/1.jpg"] == data_of(1, 600_000)
    # New uploads and a deletion elsewhere do not move anything.
    await add_asset(app, alice, taken=T0, file_name="new.jpg")
    await api.post("/api/assets/trash", json={"assetIds": [str(photos[0])]})
    again = await fetch(api, planned, 2)
    # Only the album's total says that a photo is gone; its order and this part's photos stay.
    before, after = (json.loads(f.pop("albums/Goa.json")) for f in (second, again))
    assert again == second
    assert (before.pop("photosInAlbum"), after.pop("photosInAlbum")) == (3, 2)
    assert after == before
    third = await fetch(api, planned, 3)
    r = await api.post("/api/exports/links", json=link_body(planned, 1))
    assert r.status_code == 404
    # Each part names the album, with its own photos and what is needed to merge their order.
    parts = [after["photos"], album_file(third, "Goa")["photos"]]
    assert [len(p) for p in parts] == [1, 1]
    assert parts[1][0]["position"] is not None


@pytest.mark.anyio
async def test_a_damaged_file_stops_its_part_and_can_be_left_out(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    good = await add_asset(app, alice, taken=T0, file_name="good.jpg", data=data_of(1))
    bad = await add_asset(app, alice, taken=T0, file_name="bad.jpg", data=data_of(2))
    async with app.state.sessionmaker() as db:
        key = await db.scalar(select(StoredObject.key).where(StoredObject.asset_id == bad))
    await app.state.store.delete([key])
    planned = await plan(api)
    made = await link(api, planned)
    waiting = await api.get(made["url"].split("?")[0] + "/progress")
    assert waiting.json()["state"] == "waiting"
    with pytest.raises(Exception):  # noqa: B017 - the connection breaks; httpx passes it on
        await api.get(made["url"])
    progress = (await api.get(made["url"].split("?")[0] + "/progress")).json()
    assert progress["state"] == "stopped" and 0 < progress["sent"] < progress["total"]
    assert progress["problem"] == {"assetId": str(bad), "fileName": "bad.jpg"}
    files = await fetch(api, planned, leaveOut=[str(bad)])
    assert files["photos/2024-05/good.jpg"] == data_of(1)
    assert json.loads(files["openphotos-export.json"])["leftOutDamaged"] == 1
    assert str(good) in files["photos/2024-05/good.jpg.json"].decode()


@pytest.mark.anyio
async def test_links_are_the_users_own_and_expire(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    await add_asset(app, who.library("alice"), taken=T0, data=data_of(1))
    planned = await plan(api)
    made = await link(api, planned)
    who.be("bob")
    assert (await api.get(made["url"])).status_code == 404
    assert (await api.get(made["url"].split("?")[0] + "/progress")).status_code == 404
    who.be("alice")
    assert (await api.get(made["url"])).status_code == 200
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(DownloadLink).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    assert (await api.get(made["url"])).status_code == 404
    both = {"albumId": str(uuid.uuid4()), "assetIds": [str(uuid.uuid4())]}
    assert (await api.post("/api/exports/plan", json=both)).status_code == 422
    assert (await api.post("/api/exports/plan", json={"partBytes": 1})).status_code == 422
