"""The database is put back to an older copy by its host, for example by a restore in PlanetScale.
OpenPhotos is not told. Photos uploaded after that copy are in the bucket, no row names them, and
the bucket may have their only copy: no clean-up may delete them."""

import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from sqlalchemy import func, select
from uploadkit import PART, TestStore, complete, payload, send_all, start, upload_file, upload_row

from openphotos.db.models import Asset, Base
from openphotos.library import orphans
from openphotos.uploads import service

pytestmark = pytest.mark.anyio

COPY = "older_copy"


class OlderCopy:
    """All tables as they are now, to be put back later without a word to OpenPhotos."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._run(self._take)

    def _run(self, step: Callable[[sa.Connection], None]) -> None:
        engine = sa.create_engine(self._url)
        try:
            with engine.begin() as conn:
                step(conn)
        finally:
            engine.dispose()

    def _take(self, conn: sa.Connection) -> None:
        conn.execute(sa.text(f"DROP SCHEMA IF EXISTS {COPY} CASCADE"))
        conn.execute(sa.text(f"CREATE SCHEMA {COPY}"))
        for table in Base.metadata.sorted_tables:
            name = table.name
            conn.execute(sa.text(f'CREATE TABLE {COPY}."{name}" AS TABLE public."{name}"'))

    def put_back(self) -> None:
        self._run(self._put_back)

    def _put_back(self, conn: sa.Connection) -> None:
        names = [table.name for table in Base.metadata.sorted_tables]
        # As pg_restore does it: no triggers, and the tables in any order.
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        conn.execute(sa.text("TRUNCATE " + ", ".join(f'"{n}"' for n in names) + " CASCADE"))
        stored = sa.text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
            "AND table_name = :name AND is_generated = 'NEVER'"
        )
        for name in names:
            columns = ", ".join(f'"{c}"' for c in conn.scalars(stored, {"name": name}))
            into = f'INSERT INTO "{name}" ({columns}) OVERRIDING SYSTEM VALUE '
            conn.execute(sa.text(f'{into} SELECT {columns} FROM {COPY}."{name}"'))  # noqa: S608
        conn.execute(sa.text(f"DROP SCHEMA {COPY} CASCADE"))


def age(store: TestStore, key: str, *, days: float) -> None:
    data, info = store._objects[key]  # pyright: ignore[reportPrivateUsage]
    old = dataclasses.replace(info, last_modified=datetime.now(UTC) - timedelta(days=days))
    store._objects[key] = (data, old)  # pyright: ignore[reportPrivateUsage]


async def originals(store: TestStore) -> set[str]:
    return {o.key async for o in store.list("o/")}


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
