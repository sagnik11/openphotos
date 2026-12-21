"""A bounded on-disk LRU of small CIPHERTEXT objects, for the API server (OP-030 follow-up).

A photo grid asks for hundreds of thumbnails at a time and every one is a GET to the bucket, which
costs a round trip of tens of milliseconds and, with a cloud bucket, money. Thumbnails are small
and never change (an object is written once; a regenerated derivative has a new object id and so a
new key), which makes them ideal to keep next to the API.

What is stored is exactly what the bucket holds: the complete OPHE object (header, encrypted
chunks, tags), under a file name that is a hash of the bucket key. A hit is decrypted and verified
on every request, as a read from the bucket is. Nothing here ever sees a key or plaintext, so the
rule of encryption design 7.3 holds: plaintext is never cached on the server, and a copy of the
cache directory is as useless as a copy of the bucket.

Rules:

* Only objects under ``d/`` (derived files; originals are ``o/``) whose ciphertext is at most
  ``max_object_bytes`` are accepted (``accepts``). The caller decides from the database what a
  thumbnail is; this is the second lock, so an original can never end up here.
* Bounded by bytes. Least recently used entries are removed when the total exceeds ``max_bytes``.
  The order survives a restart as file modification times (a hit is not written to disk).
* A file appears only complete: written to a temporary name in the same directory, then renamed
  into place (atomic on POSIX and on Windows). A temporary file left by a crash is removed when
  the cache opens. A file whose length is not what the caller expects is a miss and is removed.
* Concurrent requests for a key that is not cached share one bucket read (``fetch`` runs once);
  all of them get the bytes, or all of them get the error. A caller that goes away does not cancel
  the read the others wait for.
* ``evict`` removes keys (purges and integrity failures call it); the API calls it when a purge
  is requested and the worker's purge job calls ``evict_files`` on the same directory once the
  objects are gone. Keys of replaced derivatives are never asked for again; they age out.
* Deep-zoom tiles (OP-039) are entries of their own: a pack is too large to cache whole, so
  ``EncryptedStore.get_range(..., cache_window=True)`` caches the window of ciphertext chunks one
  tile was read from, under ``<pack key>#<first byte>-<last byte>`` (still under ``d/``, still
  exactly the bucket's bytes; only a window that starts at chunk 0 begins with the header).

One cache belongs to one process: the index is in memory. Do not share a directory between two API
processes (the files stay safe, the byte bound would not be enforced across them).
"""

import asyncio
import contextlib
import hashlib
import logging
import os
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from openphotos.config import Settings
from openphotos.storage.errors import SizeMismatch

log = logging.getLogger("openphotos.cache")

DEFAULT_MAX_BYTES = 2 * 1024**3
DEFAULT_MAX_OBJECT_BYTES = 512 * 1024
CACHEABLE_PREFIX = "d/"  # derived objects; originals live under ``o/``
_TMP_SUFFIX = ".tmp"

Fetch = Callable[[], Awaitable[AsyncIterator[bytes]]]


@dataclass(slots=True)
class CacheStats:
    hits: int = 0
    misses: int = 0  # requests that found nothing usable (``fetches`` counts the bucket reads)
    fetches: int = 0  # bucket reads made for the cache
    waits: int = 0  # requests that shared a read already in flight
    evictions: int = 0  # entries removed to stay under ``max_bytes``
    bytes: int = 0  # ciphertext bytes held
    entries: int = 0


class CiphertextCache:
    def __init__(
        self,
        directory: Path,
        max_bytes: int = DEFAULT_MAX_BYTES,
        *,
        max_object_bytes: int = DEFAULT_MAX_OBJECT_BYTES,
    ) -> None:
        if max_bytes <= 0 or max_object_bytes <= 0:
            raise ValueError("cache limits must be positive")
        self.directory = directory
        self.max_bytes = max_bytes
        self.max_object_bytes = min(max_object_bytes, max_bytes)
        self.stats = CacheStats()
        self._index: OrderedDict[str, int] = OrderedDict()  # file name -> size, oldest first
        self._total = 0
        self._inflight: dict[str, asyncio.Task[bytes]] = {}
        self._scan()

    # --- Policy -------------------------------------------------------------------------------

    def accepts(self, key: str, size: int) -> bool:
        """May the object stored at ``key`` with a ciphertext of ``size`` bytes be cached?"""
        return key.startswith(CACHEABLE_PREFIX) and 0 < size <= self.max_object_bytes

    # --- Reading ------------------------------------------------------------------------------

    async def read(self, key: str, size: int, fetch: Fetch) -> bytes:
        """The complete ciphertext of ``key`` (``size`` bytes): from disk, else from ``fetch``
        (which opens the bucket read), keeping a copy. Raises what ``fetch`` raises,
        ``SizeMismatch`` if the bucket's bytes are not ``size`` long (nothing is kept), and
        ``ValueError`` if ``key`` is not cacheable (ask ``accepts`` first)."""
        if not self.accepts(key, size):
            raise ValueError("this object is not cacheable")
        name = _name(key)
        data = await self._hit(name, size)
        if data is not None:
            self.stats.hits += 1
            return data
        self.stats.misses += 1
        task = self._inflight.get(name)
        if task is None:
            task = asyncio.create_task(self._fill(name, size, fetch))
            self._inflight[name] = task
            task.add_done_callback(lambda t, n=name: self._done(n, t))
        else:
            self.stats.waits += 1
        # Shielded: one request going away must not cancel the read the others wait for.
        return await asyncio.shield(task)

    async def _hit(self, name: str, size: int) -> bytes | None:
        if self._index.get(name) != size:
            return None
        self._index.move_to_end(name)
        try:
            data = await asyncio.to_thread(self._path(name).read_bytes)
        except OSError:
            data = None
        if data is None or len(data) != size:
            self._drop(name)  # vanished or damaged on disk: treat as a miss and heal it
            return None
        return data

    def _done(self, name: str, task: "asyncio.Task[bytes]") -> None:
        if self._inflight.get(name) is task:
            del self._inflight[name]
        if not task.cancelled():
            task.exception()  # retrieved: waiters that left must not cause a warning

    async def _fill(self, name: str, size: int, fetch: Fetch) -> bytes:
        self.stats.fetches += 1
        source = await fetch()
        parts: list[bytes] = []
        total = 0
        try:
            async for chunk in source:
                total += len(chunk)
                if total > size:
                    break
                parts.append(chunk)
        finally:
            aclose = getattr(source, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()
        if total != size:
            raise SizeMismatch(f"the bucket returned {total} bytes, expected {size}")
        data = b"".join(parts)
        try:
            await asyncio.to_thread(self._write, name, data)
        except OSError as exc:  # a full or read-only disk must not fail the request
            log.warning("ciphertext cache write failed: %s", type(exc).__name__)
            return data
        self._admit(name, size)
        return data

    # --- Writing and eviction -----------------------------------------------------------------

    def _write(self, name: str, data: bytes) -> None:
        path = self._path(name)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}{_TMP_SUFFIX}")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    def _admit(self, name: str, size: int) -> None:
        self._total -= self._index.pop(name, 0)
        self._index[name] = size
        self._total += size
        while self._total > self.max_bytes and len(self._index) > 1:
            oldest = next(iter(self._index))
            self._drop(oldest)
            self.stats.evictions += 1
        self._refresh()

    def _drop(self, name: str) -> None:
        self._total -= self._index.pop(name, 0)
        with contextlib.suppress(OSError):
            self._path(name).unlink()
        self._refresh()

    def evict(self, keys: Iterable[str]) -> int:
        """Remove ``keys`` (a purge, or an object that failed verification). Returns how many
        were held."""
        removed = 0
        for key in keys:
            name = _name(key)
            if name in self._index:
                removed += 1
            self._drop(name)
        return removed

    def clear(self) -> None:
        for name in list(self._index):
            self._drop(name)

    def _refresh(self) -> None:
        self.stats.bytes = self._total
        self.stats.entries = len(self._index)

    def __contains__(self, key: str) -> bool:
        return _name(key) in self._index

    def _path(self, name: str) -> Path:
        return self.directory / name[:2] / name

    def _scan(self) -> None:
        """Index what is on disk, oldest first; remove temporary files and what is over budget."""
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        found: list[tuple[float, str, int]] = []
        for sub in self.directory.iterdir():
            if not sub.is_dir():
                continue
            for path in sub.iterdir():
                try:
                    if path.name.endswith(_TMP_SUFFIX):
                        path.unlink()
                        continue
                    info = path.stat()
                except OSError:
                    continue
                found.append((info.st_mtime, path.name, info.st_size))
        for _, name, size in sorted(found):
            self._index[name] = size
            self._total += size
        while self._total > self.max_bytes and self._index:
            self._drop(next(iter(self._index)))
        self._refresh()


def _name(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def evict_files(directory: Path, keys: Iterable[str]) -> int:
    """Delete the cached files of ``keys`` from a cache directory without opening the cache.

    For a process that is not the API (the worker's purge job): ``CiphertextCache`` is one per
    process and its constructor would also sweep the directory's temporary files, which belong to
    the API process while it writes them. Only the files go; the API's in-memory index drops an
    entry the next time it finds the file gone, and a purged key is never asked for again.
    Returns how many files were removed.
    """
    removed = 0
    for key in keys:
        name = _name(key)
        try:
            (directory / name[:2] / name).unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            log.warning("ciphertext cache eviction failed: %s", type(exc).__name__)
            continue
        removed += 1
    return removed


def open_ciphertext_cache(settings: Settings) -> CiphertextCache | None:
    """The cache the settings ask for, or ``None``: unset directory (off), or a directory that
    cannot be used (logged; the API serves straight from the bucket)."""
    if settings.ciphertext_cache_dir is None:
        return None
    try:
        return CiphertextCache(
            settings.ciphertext_cache_dir,
            settings.ciphertext_cache_bytes,
            max_object_bytes=settings.ciphertext_cache_max_object_bytes,
        )
    except OSError as exc:
        log.warning(
            "ciphertext cache disabled, %s is not usable: %s", settings.ciphertext_cache_dir, exc
        )
        return None
