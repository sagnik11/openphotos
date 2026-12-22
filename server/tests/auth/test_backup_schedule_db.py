"""The daily backup, from the worker's job to a working server on an empty database.

Real Postgres, ``pg_dump`` and ``pg_restore``. The restore uses what the owner still has after
losing the server: the bucket and the recovery kit.
"""

import asyncio
import os
import re
import shlex
import subprocess
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
import sqlalchemy as sa
from botocore.config import Config as BotoConfig
from sitekit import Site, originals, photo

from openphotos import cli
from openphotos.api.keygate import run_key_checks
from openphotos.backups.pg import PgTools
from openphotos.jobs.periodic import next_due, schedule_due
from openphotos.jobs.registry import PermanentError, load_handlers
from openphotos.jobs.runner import Asleep, Worker
from openphotos.jobs.stages import STAGE_BACKUP, STAGE_KEY_COPIES, STAGE_TRASH_SWEEP
from openphotos.keys.repo import S_BACKUP_LAST_SUCCESS, utcnow
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library.orphans import sweep_orphans
from openphotos.storage import StorageUnavailable
from openphotos.uploads import service as uploads
from pgkit import Databases

pytestmark = pytest.mark.anyio

HOUR = timedelta(minutes=61)


async def health(site: Site) -> dict[str, object]:
    status = await site.call("GET", "/api/admin/keys")
    assert status.status_code == 200, status.text
    return status.json()["backup"]


async def last_success(site: Site, *, ago: timedelta) -> None:
    async with site.apps[0].state.sessionmaker() as db:
        repo = SqlKeyRepository(db)
        await repo.set_setting(S_BACKUP_LAST_SUCCESS, (utcnow() - ago).isoformat())
        await repo.commit()


async def downloads(site: Site, people: list[str], ids: list[uuid.UUID]) -> set[bytes]:
    """Every original these people can open through the API."""
    found: set[bytes] = set()
    for who in people:
        for asset_id in ids:
            answer = await site.call("GET", f"/api/assets/{asset_id}/original", who)
            assert answer.status_code in (200, 404), answer.text
            if answer.status_code == 200:
                found.add(answer.content)
    return found


async def test_a_scheduled_backup_brings_the_server_back(
    site: Site,
    pg_tools: PgTools,
    databases: Databases,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await site.wizard()
    member = site.seed.session(site.seed.user("member"))
    files = {photo(20), photo(21), photo(22)}
    for who, n in ((site.owner, 20), (site.owner, 21), (member, 22)):
        await site.upload(who, photo(n))
    open_upload = (await site.begin(site.owner, photo(26))).json()["upload"]["id"]
    await site.send(site.owner, open_upload, photo(26))
    assert (await health(site))["state"] == "none"
    await site.run_periodic(STAGE_BACKUP, after=timedelta(0))
    assert (await health(site))["state"] == "ok"
    # The day goes on: one more photo, and one whose upload was under way during the backup.
    late, under_way = photo(25), photo(26)
    await site.upload(site.owner, late)
    path = f"/api/uploads/{open_upload}/complete"
    assert (await site.call("POST", path)).status_code in (200, 202)
    (backup,) = site.bucket.names("backups/")
    assert site.bucket.data(backup)[:4] == b"OPHE"

    # The server is gone. An empty database, the bucket and the kit are left.
    target = databases.empty()
    url_file, kit_file = tmp_path / "database-url", tmp_path / "kit"
    url_file.write_text(target + "\n")
    kit_file.write_text(site.kit + "\n")
    kit_file.chmod(0o600)
    monkeypatch.setattr(cli, "create_store", lambda _settings: site.bucket)
    lost = site.settings.model_copy(update={"database_url": "postgresql+psycopg://gone.invalid/x"})
    done = await cli.backup_restore(
        lost, backup_id=None, database_url_file=url_file, key_file=kit_file
    )
    assert done == cli.EXIT_OK

    everything = files | {late, under_way}
    assert await originals(site.bucket, site.kit) == everything
    engine = sa.create_engine(target)
    with engine.connect() as conn:
        ids = list(conn.scalars(sa.text("SELECT id FROM assets")))
        names = set(conn.scalars(sa.text("SELECT email FROM users")))
    engine.dispose()
    assert len(ids) == 3 and len(names) == 2

    # A server on the restored database: the same people are signed in and open the same photos.
    restored = Site(
        site.settings.model_copy(update={"database_url": target}), site.seed, site.bucket
    )
    restored.kit, restored.owner = site.kit, site.owner
    restored.process()
    try:
        await run_key_checks(restored.apps[0])
        assert await downloads(restored, [site.owner, member], ids) == files
        assert (await restored.copies())["state"] == "ok"
        await restored.upload(member, photo(23))
        # The clean-up of the next weeks does not take the two photos this database lacks.
        later = utcnow() + timedelta(days=30)
        async with restored.apps[0].state.sessionmaker() as db:
            swept = await sweep_orphans(
                db, site.bucket, grace=timedelta(days=2), dry_run=False, now=later
            )
            library = await restored.library(site.owner)
            expired = await uploads.sweep(db, site.bucket, library, now=later)
        assert (swept.kept, swept.deleted) == (1, 0)  # the session still names the other
        assert (expired.expired, expired.failed) == (1, 0)
        assert await originals(site.bucket, site.kit) == everything | {photo(23)}
    finally:
        await restored.aclose()


async def test_once_a_day_however_late_the_worker_wakes(site: Site, pg_tools: PgTools) -> None:
    await site.library(site.owner)  # signed in, but no keys and no bucket yet: nothing to do
    await site.run_periodic(STAGE_BACKUP, after=timedelta(0))
    await site.wizard()

    async def backups_after(ago: timedelta | None) -> int:
        if ago is not None:
            await last_success(site, ago=ago)
        await site.run_periodic(STAGE_BACKUP, after=HOUR)
        return len(site.bucket.names("backups/"))

    assert await backups_after(None) == 1
    assert await backups_after(None) == 1
    assert await backups_after(timedelta(hours=22)) == 1
    assert await backups_after(timedelta(days=5)) == 2  # one, not one for each day it slept
    assert await backups_after(None) == 2
    # The newest one is not in the bucket any more: that is no backup.
    await site.bucket.delete([site.bucket.names("backups/")[-1]])
    assert await backups_after(None) == 2


@asynccontextmanager
async def sleepy_worker(site: Site) -> AsyncIterator[Worker]:
    """The worker process as on Cloudflare: started for a while, and asked to sleep when idle."""
    app, handlers = site.apps[0], load_handlers()
    worker = Worker(
        app.state.sessionmaker,
        site.settings,
        app.state.keyring,
        store_factory=lambda: site.bucket,
        registry={stage: handlers[stage] for stage in (STAGE_BACKUP, STAGE_KEY_COPIES)},
        poll_interval=0.05,
        reclaim_interval=0.1,
        grace=0.1,
        idle_sleep=timedelta(minutes=10),
        settle=0.1,
    )
    stop = asyncio.Event()
    running = asyncio.create_task(worker.run(stop))
    try:
        yield worker
    finally:
        stop.set()
        await asyncio.wait_for(running, 60)
        site.bucket.backups_may_end.set()


@asynccontextmanager
async def halfway(site: Site) -> AsyncIterator[Worker]:
    """A worker with a backup under way: part of the dump is on its way to the bucket."""
    site.bucket.backup_begun.clear()
    site.bucket.backups_may_end.clear()
    async with sleepy_worker(site) as worker:
        async with asyncio.timeout(60):
            await site.bucket.backup_begun.wait()
        yield worker


async def an_hour_later(site: Site, *, last_backup: timedelta) -> None:
    await last_success(site, ago=last_backup)
    async with site.apps[0].state.sessionmaker() as db:
        await db.execute(sa.text("UPDATE jobs SET updated_at = updated_at - interval '1 hour'"))
        await db.commit()


async def backup_job(site: Site) -> tuple[str, int]:
    async with site.apps[0].state.sessionmaker() as db:
        found = await db.execute(
            sa.text("SELECT status, attempts FROM jobs WHERE stage = :s"), {"s": STAGE_BACKUP}
        )
        status, attempts = found.one()
        return status, attempts


async def falls_asleep(worker: Worker) -> Asleep:
    async with asyncio.timeout(60):
        while True:
            answer = await worker.go_to_sleep()
            if isinstance(answer, Asleep):
                return answer
            await asyncio.sleep(0.02)


async def test_the_hourly_wake_up_of_a_sleeping_worker_makes_the_backup(
    site: Site, pg_tools: PgTools
) -> None:
    await site.wizard()
    async with sleepy_worker(site) as worker:
        asleep = await falls_asleep(worker)
    assert len(site.bucket.names("backups/")) == 1
    assert 3000 < asleep.wake_in <= 3600
    # The edge looks at the queue for the stages it is told, so it needs no list of its own. A
    # backup job left in the queue starts the worker at once.
    assert STAGE_BACKUP in asleep.stages and STAGE_BACKUP not in asleep.patient_stages

    # Awake again, and nothing is due: it goes back to sleep without a backup.
    await an_hour_later(site, last_backup=timedelta(hours=5))
    async with sleepy_worker(site) as worker:
        await falls_asleep(worker)
    assert len(site.bucket.names("backups/")) == 1

    # A day after the last one, it wakes for the backup. However often the platform asks, it does
    # not agree to sleep before the backup is in the bucket.
    await an_hour_later(site, last_backup=timedelta(hours=23, minutes=30))
    async with halfway(site) as worker:
        for _ in range(25):  # long past the time it settles
            assert worker.sleep_in() is None
            assert await worker.go_to_sleep() == "busy"
            await asyncio.sleep(0.02)
        assert len(site.bucket.names("backups/")) == 1
        site.bucket.backups_may_end.set()
        asleep = await falls_asleep(worker)
        assert len(site.bucket.names("backups/")) == 2
    assert await backup_job(site) == ("succeeded", 1)
    assert (await health(site))["state"] == "ok"
    assert 3000 < asleep.wake_in <= 3600


@pytest.mark.parametrize("killed", [False, True], ids=["stopped", "killed"])
async def test_a_backup_cut_off_by_a_deploy_does_not_count_and_is_made_again(
    site: Site, pg_tools: PgTools, killed: bool
) -> None:
    await site.wizard()
    await site.run_periodic(STAGE_BACKUP, after=timedelta(0))
    first = site.bucket.names("backups/")
    await an_hour_later(site, last_backup=timedelta(days=3))
    async with halfway(site) as worker:
        assert worker.sleep_in() is None
    # The container was told to stop, and the backup did not end within the grace period.
    assert site.bucket.names("backups/") == first
    assert (await health(site))["state"] == "overdue"  # the last good one is still the old one
    async with site.apps[0].state.sessionmaker() as db:
        assert len(await SqlKeyRepository(db).list_backups()) == 1
        if killed:  # without a chance to hand the job back: its lease runs out
            await db.rollback()
            await db.execute(
                sa.text(
                    "UPDATE jobs SET status = 'running', locked_by = 'gone', "
                    "lease_expires_at = now() - interval '1 second' WHERE stage = :s"
                ),
                {"s": STAGE_BACKUP},
            )
            await db.commit()

    async with sleepy_worker(site) as worker:
        await falls_asleep(worker)
    assert len(site.bucket.names("backups/")) == 2
    assert (await backup_job(site))[0] == "succeeded"
    assert (await health(site))["state"] == "ok"


async def test_a_long_backup_shares_the_next_wake_up(site: Site) -> None:
    settings, sessions = site.settings, site.apps[0].state.sessionmaker
    await site.library(site.owner)
    stages, now = [STAGE_BACKUP, STAGE_TRASH_SWEEP], utcnow()
    hour = timedelta(hours=1)
    async with sessions() as db:
        assert await schedule_due(db, settings, stages, now=now) == 2
        for stage, took in ((STAGE_TRASH_SWEEP, 0), (STAGE_BACKUP, 20)):
            await db.execute(
                sa.text("UPDATE jobs SET status = 'succeeded', updated_at = :t WHERE stage = :s"),
                {"t": now + timedelta(minutes=took), "s": stage},
            )
        await db.commit()
        asleep_at = now + timedelta(minutes=21)
        wake_at = await next_due(db, settings, stages, at_least=hour, now=asleep_at)
        assert wake_at == now + hour
        assert await schedule_due(db, settings, stages, now=wake_at) == 2


async def test_a_failure_shows_and_does_not_stop_uploads(
    site: Site, pg_tools: PgTools, tmp_path: Path
) -> None:
    await site.wizard()
    good = site.settings
    (tmp_path / "15").mkdir()
    (tmp_path / "15" / "pg_dump").write_text("")
    site.settings = good.model_copy(update={"pg_dump_path": f"{tmp_path}/{{major}}/pg_dump"})
    with pytest.raises(PermanentError):
        await site.run_periodic(STAGE_BACKUP, after=timedelta(0))
    state = await health(site)
    assert (state["state"], state["problem"]) == ("failing", "postgres_version_unsupported")
    assert "back up and restore PostgreSQL 15." in str(state["detail"])
    assert state["lastSuccessAt"] is None and state["failedAt"]

    site.settings = good
    site.bucket.backups_down = True
    with pytest.raises(StorageUnavailable):  # retried, then tried again at the next run
        await site.run_periodic(STAGE_BACKUP, after=HOUR)
    assert (await health(site))["problem"] == "storage_unavailable"
    assert site.bucket.names("backups/") == []
    await site.upload(site.owner, photo(24))
    site.bucket.backups_down = False

    await site.run_periodic(STAGE_BACKUP, after=HOUR)
    state = await health(site)
    assert (state["state"], state["problem"]) == ("ok", None)
    await last_success(site, ago=timedelta(days=3))
    assert (await health(site))["state"] == "overdue"


GUIDE = Path(__file__).parents[3] / "docs/deploy-cloudflare.md"


def documented_restore(values: dict[str, str]) -> tuple[str, list[list[str]]]:
    """``restore.env`` and the commands of the guide, with ``values`` for the placeholders."""
    section = GUIDE.read_text("utf-8").split("\n## 22. Backups and restore\n")[1]
    blocks = re.findall(r"^ {3}```(?:sh)?\n(.*?)^ {3}```$", section, re.S | re.M)
    lines = [line.strip().split("=", 1) for line in blocks[0].splitlines()]
    assert {name for name, value in lines if "<" in value or "..." in value} == set(values)
    env = "".join(f"{name}={values.get(name, value)}\n" for name, value in lines)
    return env, [shlex.split(block) for block in blocks[1:]]


@pytest.mark.skipif(
    "OPENPHOTOS_TEST_IMAGE" not in os.environ, reason="needs the server image and an S3 server"
)
async def test_the_restore_in_the_guide(
    site: Site, pg_tools: PgTools, databases: Databases, tmp_path: Path
) -> None:
    await site.wizard()
    await site.upload(site.owner, photo(30))
    await site.run_periodic(STAGE_BACKUP, after=timedelta(0))
    name, target = f"restore-{uuid.uuid4().hex[:12]}", databases.hosted()
    values = {
        "OPENPHOTOS_DATABASE_URL": target,
        "OPENPHOTOS_MASTER_KEY": site.kit,
        "OPENPHOTOS_STORAGE_S3_BUCKET": name,
        "OPENPHOTOS_STORAGE_S3_ENDPOINT_URL": os.environ["OPENPHOTOS_TEST_S3_ENDPOINT"],
        "OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID": os.environ["OPENPHOTOS_TEST_S3_ACCESS_KEY"],
        "OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY": os.environ["OPENPHOTOS_TEST_S3_SECRET_KEY"],
    }
    env, commands = documented_restore(values)
    (tmp_path / "restore.env").write_text(env)

    def fill_bucket() -> None:
        s3: Any = boto3.client(
            "s3",
            endpoint_url=values["OPENPHOTOS_STORAGE_S3_ENDPOINT_URL"],
            aws_access_key_id=values["OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID"],
            aws_secret_access_key=values["OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY"],
            region_name="us-east-1",
            config=BotoConfig(s3={"addressing_style": "path"}),
        )
        s3.create_bucket(Bucket=name)
        for key in site.bucket.names():
            s3.put_object(Bucket=name, Key=key, Body=site.bucket.data(key))

    def run(command: list[str]) -> str:
        assert command[:2] == ["docker", "run"] and "openphotos-server" in command
        image = os.environ["OPENPHOTOS_TEST_IMAGE"]
        rest = [image if part == "openphotos-server" else part for part in command[2:]]
        done = subprocess.run(  # noqa: S603 - the guide's own commands
            ["docker", "run", "--network", "host", *rest],  # noqa: S607
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert site.kit not in done.stdout + done.stderr
        return done.stdout

    await asyncio.to_thread(fill_bucket)
    listed, restored = [await asyncio.to_thread(run, command) for command in commands]
    (backup,) = site.bucket.names("backups/")
    assert backup.removeprefix("backups/") in listed
    assert "key status: ready" in restored
    engine = sa.create_engine(target)
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT count(*) FROM assets")) == 1
    engine.dispose()
