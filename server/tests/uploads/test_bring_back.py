"""Originals the database does not know become photos again (OP-072, ``library.bring_back``)."""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from uploadkit import (
    PART,
    Actor,
    OlderCopy,
    TestStore,
    age,
    originals,
    payload,
    sha,
    start,
    upload_file,
    upload_row,
)

from openphotos.crypto.ophe import Expect, Role, decrypt_object
from openphotos.db.models import Album, AlbumAsset, Asset, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import bring_back as job
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext
from openphotos.jobs.stages import STAGE_BRING_BACK
from openphotos.keys.repo import S_HELD_FILES, S_MASTER_KEY_ID
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import bring_back, trash_hold

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def hurry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing processes the photos in these tests, so their jobs would be waited for."""
    monkeypatch.setattr(job, "YIELD_LOOKS", 0)


def jpeg(size: int, seed: int) -> bytes:
    return b"\xff\xd8\xff\xe0" + payload(size, seed=seed)


async def begin(app: FastAPI) -> bool:
    async with app.state.sessionmaker() as db:
        started = await bring_back.start(db, actor_id=None)
        await db.commit()
        return started


async def work(app: FastAPI, *, rounds: int = 1) -> None:
    """Runs the job as the worker does. What it raises comes through, and the job is queued again,
    as after a crash."""
    for _ in range(rounds):
        async with app.state.sessionmaker() as db:
            (claimed,) = await queue.claim(
                db, worker_id="test", stages=[STAGE_BRING_BACK], now=datetime.now(UTC)
            )
            await db.commit()
        async with app.state.sessionmaker() as db:
            ctx = JobContext(
                job=claimed,
                session=db,
                settings=app.state.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: app.state.store,
            )
            try:
                await job.bring_back_files(ctx)
            except BaseException:
                await db.rollback()
                await queue.release(db, claimed.id, "test")
                await db.commit()
                raise
            await queue.complete(db, claimed.id, "test")
            await db.commit()


async def last(app: FastAPI) -> bring_back.Run:
    async with app.state.sessionmaker() as db:
        run = await bring_back.current(db)
        assert run is not None
        return run


@dataclass
class Photo:
    asset: Asset
    stored: StoredObject
    albums: list[str]


async def photo(app: FastAPI, library_id: uuid.UUID, data: bytes) -> Photo | None:
    async with app.state.sessionmaker() as db:
        asset = await db.scalar(
            select(Asset).where(Asset.library_id == library_id, Asset.sha256 == sha(data))
        )
        if asset is None:
            return None
        stored = await db.scalar(select(StoredObject).where(StoredObject.asset_id == asset.id))
        assert stored is not None
        names = await db.scalars(
            select(Album.name)
            .join(AlbumAsset, AlbumAsset.album_id == Album.id)
            .where(AlbumAsset.asset_id == asset.id, Album.library_id == library_id)
        )
        return Photo(asset, stored, list(names))


async def content_of(app: FastAPI, store: TestStore, found: Photo) -> bytes:
    """The original as the row says it is to be opened."""
    row = found.stored
    async with app.state.sessionmaker() as db:
        kek = await app.state.keyring.library_kek(
            SqlKeyRepository(db), row.library_id, row.library_key_version
        )
    ciphertext = store.get_bytes(row.key)
    assert (row.crypto_header, row.bytes) == (ciphertext[:108], len(ciphertext))
    return decrypt_object(
        ciphertext, kek, Expect.for_kek(kek, role=Role.ORIGINAL, object_id=row.id)
    )


async def make_old(store: TestStore) -> None:
    for key in await originals(store):
        age(store, key, days=10)


async def forgotten(
    api: httpx.AsyncClient, store: TestStore, url: str, files: list[bytes]
) -> list[str]:
    """Uploads that only the bucket knows. Returns their keys."""
    older = OlderCopy(url)
    before = await originals(store)
    for data in files:
        assert (await upload_file(api, data)).status_code == 200
    older.put_back()
    await make_old(store)
    return sorted(await originals(store) - before)


async def test_photos_uploaded_after_an_older_copy_come_back_to_whom_they_belong(
    app: FastAPI, api: httpx.AsyncClient, actor: Actor, store: TestStore, migrated_url: str
) -> None:
    kept = jpeg(PART, 1)
    assert (await upload_file(api, kept)).status_code == 200
    older = OlderCopy(migrated_url)
    of_alice, long = jpeg(100, 2), jpeg(3 * PART + 5, 3)
    for data in (of_alice, long):
        assert (await upload_file(api, data)).status_code == 200
    actor.be("bob")
    of_bob = jpeg(PART + 9, 4)
    assert (await upload_file(api, of_bob)).status_code == 200
    older.put_back()
    await make_old(store)
    alice, bob = actor.library("alice"), actor.library("bob")
    assert await photo(app, alice, long) is None
    before = {key: store.get_bytes(key) for key in await originals(store)}

    assert await begin(app)
    assert not await begin(app)  # one at a time
    await work(app)

    assert {key: store.get_bytes(key) for key in await originals(store)} == before
    run = await last(app)
    assert run.finished_at is not None
    assert (run.found, run.handled, run.added) == (3, 3, 3)
    assert run.found_bytes == run.handled_bytes > 0
    name = f"Recovered on {run.started_at[:10]}"
    for library, data in ((alice, of_alice), (alice, long), (bob, of_bob)):
        found = await photo(app, library, data)
        assert found is not None and found.albums == [name]
        assert await content_of(app, store, found) == data
        assert found.asset.file_name.startswith("recovered-")
        assert found.asset.file_name.endswith(f"-{sha(data)[:8]}.jpg")
        assert (found.asset.mime, found.asset.kind) == ("image/jpeg", "photo")
        assert found.asset.trashed_at is None
        async with app.state.sessionmaker() as db:
            stages = await db.scalars(select(Job.stage).where(Job.asset_id == found.asset.id))
            assert set(stages) == {"metadata", "thumb"}
    assert await photo(app, alice, of_bob) is None
    untouched = await photo(app, alice, kept)
    assert untouched is not None and untouched.albums == []
    async with app.state.sessionmaker() as db:
        assert (await SqlKeyRepository(db).get_setting(S_HELD_FILES))["count"] == 0
        assert await db.scalar(select(func.count()).select_from(Album)) == 2

    assert await begin(app)  # again: there is nothing left
    await work(app)
    assert ((await last(app)).found, (await last(app)).finished_at is not None) == (0, True)


async def test_what_cannot_come_back_stays_and_is_counted(
    app: FastAPI, api: httpx.AsyncClient, actor: Actor, store: TestStore, migrated_url: str
) -> None:
    good = jpeg(PART + 1, 10)
    files = [good, *(jpeg(200 + n, 11 + n) for n in range(3))]
    keys = await forgotten(api, store, migrated_url, [*files, payload(300, seed=20)])
    originals_of = {key: store.get_bytes(key) for key in keys}
    small = [key for key in keys if 250 < len(originals_of[key]) < 108 + 16 + 4 + 203 + 1]
    damaged, no_library, no_key = small[:3]

    async def change(key: str, at: int, to: bytes) -> None:
        data = bytearray(store.get_bytes(key))
        data[at : at + len(to)] = to
        await store.put(key, bytes(data))

    await change(damaged, 150, b"\x00\x01\x02\x03\x04")
    await change(no_library, 8, uuid7().bytes)
    await change(no_key, 40, (77).to_bytes(4))
    await store.put(f"o/ab/{uuid7()}", b"not a file of ours")
    await make_old(store)
    async with app.state.sessionmaker() as db:
        # As key setup leaves it. Without it, a missing key reads as a master key that changed.
        key_id = app.state.keyring.status.master_key_id
        assert key_id is not None
        await SqlKeyRepository(db).set_setting(S_MASTER_KEY_ID, key_id)
        await db.commit()
    before = {key: store.get_bytes(key) for key in await originals(store)}

    assert await begin(app)
    await work(app)
    run = await last(app)
    assert run.finished_at is not None and (run.found, run.handled) == (6, 6)
    assert (run.added, run.damaged, run.duplicate) == (1, 2, 0)
    assert (run.unknown_library, run.unknown_key, run.unknown_type) == (1, 1, 1)
    assert await photo(app, actor.library("alice"), good) is not None
    assert {key: store.get_bytes(key) for key in await originals(store)} == before
    async with app.state.sessionmaker() as db:
        assert (await SqlKeyRepository(db).get_setting(S_HELD_FILES))["count"] == 5


async def test_a_second_copy_stays_and_its_photo_stays_in_the_trash(
    app: FastAPI, api: httpx.AsyncClient, actor: Actor, store: TestStore, migrated_url: str
) -> None:
    data = jpeg(PART + 3, 30)
    (held,) = await forgotten(api, store, migrated_url, [data])
    assert (await upload_file(api, data)).status_code == 200  # the person sent it again
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).values(trashed_at=datetime.now(UTC)))
        await db.commit()
    assert await begin(app)
    await work(app)
    run = await last(app)
    assert (run.found, run.added, run.duplicate) == (1, 0, 1)
    found = await photo(app, actor.library("alice"), data)
    assert found is not None and found.asset.trashed_at is not None and found.albums == []
    assert store.has(held) and store.has(found.stored.key)


async def test_files_that_are_young_or_belong_to_an_upload_are_left_out(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, migrated_url: str
) -> None:
    young = await forgotten(api, store, migrated_url, [jpeg(500, 40)])
    age(store, young[0], days=1.5)  # the grace period is 48 hours
    upload = await start(api, jpeg(600, 41))
    key = (await upload_row(app, upload["id"])).object_key
    await store.put(key, b"being uploaded")
    age(store, key, days=10)
    assert await begin(app)
    await work(app)
    assert (await last(app)).found == 0


@pytest.mark.parametrize("when", ["reading", "before the commit", "after the commit"])
async def test_a_crash_at_any_file_loses_and_doubles_nothing(
    app: FastAPI,
    api: httpx.AsyncClient,
    actor: Actor,
    store: TestStore,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    files = [jpeg(400 + n, 50 + n) for n in range(3)]
    await forgotten(api, store, migrated_url, files)
    assert await begin(app)

    class Crash(Exception):
        pass

    crashed: set[str] = set()

    def crash_once(key: str) -> None:
        if key not in crashed:
            crashed.add(key)
            raise Crash

    if when == "reading":
        read = bring_back._read  # pyright: ignore[reportPrivateUsage]

        async def reading(*args: object) -> object:
            crash_once(args[3].key)  # type: ignore[attr-defined]
            return await read(*args)  # type: ignore[arg-type]

        monkeypatch.setattr(bring_back, "_read", reading)
    elif when == "before the commit":
        save = bring_back._save  # pyright: ignore[reportPrivateUsage]

        async def saving(db: object, run: bring_back.Run) -> None:
            await save(db, run)  # type: ignore[arg-type]
            if run.after:
                crash_once(run.after)

        monkeypatch.setattr(bring_back, "_save", saving)
    else:
        one = bring_back.bring_back_one

        async def doing(*args: object, **kwargs: object) -> bring_back.Run:
            run = await one(*args, **kwargs)  # type: ignore[arg-type]
            crash_once(run.after)
            return run

        monkeypatch.setattr(bring_back, "bring_back_one", doing)

    for _ in files:
        with pytest.raises(Crash):
            await work(app)
    await work(app)
    run = await last(app)
    assert run.finished_at is not None
    assert (run.found, run.handled, run.added, run.duplicate) == (3, 3, 3, 0)
    for data in files:
        found = await photo(app, actor.library("alice"), data)
        assert found is not None and len(found.albums) == 1
        assert await content_of(app, store, found) == data
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Album)) == 1


async def test_it_goes_on_in_another_job_when_its_time_is_up(
    app: FastAPI,
    api: httpx.AsyncClient,
    store: TestStore,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await forgotten(api, store, migrated_url, [jpeg(400 + n, 60 + n) for n in range(3)])
    monkeypatch.setattr(job, "BUDGET_SECONDS", -1.0)
    assert await begin(app)
    await work(app)
    run = await last(app)
    assert (run.finished_at, run.found, run.handled) == (None, 3, 1)
    assert not await begin(app)  # its next job is waiting
    await work(app, rounds=2)
    run = await last(app)
    assert run.finished_at is not None and (run.found, run.added) == (3, 3)


async def test_a_run_that_stopped_goes_on_when_it_is_started_again(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, migrated_url: str
) -> None:
    await forgotten(api, store, migrated_url, [jpeg(400, 70)])
    assert await begin(app)
    first = await last(app)
    async with app.state.sessionmaker() as db:
        await db.execute(update(Job).where(Job.stage == STAGE_BRING_BACK).values(status="dead"))
        await db.commit()
    assert await begin(app)
    await work(app)
    run = await last(app)
    assert run.id == first.id and run.finished_at is not None and run.added == 1


async def test_two_workers_do_not_both_go_on_with_a_run(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, migrated_url: str
) -> None:
    await forgotten(api, store, migrated_url, [jpeg(400, 80)])
    assert await begin(app)
    stale = await last(app)
    await work(app)
    async with app.state.sessionmaker() as db:
        with pytest.raises(RuntimeError, match="another worker"):
            await bring_back.save_found(db, stale, [])


async def test_other_work_and_uploads_go_first(
    app: FastAPI, api: httpx.AsyncClient, users: dict[str, tuple[uuid.UUID, uuid.UUID]]
) -> None:
    library_id = users["alice"][1]

    async def wait() -> bool:
        async with app.state.sessionmaker() as db:
            ctx = JobContext(
                job=None,  # type: ignore[arg-type]
                session=db,
                settings=app.state.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: app.state.store,
            )
            return await job._others_wait(ctx)  # pyright: ignore[reportPrivateUsage]

    async def add(stage: str, priority: int, *, run_after: datetime | None = None) -> None:
        async with app.state.sessionmaker() as db:
            await queue.enqueue(
                db, library_id=library_id, stage=stage, priority=priority, run_after=run_after
            )
            await db.commit()

    assert not await wait()
    await add("trash-sweep", queue.PRIORITY_BACKFILL)  # as unimportant as this
    await add("not-in-this-build", queue.PRIORITY_FRESH)  # nobody will ever run it
    await add("metadata", queue.PRIORITY_FRESH, run_after=datetime.now(UTC) + timedelta(hours=1))
    assert not await wait()
    await add("thumb", queue.PRIORITY_FRESH)
    assert await wait()
    async with app.state.sessionmaker() as db:
        await db.execute(update(Job).values(status="succeeded"))
        await db.commit()
    assert not await wait()
    await start(api, jpeg(600, 90))
    assert await wait()


async def test_the_trash_stays_held_after_the_files_came_back(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, migrated_url: str
) -> None:
    """The photos are back, but what came back into the trash is still to be looked through."""
    await forgotten(api, store, migrated_url, [jpeg(400, 95)])
    made = datetime.now(UTC) - timedelta(days=2)
    ident = uuid.UUID(bytes=int(made.timestamp() * 1000).to_bytes(6) + uuid7().bytes[6:])
    await store.put(f"backups/{ident}", b"dump")  # by a later state of the database

    async def held() -> bool:
        async with app.state.sessionmaker() as db:
            return await trash_hold.check(db, store)

    assert await held()
    assert await begin(app)
    await work(app)
    assert (await last(app)).added == 1
    assert await held()
    async with app.state.sessionmaker() as db:
        assert (await SqlKeyRepository(db).get_setting(S_HELD_FILES))["set_back"] is True
