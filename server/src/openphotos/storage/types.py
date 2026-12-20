"""Value types shared by every adapter."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import TypeAlias

from openphotos.storage.errors import InvalidRange

Body: TypeAlias = bytes | AsyncIterator[bytes]

#: S3 limits, mirrored by the interface so every adapter behaves the same.
MIN_PART_SIZE = 5 * 1024 * 1024  # every part except the last, on S3 (FileStore does not enforce)
MAX_PARTS = 10_000


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    key: str
    size: int
    etag: str  # opaque; compare for equality only, never assume it is a content hash
    last_modified: datetime  # timezone-aware, UTC
    content_type: str | None = None


@dataclass(frozen=True, slots=True)
class Page:
    items: list[ObjectInfo]
    next_cursor: str | None  # None when there are no more results


@dataclass(frozen=True, slots=True)
class PartRef:
    part_number: int  # 1..MAX_PARTS
    etag: str


@dataclass(frozen=True, slots=True)
class ByteRange:
    """Inclusive byte range, like an HTTP ``Range: bytes=start-end`` header.

    ``end=None`` means "to the end of the object". An ``end`` past the end of the object is clamped.
    A ``start`` at or past the end raises ``InvalidRange``. Suffix ranges (``bytes=-N``) are not
    part of the interface: use ``head`` to learn the size first.
    """

    start: int
    end: int | None = None

    def __post_init__(self) -> None:
        if self.start < 0 or (self.end is not None and self.end < self.start):
            raise InvalidRange(f"invalid byte range {self.start}-{self.end}")

    def resolve(self, size: int) -> tuple[int, int]:
        """Return ``(start, stop)`` as a half-open interval clamped to ``size``."""
        if self.start >= size:
            raise InvalidRange(f"range starts at {self.start} but the object has {size} bytes")
        stop = size if self.end is None else min(self.end + 1, size)
        return self.start, stop
