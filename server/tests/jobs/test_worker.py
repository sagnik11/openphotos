"""The worker loop against Postgres: running, limits, retries, shutdown, wake-ups, leases."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from jobkit import SM, call, claim, enqueue, row, status_is, wait_until
from sqlalchemy import text

from openphotos.config import Settings
from openphotos.jobs import queue
from openphotos.jobs.limits import QUIET_AT_ONCE
from openphotos.jobs.registry import (
    JobContext,
    NotWanted,
    PermanentError,
    StageSpec,
    register,
)
from openphotos.jobs.runner import Worker, listen_dsn
from openphotos.keys.keyring import Keyring
from openphotos.ml.files import ModelUnavailable

pytestmark = pytest.mark.anyio

MakeWorker = Callable[..., Worker]


@pytest.fixture
def registry() -> dict[str, StageSpec]:
    return {}


@pytest.fixture
def make_worker(sessionmaker: SM, migrated_url: str, registry: dict[str, StageSpec]) -> MakeWorker:
    def make(**kwargs: object) -> Worker:
        options: dict[str, object] = {"poll_interval": 0.05, "reclaim_interval": 30.0}
        options.update(kwargs)
        return Worker(
            sessionmaker,
            Settings(database_url=migrated_url, log_format="console"),
            Keyring(),
            registry=registry,
            **options,  # type: ignore[arg-type]
        )

    return make


@asynccontextmanager
async def running(
    worker: Worker, hurry: asyncio.Event | None = None
) -> AsyncIterator[tuple[asyncio.Event, asyncio.Task[None]]]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop, hurry))
    try:
        yield stop, task
    finally:
        stop.set()
        await asyncio.wait_for(task, 20)


async def _jobs(
    sessionmaker: SM, library_id: uuid.UUID, n: int, **kwargs: object
) -> list[uuid.UUID]:
    return [
        (await enqueue(sessionmaker, library_id, stage="noop", **kwargs)).id  # type: ignore[arg-type]
        for _ in range(n)
    ]


async def test_worker_runs_jobs_and_records_the_handler_version(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    seen: list[uuid.UUID] = []

    @register("noop", version="7", concurrency=3, registry=registry)
    async def handler(ctx: JobContext) -> None:
        seen.append(ctx.job.id)
        assert ctx.session is not None and ctx.job.attempts == 1

    ids = await _jobs(sessionmaker, library_id, 5)
    async with running(make_worker()):
        for job_id in ids:
            await wait_until(status_is(sessionmaker, job_id, "succeeded"))
    assert sorted(seen) == sorted(ids)
    done = await row(sessionmaker, ids[0])
    assert done["model_version"] == "7" and done["locked_by"] is None


async def test_per_stage_concurrency_is_limited(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    active = peak = 0

    @register("noop", version="1", concurrency=2, registry=registry)
    async def handler(ctx: JobContext) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.1)
        active -= 1

    ids = await _jobs(sessionmaker, library_id, 6)
    async with running(make_worker(max_concurrency=8)):
        for job_id in ids:
            await wait_until(status_is(sessionmaker, job_id, "succeeded"))
    assert peak == 2


async def test_a_failing_job_is_retried_with_backoff_then_dead_lettered(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    @register("noop", version="1", registry=registry)
    async def boom(ctx: JobContext) -> None:
        raise RuntimeError("disk on fire")

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker()):
        await wait_until(lambda: _attempts_is(sessionmaker, job.id, 1))
        await wait_until(status_is(sessionmaker, job.id, "queued"))
    retried = await row(sessionmaker, job.id)
    assert retried["status"] == "queued" and "RuntimeError: disk on fire" in retried["error"]
    assert retried["run_after"] > queue.utcnow() + timedelta(seconds=20)  # backing off

    last = await enqueue(sessionmaker, library_id, stage="noop", max_attempts=1)
    async with running(make_worker()):
        await wait_until(status_is(sessionmaker, last.id, "dead"))


async def _attempts_is(sm: SM, job_id: uuid.UUID, n: int) -> bool:
    return (await row(sm, job_id))["attempts"] == n


async def test_a_permanent_error_skips_the_retries(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    @register("noop", version="1", registry=registry)
    async def corrupt(ctx: JobContext) -> None:
        raise PermanentError("not an image")

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker()):
        await wait_until(status_is(sessionmaker, job.id, "dead"))
    current = await row(sessionmaker, job.id)
    assert current["error"] == "not an image" and current["attempts"] == 1


async def test_a_handler_that_exceeds_its_timeout_fails_the_attempt(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    @register("noop", version="1", timeout=0.2, registry=registry)
    async def slow(ctx: JobContext) -> None:
        await asyncio.sleep(60)

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker()):
        await wait_until(lambda: _attempts_is(sessionmaker, job.id, 1))
        await wait_until(status_is(sessionmaker, job.id, "queued"))
    assert "timed out" in (await row(sessionmaker, job.id))["error"]


async def test_handler_writes_commit_with_completion_and_roll_back_on_failure(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    from sqlalchemy import text

    @register("noop", version="1", registry=registry)
    async def writer(ctx: JobContext) -> None:
        await ctx.session.execute(
            text("UPDATE jobs SET payload = payload || '{\"seen\": true}' WHERE id = :id"),
            {"id": ctx.job.id},
        )
        if ctx.job.payload.get("explode"):
            raise RuntimeError("after the write")

    ok = await enqueue(sessionmaker, library_id, stage="noop")
    bad = await enqueue(sessionmaker, library_id, stage="noop", payload={"explode": True})
    async with running(make_worker()):
        await wait_until(status_is(sessionmaker, ok.id, "succeeded"))
        await wait_until(lambda: _attempts_is(sessionmaker, bad.id, 1))
        await wait_until(status_is(sessionmaker, bad.id, "queued"))
    assert (await row(sessionmaker, ok.id))["payload"] == {"seen": True}
    assert "seen" not in (await row(sessionmaker, bad.id))["payload"]


async def test_shutdown_releases_unfinished_jobs(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    @register("noop", version="1", registry=registry)
    async def forever(ctx: JobContext) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker(grace=0.2)) as (stop, task):
        await asyncio.wait_for(started.wait(), 10)
        assert (await row(sessionmaker, job.id))["status"] == "running"
        stop.set()
        await asyncio.wait_for(task, 10)
    assert cancelled.is_set()
    current = await row(sessionmaker, job.id)
    assert current["status"] == "queued" and current["locked_by"] is None
    assert current["attempts"] == 0  # the interrupted attempt is refunded
    # ...and another worker can pick it up straight away.
    assert [j.id for j in await claim(sessionmaker, "w2", now=queue.utcnow())] == [job.id]


async def test_a_second_signal_skips_the_grace_period(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    started = asyncio.Event()

    @register("noop", version="1", registry=registry)
    async def forever(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(60)

    job = await enqueue(sessionmaker, library_id, stage="noop")
    hurry = asyncio.Event()
    async with running(make_worker(grace=300), hurry) as (stop, task):
        await asyncio.wait_for(started.wait(), 10)
        stop.set()
        await asyncio.sleep(0.1)
        assert not task.done()  # waiting out the grace period
        hurry.set()
        await asyncio.wait_for(task, 10)
    assert (await row(sessionmaker, job.id))["status"] == "queued"


async def test_shutdown_lets_a_job_finish_within_the_grace_period(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    started = asyncio.Event()

    @register("noop", version="1", registry=registry)
    async def short(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(0.4)

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker(grace=10)) as (stop, task):
        await asyncio.wait_for(started.wait(), 10)
        stop.set()
        await asyncio.wait_for(task, 10)
    assert (await row(sessionmaker, job.id))["status"] == "succeeded"


async def test_notify_wakes_an_idle_worker_before_the_next_poll(
    sessionmaker: SM,
    migrated_url: str,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    make_worker: MakeWorker,
) -> None:
    @register("noop", version="1", registry=registry)
    async def handler(ctx: JobContext) -> None:
        return None

    worker = make_worker(poll_interval=60.0, listen_url=listen_dsn(migrated_url))
    async with running(worker):

        async def listening() -> bool:
            return worker.listening

        await wait_until(listening)
        job = await enqueue(sessionmaker, library_id, stage="noop")
        # The poll interval is a minute: only the notification can explain a fast result.
        await wait_until(status_is(sessionmaker, job.id, "succeeded"), seconds=5)


async def test_a_cancelled_job_stops_its_handler_at_the_next_heartbeat(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()

    @register("noop", version="1", lease=timedelta(seconds=0.3), registry=registry)
    async def forever(ctx: JobContext) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker()):
        await asyncio.wait_for(started.wait(), 10)
        assert await call(sessionmaker, queue.cancel, job.id)
        await asyncio.wait_for(stopped.wait(), 10)
    assert (await row(sessionmaker, job.id))["status"] == "cancelled"


async def test_a_job_left_by_a_dead_worker_is_reclaimed_after_its_lease(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    @register("noop", version="1", registry=registry)
    async def handler(ctx: JobContext) -> None:
        return None

    job = await enqueue(sessionmaker, library_id, stage="noop")
    # A worker claims the job with a short lease and is "killed": it never reports back.
    await claim(sessionmaker, "ghost", lease=timedelta(seconds=0.4), now=queue.utcnow())
    async with running(make_worker(reclaim_interval=0.1)):
        await wait_until(status_is(sessionmaker, job.id, "succeeded"))
    current = await row(sessionmaker, job.id)
    assert current["attempts"] == 2 and current["locked_by"] is None


# --- What happens after the commit or the rollback ----------------------------------------------


async def test_hooks_run_after_the_commit_or_the_rollback_and_never_both(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    seen: dict[str, list[str]] = {"good": [], "bad": [], "stolen": []}

    @register("noop", version="1", registry=registry)
    async def handler(ctx: JobContext) -> None:
        what = ctx.job.payload["what"]

        async def note(outcome: str) -> None:
            seen[what].append(f"{outcome}, {(await row(sessionmaker, ctx.job.id))['status']}")

        ctx.on_commit(lambda: note("committed"))
        ctx.on_rollback(lambda: note("rolled back"))
        if what == "bad":
            raise RuntimeError("no")
        if what == "stolen":  # another worker has it now: this one's writes must not count
            async with sessionmaker() as db:
                await db.execute(
                    text("UPDATE jobs SET locked_by = 'other' WHERE id = :id"), {"id": ctx.job.id}
                )
                await db.commit()

    for what in seen:
        await enqueue(sessionmaker, library_id, stage="noop", payload={"what": what})
    async with running(make_worker()):

        async def settled() -> bool:
            return all(seen.values())

        await wait_until(settled)
    assert seen == {
        "good": ["committed, succeeded"],
        "bad": ["rolled back, running"],
        "stolen": ["rolled back, running"],
    }


async def test_more_jobs_wait_than_decode(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    """``max_concurrency`` bounds the decoders; jobs that only wait are not held back by it."""
    counts = {"flight": 0, "decode": 0}
    peaks = dict(counts)

    @asynccontextmanager
    async def counted(what: str) -> AsyncIterator[None]:
        counts[what] += 1
        peaks[what] = max(peaks[what], counts[what])
        try:
            yield
        finally:
            counts[what] -= 1

    @register("noop", version="1", concurrency=6, decodes=True, registry=registry)
    async def handler(ctx: JobContext) -> None:
        async with counted("flight"):
            await asyncio.sleep(0.1)
            async with ctx.decoder(), counted("decode"):
                await asyncio.sleep(0.05)

    ids = await _jobs(sessionmaker, library_id, 10)
    async with running(make_worker(max_concurrency=2)):
        for job_id in ids:
            await wait_until(status_is(sessionmaker, job_id, "succeeded"))
    assert peaks == {"flight": 6, "decode": 2}


async def test_the_clean_up_after_a_commit_is_not_taken_for_a_lost_lease(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    cleaned: list[bool] = []

    @register("noop", version="1", lease=timedelta(seconds=0.3), registry=registry)
    async def handler(ctx: JobContext) -> None:
        async def slow() -> None:  # several heartbeats long, with the job already finished
            await asyncio.sleep(0.8)
            cleaned.append(True)

        ctx.on_commit(slow)

    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker()):
        await wait_until(status_is(sessionmaker, job.id, "succeeded"))

        async def done() -> bool:
            return bool(cleaned)

        await wait_until(done)
    assert cleaned == [True]


async def test_new_files_go_again_when_completing_fails(
    sessionmaker: SM,
    library_id: uuid.UUID,
    registry: dict[str, StageSpec],
    make_worker: MakeWorker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def note(what: str) -> None:
        seen.append(what)

    @register("noop", version="1", registry=registry)
    async def handler(ctx: JobContext) -> None:
        ctx.on_commit(lambda: note("committed"))
        ctx.on_rollback(lambda: note("rolled back"))

    async def broken(*_args: object, **_kwargs: object) -> bool:
        raise ConnectionError("the database went away")

    monkeypatch.setattr(queue, "complete", broken)
    job = await enqueue(sessionmaker, library_id, stage="noop")
    async with running(make_worker()):

        async def settled() -> bool:
            return bool(seen)

        await wait_until(settled)
    assert seen == ["rolled back"]
    assert (await row(sessionmaker, job.id))["status"] == "running"  # until its lease ends


async def test_quiet_stages_compute_one_at_a_time_and_after_the_uploads(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    now_running: set[str] = set()
    ran: list[str] = []
    waiting = most = 0
    came = False

    @register("thumb", version="1", concurrency=1, registry=registry)
    async def thumb(ctx: JobContext) -> None:
        now_running.add("thumb")
        await asyncio.sleep(0.05)
        now_running.discard("thumb")
        ran.append("thumb")

    async def handler(ctx: JobContext) -> None:
        nonlocal waiting, most, came
        waiting += 1
        most = max(most, waiting)
        if len(ran) > 4 and not came:  # an upload, while some of them are under way
            came = True
            await enqueue(sessionmaker, library_id, stage="thumb", priority=10)
        await asyncio.sleep(0.1)  # reads
        async with ctx.turn():
            assert not now_running
            now_running.add(ctx.job.stage)
            await asyncio.sleep(0.02)
            now_running.discard(ctx.job.stage)
        waiting -= 1
        ran.append(ctx.job.stage)

    for stage in ("embed", "faces"):
        register(stage, version="1", concurrency=9, quiet=True, registry=registry)(handler)
        for _ in range(6):
            await enqueue(sessionmaker, library_id, stage=stage, priority=1)
    for _ in range(3):
        await enqueue(sessionmaker, library_id, stage="thumb", priority=10)
    async with running(make_worker()):

        async def all_ran() -> bool:
            return len(ran) == 3 + 1 + 12

        await wait_until(all_ran)
    assert ran[:3] == ["thumb"] * 3
    assert 2 <= most <= QUIET_AT_ONCE


async def test_a_job_nobody_wants_any_more_is_cancelled(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    undone: list[bool] = []

    @register("noop", version="1", registry=registry)
    async def handler(ctx: JobContext) -> None:
        async def undo() -> None:
            undone.append(True)

        ctx.on_rollback(undo)
        raise NotWanted

    (job_id,) = await _jobs(sessionmaker, library_id, 1)
    async with running(make_worker()):
        await wait_until(status_is(sessionmaker, job_id, "cancelled"))
    current = await row(sessionmaker, job_id)
    assert current["error"] is None and current["locked_by"] is None
    assert undone == [True]


async def test_a_job_without_its_model_waits_and_keeps_its_attempts(
    sessionmaker: SM, library_id: uuid.UUID, registry: dict[str, StageSpec], make_worker: MakeWorker
) -> None:
    @register("noop", version="1", registry=registry)
    async def handler(ctx: JobContext) -> None:
        raise ModelUnavailable("the source of the model answered 503")

    (job_id,) = await _jobs(sessionmaker, library_id, 1)
    async with running(make_worker()):

        async def put_back() -> bool:
            return bool((await row(sessionmaker, job_id))["error"])

        await wait_until(put_back)
    current = await row(sessionmaker, job_id)
    assert (current["status"], current["attempts"]) == ("queued", 0)
    assert current["error"].startswith("waiting (model_unavailable)")
    assert current["run_after"] > queue.utcnow() + timedelta(minutes=9)
