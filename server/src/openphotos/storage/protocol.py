"""The ``ObjectStore`` interface (docs/product-plan/03-architecture.md section 4.1)."""

from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from openphotos.storage.types import Body, ByteRange, ObjectInfo, Page, PartRef


@runtime_checkable
class ObjectStore(Protocol):
    """Async access to one bucket (or directory). Nothing above knows the provider.

    Semantics every adapter must follow (the conformance suite checks them):

    * Keys and prefixes are validated with ``openphotos.storage.keys``; bad ones raise
      ``InvalidKey``.
    * ``put`` replaces an existing object atomically: readers see the old or the new bytes, never
      a mix. ``if_absent=True`` makes it create-only and raises ``PreconditionFailed`` otherwise.
    * ``get`` is a coroutine that returns an async iterator. Missing objects and bad ranges raise
      when you ``await`` it, not on first iteration.
    * ``delete`` never fails for missing keys.
    * ``list`` returns keys in ascending order. Pagination cursors are opaque.
    * Provider failures are translated to ``openphotos.storage.errors`` types; retryable ones
      (``StorageUnavailable``, ``Throttled``) are retried inside the adapter before they surface.
    """

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        """Store ``body`` (bytes or an async byte stream) under ``key``.

        ``size`` is optional for streams; when given and the stream disagrees, ``SizeMismatch`` is
        raised and nothing is stored. A stream cannot be replayed, so adapters retry streaming puts
        only where they can do so safely (for example per multipart part).
        """
        ...

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        """Stream the object, or the requested range, in chunks.

        Raises ``NotFound`` or ``InvalidRange`` when awaited.
        """
        ...

    async def head(self, key: str) -> ObjectInfo | None:
        """Metadata for ``key``, or ``None`` if it does not exist."""
        ...

    async def exists(self, key: str) -> bool: ...

    async def delete(self, keys: Sequence[str]) -> None:
        """Delete every key. Missing keys are ignored. Adapters batch as the provider allows."""
        ...

    async def copy(self, src: str, dst: str) -> ObjectInfo:
        """Server-side copy, replacing ``dst``. Raises ``NotFound`` if ``src`` is missing."""
        ...

    def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
        """Iterate every object whose key starts with ``prefix``, ``page_size`` per request."""
        ...

    async def list_page(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000
    ) -> Page:
        """One page of ``list``. Pass ``Page.next_cursor`` back as ``cursor`` for the next page."""
        ...

    async def create_multipart(self, key: str, *, content_type: str | None = None) -> str:
        """Start a multipart upload and return an upload id."""
        ...

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        """Upload one part (1..10000). Parts may arrive in any order; re-uploading replaces."""
        ...

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        """Assemble ``parts`` (ascending part numbers, ETags as returned) into ``key``.

        Raises ``NotFound`` for an unknown upload and ``InvalidPart`` for a missing part, an ETag
        mismatch, duplicate or unordered part numbers, or an empty list.
        """
        ...

    async def abort_multipart(self, key: str, upload_id: str) -> None:
        """Discard a multipart upload and its parts. Idempotent."""
        ...

    async def presign_get(self, key: str, ttl_s: int) -> str:
        """Time-limited download URL. Kept for the interface, unused for user content in v1.0."""
        ...

    async def presign_put(self, key: str, ttl_s: int, *, content_type: str | None = None) -> str:
        """Time-limited upload URL. May raise ``NotSupported``."""
        ...
