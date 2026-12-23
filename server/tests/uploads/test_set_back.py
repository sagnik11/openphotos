"""The database is put back to an older copy by its host, for example by a restore in PlanetScale.
OpenPhotos is not told. Photos uploaded after that copy are in the bucket, no row names them, and
the bucket may have their only copy: no clean-up may delete them."""

from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from uploadkit import (
    PART,
    OlderCopy,
    TestStore,
    age,
    complete,
    originals,
    payload,
    send_all,
    start,
    upload_file,
    upload_row,
)

from openphotos.db.models import Asset
from openphotos.library import orphans
from openphotos.uploads import service

pytestmark = pytest.mark.anyio


async def assets(app: FastAPI) -> int:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(Asset)) or 0


async def sweep(app: FastAPI, store: TestStore) -> orphans.OrphanReport:
    async with app.state.sessionmaker() as db:
        return await orphans.sweep_orphans(db, store, grace=timedelta(hours=48), dry_run=False)


async def test_the_sweep_keeps_photos_uploaded_after_the_older_copy(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, migrated_url: str
) -> None:
    assert (await upload_file(api, payload(PART + 1, seed=1))).status_code == 200
    known = await originals(store)
    older = OlderCopy(migrated_url)
    assert (await upload_file(api, payload(2 * PART + 3, seed=2))).status_code == 200
    (later,) = await originals(store) - known
    older.put_back()
    assert await assets(app) == 1  # the second photo is in the bucket only

    for key in (*known, later):
        age(store, key, days=400)  # nobody noticed for a year
    report = await sweep(app, store)
    assert await originals(store) == known | {later}
    assert (report.held, report.deleted) == (1, 0)


@pytest.mark.parametrize("ending", ["expired", "aborted"])
async def test_an_upload_that_was_finished_after_the_older_copy_keeps_its_file(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, migrated_url: str, ending: str
) -> None:
    """The older copy says that the upload is still going on."""
    data = payload(PART + 7, seed=3)
    upload = await start(api, data)
    await send_all(api, upload["id"], data)
    older = OlderCopy(migrated_url)
    assert (await complete(api, upload["id"])).status_code == 200
    older.put_back()
    row = await upload_row(app, upload["id"])
    assert row.state == "uploading" and await assets(app) == 0

    if ending == "aborted":
        assert (await api.delete(f"/api/uploads/{upload['id']}")).status_code == 204
    else:
        later = row.expires_at + timedelta(hours=1)
        async with app.state.sessionmaker() as db:
            assert (await service.sweep(db, store, row.library_id, now=later)).expired == 1
    row = await upload_row(app, upload["id"])
    assert row.state == ending and row.cleaned_at is not None
    assert store.has(row.object_key)
    age(store, row.object_key, days=400)
    await sweep(app, store)
    assert store.has(row.object_key)


async def test_a_second_copy_is_deleted_only_while_the_first_is_there(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    """The row of a photo can come back with an older copy although its file was purged since."""
    data = payload(PART + 5, seed=4)
    assert (await upload_file(api, data)).status_code == 200
    (first,) = await originals(store)
    upload = await start(api, data, declare=False, name="again.jpg")
    await send_all(api, upload["id"], data)
    await store.delete([first])
    assert (await complete(api, upload["id"])).json()["duplicate"] is True
    row = await upload_row(app, upload["id"])
    assert row.cleaned_at is not None and store.has(row.object_key)
