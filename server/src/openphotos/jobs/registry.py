"""Stage handlers: ``@register("thumb", version="1", concurrency=4, timeout=120)``.

A handler is ``async def handler(ctx: JobContext) -> None``. It runs inside a database
transaction (``ctx.session``) that the worker commits together with marking the job succeeded,
so a handler's writes and its completion are atomic; if the lease was lost meanwhile, the
writes roll back. Raise ``PermanentError`` for a failure that retrying cannot fix (the job goes
straight to ``dead``); any other exception retries with backoff until the attempt budget is
spent. Handlers must be idempotent: a job can run again after a crash.

``version`` is recorded on every job that succeeds. Bump it when the handler's output changes
(a new model, a parser fix) and call ``openphotos.jobs.queue.rerun_stale`` to re-queue the
stage for everything that ran under an older version.

Later pipeline issues add a module that registers its stages and import it in
``load_handlers`` below.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.jobs.queue import DEFAULT_MAX_ATTEMPTS, STAGE_RE, ClaimedJob

if TYPE_CHECKING:
    from openphotos.keys.keyring import Keyring
    from openphotos.storage.protocol import ObjectStore

DEFAULT_LEASE = timedelta(minutes=10)


class PermanentError(Exception):
    """The job can never succeed (corrupt input, unsupported format): do not retry."""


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
    worked: bool = field(default=False, init=False)

    def did_work(self) -> None:
        """For a recurring stage: this run found something to do, and the next may too. A worker
        that sleeps when idle then stays up as after any other job (``Worker.sleep_in``)."""
        self.worked = True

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


REGISTRY: dict[str, StageSpec] = {}


def register(
    stage: str,
    *,
    version: str,
    concurrency: int = 1,
    timeout: float = 300.0,
    lease: timedelta = DEFAULT_LEASE,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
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
            stage, handler, version, concurrency, timeout, lease, max_attempts
        )
        return handler

    return decorator


def load_handlers() -> dict[str, StageSpec]:
    """Import every module that registers handlers and return the registry."""
    from openphotos.jobs import (  # noqa: F401
        backup,
        builtin,
        keys,
        location,
        metadata,
        places,
        thumbs,
        tiles,
        trash,
        video,
    )
    from openphotos.sharing import mail  # noqa: F401
    from openphotos.uploads import jobs  # noqa: F401

    return REGISTRY
