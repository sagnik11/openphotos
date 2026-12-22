"""Helpers for the library tests: users, assets with stored objects, and a raw ASGI caller."""

import contextlib
import dataclasses
import hashlib
import logging
import uuid
from collections.abc import MutableMapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import select
from starlette.requests import ClientDisconnect

from openphotos.db.models import Asset, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers
from openphotos.storage import MemoryStore


@dataclass
class Who:
    user_id: uuid.UUID
    users: dict[str, tuple[uuid.UUID, uuid.UUID]] = field(default_factory=dict)
    role: str = "member"  # the role the stubbed principal has

    def be(self, name: str) -> None:
        self.user_id = self.users[name][0]

    def library(self, name: str = "alice") -> uuid.UUID:
        return self.users[name][1]


async def add_asset(
    app: FastAPI,
    library_id: uuid.UUID,
    *,
    taken: datetime | None = None,
    uploaded: datetime | None = None,
    file_name: str = "IMG_0001.jpg",
    kind: str = "photo",
    mime: str = "image/jpeg",
    asset_id: uuid.UUID | None = None,
    roles: tuple[str, ...] = (),
    **columns: Any,
) -> uuid.UUID:
    """Inserts an asset row (no bytes) and, for each role, a stored-object row."""
    asset_id = asset_id or uuid7()
    async with app.state.sessionmaker() as db:
        db.add(
            Asset(
                id=asset_id,
                library_id=library_id,
                sha256=hashlib.sha256(asset_id.bytes).hexdigest(),
                file_name=file_name,
                mime=mime,
                kind=kind,
                bytes=columns.pop("bytes", 1000),
                taken_at_local=taken,
                uploaded_at=uploaded or datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
                **columns,
            )
        )
        await db.flush()
        for role in roles:
            object_id = uuid7()
            db.add(
                StoredObject(
                    id=object_id,
                    library_id=library_id,
                    asset_id=asset_id,
                    role=role,
                    key=f"d/{object_id.hex[-2:]}/{object_id}",
                    bytes=100,
                    crypto_header=b"\0" * 108,
                    plaintext_bytes=50,
                    library_key_version=1,
                    format_version=1,
                )
            )
        await db.commit()
    return asset_id


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes


async def call(
    app: FastAPI, path: str, *, headers: dict[str, str] | None = None, chunks: int = 2
) -> Reply:
    """GET ``path`` straight through ASGI; the client goes away after ``chunks`` body messages
    (an SSE stream never ends by itself)."""
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("203.0.113.10", 50000),
        "server": ("testserver", 443),
    }
    status = 0
    out: dict[str, str] = {}
    body = bytearray()
    seen = 0

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        nonlocal status, seen
        if message["type"] == "http.response.start":
            status = message["status"]
            out.update({k.decode().lower(): v.decode() for k, v in message["headers"]})
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))
            seen += 1
            if seen >= chunks:
                raise OSError("client disconnected")

    with contextlib.suppress(ClientDisconnect, OSError):
        await app(scope, receive, send)
    return Reply(status, out, bytes(body))


async def stock(app: FastAPI, *asset_ids: uuid.UUID) -> list[str]:
    """Puts a small object in the bucket for every stored-object row of the assets; returns the
    keys. (``add_asset`` only writes rows.)"""
    store = app.state.store
    async with app.state.sessionmaker() as db:
        keys = list(
            await db.scalars(select(StoredObject.key).where(StoredObject.asset_id.in_(asset_ids)))
        )
    for key in keys:
        await store.put(key, b"ciphertext")
    return keys


async def keys_of(app: FastAPI, asset_id: uuid.UUID) -> list[str]:
    async with app.state.sessionmaker() as db:
        return list(
            await db.scalars(select(StoredObject.key).where(StoredObject.asset_id == asset_id))
        )


async def bucket(store: MemoryStore, prefix: str = "") -> list[str]:
    return sorted([o.key async for o in store.list(prefix)])


def age(store: MemoryStore, key: str, hours: float) -> None:
    """Pretends the object was last modified ``hours`` ago."""
    data, info = store._objects[key]  # pyright: ignore[reportPrivateUsage]
    old = dataclasses.replace(info, last_modified=datetime.now(UTC) - timedelta(hours=hours))
    store._objects[key] = (data, old)  # pyright: ignore[reportPrivateUsage]


async def run_stage(app: FastAPI, stage: str, store: MemoryStore | None = None) -> int:
    """Claims and runs every due job of ``stage`` the way the worker does; returns how many ran.
    A handler that raises propagates (the job is left running)."""
    spec = load_handlers()[stage]
    bucket_store = store or app.state.store
    ran = 0
    while True:
        async with app.state.sessionmaker() as db:
            jobs = await queue.claim(
                db,
                worker_id="test",
                stages=[stage],
                now=datetime.now(UTC) + timedelta(days=30),
                batch=1,
            )
            await db.commit()
        if not jobs:
            return ran
        async with app.state.sessionmaker() as db:
            ctx = JobContext(
                job=jobs[0],
                session=db,
                settings=app.state.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: bucket_store,
            )
            await spec.handler(ctx)
            await queue.complete(db, jobs[0].id, "test")
            await db.commit()
            await ctx.settle(committed=True)
        ran += 1
