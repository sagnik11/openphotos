"""Stage handlers: ``@register("thumb", version="1", concurrency=4, timeout=120)``.

A handler is ``async def handler(ctx: JobContext) -> None``. It runs inside a database
transaction (``ctx.session``) that the worker commits together with marking the job succeeded,
so a handler's writes and its completion are atomic; if the lease was lost meanwhile, the
writes roll back. Raise ``PermanentError`` for a failure that retrying cannot fix (the job goes
straight to ``dead``); any other exception retries with backoff until the attempt budget is
spent. Handlers must be idempotent: a job can run again after a crash.

What must happen outside the transaction goes in ``ctx.on_commit`` (delete the objects that were
replaced) and ``ctx.on_rollback`` (delete the new ones). The database may be a quarter of a second
away: keep a handler's statements few, use ``ctx.reader`` for what is read before the slow part,
and touch ``ctx.session`` (one pooled connection until the end) only for the writes.

Many jobs run at once. The parts that need a core or much memory take turns: ``ctx.decoder()``
around a decoder child or ffmpeg, ``ctx.buffer(size)`` around an original held in memory
(``openphotos.jobs.limits``). A stage that uses the decoder says so with ``decodes=True``: such
stages are claimed strictly by priority, so deep-zoom tiles wait for the last thumbnail. A stage
that nobody waits for says ``quiet=True`` (smart search, faces): of all quiet stages together
``limits.QUIET_AT_ONCE`` jobs run at a time, and none starts while an upload, a picture, a video or
a backup waits. What needs a core in them goes in ``ctx.turn()``: one of them computes at a time,
and none while such work runs.

Raise ``NotWanted`` when the feature was switched off meanwhile: the job ends ``cancelled``.

``version`` is recorded on every job that succeeds. Bump it when the handler's output changes
(a new model, a parser fix) and call ``openphotos.jobs.queue.rerun_stale`` to re-queue the
stage for everything that ran under an older version.

Later pipeline issues add a module that registers its stages and import it in
``load_handlers`` below.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.db.session import autocommit_session, engine_of
from openphotos.jobs.limits import Limits
from openphotos.jobs.queue import DEFAULT_MAX_ATTEMPTS, STAGE_RE, ClaimedJob

if TYPE_CHECKING:
    from openphotos.keys.keyring import Keyring
    from openphotos.storage.protocol import ObjectStore

DEFAULT_LEASE = timedelta(minutes=10)


class PermanentError(Exception):
    """The job can never succeed (corrupt input, unsupported format): do not retry."""


class NotWanted(Exception):  # noqa: N818 - not an error: nobody wants the result any more
    """What the job is for was switched off or paused since it was queued: it ends ``cancelled``,
    and whoever wants it again queues it with ``force``."""


@dataclass
class JobContext:
    """What a handler gets: the job, a database session and access to storage and keys."""

    job: ClaimedJob
    session: AsyncSession
    settings: Settings
    keyring: "Keyring"
    log: logging.LoggerAdapter[logging.Logger]
    _store: Callable[[], "ObjectStore"] = field(repr=False)
    _storage: Callable[[], Awaitable["ObjectStore"]] | None = field(default=None, repr=False)
    limits: Limits = field(default_factory=Limits, repr=False)
    deadline: asyncio.Timeout | None = field(default=None, repr=False)
    worked: bool = field(default=False, init=False)
    _on_commit: list[Callable[[], Awaitable[None]]] = field(default_factory=list, init=False)
    _on_rollback: list[Callable[[], Awaitable[None]]] = field(default_factory=list, init=False)

    def did_work(self) -> None:
        """For a recurring stage: this run found something to do, and the next may too. A worker
        that sleeps when idle then stays up as after any other job (``Worker.sleep_in``)."""
        self.worked = True

    @contextlib.asynccontextmanager
    async def reader(self) -> AsyncIterator[AsyncSession]:
        """A session without a transaction, for reading before the slow part of the job: one round
        trip per query, and nothing is held afterwards."""
        async with autocommit_session(engine_of(self.session)) as db:
            yield db

    def on_commit(self, action: Callable[[], Awaitable[None]]) -> None:
        """Run ``action`` once the job's writes and its completion are committed."""
        self._on_commit.append(action)

    def on_rollback(self, action: Callable[[], Awaitable[None]]) -> None:
        """Run ``action`` if they are certainly not going to be. A commit whose outcome is unknown
        (the connection broke) runs neither."""
        self._on_rollback.append(action)

    async def settle(self, *, committed: bool) -> None:
        """Called by the worker, once, after the commit or the rollback."""
        actions = self._on_commit if committed else self._on_rollback
        self._on_commit, self._on_rollback = [], []
        for action in actions:
            try:
                await action()
            except Exception:
                self.log.warning("clean-up after the job failed", exc_info=True)

    @contextlib.asynccontextmanager
    async def decoder(self, *, long: bool = False) -> AsyncIterator[None]:
        """Hold a decoder slot. Waiting for it does not count towards the stage's timeout."""
        slot = self.limits.decoders.slot(self.job.priority, long=long)
        async with contextlib.AsyncExitStack() as stack:
            async with self._off_the_clock():
                await stack.enter_async_context(slot)
            yield

    @contextlib.asynccontextmanager
    async def buffer(self, size: int) -> AsyncIterator[None]:
        """Hold ``size`` bytes of the budget for originals in memory; take it before
        ``decoder``."""
        async with contextlib.AsyncExitStack() as stack:
            async with self._off_the_clock():
                await stack.enter_async_context(self.limits.buffers.hold(size))
            yield

    @contextlib.asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        """For the computing of a quiet stage. Waiting for it does not count towards the timeout.
        Hold no transaction."""
        async with contextlib.AsyncExitStack() as stack:
            async with self._off_the_clock():
                await stack.enter_async_context(self.limits.quiet.turn())
            yield

    @contextlib.asynccontextmanager
    async def _off_the_clock(self) -> AsyncIterator[None]:
        when = self.deadline.when() if self.deadline is not None else None
        if self.deadline is None or when is None:
            yield
            return
        clock = asyncio.get_running_loop().time
        left = when - clock()
        self.deadline.reschedule(None)
        try:
            yield
        finally:
            self.deadline.reschedule(clock() + left)

    @property
    def store(self) -> "ObjectStore":
        """The object store from the storage factory (created on first use, shared)."""
        return self._store()

    async def object_store(self) -> "ObjectStore":
        """The bucket the API uses: the connection saved through ``/api/admin/storage`` when
        the worker has a ``StoreProvider``, else ``store``."""
        if self._storage is not None:
            return await self._storage()
        return self._store()


Handler = Callable[[JobContext], Awaitable[None]]


@dataclass(frozen=True)
class StageSpec:
    stage: str
    handler: Handler
    version: str
    concurrency: int  # jobs of this stage running at once in one worker
    timeout: float  # seconds; the handler is cancelled and the attempt fails
    lease: timedelta  # crash-recovery lease, extended by heartbeats while the job runs
    max_attempts: int
    decodes: bool = False  # it takes a decoder slot
    quiet: bool = False  # few at a time with the other quiet stages, and only if nobody waits


REGISTRY: dict[str, StageSpec] = {}


def register(
    stage: str,
    *,
    version: str,
    concurrency: int = 1,
    timeout: float = 300.0,
    lease: timedelta = DEFAULT_LEASE,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    decodes: bool = False,
    quiet: bool = False,
    registry: dict[str, StageSpec] | None = None,
) -> Callable[[Handler], Handler]:
    if not STAGE_RE.match(stage):
        raise ValueError(f"invalid stage name {stage!r}")
    if concurrency < 1 or timeout <= 0 or max_attempts < 1:
        raise ValueError("concurrency and max_attempts must be >= 1 and timeout > 0")
    target = REGISTRY if registry is None else registry

    def decorator(handler: Handler) -> Handler:
        if stage in target:
            raise ValueError(f"stage {stage!r} already has a handler")
        target[stage] = StageSpec(
            stage, handler, version, concurrency, timeout, lease, max_attempts, decodes, quiet
        )
        return handler

    return decorator


def load_handlers() -> dict[str, StageSpec]:
    """Import every module that registers handlers and return the registry."""
    from openphotos.auth import mail as account_mail  # noqa: F401
    from openphotos.jobs import (  # noqa: F401
        backup,
        bring_back,
        builtin,
        embed,
        faces,
        keys,
        location,
        metadata,
        ml,
        places,
        text,
        thumbs,
        tiles,
        trash,
        video,
    )
    from openphotos.sharing import mail  # noqa: F401
    from openphotos.uploads import jobs  # noqa: F401

    return REGISTRY
