"""The orphan sweep, the recurring-job scheduler and the CLI command (OP-031)."""

import argparse
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset, age, bucket, run_stage, stock
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos import cli
from openphotos.backups.restores import Restore, missed_backups, missed_times
from openphotos.config import Settings
from openphotos.db.models import DbBackup, Job, Setting
from openphotos.ids import uuid7
from openphotos.jobs import periodic, queue
from openphotos.keys.repo import S_HELD_FILES, S_RESTORES
from openphotos.library import orphans
from openphotos.storage import MemoryStore
from openphotos.storage.errors import StorageUnavailable

DAY = 24


def key(prefix: str = "d") -> str:
    ident = uuid.uuid4()
    return f"{prefix}/{ident.hex[-2:]}/{ident}"


async def put_old(store: MemoryStore, name: str, hours: float) -> str:
    await store.put(name, b"ciphertext")
    age(store, name, hours)
    return name


async def sweep(app: FastAPI, *, grace_hours: float, dry_run: bool) -> orphans.OrphanReport:
    async with app.state.sessionmaker() as db:
        return await orphans.sweep_orphans(
            db, app.state.store, grace=timedelta(hours=grace_hours), dry_run=dry_run
        )


@pytest.mark.anyio
async def test_only_old_unreferenced_derivatives_are_deleted(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    asset = await add_asset(app, who.library(), roles=("original", "thumb256"))
    used = await stock(app, asset)
    for name in used:
        age(store, name, 10 * DAY)  # old, but a row has them
    original = await put_old(store, key("o"), 400 * DAY)  # may be a photo: never deleted
    orphan_d = await put_old(store, key("d"), 2 * DAY + 1)
    young = await put_old(store, key("d"), 23)  # under the 24 hour floor
    just_old = await put_old(store, key("d"), 25)
    others = [
        await put_old(store, n, 30 * DAY)
        for n in ("keys/lib/x/v1.json", "backups/b1", "meta/i.json")
    ]

    report = await sweep(app, grace_hours=48, dry_run=True)
    assert report.dry_run and report.deleted == 0
    assert report.scanned == len(used) + 4  # keys/, backups/ and meta/ are not listed
    assert report.referenced == len(used) and report.young == 2
    assert [o.key for o in report.sample] == [orphan_d]
    assert report.orphans == 1 and report.orphan_bytes == len(b"ciphertext")
    assert (report.held, report.held_bytes) == (1, len(b"ciphertext"))
    assert len(await bucket(store)) == len(used) + 4 + 3  # nothing was deleted

    report = await sweep(app, grace_hours=48, dry_run=False)
    assert report.deleted == 1 and report.held == 1
    assert sorted(await bucket(store)) == sorted([*used, original, young, just_old, *others])


@pytest.mark.anyio
async def test_the_grace_period_never_goes_below_24_hours(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    young = await put_old(store, key("d"), 5)
    old = await put_old(store, key("d"), 25)
    report = await sweep(app, grace_hours=0, dry_run=False)  # asks for no grace at all
    assert report.grace == timedelta(hours=24)
    assert report.deleted == 1
    assert await bucket(store) == [young] and old not in await bucket(store)


@pytest.mark.anyio
async def test_the_grace_period_follows_the_setting_above_24_hours(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    three_days = await put_old(store, key("d"), 3 * DAY)
    five_days = await put_old(store, key("d"), 5 * DAY)
    await sweep(app, grace_hours=4 * DAY, dry_run=False)
    assert await bucket(store) == [three_days] and five_days not in await bucket(store)


@pytest.mark.anyio
async def test_a_listing_of_several_pages_is_swept_whole(
    app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: MemoryStore = app.state.store
    names = [await put_old(store, key("d"), 3 * DAY) for _ in range(5)]
    monkeypatch.setattr(orphans, "PAGE", 2)
    report = await sweep(app, grace_hours=48, dry_run=False)
    assert report.deleted == len(names) and await bucket(store) == []


# --- The job ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_orphan_job_deletes_after_the_configured_grace(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    app.state.settings.orphan_grace_hours = 72
    old = await put_old(store, key("d"), 4 * DAY)
    recent = await put_old(store, key("d"), 2 * DAY)
    async with app.state.sessionmaker() as db:
        await queue.enqueue(db, library_id=who.library(), stage="orphan-sweep")
        await db.commit()
    assert await run_stage(app, "orphan-sweep") == 1
    assert await bucket(store) == [recent] and old not in await bucket(store)


@pytest.mark.anyio
async def test_objects_from_between_a_backup_and_its_restore_are_kept(
    app: FastAPI, who: Who
) -> None:
    store: MemoryStore = app.state.store
    now = datetime.now(UTC)
    await put_old(store, key("d"), 30 * DAY)
    between = await put_old(store, key("d"), 15 * DAY)
    await put_old(store, key("d"), 5 * DAY)
    noted = {
        "backed_up_at": (now - timedelta(days=20)).isoformat(),
        "restored_at": (now - timedelta(days=10)).isoformat(),
    }
    async with app.state.sessionmaker() as db:
        await db.execute(insert(Setting).values(key=S_RESTORES, value=[noted]))
        await db.commit()
    try:
        report = await sweep(app, grace_hours=48, dry_run=False)
    finally:
        async with app.state.sessionmaker() as db:
            await db.execute(delete(Setting).where(Setting.key == S_RESTORES))
            await db.commit()
    assert (report.kept, report.deleted) == (1, 2)
    assert await bucket(store) == [between]


# --- A database that its host put back to an older copy ---------------------------------------


NOW = datetime(2030, 6, 30, tzinfo=UTC)


def backup_id(days_ago: float, now: datetime = NOW) -> uuid.UUID:
    ms = int((now - timedelta(days=days_ago)).timestamp() * 1000)
    return uuid.UUID(bytes=ms.to_bytes(6) + uuid7().bytes[6:])


def missed(recorded: list[float], in_bucket: list[float], noted: list[Restore] | None = None):
    ids = {d: backup_id(d) for d in {*recorded, *in_bucket}}
    known = [ids[d] for d in recorded]
    backups = missed_backups(known, [ids[d] for d in in_bucket], noted or [], NOW)
    found = missed_times(known, backups, NOW)
    return [((NOW - r.backed_up_at).days, (NOW - r.restored_at).days) for r in found]


def test_backups_that_only_the_bucket_has_show_the_time_the_database_missed() -> None:
    assert missed([3, 2, 1], [3, 2, 1]) == []
    assert missed([], []) == []
    assert missed([30, 3, 2], [3, 2]) == []  # one was pruned
    # Put back to between day 6 and day 5, a few days ago; daily backups went on since.
    assert missed([7, 6, 2, 1], [7, 6, 5, 4, 3, 2, 1]) == [(6, 2)]
    # No backup since: it was put back at some time until now.
    assert missed([7, 6], [7, 6, 5]) == [(6, 0)]
    # The copy is older than every backup, or those it knew are pruned by now.
    ((since, until),) = missed([1], [5, 1])
    assert since > 10_000 and until == 1
    # Twice.
    assert missed([9, 7, 5, 3], [9, 8, 7, 5, 4, 3]) == [(9, 7), (5, 3)]


def test_a_backup_in_progress_or_from_before_a_noted_restore_shows_nothing() -> None:
    assert missed([2, 1], [2, 1, 0.05]) == []
    noted = [Restore(NOW - timedelta(days=5), NOW - timedelta(days=3))]
    assert missed([7, 6, 2], [7, 6, 5, 4, 2], noted) == []


async def put_backup(app: FastAPI, days_ago: float, *, recorded: bool) -> str:
    ident = backup_id(days_ago, datetime.now(UTC))
    name = f"backups/{ident}"
    await app.state.store.put(name, b"dump")
    if recorded:
        async with app.state.sessionmaker() as db:
            db.add(
                DbBackup(
                    id=ident,
                    key=name,
                    bytes=4,
                    plaintext_bytes=4,
                    crypto_header=b"\0" * 108,
                    kind="daily",
                )
            )
            await db.commit()
    return name


@pytest.mark.anyio
async def test_derivatives_from_the_time_the_database_missed_are_kept(
    app: FastAPI, who: Who
) -> None:
    store: MemoryStore = app.state.store
    for days, recorded in ((20, True), (15, False), (10, True)):
        await put_backup(app, days, recorded=recorded)
    await put_old(store, key("d"), 30 * DAY)
    between = await put_old(store, key("d"), 16 * DAY)
    await put_old(store, key("d"), 5 * DAY)
    report = await sweep(app, grace_hours=48, dry_run=False)
    assert (report.kept, report.deleted) == (1, 2)
    assert await bucket(store, "d/") == [between]


@pytest.mark.anyio
@pytest.mark.parametrize("prefix", ["backups/", "o/"])
async def test_nothing_is_deleted_when_the_bucket_cannot_be_listed(
    app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    store: MemoryStore = app.state.store
    orphan = await put_old(store, key("d"), 30 * DAY)
    real = store.list_page

    async def list_page(wanted: str = "", **kwargs: Any) -> Any:
        if wanted == prefix:
            raise StorageUnavailable("no answer")
        return await real(wanted, **kwargs)

    monkeypatch.setattr(store, "list_page", list_page)
    with pytest.raises(StorageUnavailable):
        await sweep(app, grace_hours=48, dry_run=False)
    monkeypatch.undo()
    assert await bucket(store) == [orphan]


async def held_setting(app: FastAPI) -> dict[str, Any]:
    async with app.state.sessionmaker() as db:
        value = await db.scalar(select(Setting.value).where(Setting.key == S_HELD_FILES))
    assert isinstance(value, dict)
    return cast(dict[str, Any], value)


@pytest.mark.anyio
async def test_the_job_records_what_the_owner_should_see(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store

    async def run() -> dict[str, Any]:
        async with app.state.sessionmaker() as db:
            await queue.enqueue(db, library_id=who.library(), stage="orphan-sweep")
            await db.commit()
        assert await run_stage(app, "orphan-sweep") == 1
        return await held_setting(app)

    found = await run()
    assert (found["count"], found["from"], found["set_back"]) == (0, None, False)

    first = await put_old(store, key("o"), 9 * DAY)
    last = await put_old(store, key("o"), 5 * DAY)
    await put_backup(app, 12, recorded=True)
    await put_backup(app, 9, recorded=False)
    lost = await put_backup(app, 8, recorded=False)
    await put_backup(app, 6, recorded=True)  # of the older copy: it does not know the photos
    found = await run()
    assert (found["count"], found["bytes"]) == (2, 2 * len(b"ciphertext"))
    assert found["from"] < found["to"]
    assert found["set_back"] is True
    age_days = (datetime.now(UTC) - datetime.fromisoformat(found["set_back_to"])).days
    assert age_days == 12
    assert f"backups/{found['backup']}" == lost
    assert await bucket(store, "o/") == sorted([first, last])


# --- Recurring jobs ---------------------------------------------------------------------------


async def jobs(db: AsyncSession, stage: str) -> list[Job]:
    return list(await db.scalars(select(Job).where(Job.stage == stage).order_by(Job.created_at)))


@pytest.mark.anyio
async def test_the_scheduler_arms_each_stage_once_and_again_after_its_interval(
    app: FastAPI, who: Who
) -> None:
    settings = Settings(orphan_sweep_interval_hours=168)
    stages = {"trash-sweep", "orphan-sweep"}
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    async with app.state.sessionmaker() as db:
        assert await periodic.schedule_due(db, settings, stages, now=t0) == 3  # 2 libraries + 1
    async with app.state.sessionmaker() as db:
        assert await periodic.schedule_due(db, settings, stages, now=t0) == 0  # already queued
        sweeps = await jobs(db, "trash-sweep")
        assert {j.library_id for j in sweeps} == {who.library(), who.library("bob")}
        (orphan,) = await jobs(db, "orphan-sweep")
        assert orphan.library_id == who.library()  # the oldest library carries the row
        assert orphan.asset_id is None and all(j.status == "queued" for j in sweeps)

    # Run them all, then check nothing is armed early and everything is armed late.
    async with app.state.sessionmaker() as db:
        claimed = await queue.claim(db, worker_id="w", batch=10, now=t0)
        for job in claimed:
            await queue.complete(db, job.id, "w", now=t0)
        await db.commit()
    async with app.state.sessionmaker() as db:
        assert (
            await periodic.schedule_due(db, settings, stages, now=t0 + timedelta(minutes=59)) == 0
        )
    async with app.state.sessionmaker() as db:
        assert await periodic.schedule_due(db, settings, stages, now=t0 + timedelta(hours=2)) == 2
    async with app.state.sessionmaker() as db:
        assert await periodic.schedule_due(db, settings, stages, now=t0 + timedelta(days=8)) == 1
        assert len(await jobs(db, "trash-sweep")) == 2  # the same rows, re-armed
        assert len(await jobs(db, "orphan-sweep")) == 1
        assert await db.scalar(select(func.count()).select_from(Job)) == 3


@pytest.mark.anyio
async def test_the_scheduler_skips_stages_the_worker_cannot_run_or_the_operator_turned_off(
    app: FastAPI, who: Who
) -> None:
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    async with app.state.sessionmaker() as db:
        assert await periodic.schedule_due(db, Settings(), {"thumb"}, now=t0) == 0
    off = Settings(orphan_sweep_interval_hours=0)
    async with app.state.sessionmaker() as db:
        assert await periodic.schedule_due(db, off, {"trash-sweep", "orphan-sweep"}, now=t0) == 2
        assert await jobs(db, "orphan-sweep") == []


# --- The CLI ----------------------------------------------------------------------------------


def parse(*argv: str) -> argparse.Namespace:
    return cli.build_parser().parse_args(["storage", "sweep-orphans", *argv])


def test_the_cli_defaults_to_a_dry_run() -> None:
    assert parse().dry_run is True
    assert parse("--dry-run").dry_run is True
    assert parse("--no-dry-run").dry_run is False
    assert parse("--grace-hours", "72").grace_hours == 72


@pytest.mark.anyio
async def test_the_cli_reports_and_deletes_only_when_asked(
    app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store: MemoryStore = app.state.store
    orphan = await put_old(store, key("d"), 3 * DAY)
    original = await put_old(store, key("o"), 3 * DAY)

    @asynccontextmanager
    async def fake(_settings: Settings) -> AsyncIterator[tuple[AsyncSession, MemoryStore]]:
        async with app.state.sessionmaker() as db:
            yield db, store

    monkeypatch.setattr(cli, "_db_and_bucket", fake)
    settings = Settings(orphan_grace_hours=48)

    assert await cli.dispatch(parse(), settings) == 0
    out = capsys.readouterr().out
    assert f"would delete {orphan}" in out and "Dry run: nothing was deleted" in out
    assert original not in out and "kept 1 originals without a row" in out
    assert await bucket(store) == [orphan, original]

    assert await cli.dispatch(parse("--no-dry-run"), settings) == 0
    out = capsys.readouterr().out
    assert f"deleted {orphan}" in out and "Deleted 1 object(s)." in out
    assert await bucket(store) == [original]
