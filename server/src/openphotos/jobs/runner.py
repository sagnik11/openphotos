"""The worker loop: claim, run, heartbeat, finish; wake on NOTIFY, poll as a fallback.

One ``Worker`` is one asyncio event loop. Its size is ``max_concurrency``: how many decoders
(and ffmpeg) run at once, which is what cores and memory limit. Jobs mostly wait, for the bucket
and for a database that may be far away, so many more of them are in flight
(``limits.jobs_at_once``), each stage up to its ``concurrency``. One statement claims for all
stages (``queue.claim_due``): what is urgent first, but a stage that runs nothing always gets its
turn, and stages that decode share their places by priority: deep-zoom tiles after thumbnails.
Each running job has

* its own database session (the handler's transaction, committed together with completion),
* a heartbeat task that extends the lease every third of its length and cancels the handler if
  the job was taken away (lease reclaimed, cancelled).

Shutdown (``stop`` set): no new claims; running jobs get ``grace`` seconds to finish; whatever
is still running is cancelled and released back to ``queued`` with its attempt refunded.
A second signal (``hurry``) skips the remaining grace.

Keys (``key_checks``, on in the real worker): jobs are claimed only while the key status is
``ready``, which is after the owner confirmed the recovery kit, not merely once the master key is
loaded (``kit_unconfirmed``). The status is checked again when the API announces a key change
(``NOTIFY openphotos_keys``: setup, kit confirmation, rotation, a restored key file), when a job
fails with a key error, and every ``key_recheck_interval`` seconds as a backstop (for a key file
replaced or removed by hand); every ``key_wait_interval`` seconds while not ready. When the status
leaves ``ready`` the worker stops claiming until it is back.

Setup failures are not the job's fault: a job that fails because the keys are not ready, or
because no bucket is connected yet (``StorageNotConfigured``), is put back after ``defer_delay``
with its attempt refunded (``queue.defer``) instead of burning retries towards ``dead``. So is one
that finds the scratch space claimed by running jobs (``ScratchBusy``, ``SCRATCH_BUSY_DELAY``). When
the keys become ready (and at start without ``key_checks``) the dead jobs that such failures
killed before this existed are queued again (``queue.revive_setup_dead``).

Sleep (``idle_sleep``, off by default): the platform may stop the worker while there is nothing to
do. It asks ``go_to_sleep``, which decides under the lock that every queue cycle runs in: no cycle
is under way, no job runs, and a last look at the database finds nothing due or about to be. If
so, the worker claims nothing more and the caller stops it. A job committed before that look is
seen by it; whoever commits one later finds the worker going or gone and starts it again
(``jobs.wake``). ``sleep_in`` says when it is worth asking: ``idle_sleep`` after the last job, but
only ``SETTLE_SECONDS`` after housekeeping (``periodic.housekeeping_stages``) that found nothing.
"""

import asyncio
import contextlib
import logging
import os
import random
import socket
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.db.session import autocommit_session, engine_of, with_system_roots
from openphotos.jobs import periodic, queue
from openphotos.jobs.limits import QUIET_AT_ONCE, Buffers, Decoders, Limits, jobs_at_once
from openphotos.jobs.queue import ClaimedJob
from openphotos.jobs.registry import (
    REGISTRY,
    JobContext,
    NotWanted,
    PermanentError,
    StageSpec,
)
from openphotos.jobs.scratch import ScratchBusy
from openphotos.jobs.stages import STAGE_VIDEO, STAGES_AHEAD
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import READY, Keyring, is_key_state_error
from openphotos.keys.repo import KEYS_NOTIFY_CHANNEL
from openphotos.keys.sql import SqlKeyRepository
from openphotos.logging import ContextLogger
from openphotos.ml.files import ModelUnavailable
from openphotos.storage.factory import StorageNotConfigured

if TYPE_CHECKING:
    from openphotos.storage.protocol import ObjectStore
    from openphotos.storage.runtime import StoreProvider

log = logging.getLogger("openphotos.worker")


# After housekeeping only (or a start for nothing), sleep this soon.
SETTLE_SECONDS = 60.0
# Stopping and starting again costs about as much as waiting this long for the next job.
STAY_FOR = timedelta(minutes=5)
# Before it sleeps the worker runs the recurring stages that are due, but not one that ran this
# recently: with a very short interval it would never get to sleep.
LAST_CALL = timedelta(minutes=10)
SCRATCH_BUSY_DELAY = timedelta(minutes=1)
MODEL_UNAVAILABLE_DELAY = timedelta(minutes=10)


@dataclass(frozen=True)
class Asleep:
    """``go_to_sleep`` agreed. What the platform needs to know to start the worker in time."""

    wake_in: float  # seconds until the recurring stages need the worker again
    stages: list[str]  # what this worker has handlers for: a job of another stage is not its work
    patient_stages: list[str]  # due jobs of these may wait ``patience`` seconds
    patience: float


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


def default_max_concurrency() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


def _causes(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` and what caused it (``raise ... from``, or raised while handling)."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def waiting_reason(exc: BaseException, keyring: Keyring) -> str | None:
    """``queue.REASON_*`` when ``exc`` (or what caused it) is not the job's fault: the keys are
    not ready, no bucket is connected yet, running jobs hold the scratch space, or a model cannot
    be fetched. None for a failure of the job itself."""
    for cause in _causes(exc):
        if isinstance(cause, KeyLifecycleError):
            if is_key_state_error(cause, keyring.status):
                return queue.REASON_KEYS_NOT_READY
            return None
        if isinstance(cause, StorageNotConfigured):
            return queue.REASON_STORAGE_NOT_CONFIGURED
        if isinstance(cause, ScratchBusy):
            return queue.REASON_SCRATCH_BUSY
        if isinstance(cause, ModelUnavailable):
            return queue.REASON_MODEL_UNAVAILABLE
    return None


def listen_dsn(database_url: str) -> str:
    """A libpq URL for the LISTEN connection from the SQLAlchemy URL (drops ``+psycopg``). TLS
    parameters stay; verified TLS gets the system roots (``db.session.with_system_roots``)."""
    url = make_url(with_system_roots(database_url)).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


class Worker:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
        keyring: Keyring,
        *,
        store_factory: Callable[[], "ObjectStore"] | None = None,
        storage: "StoreProvider | None" = None,
        registry: dict[str, StageSpec] | None = None,
        worker_id: str | None = None,
        listen_url: str | None = None,
        poll_interval: float = 5.0,
        reclaim_interval: float = 30.0,
        schedule_interval: float = 300.0,
        grace: float = 30.0,
        max_concurrency: int | None = None,
        key_checks: bool = False,
        key_recheck_interval: float = 30.0,
        key_wait_interval: float = 5.0,
        defer_delay: timedelta = queue.DEFER_DELAY,
        clock: Callable[[], datetime] = queue.utcnow,
        listen_reconnect_delay: float = 1.0,
        listen_max_reconnect_delay: float = 60.0,
        listen_probe_interval: float = 30.0,
        idle_sleep: timedelta | None = None,
        wake_interval: timedelta = timedelta(hours=1),
        settle: float = SETTLE_SECONDS,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._settings = settings
        self._keyring = keyring
        self._registry = REGISTRY if registry is None else registry
        self.worker_id = worker_id or default_worker_id()
        self._listen_url = listen_url
        self._poll = poll_interval
        self._reclaim_interval = reclaim_interval
        self._schedule_interval = schedule_interval
        self._grace = grace
        slots = max_concurrency or default_max_concurrency()
        self._cap = jobs_at_once(slots)
        self._limits = Limits(Decoders(slots), Buffers(settings.decode_max_original_bytes))
        self._limits.quiet.busy = self._loud
        self._clock = clock
        self._store_factory = store_factory
        self._storage = storage
        self._store: ObjectStore | None = None
        self._wake = asyncio.Event()
        self._inflight: dict[uuid.UUID, ClaimedJob] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._running: dict[str, int] = {}
        self._listening = False
        self._key_checks = key_checks
        self._key_recheck_interval = key_recheck_interval
        self._key_wait_interval = key_wait_interval
        self._defer_delay = defer_delay
        self._keys_dirty = True
        self._last_key_check = float("-inf")
        self._keys_ready: bool | None = None  # None until the first check
        self._listen_reconnect = listen_reconnect_delay
        self._listen_max_reconnect = listen_max_reconnect_delay
        self._listen_probe = listen_probe_interval
        self._last_cycle: float | None = None  # monotonic time the loop last went round
        self._idle_sleep = idle_sleep
        self._wake_interval = wake_interval
        self._settle = settle
        self._housekeeping = periodic.housekeeping_stages(settings)
        self._cycle = asyncio.Lock()  # held by a queue cycle, and by the decision to sleep
        self._asleep: Asleep | None = None  # set: nothing is claimed any more
        self._last_work: float | None = None  # monotonic: a job that was not mere housekeeping
        self._last_job: float | None = None  # monotonic: any job, or the start

    # --- public ---------------------------------------------------------------------------

    @property
    def listening(self) -> bool:
        return self._listening

    @property
    def last_cycle(self) -> float | None:
        """``time.monotonic()`` when the job loop last started a cycle; ``None`` before the
        first. The worker's health endpoint calls the loop dead when this gets old."""
        return self._last_cycle

    @property
    def keys_ready(self) -> bool:
        """Whether the worker claims jobs (the key status was ``ready`` at the last check)."""
        return bool(self._keys_ready)

    def keys_changed(self) -> None:
        """Check the keys again before the next claim (a key change, a job's key error)."""
        self._keys_dirty = True
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def sleep_in(self) -> float | None:
        """Seconds until ``go_to_sleep`` is worth asking if nothing happens; 0 for now. None while
        a job runs, before the loop runs, and when sleeping is off."""
        if self._idle_sleep is None or self._last_job is None or self._inflight:
            return None
        until = self._last_job + self._settle
        if self._last_work is not None:
            until = max(until, self._last_work + self._idle_sleep.total_seconds())
        return max(0.0, until - time.monotonic())

    async def go_to_sleep(self) -> Asleep | str:
        """``Asleep`` when there is nothing to do: from then on nothing is claimed, and the caller
        must stop the worker (asking again gives the same answer). Otherwise why not, and the
        worker carries on."""
        async with self._cycle:
            if self._asleep is not None:
                return self._asleep
            wait = self.sleep_in()
            if wait is None:
                return "busy"
            if wait > 0:
                return "recently active"
            stages = sorted(self._registry)
            now = self._clock()
            async with self._sessionmaker() as db:
                if await periodic.schedule_due(
                    db, self._settings, stages, now=now, at_least=LAST_CALL
                ):
                    self.wake()
                    return "recurring jobs are due"
                ahead = await queue.outlook(db, within=STAY_FOR, stages=stages, now=now)
                if ahead.soon or ahead.running:
                    return "jobs are waiting"
                wake_at = await periodic.next_due(
                    db, self._settings, stages, at_least=self._wake_interval, now=now
                )
            self._asleep = Asleep(
                wake_in=max(0.0, (wake_at - now).total_seconds()),
                stages=stages,
                patient_stages=sorted(periodic.PATIENT_STAGES),
                patience=self._wake_interval.total_seconds(),
            )
        log.info("nothing to do; going to sleep", extra={"wake_at": wake_at.isoformat()})
        return self._asleep

    async def run(self, stop: asyncio.Event, hurry: asyncio.Event | None = None) -> None:
        listener = asyncio.create_task(self._listen(stop)) if self._listen_url else None
        self._last_job = time.monotonic()
        last_reclaim = float("-inf")
        last_schedule = float("-inf")
        log.info(
            "worker started",
            extra={
                "worker": self.worker_id,
                "stages": sorted(self._registry),
                "max_concurrency": self._limits.decoders.slots,
                "jobs_at_once": self._cap,
            },
        )
        try:
            while not stop.is_set():
                self._wake.clear()
                self._last_cycle = time.monotonic()
                try:
                    async with self._cycle:
                        if self._asleep is None:
                            ready = await self._check_keys()
                            if time.monotonic() - last_reclaim >= self._reclaim_interval:
                                last_reclaim = time.monotonic()
                                await self._reclaim()
                            if time.monotonic() - last_schedule >= self._schedule_interval:
                                last_schedule = time.monotonic()
                                await self._schedule()
                            if ready:
                                await self._claim_cycle()
                except Exception:
                    log.exception("queue cycle failed; retrying", extra={"worker": self.worker_id})
                await self._sleep(stop)
        finally:
            if listener:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
            await self._drain(hurry)
            log.info("worker stopped", extra={"worker": self.worker_id})

    # --- loop pieces ----------------------------------------------------------------------

    async def _check_keys(self) -> bool:
        """Whether to claim jobs now. Re-checks the key status when it is due (see the module
        docstring) and, when the keys become ready, revives the jobs that setup failures killed."""
        if self._key_checks:
            interval = (
                self._key_recheck_interval
                if self._keyring.status.code == READY
                else self._key_wait_interval
            )
            if self._keys_dirty or time.monotonic() - self._last_key_check >= interval:
                self._keys_dirty = False
                self._last_key_check = time.monotonic()
                try:
                    async with self._sessionmaker() as db:
                        await self._keyring.refresh(SqlKeyRepository(db))
                except Exception:
                    log.warning("key check failed; trying again", exc_info=True)
            ready = self._keyring.status.code == READY
        else:
            ready = True
        if ready != self._keys_ready:
            if ready:
                await self._revive_setup_dead()
                if self._keys_ready is False:
                    log.info("keys ready; claiming jobs", extra={"worker": self.worker_id})
            else:
                status = self._keyring.status
                log.log(
                    logging.ERROR if status.refused else logging.WARNING,
                    "not claiming jobs until the keys are ready (%s): %s",
                    status.code,
                    status.message,
                    extra={"worker": self.worker_id, "key_status": status.code},
                )
            self._keys_ready = ready
        return ready

    async def _revive_setup_dead(self) -> None:
        async with self._sessionmaker() as db:
            revived = await queue.revive_setup_dead(db, now=self._clock())
            await db.commit()
        if revived:
            log.warning(
                "queued again the jobs that died before setup was finished",
                extra={"revived": revived, "worker": self.worker_id},
            )

    async def _sleep(self, stop: asyncio.Event) -> None:
        waiters = {asyncio.create_task(self._wake.wait()), asyncio.create_task(stop.wait())}
        try:
            await asyncio.wait(waiters, timeout=self._poll, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def _reclaim(self) -> None:
        async with self._sessionmaker() as db:
            result = await queue.reclaim_expired(db, now=self._clock())
            await db.commit()
        if result.requeued or result.dead:
            log.warning(
                "reclaimed jobs with expired leases",
                extra={"requeued": result.requeued, "dead": result.dead},
            )

    async def _schedule(self) -> None:
        """Arm the recurring stages (trash sweep, orphan sweep) this worker has handlers for."""
        async with self._sessionmaker() as db:
            armed = await periodic.schedule_due(
                db, self._settings, self._registry.keys(), now=self._clock()
            )
        if armed:
            log.info("queued recurring jobs", extra={"count": armed})
            self.wake()

    def _loud(self) -> bool:
        """Quiet stages wait for the others, but not for a transcode, which can take hours."""
        return any(self._running.get(s) for s in STAGES_AHEAD - {STAGE_VIDEO})

    async def _claim_cycle(self) -> None:
        # The quiet jobs have places of their own: while they give way they must not be in the way.
        quiet = sum(self._running.get(s.stage, 0) for s in self._registry.values() if s.quiet)
        free = self._cap - (len(self._inflight) - quiet)
        quiet_free = 0 if self._loud() else max(0, QUIET_AT_ONCE - quiet)
        wanted = [
            queue.Wanted(
                stage=spec.stage,
                free=min(
                    quiet_free if spec.quiet else free,
                    spec.concurrency - self._running.get(spec.stage, 0),
                ),
                lease=spec.lease,
                idle=not self._running.get(spec.stage),
                decodes=spec.decodes,
                quiet=spec.quiet,
            )
            for spec in self._registry.values()
            # With a single slot, a transcode that runs holds up every thumbnail claimed now.
            if not (spec.decodes and self._limits.decoders.blocked)
        ]
        wanted = [w for w in wanted if w.free > 0]
        if not wanted:
            return
        decoding = sum(self._running.get(s.stage, 0) for s in self._registry.values() if s.decodes)
        places = max((s.concurrency for s in self._registry.values() if s.decodes), default=0)
        async with self._autocommit() as db:
            jobs = await queue.claim_due(
                db,
                worker_id=self.worker_id,
                wanted=wanted,
                batch=free,
                decode_free=max(0, places - decoding),
                quiet_free=quiet_free,
                ahead=STAGES_AHEAD & self._registry.keys(),
                now=self._clock(),
            )
        for job in jobs:
            self._inflight[job.id] = job
            self._running[job.stage] = self._running.get(job.stage, 0) + 1
            task = asyncio.create_task(self._run_job(job, self._registry[job.stage]))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    @contextlib.asynccontextmanager
    async def _autocommit(self) -> AsyncIterator[AsyncSession]:
        """For the single statements of the queue: one round trip, and committed when it returns."""
        async with autocommit_session(engine_of(self._sessionmaker())) as db:
            yield db

    # --- one job --------------------------------------------------------------------------

    def _get_store(self) -> "ObjectStore":
        if self._store is None:
            if self._store_factory is None:
                from openphotos.storage.factory import create_store

                self._store = create_store(self._settings)
            else:
                self._store = self._store_factory()
        return self._store

    async def _run_job(self, job: ClaimedJob, spec: StageSpec) -> None:
        jlog = ContextLogger(
            log,
            {
                "job_id": str(job.id),
                "stage": job.stage,
                "asset_id": str(job.asset_id) if job.asset_id else None,
                "attempt": job.attempts,
                "worker": self.worker_id,
            },
        )
        started = time.monotonic()
        self._note_activity(job)
        jlog.info("job started")
        outcome = "lost"
        finished = False
        lost, completing = asyncio.Event(), asyncio.Event()
        handler = asyncio.create_task(self._execute(job, spec, completing, jlog))
        beat = asyncio.create_task(self._heartbeat(job, spec, handler, lost, completing, jlog))
        try:
            outcome = await handler
            finished = True
        except asyncio.CancelledError:
            if lost.is_set():  # the lease was lost, not a shutdown
                outcome, finished = "lost", True
            else:
                outcome = "interrupted"
                raise
        except Exception:
            jlog.exception("job bookkeeping failed; the lease will expire and the job be reclaimed")
            finished = True
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)
            if finished:
                self._inflight.pop(job.id, None)
            self._note_activity(job)
            self._running[job.stage] = max(self._running.get(job.stage, 1) - 1, 0)
            jlog.info(
                "job %s",
                outcome,
                extra={"outcome": outcome, "duration_ms": int((time.monotonic() - started) * 1000)},
            )
            self._wake.set()

    def _note_activity(self, job: ClaimedJob, *, worked: bool = False) -> None:
        """The time of the last job, for ``sleep_in``."""
        self._last_job = time.monotonic()
        if worked or job.stage not in self._housekeeping:
            self._last_work = self._last_job

    async def _execute(
        self,
        job: ClaimedJob,
        spec: StageSpec,
        completing: asyncio.Event,
        jlog: logging.LoggerAdapter[logging.Logger],
    ) -> str:
        """Run the handler; returns ``succeeded``, ``cancelled``, ``retry``, ``waiting``, ``dead``
        or ``lost``.
        ``completing`` is set once the job's row says that it is done (not committed yet)."""
        error: str
        retryable = True
        waiting: str | None = None
        async with self._sessionmaker() as session:
            ctx = JobContext(
                job=job,
                session=session,
                settings=self._settings,
                keyring=self._keyring,
                log=jlog,
                _store=self._get_store,
                _storage=self._storage.get if self._storage is not None else None,
                limits=self._limits,
            )
            try:
                async with asyncio.timeout(spec.timeout) as ctx.deadline:
                    await spec.handler(ctx)
            except asyncio.CancelledError:
                await session.rollback()
                await ctx.settle(committed=False)
                raise
            except NotWanted:
                await session.rollback()
                await ctx.settle(committed=False)
                await queue.cancel(session, job.id, worker_id=job.worker_id, now=self._clock())
                await session.commit()
                return "cancelled"
            except PermanentError as exc:
                await session.rollback()
                error, retryable = f"{exc}", False
            except TimeoutError:
                await session.rollback()
                error = f"timed out after {spec.timeout:g}s"
            except Exception as exc:
                await session.rollback()
                error = f"{type(exc).__name__}: {exc}"
                if any(isinstance(c, KeyLifecycleError) for c in _causes(exc)):
                    self.keys_changed()  # the keys may have changed under us: check them now
                waiting = waiting_reason(exc, self._keyring)
                if waiting is None:
                    jlog.warning("job failed", exc_info=True)
            else:
                try:
                    ok = await queue.complete(
                        session, job.id, job.worker_id, version=spec.version, now=self._clock()
                    )
                except BaseException:  # certainly not committed
                    await session.rollback()
                    await ctx.settle(committed=False)
                    raise
                if ok:
                    completing.set()  # the row is ours until the commit: the lease cannot be lost
                    await session.commit()
                    if ctx.worked:
                        self._note_activity(job, worked=True)
                    await ctx.settle(committed=True)
                    return "succeeded"
                await session.rollback()
                await ctx.settle(committed=False)
                return "lost"
            await ctx.settle(committed=False)
        if waiting is not None:
            async with self._sessionmaker() as db:
                held = await queue.defer(
                    db,
                    job.id,
                    job.worker_id,
                    waiting,
                    error,
                    delay={
                        queue.REASON_SCRATCH_BUSY: SCRATCH_BUSY_DELAY,
                        queue.REASON_MODEL_UNAVAILABLE: MODEL_UNAVAILABLE_DELAY,
                    }.get(waiting, self._defer_delay),
                    now=self._clock(),
                )
                await db.commit()
            if not held:
                return "lost"
            jlog.info(
                "job put back, it cannot run yet (%s); the attempt does not count",
                waiting,
                extra={"reason": waiting, "error": error},
            )
            return "waiting"
        async with self._sessionmaker() as db:
            status = await queue.fail(
                db, job.id, job.worker_id, error, retryable=retryable, now=self._clock()
            )
            await db.commit()
        if status is None:
            return "lost"
        if status == "dead":
            jlog.error("job dead-lettered", extra={"error": error})
            return "dead"
        return "retry"

    async def _heartbeat(
        self,
        job: ClaimedJob,
        spec: StageSpec,
        handler: "asyncio.Task[str]",
        lost: asyncio.Event,
        completing: asyncio.Event,
        jlog: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        interval = max(spec.lease.total_seconds() / 3, 0.05)
        while True:
            await asyncio.sleep(interval)
            if completing.is_set():
                return
            try:
                async with self._autocommit() as db:
                    ok = await queue.heartbeat(
                        db, job.id, job.worker_id, lease=spec.lease, now=self._clock()
                    )
            except Exception:
                jlog.warning("heartbeat failed; will retry", exc_info=True)
                continue
            if not ok and not completing.is_set():
                jlog.warning("job lost its lease (reclaimed or cancelled); stopping the handler")
                lost.set()
                handler.cancel()
                return

    # --- shutdown -------------------------------------------------------------------------

    async def _drain(self, hurry: asyncio.Event | None) -> None:
        tasks = set(self._tasks)
        if tasks:
            log.info(
                "draining",
                extra={"running": len(tasks), "grace_seconds": self._grace},
            )

            async def grace_period() -> None:
                await asyncio.wait(tasks, timeout=self._grace)

            async def hurried() -> None:
                if hurry is not None:
                    await hurry.wait()
                else:
                    await asyncio.Event().wait()

            helpers = [asyncio.ensure_future(grace_period()), asyncio.ensure_future(hurried())]
            await asyncio.wait(helpers, return_when=asyncio.FIRST_COMPLETED)
            for w in helpers:
                w.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            pending = [t for t in tasks if not t.done()]
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        await self._release_inflight()

    async def _release_inflight(self) -> None:
        jobs = list(self._inflight.values())
        if not jobs:
            return
        async with self._sessionmaker() as db:
            released = 0
            for job in jobs:
                if await queue.release(db, job.id, job.worker_id, now=self._clock()):
                    released += 1
            await db.commit()
        self._inflight.clear()
        log.warning("released unfinished jobs on shutdown", extra={"released": released})

    # --- LISTEN ---------------------------------------------------------------------------

    async def _listen(self, stop: asyncio.Event) -> None:
        import psycopg

        listen_url = self._listen_url or ""
        failures = 0
        while not stop.is_set():
            try:
                # Keepalives and the probe below notice a connection that died without a word (a
                # NAT or firewall on the way to a hosted database dropped it).
                async with await psycopg.AsyncConnection.connect(
                    listen_url,
                    autocommit=True,
                    connect_timeout=10,
                    keepalives=1,
                    keepalives_idle=30,
                    keepalives_interval=10,
                    keepalives_count=3,
                ) as conn:
                    await conn.execute(f"LISTEN {queue.NOTIFY_CHANNEL}")
                    await conn.execute(f"LISTEN {KEYS_NOTIFY_CHANNEL}")
                    self._listening = True
                    if failures:
                        log.info("job listener reconnected after %d failed attempts", failures)
                    else:
                        log.info("listening for job and key notifications")
                    failures = 0
                    self.keys_changed()  # a key change may have been missed while disconnected
                    self._wake.set()  # so may a job: claim now instead of at the next poll
                    while not stop.is_set():
                        async for note in conn.notifies(timeout=self._listen_probe):
                            if note.channel == KEYS_NOTIFY_CHANNEL:
                                self.keys_changed()
                            self._wake.set()
                        await conn.execute("SELECT 1")  # quiet for a while: is it still alive?
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                log.warning(
                    "job listener lost (%s); polling every %.0f s, reconnecting in %.1f s",
                    exc,
                    self._poll,
                    self._listen_delay(failures),
                )
            finally:
                self._listening = False
            if stop.is_set():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._listen_delay(max(failures, 1)))

    def _listen_delay(self, failures: int) -> float:
        """Wait before reconnect number ``failures`` (1 for the first): doubling from
        ``listen_reconnect_delay`` up to ``listen_max_reconnect_delay``, with jitter. Jobs keep
        flowing meanwhile: the loop polls every ``poll_interval`` seconds."""
        base = min(
            self._listen_max_reconnect,
            self._listen_reconnect * 2 ** max(0, failures - 1),
        )
        return base * random.uniform(0.75, 1.25)  # noqa: S311 - jitter, not security
