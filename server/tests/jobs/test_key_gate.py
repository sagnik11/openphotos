"""The worker and the instance's setup, against Postgres: it waits for ``ready`` keys, follows the
API's key changes without a restart, does not burn attempts on setup failures, and revives the
jobs that such failures killed before (e2e-stack run 50853228459: every upload stayed "preview
pending" because the worker started at ``kit_unconfirmed`` and never looked again)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import Response
from jobkit import SM, claim, enqueue, row, status_is, wait_until
from sqlalchemy import select, text

from openphotos.api import keys as keys_api
from openphotos.config import Settings
from openphotos.crypto.master import ENV_KEY_FILE
from openphotos.db.models import Library
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, StageSpec, load_handlers, register
from openphotos.jobs.runner import Worker, listen_dsn
from openphotos.jobs.stages import STAGE_ORPHAN_SWEEP, STAGE_TRASH_SWEEP
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import KIT_UNCONFIRMED, READY, Keyring, KeyStatus
from openphotos.keys.kit import kit_groups
from openphotos.keys.repo import KeyRepository
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.factory import StorageNotConfigured
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.runtime import StoreProvider

pytestmark = pytest.mark.anyio

KIT_ERROR = "KeyLifecycleError: Confirm the recovery kit to finish setup first."
FILE_ERROR = (
    "StorageConfigError: storage_provider=file is for tests and development only; "
    "configure s3 or gcs for production"
)


@pytest.fixture
def registry() -> dict[str, StageSpec]:
    return {}


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """The key file setting the API and the worker share (one host, two processes)."""
    return {ENV_KEY_FILE: str(tmp_path / "master.key")}


@pytest.fixture
async def owner_id(sessionmaker: SM, library_id: uuid.UUID) -> uuid.UUID:
    async with sessionmaker() as db:
        return (await db.scalars(select(Library.owner_id).where(Library.id == library_id))).one()


class Api:
    """The API process's side of key setup: its own keyring, the routes' own functions."""

    def __init__(self, sessionmaker: SM, env: dict[str, str], actor_id: uuid.UUID) -> None:
        self.sessionmaker = sessionmaker
        self.keyring = Keyring(env)
        self.actor_id = actor_id
        self.kit: keys_api.KitOut | None = None

    async def setup(self) -> None:
        async with self.sessionmaker() as db:
            repo = SqlKeyRepository(db)
            await self.keyring.check(repo)
            self.kit = await keys_api.setup_keys(self.actor_id, self.keyring, repo, Response())
        assert self.keyring.status.code == KIT_UNCONFIRMED

    async def confirm(self) -> None:
        assert self.kit is not None and self.kit.kit is not None
        groups = kit_groups(self.kit.kit)
        answers = [groups[n - 1] for n in self.kit.challenge.groups]
        async with self.sessionmaker() as db:
            out = await keys_api.confirm_kit(
                keys_api.ConfirmRequest(groups=answers),
                self.actor_id,
                self.keyring,
                SqlKeyRepository(db),
                None,
                Settings(),
            )
        assert out.status == READY


@pytest.fixture
def api(sessionmaker: SM, env: dict[str, str], owner_id: uuid.UUID) -> Api:
    return Api(sessionmaker, env, owner_id)


class CountingKeyring(Keyring):
    """Counts the worker's key checks."""

    checks = 0

    async def refresh(self, repo: KeyRepository, store: ObjectStore | None = None) -> KeyStatus:
        self.checks += 1
        return await super().refresh(repo, store)


def _worker(
    sessionmaker: SM, url: str, keyring: Keyring, registry: dict[str, StageSpec], **options: object
) -> Worker:
    settings = options.pop("settings", None) or Settings(database_url=url, log_format="console")
    defaults: dict[str, object] = {"poll_interval": 0.05, "reclaim_interval": 30.0}
    defaults.update(options)
    return Worker(
        sessionmaker,
        settings,  # type: ignore[arg-type]
        keyring,
        registry=registry,
        **defaults,  # type: ignore[arg-type]
    )


@asynccontextmanager
async def running(worker: Worker) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(task, 20)


def _register_key_stage(registry: dict[str, StageSpec], seen: list[uuid.UUID]) -> None:
    """A stage that needs the library key, like metadata, thumb and video."""

    @register("noop", version="1", registry=registry)
    async def needs_the_library_key(ctx: JobContext) -> None:
        await ctx.keyring.library_kek(SqlKeyRepository(ctx.session), ctx.job.library_id)
        seen.append(ctx.job.id)


async def _dead_job(sm: SM, library_id: uuid.UUID, error: str) -> uuid.UUID:
    """A dead job as the old worker left it: attempts used up, the error recorded."""
    job = await enqueue(sm, library_id, stage="noop", max_attempts=1)
    claimed = await claim(sm, worker="old-worker", stages=["noop"])
    assert [j.id for j in claimed] == [job.id]
    async with sm() as db:
        assert await queue.fail(db, job.id, "old-worker", error) == "dead"
        await db.commit()
    return job.id


async def test_worker_started_before_the_kit_is_confirmed_runs_jobs_once_it_is(
    sessionmaker: SM,
    migrated_url: str,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    api: Api,
) -> None:
    seen: list[uuid.UUID] = []
    _register_key_stage(registry, seen)
    await api.setup()  # the key exists, the kit is not confirmed yet: kit_unconfirmed
    killed = await _dead_job(sessionmaker, library_id, KIT_ERROR)  # what the old worker did
    jobs = [(await enqueue(sessionmaker, library_id, stage="noop")).id for _ in range(3)]

    # Both re-check intervals are a minute: only the API's notification can explain a fast start.
    worker = _worker(
        sessionmaker,
        migrated_url,
        Keyring(api.keyring.environ),
        registry,
        listen_url=listen_dsn(migrated_url),
        key_checks=True,
        key_recheck_interval=60.0,
        key_wait_interval=60.0,
    )
    async with running(worker):

        async def listening() -> bool:
            return worker.listening

        await wait_until(listening)
        await asyncio.sleep(0.5)
        # Master key loaded but setup not finished: nothing is claimed, nothing burns attempts.
        assert not worker.keys_ready
        for job_id in jobs:
            current = await row(sessionmaker, job_id)
            assert (current["status"], current["attempts"]) == ("queued", 0)
        assert (await row(sessionmaker, killed))["status"] == "dead"

        await api.confirm()  # POST /api/admin/keys/confirm's code: NOTIFY openphotos_keys

        for job_id in [*jobs, killed]:
            await wait_until(status_is(sessionmaker, job_id, "succeeded"), seconds=10)
        assert worker.keys_ready
    for job_id in jobs:
        assert (await row(sessionmaker, job_id))["attempts"] == 1
    assert sorted(seen) == sorted([*jobs, killed])


async def test_worker_stops_claiming_when_the_keys_leave_ready_and_resumes(
    sessionmaker: SM,
    migrated_url: str,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    api: Api,
) -> None:
    seen: list[uuid.UUID] = []
    _register_key_stage(registry, seen)
    await api.setup()
    await api.confirm()
    worker = _worker(
        sessionmaker,
        migrated_url,
        Keyring(api.keyring.environ),
        registry,
        listen_url=listen_dsn(migrated_url),
        key_checks=True,
        key_recheck_interval=60.0,
        key_wait_interval=60.0,
    )
    async with running(worker):

        async def ready() -> bool:
            return worker.keys_ready and worker.listening

        await wait_until(ready)
        # Undo the confirmation behind the worker's back and announce a key change.
        async with sessionmaker() as db:
            await db.execute(text("DELETE FROM settings WHERE key = 'crypto.kit_confirmed_at'"))
            await SqlKeyRepository(db).notify_changed("test")
            await db.commit()

        async def paused() -> bool:
            return not worker.keys_ready

        await wait_until(paused)
        job = await enqueue(sessionmaker, library_id, stage="noop")
        await asyncio.sleep(0.3)
        assert (await row(sessionmaker, job.id))["attempts"] == 0

        async with sessionmaker() as db:
            await SqlKeyRepository(db).set_setting("crypto.kit_confirmed_at", "2030-01-01")
            await SqlKeyRepository(db).notify_changed("test")
            await db.commit()
        await wait_until(status_is(sessionmaker, job.id, "succeeded"))
    assert seen == [job.id]


@pytest.mark.parametrize(
    ("make_error", "reason"),
    [
        (lambda: KeyLifecycleError("setup_incomplete", "Confirm the kit."), "keys_not_ready"),
        (lambda: KeyLifecycleError("master_key_changed", "Try again."), "keys_not_ready"),
        (lambda: StorageNotConfigured("no bucket is connected yet"), "storage_not_configured"),
    ],
)
async def test_a_setup_failure_puts_the_job_back_without_counting_the_attempt(
    sessionmaker: SM,
    migrated_url: str,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    make_error: Callable[[], Exception],
    reason: str,
) -> None:
    calls = 0

    @register("noop", version="1", registry=registry)
    async def not_set_up_yet(ctx: JobContext) -> None:
        nonlocal calls
        calls += 1
        raise make_error()

    job = await enqueue(sessionmaker, library_id, stage="noop", max_attempts=1)
    worker = _worker(
        sessionmaker, migrated_url, Keyring(), registry, defer_delay=timedelta(hours=1)
    )
    async with running(worker):

        async def failed_once() -> bool:
            return calls >= 1 and (await row(sessionmaker, job.id))["status"] == "queued"

        await wait_until(failed_once)
    current = await row(sessionmaker, job.id)
    # One attempt allowed, one failure: an ordinary error would have made the job dead.
    assert (current["status"], current["attempts"]) == ("queued", 0)
    assert current["error"].startswith(f"waiting ({reason}): ")
    assert current["run_after"] > queue.utcnow() + timedelta(minutes=50)
    assert current["locked_by"] is None


async def test_setup_failures_never_dead_letter_and_the_job_runs_when_setup_is_done(
    sessionmaker: SM, migrated_url: str, library_id: uuid.UUID, registry: dict[str, StageSpec]
) -> None:
    calls = 0

    @register("noop", version="1", registry=registry)
    async def ready_on_the_fourth_try(ctx: JobContext) -> None:
        nonlocal calls
        calls += 1
        if calls <= 3:
            raise KeyLifecycleError("setup_incomplete", "Confirm the recovery kit first.")

    job = await enqueue(sessionmaker, library_id, stage="noop", max_attempts=1)
    worker = _worker(
        sessionmaker, migrated_url, Keyring(), registry, defer_delay=timedelta(milliseconds=50)
    )
    async with running(worker):
        await wait_until(status_is(sessionmaker, job.id, "succeeded", "dead"))
    done = await row(sessionmaker, job.id)
    assert (done["status"], done["attempts"], calls) == ("succeeded", 1, 4)


async def test_a_key_error_in_a_job_makes_the_worker_check_the_keys_at_once(
    sessionmaker: SM,
    migrated_url: str,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    api: Api,
) -> None:
    await api.setup()
    await api.confirm()
    calls = 0

    @register("noop", version="1", registry=registry)
    async def master_key_changed_once(ctx: JobContext) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise KeyLifecycleError("master_key_changed", "The master key changed; try again.")

    keyring = CountingKeyring(api.keyring.environ)
    worker = _worker(
        sessionmaker,
        migrated_url,
        keyring,
        registry,
        key_checks=True,
        key_recheck_interval=60.0,
        key_wait_interval=60.0,
        defer_delay=timedelta(milliseconds=50),
    )
    async with running(worker):

        async def ready() -> bool:
            return worker.keys_ready

        await wait_until(ready)
        assert keyring.checks == 1
        job = await enqueue(sessionmaker, library_id, stage="noop")
        await wait_until(status_is(sessionmaker, job.id, "succeeded"))
    assert keyring.checks >= 2  # the failure triggered a check, not the minute-long backstop
    assert (await row(sessionmaker, job.id))["attempts"] == 1


async def test_jobs_killed_by_setup_failures_are_revived_at_start(
    sessionmaker: SM,
    migrated_url: str,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    api: Api,
) -> None:
    seen: list[uuid.UUID] = []
    _register_key_stage(registry, seen)
    await api.setup()
    await api.confirm()
    keys = await _dead_job(sessionmaker, library_id, KIT_ERROR)
    bucket = await _dead_job(sessionmaker, library_id, FILE_ERROR)
    broken = await _dead_job(sessionmaker, library_id, "RuntimeError: not an image")

    async with sessionmaker() as db:
        stats = await queue.stats(db)
    reasons = {job.id: job.reason for job in stats.dead_recent}
    assert reasons == {
        keys: "keys_not_ready",
        bucket: "storage_not_configured",
        broken: None,
    }

    worker = _worker(
        sessionmaker, migrated_url, Keyring(api.keyring.environ), registry, key_checks=True
    )
    async with running(worker):
        await wait_until(status_is(sessionmaker, keys, "succeeded"))
        await wait_until(status_is(sessionmaker, bucket, "succeeded"))
    assert (await row(sessionmaker, broken))["status"] == "dead"  # the job's own failure stays
    assert sorted(seen) == sorted([keys, bucket])


async def test_revive_setup_dead_selects_by_reason(sessionmaker: SM, library_id: uuid.UUID) -> None:
    keys = await _dead_job(sessionmaker, library_id, KIT_ERROR)
    bucket = await _dead_job(sessionmaker, library_id, FILE_ERROR)
    # "_" in a prefix is literal, not LIKE's any-character: "storageXprovider" must not match.
    lookalike = await _dead_job(
        sessionmaker, library_id, FILE_ERROR.replace("storage_provider", "storageXprovider")
    )
    async with sessionmaker() as db:
        assert await queue.revive_setup_dead(db, reason="keys_not_ready") == 1
        await db.commit()
    assert (await row(sessionmaker, keys))["status"] == "queued"
    assert (await row(sessionmaker, keys))["attempts"] == 0
    assert (await row(sessionmaker, bucket))["status"] == "dead"
    async with sessionmaker() as db:
        assert await queue.revive_setup_dead(db) == 1
        await db.commit()
    assert (await row(sessionmaker, bucket))["status"] == "queued"
    assert (await row(sessionmaker, lookalike))["status"] == "dead"


async def test_recurring_sweeps_do_not_fail_before_a_bucket_is_connected(
    sessionmaker: SM, migrated_url: str, library_id: uuid.UUID
) -> None:
    # Production with no bucket in the environment and nothing saved by the wizard yet.
    settings = Settings(
        database_url=migrated_url,
        log_format="console",
        environment="production",
        storage_provider="file",
    )
    keyring = Keyring()
    storage = StoreProvider(
        settings, sessionmaker, lambda: keyring.require_master(allow_unconfirmed=True)
    )
    handlers = load_handlers()
    registry = {stage: handlers[stage] for stage in (STAGE_ORPHAN_SWEEP, STAGE_TRASH_SWEEP)}
    with pytest.raises(StorageNotConfigured):
        await storage.get()

    worker = Worker(
        sessionmaker, settings, keyring, storage=storage, registry=registry, poll_interval=0.05
    )
    async with running(worker):  # the worker arms both recurring stages at start

        async def swept() -> bool:
            async with sessionmaker() as db:
                rows = (
                    await db.execute(
                        text(
                            "SELECT stage, status, attempts, error FROM jobs WHERE stage IN "
                            "(:orphan, :trash)"
                        ),
                        {"orphan": STAGE_ORPHAN_SWEEP, "trash": STAGE_TRASH_SWEEP},
                    )
                ).all()
            return len(rows) == 2 and all(r.status == "succeeded" for r in rows)

        await wait_until(swept)
    async with sessionmaker() as db:
        rows = (await db.execute(text("SELECT attempts, error FROM jobs"))).all()
    assert all(r.attempts == 1 and r.error is None for r in rows)
    await storage.aclose()
