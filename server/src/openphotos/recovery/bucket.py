"""The bucket as recovery sees it: read, never written.

* ``ReadOnlyStore`` has no way to change anything: every writing call raises.
* ``read_from`` streams an object and carries on where it was after a dropped connection, so a
  video of many gigabytes does not start over.
* ``load_keys`` opens the wrapped keys under ``keys/`` with the recovery kit.
"""

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from openphotos.crypto.errors import AuthError, FormatError
from openphotos.crypto.keks import Kek, KekKind, unwrap_kek
from openphotos.crypto.master import MasterKey
from openphotos.keys import envelopes
from openphotos.keys.errors import KeyLifecycleError
from openphotos.storage.errors import NotSupported, StorageError, StorageUnavailable
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.retry import RetryPolicy
from openphotos.storage.types import Body, ByteRange, ObjectInfo, Page, PartRef

log = logging.getLogger("openphotos.recovery")

STREAM_RETRY = RetryPolicy(attempts=8, base_delay_s=1.0, max_delay_s=30.0)
_ENVELOPE = re.compile(
    r"keys/(?:lib/[0-9a-f-]{36}|sys)/v[1-9][0-9]{0,8}\.(?P<mkid>[0-9a-f]{16})\.json"
)


class ReadOnlyStore:
    def __init__(self, store: ObjectStore) -> None:
        self._store = store

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        return await self._store.get(key, byte_range=byte_range)

    async def head(self, key: str) -> ObjectInfo | None:
        return await self._store.head(key)

    async def exists(self, key: str) -> bool:
        return await self._store.exists(key)

    async def list_page(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000
    ) -> Page:
        return await self._store.list_page(prefix, cursor=cursor, limit=limit)

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        raise NotSupported("recovery does not write to the bucket")

    async def delete(self, keys: Sequence[str]) -> None:
        raise NotSupported("recovery does not delete from the bucket")

    async def copy(self, src: str, dst: str) -> ObjectInfo:
        raise NotSupported("recovery does not write to the bucket")

    async def create_multipart(self, key: str, *, content_type: str | None = None) -> str:
        raise NotSupported("recovery does not write to the bucket")

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        raise NotSupported("recovery does not write to the bucket")

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        raise NotSupported("recovery does not write to the bucket")

    async def abort_multipart(self, key: str, upload_id: str) -> None:
        raise NotSupported("recovery does not delete from the bucket")

    async def presign_get(self, key: str, ttl_s: int) -> str:
        raise NotSupported("recovery does not make links")

    async def presign_put(self, key: str, ttl_s: int, *, content_type: str | None = None) -> str:
        raise NotSupported("recovery does not make links")

    # Last: inside the class, ``list`` now means this method.
    def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
        return self._store.list(prefix, page_size=page_size)


async def read_from(
    store: ObjectStore, key: str, start: int, size: int, *, retry: RetryPolicy = STREAM_RETRY
) -> AsyncIterator[bytes]:
    """The stored bytes ``[start, size)``. A connection that breaks is opened again at the byte it
    had reached; ``StorageUnavailable`` when that fails ``retry.attempts`` times without progress.
    What arrives is authenticated by the caller, so a wrong byte cannot slip in here."""
    offset, failures = start, 0
    while offset < size:
        try:
            async for piece in await store.get(key, byte_range=ByteRange(offset, None)):
                offset += len(piece)
                failures = 0
                yield piece
            if offset >= size:
                return
            reason = "the connection closed early"
        except StorageError as exc:
            if not exc.retryable:
                raise
            reason = type(exc).__name__
        except OSError as exc:  # includes timeouts
            reason = type(exc).__name__
        failures += 1
        if failures >= retry.attempts:
            raise StorageUnavailable(f"{key}: {reason}")
        await asyncio.sleep(retry.delay(failures))


class NoKeys(Exception):  # noqa: N818 - reads as a state
    """This kit opens nothing in this bucket. ``code`` is machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class Keys:
    master: MasterKey = field(repr=False)
    instance_id: uuid.UUID
    damaged: list[str] = field(default_factory=list[str])  # copies in the bucket that do not open
    _keks: dict[tuple[KekKind, uuid.UUID, int], Kek] = field(
        default_factory=dict[tuple[KekKind, uuid.UUID, int], Kek], repr=False
    )

    def library(self, library_id: uuid.UUID, version: int) -> Kek | None:
        return self._keks.get((KekKind.LIBRARY, library_id, version))

    def system(self, version: int) -> Kek | None:
        return self._keks.get((KekKind.SYSTEM, self.instance_id, version))

    def add(self, kind: KekKind, owner_id: uuid.UUID, version: int, wrapped: bytes) -> bool:
        """Opens a wrapped key. Whose it is gets authenticated, wherever it came from."""
        if (kind, owner_id, version) in self._keks:
            return True
        try:
            self._keks[kind, owner_id, version] = unwrap_kek(
                self.master,
                wrapped,
                instance_id=self.instance_id,
                kind=kind,
                owner_id=owner_id,
                version=version,
            )
        except (AuthError, FormatError):
            return False
        return True

    def __len__(self) -> int:
        return len(self._keks)


async def load_keys(store: ObjectStore, master: MasterKey) -> Keys:
    """Every key in the bucket that this kit opens. ``meta/instance.json`` helps but is not needed:
    each envelope names the instance too, and one that lies about it fails to open."""
    marker = None
    try:
        marker = await envelopes.read_marker(store)
    except KeyLifecycleError:
        log.warning("%s is damaged; going on without it", envelopes.META_KEY)
    found: list[tuple[str, envelopes.Envelope]] = []
    damaged: list[str] = []
    others: set[str] = set()
    async for info in store.list(envelopes.KEYS_PREFIX):
        name = _ENVELOPE.fullmatch(info.key)
        if name is None:
            continue
        if name["mkid"] != master.key_id_hex:
            others.add(name["mkid"])
            continue
        try:
            data = await envelopes.read_object(store, info.key)
            if data is not None:
                found.append((info.key, envelopes.Envelope.parse(data, where=info.key)))
        except KeyLifecycleError:
            damaged.append(info.key)
    if not found and not damaged:
        if not others and marker is None:
            raise NoKeys(
                "no_keys_in_bucket",
                "There are no OpenPhotos keys in this bucket. Check the bucket name and the key "
                "prefix.",
            )
        theirs = ", ".join(sorted(others)) or (marker.master_key_id if marker else "")
        raise NoKeys(
            "master_key_mismatch",
            f"This recovery kit does not belong to this bucket. The kit is for key "
            f"{master.key_id_hex}, the bucket uses key {theirs}. Use the newest kit you have.",
        )
    # The marker may be wrong or gone. An instance id is right if a key opens with it.
    candidates = [marker.instance_id] if marker is not None else []
    candidates += [e.instance_id for _, e in found if e.instance_id not in candidates]
    for instance_id in dict.fromkeys(candidates):
        keys = Keys(master, instance_id, list(damaged))
        for key, e in found:
            if not keys.add(e.kind, e.owner_id, e.version, e.wrapped):
                keys.damaged.append(key)
        if len(keys):
            return keys
    raise NoKeys(
        "keys_damaged",
        "The keys in this bucket are damaged: none of them opens with this recovery kit.",
    )
