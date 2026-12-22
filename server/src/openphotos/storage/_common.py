"""Helpers shared by adapters (and available to the S3 and GCS adapters)."""

import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence

from openphotos.storage.errors import InvalidPart, SizeMismatch
from openphotos.storage.types import MAX_PARTS, Body, ObjectInfo, Page, PartRef

CHUNK_SIZE = 1024 * 1024


def md5():
    """MD5 for ETags only (not a security use)."""
    return hashlib.md5(usedforsecurity=False)


async def iter_body(body: Body) -> AsyncIterator[bytes]:
    """Normalise ``bytes`` or an async stream into an async iterator of non-empty chunks."""
    if isinstance(body, bytes | bytearray | memoryview):
        data = bytes(body)
        for i in range(0, len(data), CHUNK_SIZE):
            yield data[i : i + CHUNK_SIZE]
        return
    async for chunk in body:
        if chunk:
            yield bytes(chunk)


def check_size(declared: int | None, actual: int) -> None:
    if declared is not None and declared != actual:
        raise SizeMismatch(f"declared size {declared} but received {actual} bytes")


async def read_all(stream: AsyncIterator[bytes]) -> bytes:
    """Collect a ``get`` stream into bytes (small objects and tests only)."""
    return b"".join([chunk async for chunk in stream])


async def paginate(
    list_page: Callable[..., Awaitable[Page]], prefix: str, page_size: int
) -> AsyncIterator[ObjectInfo]:
    """Implement ``ObjectStore.list`` on top of ``list_page``."""
    cursor: str | None = None
    while True:
        page = await list_page(prefix, cursor=cursor, limit=page_size)
        for item in page.items:
            yield item
        if page.next_cursor is None:
            return
        cursor = page.next_cursor


def check_limit(limit: int) -> int:
    if limit < 1:
        raise ValueError("limit must be at least 1")
    return limit


def check_part_number(part_number: int) -> int:
    if not 1 <= part_number <= MAX_PARTS:
        raise InvalidPart(f"part number must be between 1 and {MAX_PARTS}")
    return part_number


def check_parts(parts: Sequence[PartRef], stored: Mapping[int, str]) -> None:
    """Validate a ``complete_multipart`` request against ``{part_number: etag}`` of stored parts."""
    if not parts:
        raise InvalidPart("a multipart upload needs at least one part")
    previous = 0
    for ref in parts:
        check_part_number(ref.part_number)
        if ref.part_number <= previous:
            raise InvalidPart("parts must be listed in strictly ascending order")
        previous = ref.part_number
        if ref.part_number not in stored:
            raise InvalidPart(f"part {ref.part_number} was never uploaded")
        if stored[ref.part_number] != ref.etag:
            raise InvalidPart(f"part {ref.part_number} has a different ETag than the one uploaded")


def check_equal_parts(sizes: Sequence[int]) -> None:
    """Cloudflare R2's rule for ``complete_multipart``: every part but the last has the same size,
    and the last is not larger. The test stores apply it, so nothing that breaks it gets by."""
    if any(size != sizes[0] for size in sizes[:-1]) or sizes[-1] > sizes[0]:
        raise InvalidPart("all parts but the last must have the same size, and the last no more")


def multipart_etag(part_etags: Sequence[str]) -> str:
    """S3-style composite ETag: md5 of the concatenated part digests, plus ``-<count>``."""
    digest = md5()
    for etag in part_etags:
        digest.update(bytes.fromhex(etag))
    return f"{digest.hexdigest()}-{len(part_etags)}"
