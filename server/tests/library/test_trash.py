"""The trash API against Postgres (OP-031): listing and days left, restore (pairs, albums, the
change feed), the purge request, who can read what, auto-purge timing and the storage meter."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset, bucket, run_stage, stock
from sqlalchemy import delete, func, select, update

from openphotos.backups.restores import note_restore
from openphotos.db.models import Asset, DbBackup, Job, Setting
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.keys.repo import S_RESTORES, S_TRASH_CONFIRMED, S_TRASH_HOLD
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import purge, trash, trash_hold
from openphotos.storage.ciphertext_cache import CiphertextCache
from openphotos.storage.errors import StorageUnavailable

T0 = datetime(2024, 5, 1, 9, 0, 0)


async def trash_ids(api: httpx.AsyncClient, *ids: uuid.UUID) -> None:
    r = await api.post("/api/assets/trash", json={"assetIds": [str(i) for i in ids]})
    assert r.status_code == 200, r.text


async def set_trashed(app: FastAPI, asset_id: uuid.UUID, ago: timedelta) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(Asset).where(Asset.id == asset_id).values(trashed_at=datetime.now(UTC) - ago)
        )
        await db.commit()


async def trash_list(api: httpx.AsyncClient, **params: str | int) -> dict[str, object]:
    r = await api.get("/api/trash", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def pair(app: FastAPI, lib: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    jpeg = await add_asset(app, lib, taken=T0, file_name="DSC_1.JPG", roles=("original",))
    raw = await add_asset(
        app,
        lib,
        taken=T0,
        file_name="DSC_1.NEF",
        is_raw=True,
        paired_with=jpeg,
        roles=("original",),
    )
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    return jpeg, raw


# --- Listing ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_listing_is_newest_trashed_first_with_days_left(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    new = await add_asset(app, lib, taken=T0)
    mid = await add_asset(app, lib, taken=T0 + timedelta(days=1))
    old = await add_asset(app, lib, taken=T0 + timedelta(days=2))
    live = await add_asset(app, lib, taken=T0 + timedelta(days=3))
    await trash_ids(api, new, mid, old)
    await set_trashed(app, new, timedelta(days=1))
    await set_trashed(app, mid, timedelta(days=10))
    await set_trashed(app, old, timedelta(days=29, hours=12))

    page = await trash_list(api)
    items = page["items"]
    assert isinstance(items, list)
    assert [i["id"] for i in items] == [str(new), str(mid), str(old)]
    assert [i["daysRemaining"] for i in items] == [29, 20, 1]
    assert page["total"] == 3 and page["retentionDays"] == 30 and page["nextCursor"] is None
    first = items[0]
    assert first["fileName"] == "IMG_0001.jpg" and first["trashedAt"].endswith(("Z", "+00:00"))
    purge_at = datetime.fromisoformat(first["purgeAt"])
    assert purge_at - datetime.fromisoformat(first["trashedAt"]) == timedelta(days=30)
    assert str(live) not in {i["id"] for i in items}


@pytest.mark.anyio
async def test_listing_pages_with_a_cursor_and_ties(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    made = [await add_asset(app, lib, taken=T0 + timedelta(minutes=i)) for i in range(5)]
    await trash_ids(api, *made)  # one statement: the same trashed_at, so the id breaks ties
    expected = [str(i) for i in sorted(made, reverse=True)]
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, str | int] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = await trash_list(api, **params)
        seen += [i["id"] for i in page["items"]]  # type: ignore[index, union-attr]
        cursor = page["nextCursor"]  # type: ignore[assignment]
        if cursor is None:
            break
    assert seen == expected
    bad = await api.get("/api/trash", params={"cursor": "nope"})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_cursor"


@pytest.mark.anyio
async def test_a_pair_is_one_item_naming_its_raw(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    jpeg, raw = await pair(app, who.library())
    await trash_ids(api, jpeg)
    page = await trash_list(api)
    (item,) = page["items"]  # type: ignore[misc]
    assert item["id"] == str(jpeg) and item["pair"]["id"] == str(raw)
    assert page["total"] == 1


@pytest.mark.anyio
async def test_the_trash_is_per_library(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    theirs = await add_asset(app, who.library("bob"), taken=T0)
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == theirs).values(trashed_at=func.now()))
        await db.commit()
    assert (await trash_list(api))["items"] == []
    restore = await api.post("/api/assets/restore", json={"assetIds": [str(theirs)]})
    assert restore.json() == {"count": 0}
    purge_it = await api.post("/api/trash/purge", json={"assetIds": [str(theirs)]})
    assert purge_it.status_code == 202 and purge_it.json() == {"count": 0}
    async with app.state.sessionmaker() as db:
        row = await db.get(Asset, theirs)
        assert row is not None and row.trashed_at is not None and row.purge_requested_at is None


# --- Restore ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_restore_brings_the_asset_back_and_tells_the_change_feed(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)
    other = await add_asset(app, lib, taken=T0 + timedelta(days=1))
    token = (await api.get("/api/library")).json()["syncToken"]
    await trash_ids(api, asset)
    gone = (await api.get("/api/changes", params={"since": token})).json()
    assert gone["removedAssets"] == [str(asset)]

    r = await api.post("/api/assets/restore", json={"assetIds": [str(asset), str(other)]})
    assert r.status_code == 200 and r.json() == {"count": 1}  # ``other`` was never trashed
    listing = (await api.get("/api/assets")).json()
    assert {row["id"] for row in listing["items"]} == {str(asset), str(other)}
    assert (await trash_list(api))["items"] == []

    back = (await api.get("/api/changes", params={"since": gone["next"]})).json()
    assert [row["id"] for row in back["assets"]] == [str(asset)]
    assert back["removedAssets"] == []
    assert back["assets"][0]["rev"] == 3  # created at 1, trashed 2, restored 3
    again = await api.post("/api/assets/restore", json={"assetIds": [str(asset)]})
    assert again.json() == {"count": 0}


@pytest.mark.anyio
async def test_restoring_either_file_of_a_pair_restores_both(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    jpeg, raw = await pair(app, who.library())
    await trash_ids(api, jpeg)
    r = await api.post("/api/assets/restore", json={"assetIds": [str(raw)]})  # the hidden file
    assert r.json() == {"count": 2}
    async with app.state.sessionmaker() as db:
        rows = list(await db.scalars(select(Asset.trashed_at).where(Asset.id.in_([jpeg, raw]))))
    assert rows == [None, None]
    listing = (await api.get("/api/assets")).json()["items"]
    assert [row["id"] for row in listing] == [str(jpeg)]


@pytest.mark.anyio
async def test_albums_lose_and_regain_trashed_assets(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    keep = await add_asset(app, lib, taken=T0)
    drop = await add_asset(app, lib, taken=T0 + timedelta(days=1))
    album = (
        await api.post("/api/albums", json={"name": "Trip", "assetIds": [str(keep), str(drop)]})
    ).json()
    assert album["count"] == 2
    token = (await api.get("/api/library")).json()["syncToken"]

    await trash_ids(api, drop)
    one = (await api.get(f"/api/albums/{album['id']}")).json()
    assert one["count"] == 1 and one["cover"]["assetId"] == str(keep)
    members = (await api.get("/api/assets", params={"album": album["id"]})).json()["items"]
    assert [row["id"] for row in members] == [str(keep)]
    feed = (await api.get("/api/changes", params={"since": token})).json()
    assert [a["id"] for a in feed["albums"]] == [album["id"]]  # the count reached the feed
    assert feed["albums"][0]["count"] == 1

    token = feed["next"]
    await api.post("/api/assets/restore", json={"assetIds": [str(drop)]})
    two = (await api.get(f"/api/albums/{album['id']}")).json()
    assert two["count"] == 2
    feed = (await api.get("/api/changes", params={"since": token})).json()
    assert [a["count"] for a in feed["albums"]] == [2]
    members = (await api.get("/api/assets", params={"album": album["id"]})).json()["items"]
    assert {row["id"] for row in members} == {str(keep), str(drop)}


# --- Purge request ----------------------------------------------------------------------------


async def pending_jobs(app: FastAPI) -> int:
    async with app.state.sessionmaker() as db:
        return int(
            await db.scalar(select(func.count()).select_from(Job).where(Job.stage == "trash-purge"))
            or 0
        )


@pytest.mark.anyio
async def test_purge_marks_only_trashed_assets_and_queues_one_job(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    doomed = await add_asset(app, lib, taken=T0, roles=("original", "thumb256"))
    live = await add_asset(app, lib, taken=T0 + timedelta(days=1), roles=("original",))
    await stock(app, doomed, live)
    await trash_ids(api, doomed)

    r = await api.post("/api/trash/purge", json={"assetIds": [str(doomed), str(live)]})
    assert r.status_code == 202 and r.json() == {"count": 1}  # the live photo is not touched
    again = await api.post("/api/trash/purge", json={"assetIds": [str(doomed)]})
    assert again.json() == {"count": 0}  # already marked
    assert await pending_jobs(app) == 1
    assert (await trash_list(api))["items"] == []  # leaves the list at once
    restore = await api.post("/api/assets/restore", json={"assetIds": [str(doomed)]})
    assert restore.json() == {"count": 0}  # and can no longer come back
    assert (await api.get(f"/api/assets/{doomed}")).status_code == 404
    assert (await api.get(f"/api/assets/{doomed}/original")).status_code == 404
    assert (await api.get(f"/api/assets/{live}")).status_code == 200
    assert len(await bucket(app.state.store)) == 3  # the job has not run yet

    assert await run_stage(app, "trash-purge") == 1
    assert len(await bucket(app.state.store)) == 1  # only the live photo's object is left
    async with app.state.sessionmaker() as db:
        assert await db.get(Asset, doomed) is None and await db.get(Asset, live) is not None


@pytest.mark.anyio
async def test_empty_purges_the_whole_trash_and_a_pair_with_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    jpeg, raw = await pair(app, lib)
    single = await add_asset(app, lib, taken=T0, roles=("original", "thumb256"))
    live = await add_asset(app, lib, taken=T0, roles=("original",))
    await stock(app, jpeg, raw, single, live)
    await trash_ids(api, jpeg, single)

    r = await api.post("/api/trash/empty")
    assert r.status_code == 202 and r.json() == {"count": 3}
    assert await run_stage(app, "trash-purge") == 1
    async with app.state.sessionmaker() as db:
        left = set(await db.scalars(select(Asset.id)))
    assert left == {live}
    assert len(await bucket(app.state.store)) == 1


@pytest.mark.anyio
async def test_purging_either_file_of_a_pair_takes_both(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    jpeg, raw = await pair(app, who.library())
    await stock(app, jpeg, raw)
    await trash_ids(api, jpeg)
    r = await api.post("/api/trash/purge", json={"assetIds": [str(raw)]})
    assert r.json() == {"count": 2}
    await run_stage(app, "trash-purge")
    assert await bucket(app.state.store) == []
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Asset)) == 0


@pytest.fixture
async def cache(app: FastAPI, tmp_path: Path) -> AsyncIterator[CiphertextCache]:
    cache = CiphertextCache(tmp_path / "cache")
    app.state.ciphertext_cache = cache
    yield cache


@pytest.mark.anyio
async def test_requesting_a_purge_evicts_the_derivatives_from_the_cache(
    app: FastAPI, who: Who, api: httpx.AsyncClient, cache: CiphertextCache
) -> None:
    lib = who.library()
    doomed = await add_asset(app, lib, taken=T0, roles=("original", "thumb256"))
    other = await add_asset(app, lib, taken=T0, roles=("thumb256",))
    doomed_keys = await stock(app, doomed)
    other_keys = await stock(app, other)
    store = app.state.store
    for key in [*doomed_keys, *other_keys]:
        await cache.read(key, 10, lambda key=key: store.get(key))
    assert all(key in cache for key in [*doomed_keys, *other_keys])

    await trash_ids(api, doomed)
    await api.post("/api/trash/purge", json={"assetIds": [str(doomed)]})
    assert not any(key in cache for key in doomed_keys)  # gone before the job has run
    assert all(key in cache for key in other_keys)


# --- Who can read a trashed asset -------------------------------------------------------------


@pytest.mark.anyio
async def test_only_the_owner_reads_a_trashed_asset(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    asset = await add_asset(app, who.library(), taken=T0, roles=("original", "thumb256"))
    await stock(app, asset)
    await trash_ids(api, asset)
    assert (await api.get(f"/api/assets/{asset}")).status_code == 200  # the Trash page opens it
    who.be("bob")
    assert (await api.get(f"/api/assets/{asset}")).status_code == 404
    assert (await api.get(f"/api/assets/{asset}/thumb")).status_code == 404


# --- Auto-purge -------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_expire_marks_what_is_older_than_the_retention_and_its_partner(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    now = datetime.now(UTC)
    old = await add_asset(app, lib, taken=T0)
    edge = await add_asset(app, lib, taken=T0)
    recent = await add_asset(app, lib, taken=T0)
    jpeg, raw = await pair(app, lib)
    await trash_ids(api, old, edge, recent, jpeg)
    await set_trashed(app, old, timedelta(days=30, minutes=1))
    await set_trashed(app, edge, timedelta(days=30) - timedelta(minutes=1))
    await set_trashed(app, recent, timedelta(days=2))
    await set_trashed(app, jpeg, timedelta(days=31))  # the RAW was trashed with it, a moment later

    async with app.state.sessionmaker() as db:
        marked = await trash.expire(db, lib, retention_days=30, now=now)
        await db.commit()
    assert set(marked) == {old, jpeg, raw}
    async with app.state.sessionmaker() as db:
        pending = set(
            await db.scalars(select(Asset.id).where(Asset.purge_requested_at.is_not(None)))
        )
    assert pending == {old, jpeg, raw}
    # A shorter retention reaches the edge case; the recent one needs 1 day.
    async with app.state.sessionmaker() as db:
        later = await trash.expire(db, lib, retention_days=29, now=now)
        assert set(later) == {edge}
        await db.commit()


@pytest.mark.anyio
async def test_the_sweep_and_purge_jobs_end_to_end(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    expired = await add_asset(app, lib, taken=T0, roles=("original", "thumb256"))
    fresh = await add_asset(app, lib, taken=T0, roles=("original",))
    await stock(app, expired, fresh)
    await trash_ids(api, expired, fresh)
    await set_trashed(app, expired, timedelta(days=45))
    async with app.state.sessionmaker() as db:
        await queue.enqueue(db, library_id=lib, stage="trash-sweep")
        await db.commit()

    assert await run_stage(app, "trash-sweep") == 1
    assert await run_stage(app, "trash-purge") == 1
    async with app.state.sessionmaker() as db:
        left = set(await db.scalars(select(Asset.id)))
        assert await purge.pending_count(db, lib) == 0
    assert left == {fresh}
    assert len(await bucket(app.state.store)) == 1
    assert [i["id"] for i in (await trash_list(api))["items"]] == [str(fresh)]  # type: ignore[union-attr]


# --- A database that was put back to an older copy ---------------------------------------------


async def put_backup(app: FastAPI, ago: timedelta, *, recorded: bool = False) -> uuid.UUID:
    """A backup in the bucket. Without its row, a later state of the database made it."""
    ms = int((datetime.now(UTC) - ago).timestamp() * 1000)
    ident = uuid.UUID(bytes=ms.to_bytes(6) + uuid7().bytes[6:])
    await app.state.store.put(f"backups/{ident}", b"dump")
    if recorded:
        async with app.state.sessionmaker() as db:
            header = b"\0" * 108
            row = DbBackup(id=ident, key=f"backups/{ident}", bytes=4, plaintext_bytes=4)
            row.crypto_header, row.kind = header, "daily"
            db.add(row)
            await db.commit()
    return ident


async def run_sweep(app: FastAPI, lib: uuid.UUID) -> bool:
    """One auto-purge. Whether it deleted anything."""
    async with app.state.sessionmaker() as db:
        before = await db.scalar(select(func.count()).select_from(Asset))
        await queue.enqueue(db, library_id=lib, stage="trash-sweep")
        await db.commit()
    assert await run_stage(app, "trash-sweep") == 1
    await run_stage(app, "trash-purge")
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(Asset)) != before


async def hold(app: FastAPI) -> trash_hold.Hold | None:
    async with app.state.sessionmaker() as db:
        return await trash_hold.current(db)


async def confirm(app: FastAPI, signs: tuple[str, ...]) -> bool:
    async with app.state.sessionmaker() as db:
        done = await trash_hold.confirm(db, signs, actor_id=None)
        await db.commit()
        return done


@pytest.fixture
async def settled(app: FastAPI) -> AsyncIterator[None]:
    yield
    async with app.state.sessionmaker() as db:
        names = (S_TRASH_HOLD, S_TRASH_CONFIRMED, S_RESTORES)
        await db.execute(delete(Setting).where(Setting.key.in_(names)))
        await db.execute(delete(DbBackup))
        await db.commit()


@pytest.mark.anyio
async def test_nothing_is_purged_after_an_older_copy_until_the_owner_says_so(
    app: FastAPI, who: Who, api: httpx.AsyncClient, settled: None
) -> None:
    lib = who.library()
    back = await add_asset(app, lib, taken=T0)  # was taken out of the trash after that copy
    await stock(app, back)
    await trash_ids(api, back)
    await set_trashed(app, back, timedelta(days=31))
    await put_backup(app, timedelta(days=4), recorded=True)
    first = await put_backup(app, timedelta(days=2))

    assert not await run_sweep(app, lib)
    held = await hold(app)
    assert held is not None and held.signs == (f"backup:{first}",)
    assert held.set_back_to is not None
    assert (datetime.now(UTC) - held.set_back_to).days == 4
    assert [i["id"] for i in (await trash_list(api))["items"]] == [str(back)]  # type: ignore[union-attr]

    # Another one turns up: the owner has not seen it, so their answer does not count.
    second = await put_backup(app, timedelta(days=1))
    assert not await run_sweep(app, lib)
    assert not await confirm(app, held.signs)
    again = await hold(app)
    assert again is not None and again.since == held.since
    assert set(again.signs) == {f"backup:{first}", f"backup:{second}"}

    assert await confirm(app, again.signs)
    assert await hold(app) is None
    assert await run_sweep(app, lib)
    assert await hold(app) is None  # confirmed once is enough


@pytest.mark.anyio
async def test_what_a_person_deletes_is_deleted_while_the_trash_is_held(
    app: FastAPI, who: Who, api: httpx.AsyncClient, settled: None
) -> None:
    lib = who.library()
    chosen, other = [await add_asset(app, lib, taken=T0) for _ in range(2)]
    await stock(app, chosen, other)
    await trash_ids(api, chosen, other)
    for asset in (chosen, other):
        await set_trashed(app, asset, timedelta(days=31))
    await put_backup(app, timedelta(days=2))
    assert not await run_sweep(app, lib)
    r = await api.post("/api/trash/purge", json={"assetIds": [str(chosen)]})
    assert r.status_code == 202
    await run_stage(app, "trash-purge")
    assert [i["id"] for i in (await trash_list(api))["items"]] == [str(other)]  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_a_restore_of_ours_holds_the_trash_too(
    app: FastAPI, who: Who, api: httpx.AsyncClient, settled: None
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)
    await stock(app, asset)
    await trash_ids(api, asset)
    await set_trashed(app, asset, timedelta(days=31))
    async with app.state.sessionmaker() as db:
        await note_restore(SqlKeyRepository(db), await put_backup(app, timedelta(days=3)))
        await db.commit()
    assert not await run_sweep(app, lib)
    held = await hold(app)
    assert held is not None and await confirm(app, held.signs)
    assert await run_sweep(app, lib)


@pytest.mark.anyio
async def test_a_backup_that_is_being_made_only_puts_the_purge_off(
    app: FastAPI, who: Who, api: httpx.AsyncClient, settled: None
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)
    await stock(app, asset)
    await trash_ids(api, asset)
    await set_trashed(app, asset, timedelta(days=31))
    ident = await put_backup(app, timedelta(minutes=5))
    assert not await run_sweep(app, lib)
    assert await hold(app) is None  # nothing to tell the owner
    await app.state.store.delete([f"backups/{ident}"])
    assert await run_sweep(app, lib)


@pytest.mark.anyio
async def test_without_a_list_of_the_backups_nothing_is_purged(
    app: FastAPI, who: Who, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, settled: None
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)
    await trash_ids(api, asset)
    listed = 0

    def no_list(*_: object, **__: object) -> None:
        nonlocal listed
        listed += 1
        raise StorageUnavailable("no answer")

    monkeypatch.setattr(app.state.store, "list", no_list)
    assert not await run_sweep(app, lib)
    assert listed == 0  # nothing has expired: the bucket is not asked
    await set_trashed(app, asset, timedelta(days=31))
    with pytest.raises(StorageUnavailable):
        await run_sweep(app, lib)
    async with app.state.sessionmaker() as db:
        assert await purge.pending_count(db, lib) == 0


# --- Storage meter ----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_usage_follows_trash_and_purge(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    photo = await add_asset(
        app, lib, taken=T0, roles=("original", "thumb256", "thumb_s", "preview2048")
    )
    video = await add_asset(
        app, lib, taken=T0, kind="video", mime="video/mp4", roles=("original", "poster")
    )
    await add_asset(app, who.library("bob"), taken=T0, roles=("original",))

    def mine(body: dict[str, dict[str, int]]) -> dict[str, int]:
        return body["library"]

    r = await api.get("/api/storage/usage")
    assert r.status_code == 200
    body = r.json()
    assert body["server"] is None  # a member gets no server total
    assert mine(body) == {
        "originalBytes": 200,
        "derivativeBytes": 400,
        "totalBytes": 600,
        "photos": 1,
        "videos": 1,
        "trashItems": 0,
        "trashBytes": 0,
        "objects": 6,
    }

    await trash_ids(api, photo)
    after = mine((await api.get("/api/storage/usage")).json())
    assert after["trashItems"] == 1 and after["trashBytes"] == 400 and after["photos"] == 0
    assert after["totalBytes"] == 600  # still in the bucket

    await api.post("/api/trash/empty")
    await stock(app, photo, video)
    await run_stage(app, "trash-purge")
    final = mine((await api.get("/api/storage/usage")).json())
    assert final["totalBytes"] == 200 and final["objects"] == 2
    assert final["trashItems"] == 0 and final["trashBytes"] == 0 and final["videos"] == 1


@pytest.mark.anyio
async def test_owners_and_admins_get_the_server_total(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    await add_asset(app, who.library(), taken=T0, roles=("original", "thumb256"))
    await add_asset(app, who.library("bob"), taken=T0, roles=("original",))
    for role in ("owner", "admin"):
        who.role = role
        body = (await api.get("/api/storage/usage")).json()
        assert body["library"]["totalBytes"] == 200
        assert body["server"]["totalBytes"] == 300 and body["server"]["libraries"] == 2
        assert body["server"]["photos"] == 2
    who.role = "member"
    assert (await api.get("/api/storage/usage")).json()["server"] is None
