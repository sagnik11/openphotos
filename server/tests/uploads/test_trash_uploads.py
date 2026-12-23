"""Trash, purge and the storage meter against real uploads (OP-031): the numbers after an upload,
after moving it to the trash and after the purge; the orphan sweep next to upload sessions; and
adding a file again that is in the trash or being purged."""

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

from openphotos.db.models import Asset, Job, StoredObject
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers
from openphotos.library import orphans
from openphotos.uploads import service
from openphotos.uploads.runtime import UploadRuntime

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
            await ctx.settle(committed=True)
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

    # Once the session is finished and cleaned up, it counts as an original without a row.
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(type(row)).where(type(row).id == row.id).values(cleaned_at=datetime.now(UTC))
        )
        await db.commit()
    async with app.state.sessionmaker() as db:
        report = await orphans.sweep_orphans(db, store, grace=timedelta(hours=48), dry_run=False)
    assert report.held == 1 and report.deleted == 0 and store.has(row.object_key)


async def in_library(api: httpx.AsyncClient) -> tuple[int, int]:
    """Photos in the library, items in the trash."""
    trash = await api.get("/api/trash")
    assert trash.status_code == 200, trash.text
    return (await usage(api))["photos"], trash.json()["total"]


async def test_adding_a_trashed_file_again_takes_it_out_of_the_trash(
    api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 11, seed=35)
    asset_id = (await upload_file(api, data)).json()["assetId"]
    objects = await photo_objects(store)
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    assert await in_library(api) == (0, 1)

    # The client asks first. "Known" would end there and leave the photo in the trash.
    check = await api.post("/api/uploads/check", json={"sha256": [sha(data)]})
    assert check.json() == {"known": {}}
    assert await in_library(api) == (0, 1)  # asking changes nothing

    again = await create(api, data, name="again.jpg")
    assert again.status_code == 200, again.text
    assert again.json() == {
        "duplicate": True,
        "restored": True,
        "assetId": asset_id,
        "upload": None,
    }
    assert await in_library(api) == (1, 0)
    assert await photo_objects(store) == objects  # nothing was stored twice


async def test_a_trashed_file_sent_without_its_hash_also_comes_back(
    api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 11, seed=36)
    asset_id = (await upload_file(api, data)).json()["assetId"]
    objects = await photo_objects(store)
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})

    upload = await start(api, data, name="again.jpg", declare=False)
    for n, chunk in enumerate((data[:PART], data[PART:]), start=1):
        response = await api.put(
            f"/api/uploads/{upload['id']}/parts/{n}",
            content=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
    done = await complete(api, upload["id"])
    assert done.status_code == 200, done.text
    assert done.json()["duplicate"] is True and done.json()["assetId"] == asset_id
    assert done.json()["restored"] is True
    assert await in_library(api) == (1, 0)
    assert await photo_objects(store) == objects  # the second copy was removed


async def test_an_upload_of_a_file_whose_asset_is_being_purged_waits_for_the_purge(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 11, seed=34)
    first = await upload_file(api, data)
    asset_id = first.json()["assetId"]
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    await api.post("/api/trash/purge", json={"assetIds": [asset_id]})
    # Marked for purge, not yet deleted: the file is not "known" any more ...
    check = await api.post("/api/uploads/check", json={"sha256": [sha(data)]})
    assert check.json() == {"known": {}}
    # ... a client that says which file it has is asked to wait before it sends a byte ...
    wait = await create(api, data, name="again.jpg")
    assert wait.status_code == 503 and error_code(wait) == "asset_being_deleted"
    assert int(wait.headers["Retry-After"]) > 0
    # ... and when another one just sends it, completing it (the old row still holds the hash)
    # is refused instead of attaching the new bytes to an asset that is about to disappear.
    upload = await start(api, data, name="again.jpg", declare=False)
    for n, chunk in enumerate((data[:PART], data[PART:]), start=1):
        response = await api.put(
            f"/api/uploads/{upload['id']}/parts/{n}",
            content=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
    failed = await complete(api, upload["id"])
    assert failed.status_code == 503 and error_code(failed) == "asset_being_deleted"
    assert int(failed.headers["Retry-After"]) > 0
    row = await upload_row(app, upload["id"])
    assert row.state == "uploading" and store.has(row.object_key)  # nothing is sent again

    await run_purge_jobs(app, store)
    retry = await complete(api, upload["id"])  # the same session: after the purge it just works
    assert retry.status_code == 200, retry.text
    assert retry.json()["duplicate"] is False and retry.json()["assetId"] != asset_id
    assert store.has(row.object_key)


async def test_a_large_upload_waits_for_the_purge_without_being_read_again(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.state.settings.upload_inline_verify_max_bytes = 0
    data = payload(PART + 11, seed=37)
    asset_id = (await upload_file(api, data)).json()["assetId"]
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    await api.post("/api/trash/purge", json={"assetIds": [asset_id]})
    upload = await start(api, data, name="again.jpg", declare=False)
    for n, chunk in enumerate((data[:PART], data[PART:]), start=1):
        response = await api.put(
            f"/api/uploads/{upload['id']}/parts/{n}",
            content=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
    app.state.uploads = UploadRuntime(app.state.settings)  # the running hash is gone
    assert (await complete(api, upload["id"])).status_code == 202
    row = await upload_row(app, upload["id"])

    reads: list[int] = []
    real = service.plaintext_sha256

    async def counted(*args: Any) -> str:
        reads.append(1)
        return await real(*args)

    monkeypatch.setattr(service, "plaintext_sha256", counted)

    async def verify() -> service.Outcome | None:
        async with app.state.sessionmaker() as db:
            return await service.verify(
                db, keyring=app.state.keyring, store=store, upload_id=row.id
            )

    assert await verify() is None
    assert (await upload_row(app, upload["id"])).state == "verifying"
    async with app.state.sessionmaker() as db:
        jobs = await db.scalar(
            select(func.count()).select_from(Job).where(Job.stage == service.STAGE_VERIFY)
        )
    assert jobs == 2  # the one from the completion, and one for later

    await run_purge_jobs(app, store)
    outcome = await verify()
    assert outcome is not None and outcome.state == "complete" and not outcome.duplicate
    assert reads == [1]
    assert store.has(row.object_key)
