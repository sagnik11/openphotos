"""The worker loop: claim, run, heartbeat, finish; wake on NOTIFY, poll as a fallback.

One ``Worker`` is one asyncio event loop. Per-stage concurrency comes from the registry and a
global cap bounds the total. Each running job has

* its own database session (the handler's transaction, committed together with completion),
* a heartbeat task that extends the lease every third of its length and cancels the handler if
  the job was taken away (lease reclaimed, cancelled).

Shutdown (``stop`` set): no new claims; running jobs get ``grace`` seconds to finish; whatever
is still running is cancelled and released back to ``queued`` with its attempt refunded.
A second signal (``hurry``) skips the remaining grace.
"""

import asyncio
import contextlib
import logging
import os
import socket
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.jobs import periodic, queue
from openphotos.jobs.queue import ClaimedJob
from openphotos.jobs.registry import REGISTRY, JobContext, PermanentError, StageSpec
from openphotos.keys.keyring import Keyring

if TYPE_CHECKING:
    from openphotos.storage.protocol import ObjectStore
    from openphotos.storage.runtime import StoreProvider

log = logging.getLogger("openphotos.worker")


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


def default_max_concurrency() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


def listen_dsn(database_url: str) -> str:
    """A libpq URL for the LISTEN connection from the SQLAlchemy URL (drops ``+psycopg``)."""
    url = make_url(database_url).set(drivername="postgresql")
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
        clock: Callable[[], datetime] = queue.utcnow,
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
        self._cap = max_concurrency or default_max_concurrency()
        self._clock = clock
        self._store_factory = store_factory
        self._storage = storage
        self._store: ObjectStore | None = None
        self._wake = asyncio.Event()
        self._inflight: dict[uuid.UUID, ClaimedJob] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._running: dict[str, int] = {}
        self._listening = False
        self._rotation = 0

    # --- public ---------------------------------------------------------------------------

    @property
    def listening(self) -> bool:
        return self._listening

    def wake(self) -> None:
        self._wake.set()

    async def run(self, stop: asyncio.Event, hurry: asyncio.Event | None = None) -> None:
        listener = asyncio.create_task(self._listen(stop)) if self._listen_url else None
        last_reclaim = float("-inf")
        last_schedule = float("-inf")
        log.info(
            "worker started",
            extra={
                "worker": self.worker_id,
                "stages": sorted(self._registry),
                "max_concurrency": self._cap,
            },
        )
        try:
            while not stop.is_set():
                self._wake.clear()
                try:
                    if time.monotonic() - last_reclaim >= self._reclaim_interval:
                        last_reclaim = time.monotonic()
                        await self._reclaim()
                    if time.monotonic() - last_schedule >= self._schedule_interval:
                        last_schedule = time.monotonic()
                        await self._schedule()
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

    async def _claim_cycle(self) -> None:
        specs = sorted(self._registry.values(), key=lambda s: s.stage)
        if specs:  # rotate the start so a busy stage cannot starve the others under the cap
            self._rotation = (self._rotation + 1) % len(specs)
            specs = specs[self._rotation :] + specs[: self._rotation]
        for spec in specs:
            free = min(
                spec.concurrency - self._running.get(spec.stage, 0),
                self._cap - len(self._inflight),
            )
            if free <= 0:
                continue
            async with self._sessionmaker() as db:
                jobs = await queue.claim(
                    db,
                    worker_id=self.worker_id,
                    batch=free,
                    lease=spec.lease,
                    stages=[spec.stage],
                    now=self._clock(),
                )
                await db.commit()
            for job in jobs:
                self._inflight[job.id] = job
                self._running[job.stage] = self._running.get(job.stage, 0) + 1
                task = asyncio.create_task(self._run_job(job, spec))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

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
        jlog = logging.LoggerAdapter(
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
        jlog.info("job started")
        outcome = "lost"
        finished = False
        lost = asyncio.Event()
        handler = asyncio.create_task(self._execute(job, spec, jlog))
        beat = asyncio.create_task(self._heartbeat(job, spec, handler, lost, jlog))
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
            self._running[job.stage] = max(self._running.get(job.stage, 1) - 1, 0)
            jlog.info(
                "job %s",
                outcome,
                extra={"outcome": outcome, "duration_ms": int((time.monotonic() - started) * 1000)},
            )
            self._wake.set()

    async def _execute(
        self, job: ClaimedJob, spec: StageSpec, jlog: logging.LoggerAdapter[logging.Logger]
    ) -> str:
        """Run the handler; returns ``succeeded``, ``retry``, ``dead`` or ``lost``."""
        error: str
        retryable = True
        async with self._sessionmaker() as session:
            ctx = JobContext(
                job=job,
                session=session,
                settings=self._settings,
                keyring=self._keyring,
                log=jlog,
                _store=self._get_store,
                _storage=self._storage.get if self._storage is not None else None,
            )
            try:
                async with asyncio.timeout(spec.timeout):
                    await spec.handler(ctx)
            except asyncio.CancelledError:
                await session.rollback()
                raise
            except PermanentError as exc:
                await session.rollback()
                error, retryable = f"{exc}", False
            except TimeoutError:
                await session.rollback()
                error = f"timed out after {spec.timeout:g}s"
            except Exception as exc:
                await session.rollback()
                jlog.warning("job failed", exc_info=True)
                error = f"{type(exc).__name__}: {exc}"
            else:
                ok = await queue.complete(
                    session, job.id, job.worker_id, version=spec.version, now=self._clock()
                )
                if ok:
                    await session.commit()
                    return "succeeded"
                await session.rollback()
                return "lost"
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
        jlog: logging.LoggerAdapter[logging.Logger],
    ) -> None:
        interval = max(spec.lease.total_seconds() / 3, 0.05)
        while True:
            await asyncio.sleep(interval)
            try:
                async with self._sessionmaker() as db:
                    ok = await queue.heartbeat(
                        db, job.id, job.worker_id, lease=spec.lease, now=self._clock()
                    )
                    await db.commit()
            except Exception:
                jlog.warning("heartbeat failed; will retry", exc_info=True)
                continue
            if not ok:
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
        while not stop.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(
                    listen_url, autocommit=True
                ) as conn:
                    await conn.execute(f"LISTEN {queue.NOTIFY_CHANNEL}")
                    self._listening = True
                    log.info("listening for job notifications")
                    async for _ in conn.notifies():
                        self._wake.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("job listener lost (%s); polling until it reconnects", exc)
            finally:
                self._listening = False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=5.0)
