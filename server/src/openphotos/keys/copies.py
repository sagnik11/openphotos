"""Remembers, per process, which library keys have a confirmed copy in the bucket.

``KeyCopies.ensure`` stands in front of every upload (``openphotos.uploads.service``): a file is
accepted only under a key whose copy was read back from the bucket the file goes to, and a missing
copy is written on the spot. So a new member's first upload, or the first one after a library-key
rotation, publishes the key without anyone noticing, and a bucket that cannot be written refuses
the upload instead of storing a photo that only the database could open.

An answer counts for ``CONFIRMED_SECONDS`` and only for the store object it was given for: a saved
or changed bucket connection makes a new one (``storage.runtime.StoreProvider``), and so everything
is confirmed again in the new bucket. A failure is remembered for ``FAILED_SECONDS``, so that
requests during an outage are refused at once instead of queueing for the key lock.
"""

import asyncio
import time
import uuid
from collections.abc import Callable

from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.keys.envelopes import envelope_key
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.publish import publish_envelopes
from openphotos.keys.repo import KeyRepository
from openphotos.storage.errors import StorageError
from openphotos.storage.protocol import ObjectStore

CONFIRMED_SECONDS = 300.0
FAILED_SECONDS = 5.0
ENSURE_SECONDS = 15.0  # an upload waits at most about this long for the bucket


class KeyCopies:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._store: ObjectStore | None = None
        self._confirmed: dict[str, float] = {}
        self._failed: dict[str, tuple[StorageError | KeyLifecycleError, float]] = {}
        self._lock = asyncio.Lock()

    def _is_confirmed(self, store: ObjectStore, name: str) -> bool:
        return self._store is store and self._confirmed.get(name, 0.0) > self._clock()

    async def ensure(
        self,
        master: MasterKey,
        instance_id: uuid.UUID,
        repo: KeyRepository,
        store: ObjectStore,
        *,
        library_id: uuid.UUID,
        version: int,
    ) -> None:
        """Return once this library key is confirmed in ``store``; raise ``StorageError`` or
        ``KeyLifecycleError`` if it cannot be. May commit or roll back: call it before a
        transaction does anything else."""
        name = envelope_key(KekKind.LIBRARY, library_id, version, master.key_id_hex)
        if self._is_confirmed(store, name):
            return
        await repo.commit()  # hold no connection while waiting; a rollback would expire objects
        async with self._lock:
            if self._store is not store:
                self._store = store
                self._confirmed.clear()
                self._failed.clear()
            if self._is_confirmed(store, name):
                return
            if name in self._failed:
                error, until = self._failed.pop(name)
                if until > self._clock():
                    self._failed[name] = (error, until)
                    raise error.with_traceback(None)
            try:
                report = await publish_envelopes(
                    master, instance_id, repo, store, library_id=library_id, seconds=ENSURE_SECONDS
                )
                await repo.commit()
                report.require(name)
            except BaseException as exc:
                await repo.rollback()
                if isinstance(exc, (StorageError, KeyLifecycleError)):
                    self._failed[name] = (exc, self._clock() + FAILED_SECONDS)
                raise
            until = self._clock() + CONFIRMED_SECONDS
            self._confirmed.update(dict.fromkeys(report.confirmed, until))
