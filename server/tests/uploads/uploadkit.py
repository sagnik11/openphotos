"""Helpers shared by the upload API tests."""

import asyncio
import hashlib
import random
import uuid
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from openphotos.auth.csrf import CSRF_HEADER
from openphotos.db.models import Upload
from openphotos.storage import MemoryStore, PartRef, StorageUnavailable
from openphotos.storage._common import check_equal_parts
from openphotos.storage.types import ObjectInfo

PART = 2 * 64 * 1024  # 128 KiB parts keep the tests fast; the logic is the same at 8 MiB
CANARY = b"OPENPHOTOS-PLAINTEXT-CANARY-31c9e"


@dataclass
class Actor:
    user_id: uuid.UUID
    users: dict[str, tuple[uuid.UUID, uuid.UUID]] = field(default_factory=dict)

    def be(self, name: str) -> None:
        self.user_id = self.users[name][0]

    def library(self, name: str) -> uuid.UUID:
        return self.users[name][1]


class TestStore(MemoryStore):
    """MemoryStore that counts part uploads and can fail the next few bucket calls."""

    __test__ = False

    def __init__(self) -> None:
        super().__init__()
        self.part_calls: list[int] = []
        self.fail_parts = 0
        self.fail_deletes = 0

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        self.part_calls.append(part_number)
        if self.fail_parts:
            self.fail_parts -= 1
            raise StorageUnavailable("injected failure")
        return await super().upload_part(key, upload_id, part_number, body)

    async def delete(self, keys: Sequence[str]) -> None:
        if self.fail_deletes:
            self.fail_deletes -= 1
            raise StorageUnavailable("injected failure")
        await super().delete(keys)

    def everything(self) -> list[bytes]:
        """Every byte held: objects and pending multipart parts."""
        out = [data for data, _ in self._objects.values()]
        for upload in self._uploads.values():
            out += [data for _, data in upload.parts.values()]
        return out

    def get_bytes(self, key: str) -> bytes:
        return self._objects[key][0]

    def open_multiparts(self) -> int:
        return len(self._uploads)

    def has(self, key: str) -> bool:
        return key in self._objects


class SinkStore(MemoryStore):
    """Keeps no part bytes: only sizes and ETags. For measuring the server's own memory."""

    def __init__(self) -> None:
        super().__init__()
        self.sizes: dict[tuple[str, int], int] = {}

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        self._upload(key, upload_id)
        etag = hashlib.md5(body, usedforsecurity=False).hexdigest()
        self.sizes[(upload_id, part_number)] = len(body)
        return PartRef(part_number, etag)

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        self._upload(key, upload_id)
        sizes = [self.sizes[(upload_id, p.part_number)] for p in parts]
        check_equal_parts(sizes)
        size = sum(sizes)
        info = replace(self._store(key, b"", "sink", "application/octet-stream"), size=size)
        self._objects[key] = (b"", info)
        del self._uploads[upload_id]
        return info


def payload(size: int, seed: int = 0) -> bytes:
    data = bytearray(random.Random(seed).randbytes(size))  # noqa: S311 - test data
    for offset in range(0, max(size - len(CANARY), 0), 50_021):
        data[offset : offset + len(CANARY)] = CANARY
    return bytes(data)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def part_of(data: bytes, n: int, part_size: int = PART) -> bytes:
    return data[(n - 1) * part_size : n * part_size]


def parts_in(data: bytes, part_size: int = PART) -> int:
    return max(1, -(-len(data) // part_size))


async def create(
    api: httpx.AsyncClient,
    data: bytes,
    *,
    name: str = "IMG_0001.jpg",
    mime: str | None = "image/jpeg",
    declare: bool = True,
    sha256: str | None = None,
    **extra: Any,
) -> httpx.Response:
    body: dict[str, Any] = {"fileName": name, "size": len(data), **extra}
    if mime is not None:
        body["mime"] = mime
    if declare:
        body["sha256"] = sha256 or sha(data)
    return await api.post("/api/uploads", json=body)


async def start(api: httpx.AsyncClient, data: bytes, **kw: Any) -> dict[str, Any]:
    response = await create(api, data, **kw)
    assert response.status_code == 201, response.text
    upload = response.json()["upload"]
    assert upload is not None
    return upload


async def put(api: httpx.AsyncClient, upload_id: str, n: int, content: bytes) -> httpx.Response:
    return await api.put(
        f"/api/uploads/{upload_id}/parts/{n}",
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )


async def send_all(
    api: httpx.AsyncClient,
    upload_id: str,
    data: bytes,
    order: Sequence[int] | None = None,
    part_size: int = PART,
) -> None:
    for n in order or range(1, parts_in(data, part_size) + 1):
        response = await put(api, upload_id, n, part_of(data, n, part_size))
        assert response.status_code == 200, response.text


async def send_together(
    api: httpx.AsyncClient,
    upload_id: str,
    data: bytes,
    order: Sequence[int],
    *,
    at_once: int = 8,
    part_size: int = PART,
) -> list[httpx.Response]:
    """Send the parts in ``order``, ``at_once`` of them in flight, like the web client."""
    slots = asyncio.Semaphore(at_once)

    async def one(n: int) -> httpx.Response:
        async with slots:
            return await put(api, upload_id, n, part_of(data, n, part_size))

    return list(await asyncio.gather(*(one(n) for n in order)))


async def complete(api: httpx.AsyncClient, upload_id: str) -> httpx.Response:
    return await api.post(f"/api/uploads/{upload_id}/complete")


async def upload_file(
    api: httpx.AsyncClient, data: bytes, *, order: Sequence[int] | None = None, **kw: Any
) -> httpx.Response:
    upload = await start(api, data, **kw)
    await send_all(api, upload["id"], data, order)
    return await complete(api, upload["id"])


async def upload_row(app: FastAPI, upload_id: str) -> Upload:
    async with app.state.sessionmaker() as db:
        row = await db.scalar(select(Upload).where(Upload.id == uuid.UUID(upload_id)))
        assert row is not None
        return row


def error_code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


async def put_then_disconnect(
    app: FastAPI, upload_id: str, n: int, first_half: bytes, declared: int
) -> list[dict[str, Any]]:
    """A part request whose client goes away mid-body, at the ASGI level."""
    path = f"/api/uploads/{upload_id}/parts/{n}"
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "PUT",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-length", str(declared).encode()),
            (b"content-type", b"application/octet-stream"),
            (CSRF_HEADER.lower().encode(), b"1"),
        ],
        "client": ("203.0.113.10", 50000),
        "server": ("testserver", 443),
    }
    sent = [False]

    async def receive() -> dict[str, Any]:
        if not sent[0]:
            sent[0] = True
            return {"type": "http.request", "body": first_half, "more_body": True}
        return {"type": "http.disconnect"}

    messages: list[dict[str, Any]] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        messages.append(dict(message))

    await app(scope, receive, send)
    return messages
