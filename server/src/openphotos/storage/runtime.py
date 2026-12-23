"""The store the application uses at runtime.

``StoreProvider`` loads the saved bucket connection (credentials unsealed with the master key from
the keyring) and falls back to the environment settings (``create_store``) when nothing is saved,
which is what development and the tests use. The instance is cached. After a save, or when the last
look at the saved connection is older than ``CACHE_TTL_S`` (so other API processes pick up a
change), it is read again, and replaced only if it changed: a new store has to open new connections
to the bucket. A connection without saved credentials is always replaced: its keys come from the
machine (a shared credentials file, for example), and may have been changed there.

While nothing is saved and the environment names no usable bucket (a production instance whose
owner has not finished the setup wizard yet), ``get`` raises ``StorageNotConfigured``: the worker
puts a job that needs the bucket back without counting the attempt, and the orphan sweep skips.
"""

import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any, cast

import anyio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.crypto import MasterKey
from openphotos.storage.connection import build_store
from openphotos.storage.factory import StorageConfigError, StorageNotConfigured, create_store
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.saved import load_row, open_credentials, row_settings

log = logging.getLogger("openphotos.storage")

CACHE_TTL_S = 60.0


def is_environment_managed(settings: Settings) -> bool:
    """Whether the operator configured a bucket through the environment (so the wizard is off)."""
    return settings.storage_provider != "file"


class StoreProvider:
    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        keys: Callable[[], tuple[MasterKey, uuid.UUID]],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._sessionmaker = sessionmaker
        self._keys = keys
        self._clock = clock
        self._lock = anyio.Lock()
        self._store: ObjectStore | None = None
        self._loaded_at = 0.0
        self._loaded_from: object = None
        self._retired: list[ObjectStore] = []

    async def get(self, db: AsyncSession | None = None) -> ObjectStore:
        """The bucket. A request passes its own session as ``db``: whoever holds a connection must
        not wait for another one, or for someone who does, because when all requests do that none
        of them goes on. ``db`` is left as it was: with its connection, or without one."""
        if self._store is not None and self._clock() - self._loaded_at < CACHE_TTL_S:
            return self._store
        if is_environment_managed(self._settings):
            return await self._current(None)
        if db is None:
            async with self._sessionmaker() as own:
                return await self.get(own)
        held = db.in_transaction()
        try:
            await db.connection()  # before the lock, which others wait for with theirs
            return await self._current(db)
        finally:
            if not held:
                await db.rollback()

    async def _current(self, db: AsyncSession | None) -> ObjectStore:
        async with self._lock:
            if self._store is None or self._clock() - self._loaded_at >= CACHE_TTL_S:
                fresh, source = await self._load(db)
                if fresh is not None:
                    if self._store is not None:
                        self._retired.append(self._store)
                    self._store, self._loaded_from = fresh, source
                self._loaded_at = self._clock()
            return cast(ObjectStore, self._store)

    async def _load(self, db: AsyncSession | None) -> tuple[ObjectStore | None, object]:
        """The store and what it was made from. No store: the current one was made from the same."""
        if db is not None:
            row = await load_row(db)
            if row is not None:
                master, instance_id = None, None
                source: object = (row.id, row_settings(row))
                if row.credentials_enc is not None:
                    master, instance_id = self._keys()
                    source = (source, bytes(row.credentials_enc), master.key_id, instance_id)
                    if self._store is not None and source == self._loaded_from:
                        return None, source
                credentials = None
                if master is not None and instance_id is not None:
                    credentials = open_credentials(master, row, instance_id=instance_id)
                return build_store(row_settings(row), credentials), source
            try:
                return create_store(self._settings), None
            except StorageConfigError as exc:
                raise StorageNotConfigured(
                    f"no bucket is connected yet; the owner connects one in the setup wizard "
                    f"({exc})"
                ) from exc
        return create_store(self._settings), None

    def reload(self) -> None:
        """Drop the cached store: the next ``get`` loads the saved connection again.

        The old store is closed at shutdown, not now, because requests may still be using it.
        """
        if self._store is not None:
            self._retired.append(self._store)
        self._store = None

    async def aclose(self) -> None:
        stores = [*self._retired, *([self._store] if self._store else [])]
        self._store, self._retired = None, []
        for store in stores:
            closer: Any = getattr(store, "aclose", None)
            if closer is not None:
                with contextlib.suppress(Exception):
                    await closer()
