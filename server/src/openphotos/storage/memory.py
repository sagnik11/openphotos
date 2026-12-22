"""In-memory ``ObjectStore`` for unit tests that need a store but not a disk.

It is as strict as the strictest provider about multipart uploads (``check_equal_parts``)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from openphotos.storage import _common as c
from openphotos.storage.errors import NotFound, NotSupported, PreconditionFailed
from openphotos.storage.keys import validate_key, validate_prefix
from openphotos.storage.types import Body, ByteRange, ObjectInfo, Page, PartRef


@dataclass
class _Upload:
    key: str
    content_type: str | None
    parts: dict[int, tuple[str, bytes]] = field(default_factory=dict)  # number -> (etag, data)


class MemoryStore:
    """Everything lives in a dict. Not durable, not for production."""

    def __init__(self) -> None:
        self._objects: dict[str, tuple[bytes, ObjectInfo]] = {}
        self._uploads: dict[str, _Upload] = {}

    def _store(self, key: str, data: bytes, etag: str, content_type: str | None) -> ObjectInfo:
        info = ObjectInfo(key, len(data), etag, datetime.now(UTC), content_type)
        self._objects[key] = (data, info)
        return info

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        validate_key(key)
        chunks = [chunk async for chunk in c.iter_body(body)]
        data = b"".join(chunks)
        c.check_size(size, len(data))
        if if_absent and key in self._objects:
            raise PreconditionFailed(f"{key} already exists")
        digest = c.md5()
        digest.update(data)
        return self._store(key, data, digest.hexdigest(), content_type)

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        validate_key(key)
        entry = self._objects.get(key)
        if entry is None:
            raise NotFound(key)
        data, info = entry
        start, stop = byte_range.resolve(info.size) if byte_range else (0, info.size)
        return self._stream(data[start:stop])

    @staticmethod
    async def _stream(data: bytes) -> AsyncIterator[bytes]:
        for i in range(0, len(data), c.CHUNK_SIZE):
            yield data[i : i + c.CHUNK_SIZE]

    async def head(self, key: str) -> ObjectInfo | None:
        validate_key(key)
        entry = self._objects.get(key)
        return entry[1] if entry else None

    async def exists(self, key: str) -> bool:
        return await self.head(key) is not None

    async def delete(self, keys: Sequence[str]) -> None:
        for key in keys:
            validate_key(key)
        for key in keys:
            self._objects.pop(key, None)

    async def copy(self, src: str, dst: str) -> ObjectInfo:
        validate_key(src)
        validate_key(dst)
        entry = self._objects.get(src)
        if entry is None:
            raise NotFound(src)
        return self._store(dst, entry[0], entry[1].etag, entry[1].content_type)

    def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
        return c.paginate(self.list_page, prefix, page_size)

    async def list_page(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000
    ) -> Page:
        validate_prefix(prefix)
        c.check_limit(limit)
        keys = sorted(
            k for k in self._objects if k.startswith(prefix) and (not cursor or k > cursor)
        )
        window = keys[: limit + 1]
        items = [self._objects[k][1] for k in window[:limit]]
        return Page(items, items[-1].key if len(window) > limit else None)

    async def create_multipart(self, key: str, *, content_type: str | None = None) -> str:
        validate_key(key)
        upload_id = uuid.uuid4().hex
        self._uploads[upload_id] = _Upload(key, content_type)
        return upload_id

    def _upload(self, key: str, upload_id: str) -> _Upload:
        validate_key(key)
        upload = self._uploads.get(upload_id)
        if upload is None or upload.key != key:
            raise NotFound(f"no multipart upload {upload_id} for {key}")
        return upload

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        upload = self._upload(key, upload_id)
        c.check_part_number(part_number)
        digest = c.md5()
        digest.update(body)
        etag = digest.hexdigest()
        upload.parts[part_number] = (etag, bytes(body))
        return PartRef(part_number, etag)

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        upload = self._upload(key, upload_id)
        c.check_parts(parts, {n: etag for n, (etag, _) in upload.parts.items()})
        c.check_equal_parts([len(upload.parts[p.part_number][1]) for p in parts])
        data = b"".join(upload.parts[p.part_number][1] for p in parts)
        etag = c.multipart_etag([p.etag for p in parts])
        info = self._store(key, data, etag, upload.content_type)
        del self._uploads[upload_id]
        return info

    async def abort_multipart(self, key: str, upload_id: str) -> None:
        validate_key(key)
        upload = self._uploads.get(upload_id)
        if upload is not None and upload.key == key:
            del self._uploads[upload_id]

    async def presign_get(self, key: str, ttl_s: int) -> str:
        raise NotSupported("MemoryStore cannot presign URLs")

    async def presign_put(self, key: str, ttl_s: int, *, content_type: str | None = None) -> str:
        raise NotSupported("MemoryStore cannot presign URLs")
