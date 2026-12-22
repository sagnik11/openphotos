"""Helpers for the album sharing tests: users with roles, assets with real encrypted originals."""

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI

from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers
from openphotos.keys.sql import SqlKeyRepository
from openphotos.sharing import cleaning

CHUNK = 64 * 1024


@dataclass
class Person:
    user_id: uuid.UUID
    library_id: uuid.UUID
    email: str
    role: str


@dataclass
class Who:
    current: str
    people: dict[str, Person] = field(default_factory=dict)
    session_created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def be(self, name: str) -> None:
        self.current = name

    def library(self, name: str | None = None) -> uuid.UUID:
        return self.people[name or self.current].library_id

    def user(self, name: str | None = None) -> uuid.UUID:
        return self.people[name or self.current].user_id


def data_of(seed: int, size: int = 2 * CHUNK + 333) -> bytes:
    return bytes((i * 31 + seed * 7 + i // 97) % 256 for i in range(size))


async def add_object(
    app: FastAPI, library_id: uuid.UUID, asset_id: uuid.UUID, role: str, data: bytes
) -> uuid.UUID:
    """A real OPHE object in the app's store plus its ``stored_objects`` row."""
    object_id = uuid7()
    prefix = "o" if role == "original" else "d"
    key = f"{prefix}/{object_id.hex[-2:]}/{object_id}"
    async with app.state.sessionmaker() as db:
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library_id)
        written = await EncryptedStore(app.state.store).put(
            key, data, kek=kek, role=Role.from_label(role), object_id=object_id
        )
        db.add(
            StoredObject(
                id=object_id,
                library_id=library_id,
                asset_id=asset_id,
                role=role,
                key=key,
                bytes=written.ciphertext_bytes,
                crypto_header=written.header,
                plaintext_bytes=written.plaintext_bytes,
                library_key_version=kek.version,
                format_version=1,
            )
        )
        await db.commit()
    return object_id


async def add_asset(
    app: FastAPI,
    library_id: uuid.UUID,
    *,
    data: bytes | None = None,
    file_name: str = "IMG_0001.jpg",
    mime: str = "image/jpeg",
    taken: datetime | None = None,
    thumb: bytes | None = None,
    checked: bool = True,
    **columns: Any,
) -> uuid.UUID:
    """An asset with an encrypted original (``data``, default a few chunks of filler) and,
    optionally, a ``thumb256``. Filler is no picture, so ``checked`` says it was looked at and
    holds no location (OP-063); False leaves that to the code under test."""
    asset_id = uuid7()
    payload = data if data is not None else data_of(asset_id.int % 251)
    async with app.state.sessionmaker() as db:
        db.add(
            Asset(
                id=asset_id,
                library_id=library_id,
                sha256=hashlib.sha256(asset_id.bytes).hexdigest(),
                file_name=file_name,
                mime=mime,
                kind="photo",
                bytes=len(payload),
                taken_at_local=taken,
                uploaded_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
                **columns,
            )
        )
        await db.commit()
    await add_object(app, library_id, asset_id, "original", payload)
    if checked:
        async with app.state.sessionmaker() as db:
            await cleaning.save_plan(db, asset_id, library_id, cleaning.Plan("clean"))
            await db.commit()
    if thumb is not None:
        await add_object(app, library_id, asset_id, "thumb256", thumb)
    return asset_id


def code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


async def make_album(api: httpx.AsyncClient, name: str, asset_ids: list[uuid.UUID]) -> str:
    r = await api.post("/api/albums", json={"name": name, "assetIds": [str(a) for a in asset_ids]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def share(
    api: httpx.AsyncClient, album_id: str, email: str, role: str = "viewer"
) -> httpx.Response:
    return await api.post(f"/api/albums/{album_id}/shares", json={"email": email, "role": role})


async def run_stage(app: FastAPI, stage: str) -> int:
    """Claims and runs every due job of ``stage`` the way the worker does; returns how many ran."""
    spec, ran = load_handlers()[stage], 0
    while True:
        async with app.state.sessionmaker() as db:
            later = datetime.now(UTC) + timedelta(days=1)
            jobs = await queue.claim(db, worker_id="test", stages=[stage], now=later, batch=1)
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
                _store=lambda: app.state.store,
            )
            await spec.handler(ctx)
            await queue.complete(db, jobs[0].id, "test")
            await db.commit()
            await ctx.settle(committed=True)
        ran += 1
