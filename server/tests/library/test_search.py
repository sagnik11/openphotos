"""Smart search with a model in miniature that knows four colours: from the stored thumbnail through
the ``embed`` job to ``POST /api/search``, for two users who share an album."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import pyvips
import tinysearch
import videokit as vk
from fastapi import FastAPI
from librarykit import Who, add_asset, bucket, run_stage
from sqlalchemy import delete, func, select, update

from openphotos.crypto import EncryptedStore, Role
from openphotos.db.models import AlbumShare, Asset, AssetVector, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs.registry import PermanentError, load_handlers
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import features, files, manifest
from openphotos.ml.index import Stamp, VectorIndex
from openphotos.ml.manifest import ModelFile
from openphotos.ml.search import embed_text
from openphotos.ml.sessions import SESSIONS
from openphotos.uploads.runtime import RateLimiter

pytestmark = pytest.mark.anyio

COLOURS = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "white": (255, 255, 255),
    "pink": (255, 130, 130),  # rather red, and a little white
}
T0 = datetime(2026, 7, 1, 12, 0)


@pytest.fixture
async def on(app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    async def fetch(file: ModelFile) -> bytes:
        return tinysearch.BY_HASH[file.sha256]

    monkeypatch.setattr(files, "fetch", fetch)
    SESSIONS._entries.clear()  # pyright: ignore[reportPrivateUsage]
    load_handlers()
    app.state.settings.smart_search = "on"
    who.role = "owner"
    with manifest.using({"search": tinysearch.MODEL}):
        yield app


def be(who: Who, name: str) -> None:
    who.be(name)
    who.role = "owner" if name == "alice" else "member"


def picture(colour: str) -> bytes:
    image = (pyvips.Image.black(400, 300, bands=3) + list(COLOURS[colour])).cast("uchar")
    return image.copy(interpretation="srgb").webpsave_buffer(lossless=True)


async def photo(
    app: FastAPI, library: uuid.UUID, colour: str, *, role: str = "thumb_m", **columns: Any
) -> uuid.UUID:
    """A photo of one colour with its encrypted thumbnail."""
    return await stored(app, library, picture(colour), role=role, **columns)


async def stored(
    app: FastAPI, library: uuid.UUID, data: bytes, *, role: str, **columns: Any
) -> uuid.UUID:
    asset_id = await add_asset(app, library, **{"preview_status": "ready", "taken": T0, **columns})
    object_id = uuid7()
    key = f"d/{object_id.hex[-2:]}/{object_id}"
    async with app.state.sessionmaker() as db:
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library)
        made = await EncryptedStore(app.state.store).put(
            key, data, kek=kek, role=Role.from_label(role), object_id=object_id, size=len(data)
        )
        db.add(
            StoredObject(
                id=object_id,
                library_id=library,
                asset_id=asset_id,
                role=role,
                key=key,
                bytes=made.ciphertext_bytes,
                crypto_header=made.header,
                plaintext_bytes=len(data),
                library_key_version=kek.version,
            )
        )
        await db.commit()
    return asset_id


async def index(app: FastAPI) -> None:
    async with app.state.sessionmaker() as db:
        await features.arm_backfill(db)
        await db.commit()
    await run_stage(app, "ml-backfill")
    await run_stage(app, "embed")


async def ask(api: httpx.AsyncClient, text: str | None = None, **body: Any) -> dict[str, Any]:
    if text is not None:
        body["text"] = text
    answer = await api.post("/api/search", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def hits(answer: dict[str, Any]) -> list[tuple[uuid.UUID, str]]:
    return [(uuid.UUID(i["asset"]["id"]), i["match"]) for i in answer["items"]]


async def album(api: httpx.AsyncClient, name: str, *assets: uuid.UUID) -> str:
    answer = await api.post(
        "/api/albums", json={"name": name, "assetIds": [str(a) for a in assets]}
    )
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


async def share(app: FastAPI, who: Who, album_id: str) -> None:
    """Alice's album, with Bob."""
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=uuid.UUID(album_id),
                library_id=who.library("alice"),
                email="bob@example.test",
                user_id=who.users["bob"][0],
                role="contributor",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()


# --- By text --------------------------------------------------------------------------------------


async def test_a_text_finds_what_photos_show_best_first(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    alice = who.library()
    pink = await photo(on, alice, "pink")
    red = await photo(on, alice, "red", taken=T0 - timedelta(days=400))
    await photo(on, alice, "green")
    before = await ask(api, "red")
    assert (before["items"], before["indexed"], before["total"]) == ([], 0, 3)
    assert not before["ready"]

    await index(on)
    found = await ask(api, " Red! ")
    assert hits(found) == [(red, "strong"), (pink, "weak")]
    assert (found["indexed"], found["total"], found["ready"]) == (3, 3, True)
    row = (await api.post("/api/assets/query", json={})).json()["items"]
    assert found["items"][0]["asset"] in row
    assert hits(await ask(api, "red", limit=1)) == [(red, "strong")]
    assert hits(await ask(api, "red", filter={"years": [2026]})) == [(pink, "weak")]
    async with on.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == pink).values(favorite=True))
        await db.commit()
    assert hits(await ask(api, "red", filter={"favorite": True})) == [(pink, "weak")]

    async with on.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(AssetVector)) == 3
        sealed = await db.scalar(select(AssetVector.vector_enc).limit(1))
    assert len(sealed) > 6


async def test_names_of_files_and_albums_come_first(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    alice = who.library()
    red = await photo(on, alice, "red")
    named = await photo(on, alice, "green", file_name="My red bike.jpg")
    member = await photo(on, alice, "blue", taken=T0 + timedelta(days=1))
    await album(api, "Red Sea", member)
    assert hits(await ask(api, "red")) == [(member, "name"), (named, "name")]  # with no model yet
    await index(on)
    assert hits(await ask(api, "red")) == [(member, "name"), (named, "name"), (red, "strong")]
    assert hits(await ask(api, "100%")) == []

    # So do the words that the user gave a photo, and only theirs.
    tag = {"assetIds": [str(red)], "add": ["Infrared"]}
    assert (await api.post("/api/tags/apply", json=tag)).status_code == 200
    assert (red, "name") in hits(await ask(api, "red"))
    assert hits(await ask(api, "infra"))[0] == (red, "name")
    (tag_id,) = [t["id"] for t in (await api.get("/api/tags")).json()["items"]]
    assert hits(await ask(api, "red", filter={"tagIds": [tag_id]})) == [(red, "name")]
    trip = await album(api, "Trip", red)
    await share(on, who, trip)
    who.be("bob")
    seen = await ask(api, "infra", filter={"albumIds": [trip]})
    assert (red, "name") not in hits(seen)
    refused = {"text": "red", "filter": {"albumIds": [trip], "tagIds": [tag_id]}}
    answer = await api.post("/api/search", json=refused)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (422, "tags_not_here")


async def test_the_index_follows_the_library(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    alice = who.library()
    first, second = await photo(on, alice, "red"), await photo(on, alice, "red")
    await index(on)
    assert {i for i, _ in hits(await ask(api, "red"))} == {first, second}

    third = await photo(on, alice, "red")
    await index(on)
    async with on.state.sessionmaker() as db:
        await db.execute(
            update(Asset).where(Asset.id == first).values(trashed_at=datetime.now(UTC))
        )
        await db.execute(delete(AssetVector).where(AssetVector.asset_id == second))
        await db.commit()
    found = await ask(api, "red")
    assert [i for i, _ in hits(found)] == [third]  # in the trash; without its vector; new
    assert (found["indexed"], found["total"]) == (1, 2)


async def test_a_text_is_not_logged(
    on: FastAPI, api: httpx.AsyncClient, who: Who, caplog: pytest.LogCaptureFixture
) -> None:
    await photo(on, who.library(), "red")
    await index(on)
    with caplog.at_level(logging.DEBUG, logger="openphotos"):
        await ask(api, "red zanzibar")
    assert "zanzibar" not in caplog.text


async def test_while_the_model_loads_names_are_found_and_no_connection_is_held(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    await photo(on, who.library(), "red")
    named = await photo(on, who.library(), "green", file_name="red.jpg")
    await index(on)
    waiting, go_on = asyncio.Event(), asyncio.Event()

    async def slow(*args: Any) -> Any:
        waiting.set()
        await go_on.wait()
        return await embed_text(*args)

    monkeypatch.setattr("openphotos.ml.search.embed_text", slow)
    first = asyncio.create_task(ask(api, "red"))
    await waiting.wait()
    async with asyncio.timeout(5):
        while on.state.engine.pool.checkedout():  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    go_on.set()
    assert len(hits(await first)) == 2

    go_on.clear()
    monkeypatch.setattr("openphotos.ml.search.PATIENCE", 0.2)
    found = await ask(api, "red")
    assert hits(found) == [(named, "name")] and not found["ready"]
    go_on.set()


async def test_only_a_few_weak_ones_are_shown_when_none_is_strong(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openphotos.ml.search.FEW", 2)
    pinks = [await photo(on, who.library(), "pink") for _ in range(4)]
    named = await photo(on, who.library(), "blue", file_name="red-car.jpg")
    await index(on)
    found = hits(await ask(api, "red"))
    assert found[0] == (named, "name") and [match for _, match in found[1:]] == ["weak"] * 2
    assert len(hits(await ask(api, similarTo=str(pinks[0])))) == 3
    red = await photo(on, who.library(), "red")
    await index(on)
    found = hits(await ask(api, "red"))
    assert found[1] == (red, "strong") and len(found) == 6


async def test_photos_in_the_trash_take_no_place_from_the_others(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openphotos.ml.search.CANDIDATES", 2)
    trashed = [await photo(on, who.library(), "red") for _ in range(2)]
    pink = await photo(on, who.library(), "pink")
    await index(on)
    async with on.state.sessionmaker() as db:
        gone = update(Asset).where(Asset.id.in_(trashed)).values(trashed_at=datetime.now(UTC))
        await db.execute(gone)
        await db.commit()
    assert hits(await ask(api, "red")) == [(pink, "weak")]


async def test_photos_that_are_not_shared_do_not_change_what_a_partner_finds(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "openphotos.ml.search.less", lambda scores, limits: 0.3 * float(scores.mean())
    )
    shared = await photo(on, who.library("alice"), "pink")
    trip = await album(api, "Trip", shared)
    await share(on, who, trip)
    await index(on)
    be(who, "bob")
    before = hits(await ask(api, "red", filter={"albumId": trip}))
    assert before == [(shared, "weak")]
    for _ in range(5):
        await photo(on, who.library("alice"), "red")
    await index(on)
    assert hits(await ask(api, "red", filter={"albumId": trip})) == before


async def test_a_share_that_ends_during_a_search_ends_it_too(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = await photo(on, who.library("alice"), "red")
    trip = await album(api, "Trip", shared)
    await share(on, who, trip)
    await index(on)

    async def revoked(*args: Any) -> Any:
        async with on.state.sessionmaker() as db:
            await db.execute(delete(AlbumShare))
            await db.commit()
        return await embed_text(*args)

    be(who, "bob")
    assert hits(await ask(api, "red", filter={"albumId": trip})) == [(shared, "strong")]
    monkeypatch.setattr("openphotos.ml.search.embed_text", revoked)
    assert (await ask(api, "red", filter={"albumId": trip}))["items"] == []


async def test_a_batch_that_fails_is_read_again(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    red = await photo(on, who.library(), "red")
    await index(on)

    failed: list[bool] = []

    async def broken(*args: Any, **kwargs: Any) -> Any:
        failed.append(True)
        raise RuntimeError("no key")

    with monkeypatch.context() as patch:
        patch.setattr("openphotos.ml.index.vectors.sealer", broken)
        with contextlib.suppress(Exception):
            await ask(api, "red")
    assert failed
    assert hits(await ask(api, "red")) == [(red, "strong")]


# --- By photo -------------------------------------------------------------------------------------


async def test_photos_like_this_one(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    alice = who.library()
    red = await photo(on, alice, "red")
    await index(on)  # the oldest vector: those of one batch are made in any order
    same, pink, blue = [await photo(on, alice, c) for c in ("red", "pink", "blue")]
    await index(on)
    found = await ask(api, similarTo=str(red))
    on.state.vector_index = VectorIndex(max_bytes=3 * 2 * 3)  # no room for the first one
    assert hits(await ask(api, similarTo=str(red))) == hits(found)
    assert hits(found) == [(same, "strong"), (pink, "weak")] and found["ready"]
    assert hits(await ask(api, similarTo=str(blue))) == []
    late = await photo(on, alice, "red")
    assert not (await ask(api, similarTo=str(late)))["ready"]
    for nobody in (uuid7(), await photo(on, who.library("bob"), "red")):
        answer = await api.post("/api/search", json={"similarTo": str(nobody)})
        assert (answer.status_code, answer.json()["detail"]["code"]) == (404, "not_found")


# --- Two users ------------------------------------------------------------------------------------


async def test_nobody_finds_what_is_not_shared_with_them(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    shared, private = await photo(on, alice, "red"), await photo(on, alice, "red")
    trashed = await photo(on, alice, "red")
    his = await photo(on, bob, "red")
    trip = await album(api, "Red trip", shared, trashed)
    closed = await album(api, "Red secrets", private)
    async with on.state.sessionmaker() as db:
        await db.execute(
            update(Asset).where(Asset.id == trashed).values(trashed_at=datetime.now(UTC))
        )
        await db.commit()
    await index(on)

    be(who, "bob")
    found = await ask(api, "red")
    assert hits(found) == [(his, "strong")] and (found["indexed"], found["total"]) == (1, 1)
    in_trip = {"text": "red", "filter": {"albumIds": [trip]}}
    assert (await api.post("/api/search", json=in_trip)).status_code == 404
    similar = {"similarTo": str(shared)}
    assert (await api.post("/api/search", json=similar)).status_code == 404

    be(who, "alice")
    await share(on, who, trip)
    be(who, "bob")
    found = await ask(api, **in_trip)
    assert hits(found) == [(shared, "name")] and (found["indexed"], found["total"]) == (1, 1)
    row = found["items"][0]["asset"]
    assert (row["mine"], row["ownerName"]) == (False, "alice")
    assert await ask(api, "red", filter={"albumId": trip}) == found
    assert hits(await ask(api, "red", filter={"albumId": trip, "favorite": True})) == []
    listed = await api.post("/api/assets/query", json={"albumIds": [trip]})
    assert listed.json()["items"] == [row]  # the same row, with nothing more about it
    assert hits(await ask(api, "red")) == [(his, "strong")]
    assert hits(await ask(api, "white", filter={"albumIds": [trip]})) == []
    # Alice's photo to compare with; the results are his own.
    assert hits(await ask(api, **similar)) == [(his, "strong")]
    for asset in (private, trashed):
        answer = await api.post("/api/search", json={"similarTo": str(asset)})
        assert answer.status_code == 404
    secret = {"text": "red", "filter": {"albumIds": [closed]}}
    assert (await api.post("/api/search", json=secret)).status_code == 404

    # What he puts into the album is found there by both, and nowhere else by her.
    answer = await api.post(f"/api/albums/{trip}/assets", json={"assetIds": [str(his)]})
    assert answer.status_code == 200, answer.text
    be(who, "alice")
    found = await ask(api, "red", filter={"albumIds": [trip]})
    assert {i for i, _ in hits(found)} == {shared, his} and found["total"] == 2
    assert his not in {i for i, _ in hits(await ask(api, "red"))}


# --- Switches, limits, mistakes -------------------------------------------------------------------


async def test_off_means_no_search(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    await photo(on, who.library(), "red")
    await index(on)
    answer = await api.put("/api/ml/server", json={"search": False})
    assert answer.status_code == 200
    body = {"text": "red"}
    refused = await api.post("/api/search", json=body)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (404, "search_off")
    await api.put("/api/ml/server", json={"search": True})
    assert len(hits(await ask(api, "red"))) == 1
    on.state.settings.smart_search = "off"
    assert (await api.post("/api/search", json=body)).status_code == 404


async def test_deleted_search_data_is_found_no_more(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    red = await photo(on, who.library(), "red")
    await photo(on, who.library(), "red")
    await index(on)
    assert len(hits(await ask(api, "red"))) == 2
    assert (await api.post("/api/ml/search/delete")).status_code == 200
    assert on.state.vector_index.bytes == 0
    await api.put("/api/ml/server", json={"search": True})
    found = await ask(api, "red")
    assert (found["items"], found["indexed"], found["ready"]) == ([], 0, False)
    found = await ask(api, similarTo=str(red))  # what was in memory is gone too
    assert (found["items"], found["ready"]) == ([], False)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"text": "  "},
        {"text": "x" * 201},
        {"text": "a", "similarTo": str(uuid.UUID(int=1))},
        {"text": "a", "limit": 501},
        {"text": "a", "filter": {"nope": 1}},
        {"text": "a", "more": 1},
    ],
)
async def test_mistakes(on: FastAPI, api: httpx.AsyncClient, body: dict[str, Any]) -> None:
    assert (await api.post("/api/search", json=body)).status_code == 422


async def test_searches_are_limited_for_each_user(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openphotos.api.search.PER_MINUTE", 1)
    on.state.search_limiter = RateLimiter()
    codes = [(await api.post("/api/search", json={"text": "red"})) for _ in range(5)]
    refused = [a for a in codes if a.status_code == 429]
    assert codes[0].status_code == 200 and refused
    assert refused[0].json()["detail"]["code"] == "rate_limited"
    assert int(refused[0].headers["Retry-After"]) >= 1
    be(who, "bob")
    assert (await api.post("/api/search", json={"text": "red"})).status_code == 200


async def test_a_large_library_arrives_in_parts(
    on: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openphotos.ml.index.BATCH", 1)
    alice = who.library()
    for _ in range(3):
        await photo(on, alice, "red")
    await index(on)
    red = np.array([[1, -1, -1]], np.float32) / np.sqrt(3)
    large, small = VectorIndex(), VectorIndex(max_bytes=2 * 2 * 3)  # room for two vectors
    async with on.state.sessionmaker() as db:
        seqs = (await db.scalars(select(AssetVector.seq))).all()
        newest = await db.scalar(
            select(AssetVector.asset_id).order_by(AssetVector.seq.desc()).limit(1)
        )
        stamp, model = Stamp(3, sum(seqs), 1), tinysearch.MODEL

        async def round_(which: VectorIndex, deadline: float = 0.0) -> tuple[bool, list[uuid.UUID]]:
            done = await which.refresh(db, on.state.keyring, alice, stamp, model, deadline=deadline)
            return done, [i for i, _ in await which.nearest([alice], red, floor=0.9, limit=9)]

        rounds = [await round_(large) for _ in range(4)]
        assert [(done, len(found)) for done, found in rounds] == [
            (False, 1),
            (False, 2),
            (True, 3),
            (True, 3),
        ]
        assert rounds[0][1] == [newest]
        done, found = await round_(small, float("inf"))
        assert done and len(found) == 2 and newest in found and small.bytes == 12


# --- The job --------------------------------------------------------------------------------------


async def test_one_job_makes_one_vector_and_the_model_is_there_for_the_api(
    on: FastAPI, who: Who
) -> None:
    asset = await photo(on, who.library(), "red", role="thumb256")
    await index(on)
    models = {f.key for f in tinysearch.PINNED.values()}
    assert set(await bucket(on.state.store, "models/")) == models
    async with on.state.sessionmaker() as db:
        (row,) = (await db.scalars(select(AssetVector))).all()
        assert (row.asset_id, row.part, row.model) == (asset, 0, tinysearch.MODEL.model)
        seq = row.seq
        await db.execute(delete(Job).where(Job.stage == "embed"))
        await features.queue_new(db, on.state.settings, asset)
        await db.commit()
    assert await run_stage(on, "embed") == 1  # done already
    async with on.state.sessionmaker() as db:
        assert (await db.scalars(select(AssetVector.seq))).all() == [seq]
        await db.execute(update(AssetVector).values(model="older.1"))
        await db.execute(delete(Job).where(Job.stage == "embed"))
        await db.commit()
    await index(on)
    async with on.state.sessionmaker() as db:
        (row,) = (await db.scalars(select(AssetVector))).all()
        assert row.model == tinysearch.MODEL.model and row.seq > seq


async def test_a_video_is_looked_at_in_three_places(
    on: FastAPI, api: httpx.AsyncClient, who: Who, tmp_path: Path
) -> None:
    on.state.settings.scratch_dir = tmp_path / "scratch"
    parts = [f"color={c}:size=320x240:rate=30:duration=2" for c in ("red", "blue", "white")]
    inputs = [arg for part in parts for arg in ("-f", "lavfi", "-i", part)]
    clip = vk.make(tmp_path, "clip.mp4", *inputs, "-filter_complex", "concat=n=3", *vk.H264)
    columns: dict[str, Any] = {"kind": "video", "mime": "video/mp4"}
    video = await stored(on, who.library(), clip.read_bytes(), role="video720", **columns)
    # One that is no video at all has its poster.
    poster = await stored(on, who.library(), picture("green"), role="poster", **columns)
    await index(on)
    async with on.state.sessionmaker() as db:
        parts_of = (
            await db.execute(
                select(AssetVector.asset_id, AssetVector.part).order_by(
                    AssetVector.asset_id, AssetVector.part
                )
            )
        ).tuples()
        assert sorted(parts_of) == sorted([(video, 0), (video, 1), (video, 2), (poster, 0)])
    for colour in ("red", "blue", "white"):
        assert hits(await ask(api, colour)) == [(video, "strong")]  # once
    assert hits(await ask(api, "green")) == [(poster, "strong")]


async def test_a_lost_model_comes_back(on: FastAPI, who: Who) -> None:
    await photo(on, who.library(), "red")
    await index(on)
    await on.state.store.delete([tinysearch.PINNED["text"].key])
    await index(on)
    assert len(await bucket(on.state.store, "models/")) == 3


async def test_a_damaged_picture_fails_for_good(on: FastAPI, who: Who) -> None:
    asset = await add_asset(on, who.library(), preview_status="ready")  # without any file
    async with on.state.sessionmaker() as db:
        await features.queue_new(db, on.state.settings, asset)
        await db.commit()
    with pytest.raises(PermanentError):
        await run_stage(on, "embed")
