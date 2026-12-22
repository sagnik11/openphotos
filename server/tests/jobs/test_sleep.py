"""A worker that sleeps when idle: when it agrees to stop, what it says on the way out, and that a
job arriving around that moment is neither lost nor run twice. The other half (the edge starts it
again) is tested in cloudflare/test/workerSleep.test.ts."""

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from jobkit import SM, claim, enqueue, row, status_is, wait_until
from sqlalchemy import text
from test_worker_health import free_port, get, http

from openphotos.config import Settings
from openphotos.jobs import periodic, queue
from openphotos.jobs.health import Sleep, WorkerHealth, start_health_server
from openphotos.jobs.registry import JobContext, StageSpec, load_handlers, register
from openphotos.jobs.runner import LAST_CALL, Asleep, Worker, listen_dsn
from openphotos.jobs.wake import WAKE_HEADER, WakeHeaderMiddleware, request_wake
from openphotos.keys.keyring import Keyring
from openphotos.worker import worker_sleep

pytestmark = pytest.mark.anyio

MakeWorker = Callable[..., Worker]
IDLE = timedelta(seconds=0.6)
SETTLE = 0.1


@pytest.fixture
def registry() -> dict[str, StageSpec]:
    registry: dict[str, StageSpec] = {}

    @register("noop", version="1", concurrency=4, registry=registry)
    async def noop(ctx: JobContext) -> None:
        await asyncio.sleep(float(ctx.job.payload.get("sleep", 0)))

    return registry


@pytest.fixture
def make_worker(sessionmaker: SM, migrated_url: str, registry: dict[str, StageSpec]) -> MakeWorker:
    def make(**kwargs: object) -> Worker:
        options: dict[str, object] = {
            "poll_interval": 0.05,
            "registry": registry,
            "idle_sleep": IDLE,
            "settle": SETTLE,
        }
        options.update(kwargs)
        return Worker(
            sessionmaker,
            Settings(database_url=migrated_url, log_format="console"),
            Keyring(),
            **options,  # type: ignore[arg-type]
        )

    return make


@asynccontextmanager
async def running(worker: Worker) -> AsyncIterator[asyncio.Event]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        yield stop
    finally:
        stop.set()
        await asyncio.wait_for(task, 20)


async def falls_asleep(worker: Worker, seconds: float = 10.0) -> Asleep:
    """Asks until the worker agrees, as the platform does."""
    answer: Asleep | str = "not asked"

    async def asked() -> bool:
        nonlocal answer
        answer = await worker.go_to_sleep()
        return isinstance(answer, Asleep)

    await wait_until(asked, seconds)
    assert isinstance(answer, Asleep)
    return answer


# --- Deciding -------------------------------------------------------------------------------------


def test_sleep_is_off_unless_asked_for() -> None:
    settings = Settings()
    assert settings.worker_sleep == "off"
    assert (settings.worker_idle_minutes, settings.worker_wake_minutes) == (10, 60)
    worker = Worker(None, settings, Keyring(), registry={})  # type: ignore[arg-type]
    assert worker.sleep_in() is None


async def test_a_worker_with_nothing_to_do_sleeps_soon(make_worker: MakeWorker) -> None:
    worker = make_worker(idle_sleep=timedelta(hours=1))
    assert worker.sleep_in() is None  # not running yet
    async with running(worker):
        # Started for nothing: it does not wait the hour that follows real work.
        answer = await falls_asleep(worker)
    assert answer.stages == ["noop"] and answer.patient_stages == ["upload-cleanup"]
    assert answer.patience == 3600
    assert 0 < answer.wake_in <= 24 * 3600


async def test_real_work_keeps_it_up_for_the_idle_time(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    worker = make_worker(idle_sleep=timedelta(hours=1))
    async with running(worker):
        job = await enqueue(sessionmaker, library_id, stage="noop")
        await wait_until(status_is(sessionmaker, job.id, "succeeded"))

        async def idle() -> bool:
            return worker.sleep_in() is not None

        await wait_until(idle)
        assert 3500 < (worker.sleep_in() or 0) <= 3600
        assert await worker.go_to_sleep() == "recently active"


async def test_never_while_a_job_runs(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    worker = make_worker(idle_sleep=timedelta(0), settle=0.0)
    async with running(worker):
        job = await enqueue(sessionmaker, library_id, stage="noop", payload={"sleep": 0.7})
        await wait_until(status_is(sessionmaker, job.id, "running"))
        while (await row(sessionmaker, job.id))["status"] == "running":
            answer = await worker.go_to_sleep()
            if isinstance(answer, Asleep):  # it may have finished since the check above
                assert (await row(sessionmaker, job.id))["status"] == "succeeded"
                break
            await asyncio.sleep(0.02)
        await falls_asleep(worker)
    done = await row(sessionmaker, job.id)
    assert done["status"] == "succeeded" and done["attempts"] == 1


async def test_a_retry_that_is_due_soon_is_waited_for_and_a_later_one_is_not(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    worker = make_worker()
    now = queue.utcnow()
    soon = await enqueue(sessionmaker, library_id, stage="noop", run_after=now + timedelta(0, 2))
    later = await enqueue(sessionmaker, library_id, stage="noop", run_after=now + timedelta(days=7))
    async with running(worker):
        await asyncio.sleep(SETTLE + 0.1)
        assert await worker.go_to_sleep() == "jobs are waiting"
        await falls_asleep(worker)
    assert (await row(sessionmaker, soon.id))["status"] == "succeeded"
    assert (await row(sessionmaker, later.id))["status"] == "queued"


async def test_a_job_of_a_stage_this_version_does_not_know_does_not_keep_it_up(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    await enqueue(sessionmaker, library_id, stage="from-the-future")
    worker = make_worker()
    async with running(worker):
        answer = await falls_asleep(worker)
    # The edge looks for these stages only, or it would start the worker again at once.
    assert "from-the-future" not in answer.stages


async def test_the_job_of_a_crashed_worker_is_finished_before_sleeping(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop")
    await claim(sessionmaker, "ghost", lease=timedelta(seconds=1.5), now=queue.utcnow())
    worker = make_worker(reclaim_interval=0.1)
    async with running(worker):
        await asyncio.sleep(SETTLE + 0.1)
        assert await worker.go_to_sleep() == "jobs are waiting"  # its lease has not run out
        await falls_asleep(worker)
    done = await row(sessionmaker, job.id)
    assert done["status"] == "succeeded" and done["attempts"] == 2


# --- The race -------------------------------------------------------------------------------------


async def test_a_job_that_arrives_while_it_decides_is_seen_or_left_for_the_next_worker(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker, migrated_url: str
) -> None:
    """Many rounds of a commit racing the decision, each at another offset. Whatever the order,
    the job runs once: in this worker, or (the caller of ``enqueue`` wakes one) in the next."""
    seen_by_first = left_for_next = 0
    for i in range(24):
        first = make_worker(
            idle_sleep=timedelta(0), settle=0.0, listen_url=listen_dsn(migrated_url)
        )
        async with running(first) as stop:

            async def add(delay: float = i * 0.0015) -> uuid.UUID:
                await asyncio.sleep(delay)
                return (await enqueue(sessionmaker, library_id, stage="noop")).id

            adding = asyncio.create_task(add())
            await falls_asleep(first)
            stop.set()
            job_id = await adding
        status = (await row(sessionmaker, job_id))["status"]
        # Nothing is claimed after it agreed, so there is never a job to hand back.
        assert status in ("succeeded", "queued")
        if status == "succeeded":
            seen_by_first += 1
        else:
            left_for_next += 1
            async with running(make_worker()):
                await wait_until(status_is(sessionmaker, job_id, "succeeded"))
        assert (await row(sessionmaker, job_id))["attempts"] == 1
    assert seen_by_first + left_for_next == 24


async def test_nothing_is_claimed_once_it_agreed(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    worker = make_worker()
    async with running(worker):
        first = await falls_asleep(worker)
        job = await enqueue(sessionmaker, library_id, stage="noop")
        worker.wake()
        await asyncio.sleep(0.3)  # several polls
        assert (await row(sessionmaker, job.id))["status"] == "queued"
        assert await worker.go_to_sleep() is first  # the answer got lost and is asked for again


async def test_a_delayed_retry_that_fell_due_while_asleep_runs_after_the_wake_up(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    later = queue.utcnow() + timedelta(minutes=6)
    job = await enqueue(sessionmaker, library_id, stage="noop", run_after=later)
    asleep = make_worker()
    async with running(asleep):
        await falls_asleep(asleep)
    async with sessionmaker() as db:  # time passes
        await db.execute(text("UPDATE jobs SET run_after = now() WHERE id = :i"), {"i": job.id})
        await db.commit()
        assert (await queue.outlook(db)).soon == 1
    async with running(make_worker()):
        await wait_until(status_is(sessionmaker, job.id, "succeeded"))
    assert (await row(sessionmaker, job.id))["attempts"] == 1


# --- Recurring stages -----------------------------------------------------------------------------


def test_every_recurring_stage_is_housekeeping() -> None:
    settings = Settings()
    stages = periodic.housekeeping_stages(settings)
    assert {p.stage for p in periodic.periodic_stages(settings)} < stages
    assert "upload-cleanup" in stages and "thumb" not in stages and "tiles" not in stages


def _periodic_registry(runs: list[str], *, worked: bool = False) -> dict[str, StageSpec]:
    registry: dict[str, StageSpec] = {}
    for spec in periodic.periodic_stages(Settings()):

        @register(spec.stage, version="1", registry=registry)
        async def handler(ctx: JobContext) -> None:
            runs.append(ctx.job.stage)
            if worked:
                ctx.did_work()

    return registry


async def test_recurring_jobs_run_together_and_do_not_keep_it_up(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    runs: list[str] = []
    worker = make_worker(registry=_periodic_registry(runs), idle_sleep=timedelta(hours=1))
    async with running(worker):
        answer = await falls_asleep(worker)
    assert sorted(runs) == sorted(p.stage for p in periodic.periodic_stages(Settings()))
    # The 10-minute backfills share the hourly wake-up.
    assert 3500 < answer.wake_in <= 3600

    # Up again for a reason of its own a moment later: they are not due and do not run again.
    again = make_worker(registry=_periodic_registry(runs), idle_sleep=timedelta(hours=1))
    before = len(runs)
    async with running(again):
        await falls_asleep(again)
    assert len(runs) == before


async def test_a_backfill_that_found_something_keeps_it_up_for_the_next_batch(
    library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    runs: list[str] = []
    registry = _periodic_registry(runs, worked=True)
    worker = make_worker(registry=registry, idle_sleep=timedelta(hours=1))
    async with running(worker):

        async def all_ran() -> bool:
            return len(runs) == len(registry) and worker.sleep_in() is not None

        await wait_until(all_ran)
        assert (worker.sleep_in() or 0) > 3500


async def test_what_came_due_while_it_was_up_runs_before_it_sleeps(
    sessionmaker: SM, library_id: uuid.UUID, make_worker: MakeWorker
) -> None:
    runs: list[str] = []
    worker = make_worker(registry=_periodic_registry(runs), schedule_interval=3600.0)
    count = len(periodic.periodic_stages(Settings()))
    async with running(worker):

        async def settled() -> bool:
            return len(runs) == count and worker.sleep_in() == 0

        await wait_until(settled)
        async with sessionmaker() as db:
            await db.execute(
                text("UPDATE jobs SET updated_at = updated_at - :by"),
                {"by": LAST_CALL + timedelta(seconds=1)},
            )
            await db.commit()
        assert await worker.go_to_sleep() == "recurring jobs are due"
        await falls_asleep(worker)
    # The two with a 10-minute interval were due again, the hourly and weekly ones were not.
    assert sorted(runs[count:]) == ["place-backfill", "tiles-backfill"]


async def test_next_due_is_the_first_stage_but_not_before_the_wake_interval(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    settings = Settings()
    stages = load_handlers().keys()
    now = queue.utcnow()
    async with sessionmaker() as db:
        await periodic.schedule_due(db, settings, stages, now=now)
        await db.execute(text("UPDATE jobs SET status = 'succeeded', updated_at = :t"), {"t": now})
        await db.commit()

        async def due(minutes: float, only: set[str] | None = None) -> timedelta:
            floor = timedelta(minutes=minutes)
            return (
                await periodic.next_due(db, settings, only or stages, at_least=floor, now=now) - now
            )

        assert await due(60) == timedelta(hours=1)
        assert await due(10) == timedelta(minutes=10)
        assert await due(360) == timedelta(hours=6)
        assert await due(60, {"trash-sweep"}) == timedelta(hours=1)
        assert await due(60, {"thumb"}) == timedelta(days=1)  # nothing recurs: look once a day


# --- The endpoint ---------------------------------------------------------------------------------


@asynccontextmanager
async def endpoint(sleep: Sleep | None) -> AsyncIterator[tuple[WorkerHealth, int]]:
    async def ping() -> None:
        return None

    health = WorkerHealth(db_ping=ping, phase="running", sleep=sleep)
    health.last_cycle = health.clock
    port = free_port()
    server = await start_health_server(health, "127.0.0.1", port)
    try:
        yield health, port
    finally:
        server.close()
        await server.wait_closed()


async def test_the_endpoint_is_not_there_when_sleeping_is_off() -> None:
    async with endpoint(None) as (_, port):
        assert (await get(port, "/sleep", "POST"))[0] == 404
        assert "sleepInSeconds" not in (await get(port))[1]


async def test_the_endpoint_stops_the_worker_only_when_it_agreed() -> None:
    answers: list[dict | str | Exception] = [
        "jobs are waiting",
        ConnectionResetError("database gone"),
        {"wakeInSeconds": 5.0},
    ]
    stopped: list[bool] = []

    async def go() -> dict | str:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    sleep = Sleep(due_in=lambda: 12.5, go=go, stop=lambda: stopped.append(True))
    async with endpoint(sleep) as (health, port):
        assert (await get(port))[1]["sleepInSeconds"] == 12.5
        assert (await get(port, "/sleep"))[0] == 404  # GET does nothing
        status, body = await get(port, "/sleep", "POST")
        assert (status, body) == (409, {"status": "busy", "reason": "jobs are waiting"})
        assert (await get(port, "/sleep", "POST"))[0] == 503
        assert stopped == [] and health.phase == "running"
        status, _, raw = await http(port, b"POST /sleep HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
        assert status == 200
        assert json.loads(raw) == {"status": "asleep", "wakeInSeconds": 5.0}
        assert stopped == [True]
        assert (await get(port))[0] == 503  # on its way out


async def test_the_endpoint_waits_for_a_worker_that_is_up() -> None:
    async def go() -> dict | str:
        raise AssertionError("not asked")

    async with endpoint(Sleep(lambda: None, go, lambda: None)) as (health, port):
        health.phase = "waiting"
        assert (await get(port, "/sleep", "POST"))[0] == 503


async def test_it_says_that_it_stops_while_jobs_still_have_their_grace_period() -> None:
    """The platform looks before it sends SIGTERM: a second one would end the grace period."""

    async def go() -> dict | str:
        raise AssertionError("not asked")

    async with endpoint(Sleep(lambda: 0.0, go, lambda: None)) as (health, port):
        assert (await get(port))[1]["phase"] == "running"
        health.stopping = lambda: True  # the signal handler has set ``stop``
        status, body = await get(port)
        assert (status, body["phase"]) == (503, "stopping")
        assert (await get(port, "/sleep", "POST"))[0] == 503


async def test_a_real_worker_sleeps_over_http_and_ends(make_worker: MakeWorker) -> None:
    worker = make_worker()
    stop = asyncio.Event()
    async with endpoint(worker_sleep(worker, stop)) as (_, port):
        task = asyncio.create_task(worker.run(stop))
        body: dict = {}

        async def agreed() -> bool:
            nonlocal body
            status, body = await get(port, "/sleep", "POST")
            return status == 200

        await wait_until(agreed)
        await asyncio.wait_for(task, 20)
    assert set(body) == {
        "status",
        "wakeInSeconds",
        "stages",
        "patientStages",
        "patienceSeconds",
    }


# --- The API side ---------------------------------------------------------------------------------


async def test_a_response_says_when_the_request_queued_a_job() -> None:
    app = FastAPI()

    @app.post("/queue")
    async def queues() -> dict[str, bool]:
        request_wake()
        return {}

    @app.post("/thread")
    def queues_in_a_thread() -> dict[str, bool]:
        request_wake()
        return {}

    @app.get("/read")
    async def reads() -> dict[str, bool]:
        return {}

    app.add_middleware(WakeHeaderMiddleware)
    request_wake()  # outside a request: nothing to mark
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/queue")).headers[WAKE_HEADER] == "1"
        assert (await client.post("/thread")).headers[WAKE_HEADER] == "1"
        assert WAKE_HEADER not in (await client.get("/read")).headers


async def test_only_a_job_for_now_wakes_the_worker(
    sessionmaker: SM, library_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[bool] = []
    monkeypatch.setattr(queue, "request_wake", lambda: woken.append(True))
    later = queue.utcnow() + timedelta(days=7)
    await enqueue(sessionmaker, library_id, stage="noop", run_after=later)
    assert woken == []
    await enqueue(sessionmaker, library_id, stage="noop")
    assert woken == [True]


# --- The look from outside ------------------------------------------------------------------------


async def test_the_edge_reads_the_queue_as_the_worker_does(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    """cloudflare/src/lookout.ts decides with this SQL whether a sleeping worker is started."""
    source = (Path(__file__).parents[3] / "cloudflare/src/lookout.ts").read_text(encoding="utf-8")
    found = re.search(r"const DUE = `(.*?)`;", source, re.S)
    assert found
    sql = found[1].replace("$1::text[]", "CAST(:stages AS text[])")
    sql = sql.replace("$2::text[]", "CAST(:patient AS text[])")
    sql = sql.replace("$3::float8", "CAST(:patience AS float8)")
    assert "$" not in sql

    async def due(stages: list[str] | None = None, patient: tuple[str, ...] = ()) -> bool:
        async with sessionmaker() as db:
            values = {"stages": stages, "patient": list(patient), "patience": 3600.0}
            return bool(await db.scalar(text(sql), values))

    now = queue.utcnow()
    assert not await due()
    await enqueue(sessionmaker, library_id, stage="noop", run_after=now + timedelta(hours=1))
    assert not await due()
    job = await enqueue(
        sessionmaker, library_id, stage="noop", run_after=now - timedelta(minutes=5)
    )
    assert await due() and await due(["noop"])
    assert not await due(["thumb"]) and not await due(["noop"], ("noop",))
    await claim(sessionmaker, "w", lease=timedelta(minutes=1), now=now)
    assert (await row(sessionmaker, job.id))["status"] == "running"
    assert not await due()
    async with sessionmaker() as db:
        await db.execute(text("UPDATE jobs SET lease_expires_at = now() - interval '1 second'"))
        await db.commit()
    assert await due()
