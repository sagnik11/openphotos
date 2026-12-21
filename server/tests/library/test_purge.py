"""Purging for real (OP-031): every object and row goes, a crash part way is finished by the
retry, objects another row still uses are kept, a busy asset waits, and the cache is evicted."""

import uuid
from collections.abc import Sequence
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from librarykit import Who, add_asset, bucket, keys_of, run_stage, stock
from sqlalchemy import func, select, update

from openphotos.db.models import (
    Album,
    AlbumAsset,
    Asset,
    AssetMetadata,
    AssetVideo,
    Job,
    StoredObject,
)
from openphotos.jobs import queue
from openphotos.library import purge
from openphotos.storage import MemoryStore
from openphotos.storage.ciphertext_cache import CiphertextCache

ALL_ROLES = (
    "original",
    "thumb256",
    "thumb_s",
    "thumb_m",
    "preview2048",
    "poster",
    "video720",
    "facecrop",
)


class CrashingStore(MemoryStore):
    """Deletes the first half of a batch, then fails once: a crash in the middle of a purge."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = True

    async def delete(self, keys: Sequence[str]) -> None:
        if self.armed:
            self.armed = False
            await super().delete(list(keys)[: len(keys) // 2])
            raise ConnectionError("the bucket went away")
        await super().delete(keys)


async def mark(app: FastAPI, *ids: uuid.UUID, trashed: bool = True) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(Asset)
            .where(Asset.id.in_(ids))
            .values(trashed_at=func.now() if trashed else None, purge_requested_at=func.now())
        )
        await db.commit()


async def run_purge(app: FastAPI, lib: uuid.UUID, store: MemoryStore, **kw: object) -> int:
    done = 0
    while True:
        async with app.state.sessionmaker() as db:
            result = await purge.purge_batch(db, store, lib, **kw)  # type: ignore[arg-type]
        if result.assets == 0:
            return done
        done += result.assets


async def count(app: FastAPI, model: type) -> int:
    async with app.state.sessionmaker() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


@pytest.mark.anyio
async def test_a_purge_removes_every_object_and_everything_that_refers_to_the_asset(
    app: FastAPI, who: Who
) -> None:
    lib = who.library()
    doomed = await add_asset(
        app, lib, kind="video", mime="video/mp4", roles=ALL_ROLES, file_name="clip.mp4"
    )
    neighbour = await add_asset(app, lib, roles=("original", "thumb256"))
    await stock(app, doomed, neighbour)
    async with app.state.sessionmaker() as db:
        album = Album(library_id=lib, name="Keep me")
        db.add(album)
        await db.flush()
        db.add_all(
            [AlbumAsset(album_id=album.id, asset_id=a, library_id=lib) for a in (doomed, neighbour)]
        )
        db.add(AssetMetadata(asset_id=doomed, library_id=lib, raw={}, parser_version="1"))
        db.add(AssetVideo(asset_id=doomed, library_id=lib, proxy_status="ready"))
        await queue.enqueue(db, library_id=lib, asset_id=doomed, stage="thumb")
        await db.commit()
    assert len(await bucket(app.state.store)) == len(ALL_ROLES) + 2

    await mark(app, doomed)
    assert await run_purge(app, lib, app.state.store) == 1

    kept = await keys_of(app, neighbour)
    assert await bucket(app.state.store) == sorted(kept)  # the bucket lists only the neighbour
    async with app.state.sessionmaker() as db:
        assert await db.get(Asset, doomed) is None
        for model in (AssetMetadata, AssetVideo):
            assert await db.scalar(select(func.count()).select_from(model)) == 0
        assert await db.scalar(select(func.count()).select_from(Job)) == 0  # cascaded
        members = list(await db.scalars(select(AlbumAsset.asset_id)))
        assert members == [neighbour]  # the album stays, minus the asset
        assert await db.scalar(select(func.count()).select_from(Album)) == 1
        stored = list(await db.scalars(select(StoredObject.asset_id)))
        assert set(stored) == {neighbour}  # no row left behind with asset_id null


@pytest.mark.anyio
async def test_a_purge_that_crashes_in_the_bucket_is_finished_by_the_retry(
    app: FastAPI, who: Who
) -> None:
    lib = who.library()
    store = CrashingStore()
    first = await add_asset(app, lib, roles=ALL_ROLES)
    second = await add_asset(app, lib, roles=("original", "thumb256"))
    for asset in (first, second):
        for key in await keys_of(app, asset):
            await store.put(key, b"x")
    await mark(app, first, second)

    async with app.state.sessionmaker() as db:
        with pytest.raises(ConnectionError):
            await purge.purge_batch(db, store, lib)
    # Half the objects are gone, every row and the purge marks are still there.
    assert 0 < len(await bucket(store)) < len(ALL_ROLES) + 2
    assert await count(app, Asset) == 2 and await count(app, StoredObject) == len(ALL_ROLES) + 2
    async with app.state.sessionmaker() as db:
        assert await purge.pending_count(db, lib) == 2

    assert await run_purge(app, lib, store) == 2  # the retry
    assert await bucket(store) == []
    assert await count(app, Asset) == 0 and await count(app, StoredObject) == 0


@pytest.mark.anyio
async def test_a_crash_between_the_objects_and_the_rows_is_finished_by_the_retry(
    app: FastAPI, who: Who
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, roles=("original", "thumb256", "poster"))
    await stock(app, asset)
    await mark(app, asset)

    def crash() -> None:
        raise RuntimeError("killed after the objects were deleted")

    async with app.state.sessionmaker() as db:
        with pytest.raises(RuntimeError):
            await purge.purge_batch(db, app.state.store, lib, after_objects=crash)
    assert await bucket(app.state.store) == []  # objects first ...
    assert await count(app, StoredObject) == 3 and await count(app, Asset) == 1  # ... rows last
    assert await run_purge(app, lib, app.state.store) == 1  # the missing objects are fine
    assert await count(app, StoredObject) == 0 and await count(app, Asset) == 0
    assert await run_purge(app, lib, app.state.store) == 0  # nothing left to do


@pytest.mark.anyio
async def test_missing_objects_count_as_already_gone(app: FastAPI, who: Who) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, roles=("original", "thumb256"))
    # Never stocked: the bucket has none of them.
    await mark(app, asset)
    assert await run_purge(app, lib, app.state.store) == 1
    assert await count(app, Asset) == 0


@pytest.mark.anyio
async def test_an_object_another_row_still_uses_is_kept(app: FastAPI, who: Who) -> None:
    """Keys are unique per stored object today. If they ever are not (content-addressed
    objects), purging one asset must not delete what another asset reads."""
    lib = who.library()
    a = await add_asset(app, lib, roles=("original", "thumb256"))
    b = await add_asset(app, lib, roles=("original",))
    shared_key = (await keys_of(app, a))[0]
    own_key = (await keys_of(app, a))[1]
    await stock(app, a, b)
    b_key = (await keys_of(app, b))[0]
    async with app.state.sessionmaker() as db:
        conn = await db.connection()
        name = await conn.scalar(
            sa.text(
                "SELECT conname FROM pg_constraint WHERE conrelid = 'stored_objects'::regclass "
                "AND contype = 'u'"
            )
        )
        await db.execute(sa.text(f'ALTER TABLE stored_objects DROP CONSTRAINT "{name}"'))
        await db.execute(
            update(StoredObject).where(StoredObject.key == b_key).values(key=shared_key)
        )
        await db.commit()
    try:
        await mark(app, a)
        assert await run_purge(app, lib, app.state.store) == 1
        left = await bucket(app.state.store)
        assert shared_key in left  # still used by b
        assert own_key not in left  # a's own object went
        async with app.state.sessionmaker() as db:
            assert await db.get(Asset, b) is not None
            assert (
                await db.scalar(select(StoredObject.key).where(StoredObject.asset_id == b))
                == shared_key
            )
    finally:
        async with app.state.sessionmaker() as db:
            await db.execute(sa.text("DELETE FROM stored_objects"))
            await db.commit()  # the change-feed triggers run at commit; ALTER needs them done
            await db.execute(
                sa.text(f'ALTER TABLE stored_objects ADD CONSTRAINT "{name}" UNIQUE (key)')
            )
            await db.commit()


def test_deletable_keys_skips_shared_ones_and_counts_each_key_once() -> None:
    one, two = uuid.uuid4(), uuid.uuid4()
    rows = [(one, "d/aa/1", 10), (two, "d/bb/2", 20), (uuid.uuid4(), "d/bb/2", 20)]
    assert purge.deletable_keys(rows, set()) == (["d/aa/1", "d/bb/2"], 30)
    assert purge.deletable_keys(rows, {"d/bb/2"}) == (["d/aa/1"], 10)


@pytest.mark.anyio
async def test_an_asset_a_job_is_processing_waits_for_the_next_run(app: FastAPI, who: Who) -> None:
    lib = who.library()
    busy = await add_asset(app, lib, roles=("original",))
    idle = await add_asset(app, lib, roles=("original",))
    await stock(app, busy, idle)
    await mark(app, busy, idle)
    async with app.state.sessionmaker() as holder:
        await holder.execute(select(Asset.id).where(Asset.id == busy).with_for_update())
        async with app.state.sessionmaker() as db:
            result = await purge.purge_batch(db, app.state.store, lib)
        assert result.assets == 1  # the idle one; the busy one is skipped, not waited for
        assert await count(app, Asset) == 1
        async with app.state.sessionmaker() as db:
            assert await purge.pending_count(db, lib) == 1
        # The job fails its attempt so the queue retries it with backoff.
        with pytest.raises(RuntimeError, match="busy"):
            await _purge_job(app)
        await holder.rollback()
    await _purge_job(app)
    assert await count(app, Asset) == 0 and await bucket(app.state.store) == []


async def _purge_job(app: FastAPI) -> None:
    async with app.state.sessionmaker() as db:
        lib = await db.scalar(select(Asset.library_id).limit(1))
        assert lib is not None
        await queue.enqueue(db, library_id=lib, stage="trash-purge", force=True)
        await db.commit()
    await run_stage(app, "trash-purge")


@pytest.mark.anyio
async def test_the_purge_job_evicts_cached_derivatives_from_the_cache_directory(
    app: FastAPI, who: Who, tmp_path: Path
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, roles=("original", "thumb256", "thumb_s"))
    other = await add_asset(app, lib, roles=("thumb256",))
    doomed_keys = await stock(app, asset)
    other_keys = await stock(app, other)
    # The API process cached them; the worker is another process with the same directory.
    api_cache = CiphertextCache(tmp_path / "cache")
    store = app.state.store
    for key in [*doomed_keys, *other_keys]:
        await api_cache.read(key, 10, lambda key=key: store.get(key))
    app.state.settings.ciphertext_cache_dir = tmp_path / "cache"
    await mark(app, asset)
    async with app.state.sessionmaker() as db:
        await queue.enqueue(db, library_id=lib, stage="trash-purge")
        await db.commit()
    await run_stage(app, "trash-purge")

    reopened = CiphertextCache(tmp_path / "cache")  # what is on disk now
    assert not any(key in reopened for key in doomed_keys)
    assert all(key in reopened for key in other_keys)


@pytest.mark.anyio
async def test_a_large_purge_runs_in_batches(app: FastAPI, who: Who) -> None:
    lib = who.library()
    ids = [await add_asset(app, lib, roles=("original",)) for _ in range(7)]
    await stock(app, *ids)
    await mark(app, *ids)
    async with app.state.sessionmaker() as db:
        first = await purge.purge_batch(db, app.state.store, lib, limit=3)
    assert first.assets == 3 and first.objects == 3
    assert await run_purge(app, lib, app.state.store, limit=3) == 4
    assert await bucket(app.state.store) == []


@pytest.mark.anyio
async def test_the_trash_job_is_queued_once_while_waiting(app: FastAPI, who: Who) -> None:
    lib = who.library()
    async with app.state.sessionmaker() as db:
        assert await purge.enqueue_purge(db, lib) is True
        await db.commit()
    async with app.state.sessionmaker() as db:
        assert await purge.enqueue_purge(db, lib) is False
        await db.commit()
    assert await count(app, Job) == 1
