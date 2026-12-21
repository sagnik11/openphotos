"""Helpers for the media delivery tests: encrypted objects in a store, a tiny app around
``deliver`` (no database), and a raw ASGI caller that can simulate a client going away."""

import asyncio
import contextlib
import tracemalloc
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request, Response
from starlette.requests import ClientDisconnect

from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.media.delivery import VARIANTS, Target, deliver
from openphotos.storage.ciphertext_cache import CiphertextCache
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import ByteRange

LIBRARY_ID = uuid.UUID("01940000-0000-7000-8000-0000000000a1")
KEK = Kek(KekKind.LIBRARY, LIBRARY_ID, 1, bytes(range(0xA0, 0xC0)))
CHUNK = 64 * 1024
ROLE_OF = {
    "original": Role.ORIGINAL,
    "thumb": Role.THUMB256,
    "thumb_s": Role.THUMB_S,
    "thumb_m": Role.THUMB_M,
    "preview": Role.PREVIEW2048,
    "video": Role.VIDEO720,
    "poster": Role.POSTER,
}


class TrackingStore(MemoryStore):
    """A MemoryStore that reads without copying a whole range, and records what it served."""

    def __init__(self) -> None:
        super().__init__()
        self.opened = 0
        self.closed = 0
        self.delay = 0.0  # seconds a GET takes before it answers (a bucket's round trip)
        self.range_gets = 0
        self.chunks_served = 0

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        data, info = self._objects.get(key, (None, None))
        if data is None or info is None:
            return await super().get(key, byte_range=byte_range)  # raises NotFound
        start, stop = byte_range.resolve(info.size) if byte_range else (0, info.size)
        self.opened += 1
        self.range_gets += byte_range is not None
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._tracked(memoryview(data), start, stop)

    async def _tracked(self, view: memoryview, start: int, stop: int) -> AsyncIterator[bytes]:
        try:
            for i in range(start, stop, CHUNK):
                self.chunks_served += 1
                yield bytes(view[i : min(i + CHUNK, stop)])
        finally:
            self.closed += 1

    def corrupt(self, key: str, offset: int) -> None:
        data, info = self._objects[key]
        buf = bytearray(data)
        buf[offset] ^= 1
        self._objects[key] = (bytes(buf), info)


@dataclass
class World:
    store: TrackingStore = field(default_factory=TrackingStore)
    targets: dict[str, Target] = field(default_factory=dict)
    plain: dict[str, bytes] = field(default_factory=dict)
    cache: CiphertextCache | None = None

    async def add(
        self,
        name: str,
        data: bytes,
        *,
        variant: str = "original",
        mime: str = "image/jpeg",
        file_name: str = "IMG_0001.jpg",
        key_version: int = 1,
    ) -> Target:
        object_id = uuid.uuid4()
        role = ROLE_OF[variant]
        prefix = "o" if variant == "original" else "d"  # as in production (originals vs derived)
        key = f"{prefix}/{object_id.hex[-2:]}/{object_id}"
        written = await EncryptedStore(self.store).put(
            key, data, kek=KEK, role=role, object_id=object_id
        )
        target = Target(
            asset_id=uuid.uuid4(),
            library_id=LIBRARY_ID,
            object_id=object_id,
            key=key,
            role=role.label,
            header=written.header,
            plaintext_bytes=written.plaintext_bytes,
            key_version=key_version,
            variant=VARIANTS[variant],
            mime=mime,
            file_name=file_name,
        )
        self.targets[name] = target
        self.plain[name] = data
        return target

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.api_route("/m/{name}", methods=["GET", "HEAD"])
        async def media(
            request: Request, name: str, download: bool = False, v: str | None = None
        ) -> Response:
            return await deliver(
                request,
                self.targets[name],
                EncryptedStore(self.store),
                KEK,
                download=download,
                requested_version=v,
                cache=self.cache,
            )

        return app


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes
    chunks: int


async def call(
    app: FastAPI,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    query: str = "",
    disconnect_after: int | None = None,
    on_chunk: Callable[[int], Awaitable[None] | None] | None = None,
    keep_body: bool = True,
) -> Reply:
    """Call the ASGI app directly (httpx's ASGI transport buffers the whole body, which would
    hide what these tests measure). After ``disconnect_after`` body messages ``send`` raises
    ``OSError``, as servers speaking ASGI 2.4 do when the client is gone."""
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("203.0.113.10", 50000),
        "server": ("testserver", 443),
    }
    status = 0
    out_headers: dict[str, str] = {}
    body = bytearray()
    chunks = 0

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        nonlocal status, chunks
        if message["type"] == "http.response.start":
            status = message["status"]
            out_headers.update({k.decode().lower(): v.decode() for k, v in message["headers"]})
        elif message["type"] == "http.response.body":
            chunks += 1
            if keep_body:
                body.extend(message.get("body", b""))
            if on_chunk is not None:
                maybe = on_chunk(chunks)
                if maybe is not None:
                    await maybe
            if disconnect_after is not None and chunks >= disconnect_after:
                raise OSError("client disconnected")

    with contextlib.suppress(ClientDisconnect):
        await app(scope, receive, send)
    return Reply(status, out_headers, bytes(body), chunks)


class Peak:
    """Peak traced memory above the level at ``__enter__``."""

    def __enter__(self) -> "Peak":
        tracemalloc.start()
        self.base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        return self

    def __exit__(self, *exc: object) -> None:
        self.peak = tracemalloc.get_traced_memory()[1] - self.base
        tracemalloc.stop()
