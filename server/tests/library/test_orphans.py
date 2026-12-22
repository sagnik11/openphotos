"""The orphan sweep, the recurring-job scheduler and the CLI command (OP-031)."""

import argparse
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset, age, bucket, run_stage, stock
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos import cli
from openphotos.config import Settings
from openphotos.db.models import Job, Setting
from openphotos.jobs import periodic, queue
from openphotos.keys.repo import S_RESTORES
from openphotos.library import orphans
from openphotos.storage import MemoryStore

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
async def test_only_old_unreferenced_objects_under_library_prefixes_are_deleted(
    app: FastAPI, who: Who
) -> None:
    store: MemoryStore = app.state.store
    asset = await add_asset(app, who.library(), roles=("original", "thumb256"))
    used = await stock(app, asset)
    for name in used:
        age(store, name, 10 * DAY)  # old, but a row has them
    orphan_o = await put_old(store, key("o"), 3 * DAY)
    orphan_d = await put_old(store, key("d"), 2 * DAY + 1)
    young = await put_old(store, key("d"), 23)  # under the 24 hour floor
    just_old = await put_old(store, key("o"), 25)
    others = [
        await put_old(store, n, 30 * DAY)
        for n in ("keys/lib/x/v1.json", "backups/b1", "meta/i.json")
    ]

    report = await sweep(app, grace_hours=48, dry_run=True)
    assert report.dry_run and report.deleted == 0
    assert report.scanned == len(used) + 4  # keys/, backups/ and meta/ are not listed
    assert report.referenced == len(used) and report.young == 2
    assert {o.key for o in report.sample} == {orphan_o, orphan_d}
    assert report.orphans == 2 and report.orphan_bytes == 2 * len(b"ciphertext")
    assert len(await bucket(store)) == len(used) + 4 + 3  # nothing was deleted

    report = await sweep(app, grace_hours=48, dry_run=False)
    assert report.deleted == 2
    assert sorted(await bucket(store)) == sorted([*used, young, just_old, *others])


@pytest.mark.anyio
async def test_the_grace_period_never_goes_below_24_hours(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    young = await put_old(store, key("o"), 5)
    old = await put_old(store, key("o"), 25)
    report = await sweep(app, grace_hours=0, dry_run=False)  # asks for no grace at all
    assert report.grace == timedelta(hours=24)
    assert report.deleted == 1
    assert await bucket(store) == [young] and old not in await bucket(store)


@pytest.mark.anyio
async def test_the_grace_period_follows_the_setting_above_24_hours(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    three_days = await put_old(store, key("o"), 3 * DAY)
    five_days = await put_old(store, key("o"), 5 * DAY)
    await sweep(app, grace_hours=4 * DAY, dry_run=False)
    assert await bucket(store) == [three_days] and five_days not in await bucket(store)


@pytest.mark.anyio
async def test_a_listing_of_several_pages_is_swept_whole(
    app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: MemoryStore = app.state.store
    names = [await put_old(store, key("o"), 3 * DAY) for _ in range(5)]
    monkeypatch.setattr(orphans, "PAGE", 2)
    report = await sweep(app, grace_hours=48, dry_run=False)
    assert report.deleted == len(names) and await bucket(store) == []


# --- The job ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_orphan_job_deletes_after_the_configured_grace(app: FastAPI, who: Who) -> None:
    store: MemoryStore = app.state.store
    app.state.settings.orphan_grace_hours = 72
    old = await put_old(store, key("o"), 4 * DAY)
    recent = await put_old(store, key("o"), 2 * DAY)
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
    await put_old(store, key("o"), 30 * DAY)
    between = await put_old(store, key("o"), 15 * DAY)
    await put_old(store, key("o"), 5 * DAY)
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
    orphan = await put_old(store, key("o"), 3 * DAY)

    @asynccontextmanager
    async def fake(_settings: Settings) -> AsyncIterator[tuple[AsyncSession, MemoryStore]]:
        async with app.state.sessionmaker() as db:
            yield db, store

    monkeypatch.setattr(cli, "_db_and_bucket", fake)
    settings = Settings(orphan_grace_hours=48)

    assert await cli.dispatch(parse(), settings) == 0
    out = capsys.readouterr().out
    assert f"would delete {orphan}" in out and "Dry run: nothing was deleted" in out
    assert await bucket(store) == [orphan]

    assert await cli.dispatch(parse("--no-dry-run"), settings) == 0
    out = capsys.readouterr().out
    assert f"deleted {orphan}" in out and "Deleted 1 object(s)." in out
    assert await bucket(store) == []
