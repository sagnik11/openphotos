"""The store the application uses at runtime.

``StoreProvider`` loads the saved bucket connection (credentials unsealed with the master key from
the keyring) and falls back to the environment settings (``create_store``) when nothing is saved,
which is what development and the tests use. The instance is cached and reloaded after a save or
when the cache is older than ``CACHE_TTL_S`` (so other API processes pick up a change).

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
        self._retired: list[ObjectStore] = []

    async def get(self) -> ObjectStore:
        if self._store is not None and self._clock() - self._loaded_at < CACHE_TTL_S:
            return self._store
        async with self._lock:
            if self._store is None or self._clock() - self._loaded_at >= CACHE_TTL_S:
                fresh = await self._load()
                if self._store is not None:
                    self._retired.append(self._store)
                self._store, self._loaded_at = fresh, self._clock()
            return cast(ObjectStore, self._store)

    async def _load(self) -> ObjectStore:
        if not is_environment_managed(self._settings):
            async with self._sessionmaker() as db:
                row = await load_row(db)
                if row is not None:
                    credentials = None
                    if row.credentials_enc is not None:
                        master, instance_id = self._keys()
                        credentials = open_credentials(master, row, instance_id=instance_id)
                    return build_store(row_settings(row), credentials)
            try:
                return create_store(self._settings)
            except StorageConfigError as exc:
                raise StorageNotConfigured(
                    f"no bucket is connected yet; the owner connects one in the setup wizard "
                    f"({exc})"
                ) from exc
        return create_store(self._settings)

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
