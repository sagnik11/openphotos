"""The frame around one ``embed``, ``faces`` or ``text`` job::

    @register(STAGE_FACES, version="1", quiet=True, timeout=300)
    async def faces(ctx: JobContext) -> None:
        async with work.item(ctx, PEOPLE) as item:
            ...  # read what is needed with ctx.reader(); if it is done already: item.skip(); return
            async with ctx.turn(), item.onnx("detect") as session:
                out = await session.run({"input": picture})
            ...  # write with ctx.session

It ends the job (``NotWanted``) when the feature was switched off or paused since it was queued,
fetches the models, measures the time, and writes the progress together with the job's result: two
statements more than the work itself. The time is what passed since the job before it ended
(``jobs.limits.Quiet``), so it says how long the next photos take and what they cost.
"""

import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from sqlalchemy import text

from openphotos.db.session import autocommit_session, engine_of
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, NotWanted
from openphotos.ml import features, files, manifest, progress
from openphotos.ml.features import Feature
from openphotos.ml.sessions import SESSIONS, Session, Sessions

RETRY_MODEL_SECONDS = 600

T = TypeVar("T")


@contextlib.asynccontextmanager
async def _after(first: Awaitable[None]) -> AsyncIterator[None]:
    await first
    yield


class Item:
    def __init__(self, ctx: JobContext, feature: Feature, sessions: Sessions) -> None:
        self._ctx = ctx
        self._feature = feature
        self._sessions = sessions
        self.model = manifest.model(feature.name)
        self.preparing = (0.0, 0.0)  # seconds, processor seconds
        self.skipped = False

    def skip(self) -> None:
        """The work was done already, or the photo is gone: its time says nothing about others."""
        self.skipped = True

    async def _obtain(self, file: manifest.ModelFile) -> bytes:
        async def fetching() -> None:
            async with autocommit_session(engine_of(self._ctx.session)) as db:
                await progress.set_state(db, self._feature, progress.PREPARING)

        store = await self._ctx.object_store()
        return await files.obtain(store, file, source=files.fetch, fetching=fetching)

    @contextlib.asynccontextmanager
    async def _timed(
        self, loading: contextlib.AbstractAsyncContextManager[Any]
    ) -> AsyncIterator[Any]:
        started = time.monotonic(), time.process_time()
        async with loading as loaded:
            self.preparing = (
                self.preparing[0] + time.monotonic() - started[0],
                self.preparing[1] + time.process_time() - started[1],
            )
            yield loaded

    def onnx(self, name: str) -> contextlib.AbstractAsyncContextManager[Session]:
        """The model file ``name`` of the manifest, ready to run."""
        return self._timed(self._sessions.onnx(self.model.files[name], self._obtain))

    def opened(
        self, name: str, open_: Callable[[bytes], T]
    ) -> contextlib.AbstractAsyncContextManager[T]:
        """A file of the manifest that is no model, as ``open_`` makes it of its bytes."""
        return self._timed(self._sessions.use(self.model.files[name], self._obtain, open_))

    async def keep(self, *names: str) -> None:
        """Have these files of the model in the bucket too, for the api."""
        store = await self._ctx.object_store()
        async with self._timed(_after(files.keep(store, [self.model.files[n] for n in names]))):
            pass


@contextlib.asynccontextmanager
async def item(
    ctx: JobContext, feature: Feature, *, sessions: Sessions = SESSIONS
) -> AsyncIterator[Item]:
    pace = ctx.limits.quiet
    started = pace.now()
    async with ctx.reader() as db:
        if not feature.allowed(ctx.settings) or not await features.wanted(
            db, feature, ctx.job.library_id
        ):
            raise NotWanted
    this = Item(ctx, feature, sessions)
    try:
        yield this
    except files.ModelUnavailable as exc:
        await _no_model(ctx, feature, exc)
        raise
    # What was skipped is left to the next one: it says nothing about others.
    seconds, cpu = (0.0, 0.0) if this.skipped else pace.took(started)
    if await progress.record(
        ctx.session,
        ctx.settings,
        feature,
        seconds=max(0.0, seconds - this.preparing[0]),
        cpu_seconds=max(0.0, cpu - this.preparing[1]),
        preparing=this.preparing,
        timed=not this.skipped,
    ):
        await features.arm_backfill(ctx.session)


async def _no_model(ctx: JobContext, feature: Feature, exc: files.ModelUnavailable) -> None:
    """Say so, and have the other jobs wait as long as this one: each would ask the source again."""
    async with autocommit_session(engine_of(ctx.session)) as db:
        await progress.set_state(db, feature, progress.FAILED, error=str(exc))
        await db.execute(
            text(
                "UPDATE jobs SET run_after = GREATEST(run_after, "
                "CAST(:now AS timestamptz) + make_interval(secs => :wait)) "
                "WHERE stage = :stage AND status = 'queued'"
            ),
            {"stage": feature.stage, "wait": RETRY_MODEL_SECONDS, "now": queue.utcnow()},
        )
