"""Per-process upload state: the running whole-file hash, rate limits and the memory bound.

None of this is needed for correctness. It is lost on restart and differs between API processes,
and every decision that matters is taken from the database:

* ``HashTracker`` keeps a running SHA-256 of an upload while its parts arrive in order on this
  process (``hashlib`` state cannot be stored, design 7.1 item 6). Completion uses it when it
  covers every part and otherwise reads the object back.
* ``RateLimiter`` is a token bucket per user and action.
* ``UploadRuntime.parts`` bounds how many part bodies this process holds in memory at once.
"""

import asyncio
import hashlib
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from openphotos.config import Settings


@dataclass
class _Running:
    next_part: int = 1
    sha: "hashlib._Hash" = field(default_factory=hashlib.sha256)
    lock: threading.Lock = field(default_factory=threading.Lock)


class HashTracker:
    """Running plaintext SHA-256 per upload, fed with committed parts in part order.

    ``offer`` may run in worker threads. Feeding is only correct for bytes that match the part's
    write-ahead record (a ``PartCommitment``), which is what the service passes.
    """

    def __init__(self, max_entries: int = 4096) -> None:
        self._entries: OrderedDict[uuid.UUID, _Running] = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_entries

    def offer(self, upload_id: uuid.UUID, part_number: int, data: memoryview) -> None:
        with self._lock:
            entry = self._entries.get(upload_id)
            if entry is None:
                if part_number != 1:
                    return
                entry = self._entries[upload_id] = _Running()
                while len(self._entries) > self._max:
                    self._entries.popitem(last=False)
            self._entries.move_to_end(upload_id)
        with entry.lock:
            if entry.next_part == part_number:
                entry.sha.update(data)
                entry.next_part += 1

    def digest(self, upload_id: uuid.UUID, part_count: int) -> str | None:
        """Hex SHA-256 if this process saw every part, in order; else ``None``."""
        with self._lock:
            entry = self._entries.get(upload_id)
        if entry is None:
            return None
        with entry.lock:
            if entry.next_part != part_count + 1:
                return None
            return entry.sha.copy().hexdigest()

    def forget(self, upload_id: uuid.UUID) -> None:
        with self._lock:
            self._entries.pop(upload_id, None)


class RateLimiter:
    """Token buckets: ``per_minute`` requests, with bursts of up to that many."""

    def __init__(
        self, *, max_keys: int = 10_000, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._buckets: OrderedDict[tuple[str, uuid.UUID], tuple[float, float]] = OrderedDict()
        self._max = max_keys
        self._clock = clock

    def take(self, action: str, user_id: uuid.UUID, per_minute: int) -> float:
        """Spend one token. Returns 0 when allowed, else the seconds until one is available."""
        now = self._clock()
        key = (action, user_id)
        tokens, last = self._buckets.get(key, (float(per_minute), now))
        tokens = min(float(per_minute), tokens + (now - last) * per_minute / 60.0)
        if tokens < 1.0:
            self._buckets[key] = (tokens, now)
            return (1.0 - tokens) * 60.0 / per_minute
        self._buckets[key] = (tokens - 1.0, now)
        self._buckets.move_to_end(key)
        while len(self._buckets) > self._max:
            self._buckets.popitem(last=False)
        return 0.0


class UploadRuntime:
    def __init__(self, settings: Settings) -> None:
        self.hashes = HashTracker()
        self.limiter = RateLimiter()
        self.parts = asyncio.Semaphore(settings.upload_max_parallel_parts)
