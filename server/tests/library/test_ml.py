"""Smart search and people: switches, progress, cost and deletion, with made-up models and handlers
in place of the real ones (docs/design/search-and-people.md, sections 2, 5, 7.1 and 9)."""

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import httpx
import numpy as np
import pytest
import tinyonnx
from fastapi import FastAPI
from librarykit import Who, add_asset, age, bucket, run_stage
from sqlalchemy import delete, func, select, text, update

from openphotos.crypto import EncryptedStore, Role
from openphotos.db.models import (
    Asset,
    AssetVector,
    AuditLog,
    Base,
    Face,
    FaceNotPerson,
    FaceVector,
    Job,
    MlProgress,
    Person,
    StoredObject,
)
from openphotos.ids import uuid7
from openphotos.jobs.registry import REGISTRY, JobContext, NotWanted, StageSpec, load_handlers
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import features, files, manifest, vectors, work
from openphotos.ml.features import PEOPLE, SEARCH
from openphotos.ml.manifest import Model, ModelFile
from openphotos.ml.sessions import Sessions

pytestmark = pytest.mark.anyio

TINY = tinyonnx.doubler()
FILE = tinyonnx.pinned(TINY)
MODELS = {
    "search": Model("tiny-search.1", 2, {"image": FILE}),
    "people": Model("tiny-people.1", 2, {"embed": FILE}),
}


async def _vector(item: work.Item, name: str) -> bytes:
    async with item.onnx(name) as session:
        (out,) = await session.run({"x": np.array([3, 4], np.float32)})
    return vectors.pack(out)


async def _embed(ctx: JobContext) -> None:
    async with work.item(ctx, SEARCH, sessions=Sessions(0)) as item:
        data = await _vector(item, "image")
        repo, asset_id = SqlKeyRepository(ctx.session), ctx.job.asset_id
        assert asset_id is not None
        sealer = await vectors.sealer(ctx.keyring, repo, ctx.job.library_id)
        where = {"row_id": asset_id, "model": item.model.model}
        sealed = sealer.seal(data, kind=vectors.VectorKind.ASSET, **where)
        await ctx.session.execute(delete(AssetVector).where(AssetVector.asset_id == asset_id))
        ctx.session.add(
            AssetVector(
                asset_id=asset_id,
                library_id=ctx.job.library_id,
                model=item.model.model,
                vector_enc=sealed,
            )
        )
        await ctx.session.flush()


async def _faces(ctx: JobContext) -> None:
    """Every photo has one face, and everybody is a person of their own."""
    async with work.item(ctx, PEOPLE, sessions=Sessions(0)) as item:
        data = await _vector(item, "embed")
        db, library_id, asset_id = ctx.session, ctx.job.library_id, ctx.job.asset_id
        assert asset_id is not None
        await db.execute(delete(Face).where(Face.asset_id == asset_id))
        repo = SqlKeyRepository(db)
        kek = await ctx.keyring.library_kek(repo, library_id)
        sealer = await vectors.sealer(ctx.keyring, repo, library_id)
        crop = uuid7()
        key = f"d/{crop.hex[-2:]}/{crop}"
        made = await EncryptedStore(await ctx.object_store()).put(
            key, b"a face", kek=kek, role=Role.FACECROP, object_id=crop, size=6
        )
        face, person, other = uuid7(), uuid7(), uuid7()
        db.add_all(
            [
                StoredObject(
                    id=crop,
                    library_id=library_id,
                    asset_id=asset_id,
                    role="facecrop",
                    key=key,
                    bytes=made.ciphertext_bytes,
                    crypto_header=made.header,
                    plaintext_bytes=6,
                    library_key_version=kek.version,
                ),
                Person(id=person, library_id=library_id),
                Person(id=other, library_id=library_id, name=str(other)),
            ]
        )
        await db.flush()
        db.add(
            Face(
                id=face,
                library_id=library_id,
                asset_id=asset_id,
                person_id=person,
                assigned_by="auto",
                box=[0.0, 0.0, 0.5, 1.0],
                score=0.9,
                quality=0.8,
                crop_object_id=crop,
            )
        )
        await db.flush()
        sealed = sealer.seal(
            data, kind=vectors.VectorKind.FACE, row_id=face, model=item.model.model
        )
        db.add_all(
            [
                FaceVector(
                    face_id=face,
                    library_id=library_id,
                    model=item.model.model,
                    vector_enc=sealed,
                ),
                FaceNotPerson(face_id=face, person_id=other, library_id=library_id),
            ]
        )
        await db.execute(update(Person).where(Person.id == person).values(cover_face_id=face))
        await db.flush()


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> list[ModelFile]:
    """Who asks the source of the models, instead of the network."""
    asked: list[ModelFile] = []

    async def fetch(file: ModelFile) -> bytes:
        asked.append(file)
        return TINY

    monkeypatch.setattr(files, "fetch", fetch)
    return asked


@pytest.fixture
def handlers(monkeypatch: pytest.MonkeyPatch, source: list[ModelFile]) -> Iterator[None]:
    load_handlers()
    for stage, handler in (("embed", _embed), ("faces", _faces)):
        spec = StageSpec(stage, handler, "1", 1, 60, timedelta(minutes=5), 4, quiet=True)
        monkeypatch.setitem(REGISTRY, stage, spec)
    with manifest.using(MODELS):
        yield


@pytest.fixture
def on(app: FastAPI, handlers: None, who: Who) -> FastAPI:
    app.state.settings.smart_search = app.state.settings.faces = "on"
    who.role = "owner"
    return app


def be(who: Who, name: str) -> None:
    who.be(name)
    who.role = "owner" if name == "alice" else "member"


async def photo(app: FastAPI, library: uuid.UUID, **columns: Any) -> uuid.UUID:
    return await add_asset(app, library, **{"preview_status": "ready", **columns})


async def look(app: FastAPI) -> int:
    """One round of ``ml-backfill``. Returns how many jobs wait afterwards."""
    async with app.state.sessionmaker() as db:
        await features.arm_backfill(db)
        await db.commit()
    assert await run_stage(app, "ml-backfill") == 1
    return await waiting(app)


async def waiting(app: FastAPI, *stages: str) -> int:
    query = select(func.count()).select_from(Job).where(Job.status == "queued")
    query = query.where(Job.stage.in_(stages or ("embed", "faces")))
    async with app.state.sessionmaker() as db:
        return int(await db.scalar(query))


async def index(app: FastAPI) -> None:
    """Until nothing is left."""
    while await look(app):
        await run_stage(app, "embed")
        await run_stage(app, "faces")


async def count(app: FastAPI, *tables: type[Base], library: uuid.UUID | None = None) -> list[int]:
    out: list[int] = []
    async with app.state.sessionmaker() as db:
        for table in tables:
            query = select(func.count()).select_from(table)
            if library is not None:
                query = query.where(table.__table__.c.library_id == library)
            out.append(int(await db.scalar(query)))
    return out


PEOPLE_TABLES = (Face, Person, FaceVector, FaceNotPerson)


async def state(api: httpx.AsyncClient) -> dict[str, Any]:
    answer = await api.get("/api/ml")
    assert answer.status_code == 200, answer.text
    return answer.json()


async def put(api: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    answer = await api.put(f"/api/ml/{path}", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


# --- Off means off ------------------------------------------------------------------------------


async def test_switched_off_by_the_operator_there_is_nothing(
    app: FastAPI, api: httpx.AsyncClient, who: Who, handlers: None, source: list[ModelFile]
) -> None:
    who.role = "owner"
    asset = await photo(app, who.library())
    async with app.state.sessionmaker() as db:
        await features.queue_new(db, app.state.settings, asset)
        await db.commit()
    assert await look(app) == 0
    assert await count(app, AssetVector, *PEOPLE_TABLES, MlProgress) == [0] * 6
    assert (await bucket(app.state.store), source) == ([], [])
    found = await state(api)
    assert not found["search"]["available"] and not found["people"]["available"]
    assert not found["people"]["onForMe"]
    for method, path, body in (
        ("PUT", "server", {"search": True}),
        ("PUT", "server", {"paused": True}),
        ("PUT", "me", {"people": True}),
        ("POST", "search/delete", None),
        ("POST", "people/delete", {"scope": "me"}),
    ):
        answer = await api.request(method, f"/api/ml/{path}", json=body)
        assert answer.status_code == 404, path


async def test_one_feature_can_be_there_without_the_other(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    on.state.settings.faces = "off"
    await photo(on, who.library())
    await index(on)
    assert await count(on, AssetVector, Face) == [1, 0]
    found = await state(api)
    assert found["search"]["available"] and not found["people"]["available"]
    assert (await api.put("/api/ml/server", json={"people": True})).status_code == 404


async def test_switched_off_by_the_owner_from_the_start_nothing_is_made(
    on: FastAPI, api: httpx.AsyncClient, who: Who, source: list[ModelFile]
) -> None:
    await put(api, "server", {"search": False, "people": False})
    asset = await photo(on, who.library())
    async with on.state.sessionmaker() as db:
        await features.queue_new(db, on.state.settings, asset)
        await db.commit()
    assert await look(on) == 0
    assert await count(on, AssetVector, *PEOPLE_TABLES, MlProgress) == [0] * 6
    assert (await bucket(on.state.store), source) == ([], [])
    found = await state(api)
    assert (found["search"]["on"], found["search"]["state"]) == (False, "off")
    assert (found["people"]["on"], found["people"]["state"]) == (False, "off")


async def test_turned_off_later_the_data_stays_and_nothing_is_added(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    await photo(on, who.library())
    await index(on)
    kept = await count(on, AssetVector, *PEOPLE_TABLES)
    objects = await bucket(on.state.store)
    await photo(on, who.library())
    assert await look(on) == 2

    found = await put(api, "server", {"search": False, "people": False})
    assert found["search"]["state"] == found["people"]["state"] == "off"
    assert await waiting(on) == 0  # taken back, so the worker can sleep
    assert await look(on) == 0
    assert await count(on, AssetVector, *PEOPLE_TABLES) == kept
    assert await bucket(on.state.store) == objects

    found = await put(api, "server", {"search": True, "people": True})
    assert (found["search"]["done"], found["search"]["total"]) == (1, 2)
    assert await waiting(on, "ml-backfill") == 1  # at once, not at the next round
    await index(on)
    assert await count(on, AssetVector, Face) == [2, 2]


async def test_a_job_that_was_queued_before_the_switch_does_nothing(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    await photo(on, who.library())
    assert await look(on) == 2
    async with on.state.sessionmaker() as db:  # as if it had been claimed a moment before
        await SqlKeyRepository(db).set_setting(SEARCH.setting, False)
        await db.commit()
    with pytest.raises(NotWanted):
        await run_stage(on, "embed")
    assert await count(on, AssetVector) == [0]


# --- Indexing -----------------------------------------------------------------------------------


async def test_everything_that_photos_shows_is_looked_at_once(
    on: FastAPI, api: httpx.AsyncClient, who: Who, source: list[ModelFile]
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    jpeg = await photo(on, alice)
    raw = await photo(on, alice, is_raw=True, paired_with=jpeg)
    video = await photo(on, alice, kind="video", mime="video/mp4")
    await photo(on, alice, preview_status="failed")
    await photo(on, alice, preview_status=None)
    await photo(on, alice, trashed_at=func.now())
    theirs = await photo(on, bob)
    assert (await state(api))["search"]["state"] == "waiting"
    await index(on)

    async with on.state.sessionmaker() as db:
        seen = set(await db.scalars(select(AssetVector.asset_id)))
    assert seen == {jpeg, video, theirs} and raw not in seen
    assert len(source) == 1  # both features use the same made-up file
    assert await look(on) == 0

    mine = await state(api)
    for feature in (mine["search"], mine["people"]):
        assert (feature["state"], feature["on"]) == ("idle", True)
        assert (feature["done"], feature["total"], feature["failed"]) == (2, 2, 0)
        assert feature["costSoFarUsd"] is None  # the price of this server is not known
    be(who, "bob")
    his = await state(api)
    assert (his["search"]["done"], his["search"]["total"]) == (1, 1)
    assert his["search"]["on"] is his["people"]["on"] is None
    assert his["people"]["onForMe"] is True


async def test_a_new_upload_is_queued_ahead_of_the_old_ones(on: FastAPI, who: Who) -> None:
    asset = await photo(on, who.library())
    async with on.state.sessionmaker() as db:
        for _ in range(2):
            await features.queue_new(db, on.state.settings, asset)
        await db.commit()
        jobs = (await db.execute(select(Job.stage, Job.priority, Job.model_version))).all()
    assert sorted(tuple(j) for j in jobs) == [("embed", 30, "1"), ("faces", 30, "1")]


async def test_what_is_missing_after_a_restore_is_made_again(on: FastAPI, who: Who) -> None:
    await photo(on, who.library())
    await index(on)
    async with on.state.sessionmaker() as db:
        await db.execute(delete(AssetVector))
        await db.execute(delete(FaceVector))
        await db.commit()
    assert await look(on) == 0  # just done: a handler that writes nothing must not go in circles
    async with on.state.sessionmaker() as db:
        await db.execute(text("UPDATE jobs SET updated_at = updated_at - interval '2 hours'"))
        await db.commit()
    await index(on)
    assert await count(on, AssetVector, FaceVector) == [1, 1]


async def test_a_new_model_replaces_the_old_vectors(on: FastAPI, who: Who) -> None:
    await photo(on, who.library())
    await index(on)
    newer = {**MODELS, "search": Model("tiny-search.2", 2, {"image": FILE})}
    with manifest.using(newer):
        async with on.state.sessionmaker() as db:
            await db.execute(text("UPDATE jobs SET updated_at = updated_at - interval '2 hours'"))
            await db.commit()
        await index(on)
    async with on.state.sessionmaker() as db:
        assert list(await db.scalars(select(AssetVector.model))) == ["tiny-search.2"]


async def test_a_photo_that_failed_is_counted_and_left_alone(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    await photo(on, who.library())
    await look(on)
    async with on.state.sessionmaker() as db:
        await db.execute(update(Job).where(Job.stage == "embed").values(status="dead"))
        await db.commit()
    assert await look(on) == 1  # the other feature's
    found = (await state(api))["search"]
    assert (found["done"], found["total"], found["failed"], found["state"]) == (0, 1, 1, "idle")


async def test_right_after_an_upload_there_is_work_to_come(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    done, new, broken = [await photo(on, who.library()) for _ in range(3)]
    await index(on)
    async with on.state.sessionmaker() as db:
        await db.execute(delete(AssetVector).where(AssetVector.asset_id != done))
        await db.execute(update(Asset).where(Asset.id != done).values(preview_status=None))
        for asset_id, status in ((new, "queued"), (broken, "dead")):
            db.add(Job(library_id=who.library(), asset_id=asset_id, stage="thumb", status=status))
        await db.commit()
    found = (await state(api))["search"]
    assert (found["done"], found["total"], found["state"]) == (1, 2, "waiting")
    async with on.state.sessionmaker() as db:  # and that one cannot be shown either
        failed = update(Asset).where(Asset.id == new).values(preview_status="failed")
        await db.execute(failed)
        await db.commit()
    found = (await state(api))["search"]
    assert (found["done"], found["total"], found["state"]) == (1, 1, "idle")


async def test_without_the_model_the_jobs_wait(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fetch(file: ModelFile) -> bytes:
        raise files.ModelUnavailable("the source of the model answered 503")

    monkeypatch.setattr(files, "fetch", fetch)
    for _ in range(3):
        await photo(on, who.library())
    await look(on)
    with pytest.raises(files.ModelUnavailable):
        await run_stage(on, "embed")
    assert (await state(api))["search"]["state"] == "failed"
    async with on.state.sessionmaker() as db:
        due = "SELECT count(*) FROM jobs WHERE stage = 'embed' AND status = 'queued' AND run_after "
        assert await db.scalar(text(due + "> now() + interval '9 minutes'")) == 2
        row = (await db.scalars(select(MlProgress).filter_by(feature="search"))).one()
        assert row.last_error == "the source of the model answered 503"
    assert await count(on, AssetVector) == [0]


# --- Cost and pause -----------------------------------------------------------------------------


async def test_the_owner_is_asked_before_it_gets_expensive(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    on.state.settings.worker_price = "cloudflare/standard-4"
    for _ in range(25):
        await photo(on, who.library())
    # At first only as many as it takes to know what one costs.
    assert await look(on) == 40
    await run_stage(on, "embed")
    async with on.state.sessionmaker() as db:  # they were slow
        row = await db.get(MlProgress, "search")
        assert row.items_timed == 20 and 0 < row.cost_usd < 0.1
        row.seconds, row.cpu_seconds, row.cost_usd = 200_000.0, 200_000.0, 10.0
        await db.commit()
    await look(on)
    assert await waiting(on, "embed") == 0
    found = (await state(api))["search"]
    assert (found["state"], found["done"], found["total"]) == ("needs_ok", 20, 25)
    assert found["costSoFarUsd"] == 10.0
    assert found["costEstimateUsd"] == pytest.approx(2.57, abs=0.05)
    # Nor does a new photo go ahead.
    asset = await photo(on, who.library())
    async with on.state.sessionmaker() as db:
        await features.queue_new(db, on.state.settings, asset)
        await db.commit()
    assert await waiting(on, "embed") == 0
    be(who, "bob")
    assert (await state(api))["search"]["costSoFarUsd"] is None
    assert (await api.put("/api/ml/server", json={"continue": True})).status_code == 403

    be(who, "alice")
    assert (await put(api, "server", {"continue": True}))["search"]["state"] != "needs_ok"
    await look(on)
    assert await waiting(on, "embed") == 6
    await run_stage(on, "embed")
    assert await count(on, AssetVector) == [26]


async def test_the_time_left_is_that_of_the_worker(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    for _ in range(10):
        await photo(on, who.library("alice"))
    assert (await state(api))["search"]["secondsLeft"] is None  # nothing was timed yet
    async with on.state.sessionmaker() as db:
        for name, seconds in (("search", 20.0), ("people", 30.0)):  # 4 s and 6 s for a photo
            db.add(MlProgress(feature=name, state="indexing", items_timed=5, seconds=seconds))
        await db.commit()

    async def left() -> tuple[int | None, int | None]:
        found = await state(api)
        return found["search"]["secondsLeft"], found["people"]["secondsLeft"]

    # They take turns: a photo for the one, a photo for the other.
    assert await left() == (100, 100)
    for _ in range(5):
        await photo(on, who.library("bob"))
    assert await left() == (150, 150)
    be(who, "bob")  # everybody's photos are in the same queue
    assert await left() == (150, 150)
    be(who, "alice")
    async with on.state.sessionmaker() as db:
        await db.execute(
            update(MlProgress).where(MlProgress.feature == "people").values(state="needs_ok")
        )
        await db.commit()
    assert await left() == (60, None)
    await put(api, "server", {"people": False})
    assert await left() == (60, None)


async def test_the_owner_can_pause(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    await photo(on, who.library())
    assert await look(on) == 2
    found = await put(api, "server", {"paused": True})
    assert found["search"]["state"] == found["people"]["state"] == "paused"
    assert await waiting(on) == 0
    assert await look(on) == 0
    await put(api, "server", {"paused": False})
    assert await look(on) == 2
    async with on.state.sessionmaker() as db:
        written = set(await db.scalars(select(AuditLog.action)))
    assert {"ml.paused", "ml.resumed"} <= written


# --- People, one library at a time --------------------------------------------------------------


async def test_everybody_decides_about_their_own_library(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    for library in (alice, bob):
        await photo(on, library)
    await look(on)
    be(who, "bob")
    found = await put(api, "me", {"people": False})
    assert (found["people"]["onForMe"], found["people"]["state"]) == (False, "off")
    assert found["search"]["state"] != "off"  # that one is the owner's to switch
    assert (await api.put("/api/ml/server", json={"people": False})).status_code == 403
    await index(on)
    assert await count(on, Face, library=bob) == [0]
    assert await count(on, Face, library=alice) == [1]
    assert await count(on, AssetVector, library=bob) == [1]
    await put(api, "me", {"people": True})
    await index(on)
    assert await count(on, Face, library=bob) == [1]


async def crops(app: FastAPI) -> int:
    async with app.state.sessionmaker() as db:
        rows = await db.scalar(
            select(func.count()).select_from(StoredObject).where(StoredObject.role == "facecrop")
        )
    assert len(await bucket(app.state.store, "d/")) == rows
    return int(rows)


async def test_deleting_my_people_leaves_nothing_of_mine_and_all_of_theirs(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    for library in (alice, alice, bob):
        await photo(on, library)
    await index(on)
    assert await crops(on) == 3
    theirs = await count(on, *PEOPLE_TABLES, library=alice)

    be(who, "bob")
    refused = await api.post("/api/ml/people/delete", json={"scope": "server"})
    assert refused.status_code == 403
    assert (await api.post("/api/ml/search/delete")).status_code == 403
    done = await api.post("/api/ml/people/delete", json={"scope": "me"})
    assert done.json() == {"faces": 1, "people": 2, "pictures": 1, "vectors": 1}
    assert await count(on, *PEOPLE_TABLES, library=bob) == [0] * 4
    assert await count(on, *PEOPLE_TABLES, library=alice) == theirs
    assert await crops(on) == 2
    found = (await state(api))["people"]
    assert (found["onForMe"], found["state"], found["done"]) == (False, "off", 0)
    assert await look(on) == 0  # nothing is made again

    await put(api, "me", {"people": True})
    await index(on)
    assert await count(on, Face, library=bob) == [1]


async def test_the_owner_can_delete_everything(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    for name in ("alice", "bob"):
        await photo(on, who.library(name))
    await index(on)
    async with on.state.sessionmaker() as db:  # as of a video, which has up to three
        one = (await db.scalars(select(AssetVector).limit(1))).one()
        more = {"asset_id": one.asset_id, "library_id": one.library_id, "model": one.model}
        db.add(AssetVector(**more, part=1, vector_enc=one.vector_enc))
        await db.commit()
    done = await api.post("/api/ml/people/delete", json={"scope": "server"})
    assert done.json() == {"faces": 2, "people": 4, "pictures": 2, "vectors": 2}
    assert await count(on, *PEOPLE_TABLES) == [0] * 4
    assert await crops(on) == 0
    assert await count(on, AssetVector) == [3]
    done = await api.post("/api/ml/search/delete")
    assert done.json() == {"faces": 0, "people": 0, "pictures": 0, "vectors": 2}
    assert await count(on, AssetVector) == [0]
    found = await state(api)
    assert found["search"]["on"] is found["people"]["on"] is False
    assert await look(on) == 0
    async with on.state.sessionmaker() as db:
        left = await db.scalars(select(Job.stage).where(Job.stage.in_(("embed", "faces"))))
        assert list(left) == []


async def test_pictures_a_deletion_did_not_get_to_go_later(on: FastAPI, who: Who) -> None:
    await photo(on, who.library())
    await index(on)
    async with on.state.sessionmaker() as db:
        await db.execute(delete(Face))
        await db.commit()
    assert await crops(on) == 1
    await look(on)
    assert await crops(on) == 0


async def test_a_purged_photo_takes_everything_along(on: FastAPI, who: Who) -> None:
    asset = await photo(on, who.library())
    await index(on)
    async with on.state.sessionmaker() as db:
        await db.execute(
            update(Asset)
            .where(Asset.id == asset)
            .values(trashed_at=func.now(), purge_requested_at=func.now())
        )
        db.add(Job(library_id=who.library(), stage="trash-purge"))
        await db.commit()
    await run_stage(on, "trash-purge")
    assert await count(on, Asset, AssetVector, Face, FaceVector, FaceNotPerson) == [0] * 5
    assert await crops(on) == 0


async def test_the_models_are_no_orphans(on: FastAPI, who: Who) -> None:
    await photo(on, who.library())
    await index(on)
    store = on.state.store
    before = await bucket(store)
    assert FILE.key in before
    for key in before:
        age(store, key, 24 * 365)
    async with on.state.sessionmaker() as db:
        db.add(Job(library_id=who.library(), stage="orphan-sweep"))
        await db.commit()
    await run_stage(on, "orphan-sweep")
    assert await bucket(store) == before


# --- The notice ---------------------------------------------------------------------------------


async def test_the_notice_is_answered_by_each_person(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    assert (await state(api))["notice"] == {"version": 1, "answered": False}
    answer = await api.post("/api/ml/notice", json={"version": 1})
    assert answer.json() == {"version": 1, "answered": True}
    assert (await state(api))["notice"]["answered"] is True
    be(who, "bob")
    assert (await state(api))["notice"]["answered"] is False
    assert (await api.post("/api/ml/notice", json={"version": 2})).status_code == 422
