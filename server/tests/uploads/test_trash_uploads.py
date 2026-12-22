"""Trash, purge and the storage meter against real uploads (OP-031): the numbers after an upload,
after moving it to the trash and after the purge; the orphan sweep next to upload sessions; and
an upload of a file whose asset is being purged."""

import dataclasses
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from uploadkit import (
    PART,
    TestStore,
    complete,
    create,
    error_code,
    payload,
    sha,
    start,
    upload_file,
    upload_row,
)

from openphotos.db.models import Asset, StoredObject
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers
from openphotos.library import orphans

pytestmark = pytest.mark.anyio


async def run_purge_jobs(app: FastAPI, store: TestStore) -> int:
    spec = load_handlers()["trash-purge"]
    ran = 0
    while True:
        async with app.state.sessionmaker() as db:
            jobs = await queue.claim(
                db,
                worker_id="test",
                stages=["trash-purge"],
                now=datetime.now(UTC) + timedelta(days=1),
                batch=1,
            )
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


async def photo_objects(store: TestStore) -> list[str]:
    """Everything but the copies of the keys, which stay."""
    return [o.key async for o in store.list() if not o.key.startswith(("keys/", "meta/"))]


async def usage(api: httpx.AsyncClient) -> dict[str, Any]:
    r = await api.get("/api/storage/usage")
    assert r.status_code == 200, r.text
    return r.json()["library"]


async def test_usage_after_upload_trash_and_purge(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    empty = await usage(api)
    assert empty["totalBytes"] == 0 and empty["photos"] == 0 and empty["objects"] == 0

    data = payload(2 * PART + 17, seed=31)
    done = await upload_file(api, data)
    asset_id = done.json()["assetId"]
    async with app.state.sessionmaker() as db:
        stored = await db.scalar(select(StoredObject.bytes).where(StoredObject.role == "original"))
    assert stored is not None and stored > len(data)  # the ciphertext, a little larger
    after_upload = await usage(api)
    assert after_upload["originalBytes"] == stored and after_upload["derivativeBytes"] == 0
    assert after_upload["photos"] == 1 and after_upload["videos"] == 0
    assert after_upload["objects"] == 1 and after_upload["trashItems"] == 0

    r = await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    assert r.json() == {"count": 1}
    in_trash = await usage(api)
    assert in_trash["photos"] == 0 and in_trash["trashItems"] == 1
    assert in_trash["trashBytes"] == stored and in_trash["totalBytes"] == stored

    purged = await api.post("/api/trash/purge", json={"assetIds": [asset_id]})
    assert purged.status_code == 202
    assert await run_purge_jobs(app, store) == 1
    final = await usage(api)
    assert final["totalBytes"] == 0 and final["trashBytes"] == 0 and final["trashItems"] == 0
    assert final["objects"] == 0
    assert await photo_objects(store) == []  # the bucket really is empty
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Asset)) == 0

    # The same bytes can be uploaded again afterwards: a new asset.
    again = await upload_file(api, data)
    assert again.json()["duplicate"] is False and again.json()["assetId"] != asset_id


async def test_a_duplicate_upload_leaves_one_set_of_objects_to_purge(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 5, seed=32)
    first = await upload_file(api, data, declare=False)
    second = await upload_file(api, data, declare=False, name="copy.jpg")
    assert second.json()["duplicate"] is True
    asset_id = first.json()["assetId"]
    assert len([o async for o in store.list("o/")]) == 1  # the copy's object is already gone
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    await api.post("/api/trash/empty")
    await run_purge_jobs(app, store)
    assert await photo_objects(store) == []


async def test_the_orphan_sweep_leaves_an_open_upload_sessions_object_alone(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 9, seed=33)
    open_session = await start(api, data)
    row = await upload_row(app, open_session["id"])
    # An object under the session's key, old enough to be swept if nothing referred to it.
    await store.put(row.object_key, b"partial")
    old = datetime.now(UTC) - timedelta(days=10)
    held, info = store._objects[row.object_key]  # pyright: ignore[reportPrivateUsage]
    store._objects[row.object_key] = (held, dataclasses.replace(info, last_modified=old))

    async with app.state.sessionmaker() as db:
        report = await orphans.sweep_orphans(db, store, grace=timedelta(hours=48), dry_run=False)
    assert report.orphans == 0 and report.referenced == 1
    assert store.has(row.object_key)

    # Once the session is finished and cleaned up, the key is no longer protected.
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(type(row)).where(type(row).id == row.id).values(cleaned_at=datetime.now(UTC))
        )
        await db.commit()
    async with app.state.sessionmaker() as db:
        report = await orphans.sweep_orphans(db, store, grace=timedelta(hours=48), dry_run=False)
    assert report.deleted == 1 and not store.has(row.object_key)


async def test_an_upload_of_a_file_whose_asset_is_being_purged_fails_cleanly(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 11, seed=34)
    first = await upload_file(api, data)
    asset_id = first.json()["assetId"]
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})

    # In the trash the file still counts as a duplicate, as before.
    dup = await create(api, data, name="again.jpg")
    assert dup.status_code == 200 and dup.json()["duplicate"] is True

    await api.post("/api/trash/purge", json={"assetIds": [asset_id]})
    # Marked for purge, not yet deleted: the file is not "known" any more ...
    check = await api.post("/api/uploads/check", json={"sha256": [sha(data)]})
    assert check.json() == {"known": {}}
    # ... so a client uploads it, and completing it (the old row still holds the hash) fails
    # instead of attaching the new bytes to an asset that is about to disappear.
    upload = await start(api, data, name="again.jpg", declare=False)
    for n, chunk in enumerate((data[:PART], data[PART:]), start=1):
        response = await api.put(
            f"/api/uploads/{upload['id']}/parts/{n}",
            content=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
    failed = await complete(api, upload["id"])
    assert failed.status_code == 409 and error_code(failed) == "asset_being_deleted"
    assert not store.has((await upload_row(app, upload["id"])).object_key)  # cleaned up

    await run_purge_jobs(app, store)
    retry = await upload_file(api, data, name="again.jpg")  # after the purge it just works
    assert retry.json()["duplicate"] is False
