"""``EncryptedStore``: an ``ObjectStore`` seen through the OPHE layer (put, get, range).

A thin composition, nothing more: it builds the object, streams it through ``ObjectStore.put``
and ``ObjectStore.get``, and computes range plans. The caller supplies the key (KEK) and, for
reads, what the database says about the object (``stored_objects``: header, plaintext length,
role, library, key version). Nothing here touches the database.

Rules from the design that this layer enforces:

* every object is written once (``if_absent=True``) under a key whose last segment is its
  object id, and that id is checked again before reading (3.7, 2.5);
* objects go to the provider as ``application/octet-stream`` with no metadata (4.1);
* a small derivative may be read through a ``CiphertextCache`` (``cache=``): the cache holds the
  object exactly as the bucket does (ciphertext), and decryption and verification are the same
  on a hit;
* range reads use the header from the database as associated data, fetch only the covering
  chunks in one ranged GET, and compare the stored header when the range starts at chunk 0 (3.5).
"""

import uuid
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass

from openphotos.crypto.errors import FormatError
from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import (
    DEFAULT_LOG2_CHUNK,
    Expect,
    ObjectEncryptor,
    OpenedObject,
    RangePlan,
    Role,
    check_plaintext_len,
    ciphertext_length,
    decrypt_stream,
    plan_range,
)
from openphotos.media.pyramid import window_cache_key
from openphotos.storage.ciphertext_cache import CiphertextCache
from openphotos.storage.errors import InvalidRange, SizeMismatch
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange, ObjectInfo

CONTENT_TYPE = "application/octet-stream"


@dataclass(frozen=True, slots=True)
class EncryptedObject:
    """What to record in ``stored_objects`` after a write."""

    key: str
    object_id: uuid.UUID
    header: bytes  # stored_objects.crypto_header (108 bytes, includes the wrapped DEK)
    plaintext_bytes: int  # stored_objects.plaintext_bytes
    ciphertext_bytes: int  # stored_objects.bytes
    info: ObjectInfo


def check_key_names_object(key: str, object_id: uuid.UUID) -> None:
    """The last segment of the bucket key must be the object id (design 2.5 and 3.7)."""
    if key.rsplit("/", 1)[-1] != str(object_id):
        raise FormatError(f"bucket key does not name object {object_id}")


class EncryptedStore:
    """Encrypting wrapper around one ``ObjectStore``."""

    def __init__(self, store: ObjectStore) -> None:
        self._store = store

    @property
    def store(self) -> ObjectStore:
        """The underlying store (ciphertext only)."""
        return self._store

    async def put(
        self,
        key: str,
        body: bytes | AsyncIterable[bytes],
        *,
        kek: Kek,
        role: Role,
        object_id: uuid.UUID,
        size: int | None = None,
    ) -> EncryptedObject:
        """Encrypt ``body`` with a fresh data key wrapped under ``kek`` and store it at ``key``.

        Raises ``PreconditionFailed`` if ``key`` already exists. ``size`` is the plaintext
        length, if known; a body of a different length raises ``SizeMismatch``.
        """
        check_key_names_object(key, object_id)
        encryptor = ObjectEncryptor(kek, role=role, object_id=object_id)
        ct_size = None if size is None else ciphertext_length(size, 1 << DEFAULT_LOG2_CHUNK)
        info = await self._store.put(
            key,
            encryptor.stream(body, size=size),
            size=ct_size,
            content_type=CONTENT_TYPE,
            if_absent=True,
        )
        plaintext_bytes = encryptor.plaintext_bytes
        if plaintext_bytes is None:  # the store did not consume the whole stream
            raise SizeMismatch("the store did not read the whole object")
        expected = ciphertext_length(plaintext_bytes, encryptor.header.chunk_size)
        if info.size != expected:
            raise SizeMismatch(f"stored {info.size} bytes but the object has {expected}")
        return EncryptedObject(
            key, object_id, encryptor.header_bytes, plaintext_bytes, info.size, info
        )

    async def get(
        self,
        key: str,
        *,
        kek: Kek,
        expect: Expect,
        header: bytes | None,
        plaintext_bytes: int | None,
        cache: CiphertextCache | None = None,
    ) -> AsyncIterator[bytes]:
        """Stream the whole decrypted object.

        ``cache`` (with ``header`` and ``plaintext_bytes``): read the ciphertext through the
        cache when it accepts the object; a hit costs no bucket request.

        Pass ``header`` and ``plaintext_bytes`` from ``stored_objects``; the stored header must
        equal ``header``. ``header=None`` (and usually ``plaintext_bytes=None``) is recovery mode:
        the header is read from the bucket and still checked against ``expect``.

        Header, expectation and key problems, ``NotFound`` and other store errors raise when
        this is awaited; damaged chunks raise during iteration, after the verified chunks before
        them have been yielded.
        """
        check_key_names_object(key, expect.object_id)
        if header is None:
            source = await self._store.get(key)
            return decrypt_stream(source, kek, expect, plaintext_len=plaintext_bytes)
        opened = OpenedObject(header, kek, expect)
        if plaintext_bytes is not None:
            check_plaintext_len(plaintext_bytes)
        if cache is not None and plaintext_bytes is not None:
            size = ciphertext_length(plaintext_bytes, opened.header.chunk_size)
            if cache.accepts(key, size):
                data = await cache.read(key, size, lambda: self._store.get(key))
                return opened.decrypt_stream(_one(data), plaintext_len=plaintext_bytes)
        source = await self._store.get(key)
        return opened.decrypt_stream(source, plaintext_len=plaintext_bytes)

    async def get_range(
        self,
        key: str,
        byte_range: ByteRange,
        *,
        kek: Kek,
        expect: Expect,
        header: bytes,
        plaintext_bytes: int,
        cache: CiphertextCache | None = None,
        cache_window: bool = False,
    ) -> AsyncIterator[bytes]:
        """Stream exactly the plaintext bytes of ``byte_range`` (inclusive; ``end=None`` means to
        the end, an ``end`` past the end is clamped, a ``start`` at or past the end raises
        ``InvalidRange``, as for ``ObjectStore.get``).

        Fetches only the covering chunks, in one ranged GET; ``header`` and ``plaintext_bytes``
        come from ``stored_objects``, never from the bucket.

        ``cache_window`` (deep-zoom tiles, OP-039): when the whole object is too large for the
        cache, the fetched window of chunks itself is cached (still ciphertext, exactly as the
        bucket returned it) under ``media.pyramid.window_cache_key``, if the cache accepts its
        size. The same tile always maps to the same window, so a repeated tile is a hit.
        """
        check_key_names_object(key, expect.object_id)
        opened = OpenedObject(header, kek, expect)
        start, stop = byte_range.resolve(plaintext_bytes)
        plan, fetch = fetch_window(start, stop - 1, plaintext_bytes, opened.header.log2_chunk)
        with_header = plan.first_chunk == 0
        if cache is not None:
            size = ciphertext_length(plaintext_bytes, opened.header.chunk_size)
            if cache.accepts(key, size):  # the whole small object is cached; slice it
                data = await cache.read(key, size, lambda: self._store.get(key))
                begin, stop = fetch.resolve(size)
                piece = data[begin:stop]
                return opened.decrypt_range(
                    _one(piece), plan, plaintext_len=plaintext_bytes, source_has_header=with_header
                )
            begin, stop = fetch.resolve(size)
            window = window_cache_key(key, begin, stop - 1)
            if cache_window and cache.accepts(window, stop - begin):  # one tile's chunks

                async def get_window() -> AsyncIterator[bytes]:
                    try:
                        return await self._store.get(key, byte_range=fetch)
                    except InvalidRange:
                        raise FormatError(f"object {expect.object_id} is truncated") from None

                piece = await cache.read(window, stop - begin, get_window)
                return opened.decrypt_range(
                    _one(piece), plan, plaintext_len=plaintext_bytes, source_has_header=with_header
                )
        try:
            source = await self._store.get(key, byte_range=fetch)
        except InvalidRange:
            # The plaintext range is valid (checked above), so the stored object is too short.
            raise FormatError(f"object {expect.object_id} is truncated") from None
        return opened.decrypt_range(
            source, plan, plaintext_len=plaintext_bytes, source_has_header=with_header
        )


def fetch_window(
    start: int, end: int, plaintext_bytes: int, log2_chunk: int = DEFAULT_LOG2_CHUNK
) -> tuple[RangePlan, ByteRange]:
    """The chunk plan for plaintext ``[start, end]`` and the ciphertext ``get_range`` fetches
    for it (from byte 0 when it starts at chunk 0, so the stored header is compared too)."""
    plan = plan_range(start, end, plaintext_bytes, log2_chunk)
    return plan, ByteRange(0 if plan.first_chunk == 0 else plan.ct_start, plan.ct_end)


def window_key(
    key: str, start: int, end: int, plaintext_bytes: int, log2_chunk: int = DEFAULT_LOG2_CHUNK
) -> str:
    """The cache name ``get_range(..., cache_window=True)`` uses for plaintext ``[start, end]``
    of the object at ``key`` (a purge evicts a pack's tiles with it)."""
    plan, fetch = fetch_window(start, end, plaintext_bytes, log2_chunk)
    return window_cache_key(key, fetch.start, plan.ct_end)


async def _one(data: bytes) -> AsyncIterator[bytes]:
    yield data
