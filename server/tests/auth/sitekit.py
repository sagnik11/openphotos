"""One OpenPhotos deployment for tests that ask what survives in the bucket: real sessions, routes
and Postgres, with a bucket in memory. ``originals`` reads the uploaded files with the bucket and
the recovery kit alone."""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from sessionkit import Seeder, cookie

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.config import Settings
from openphotos.crypto.keks import KekKind, unwrap_kek
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import HEADER_LEN, Expect, Header, Role, decrypt_object
from openphotos.jobs import queue
from openphotos.jobs.periodic import schedule_due
from openphotos.jobs.registry import JobContext, load_handlers
from openphotos.jobs.stages import STAGE_KEY_COPIES
from openphotos.keys.envelopes import read_envelope, read_marker
from openphotos.keys.keyring import Keyring
from openphotos.keys.kit import kit_groups
from openphotos.storage import MemoryStore, StorageUnavailable
from openphotos.storage._common import iter_body
from openphotos.storage.checks import CheckResult, Outcome
from openphotos.storage.connection import Connection
from openphotos.storage.types import Body, ObjectInfo

PART = 128 * 1024
BUCKET = {
    "provider": "s3",
    "bucket": "photos",
    "region": "us-east-1",
    "credentials": {"accessKeyId": "AKIDEXAMPLE", "secretAccessKey": "example-secret"},
}


class Bucket(MemoryStore):
    """Can refuse to store the key copies, or the backups, while everything else works, and can hold
    a backup back halfway."""

    def __init__(self) -> None:
        super().__init__()
        self.keys_down = False
        self.backups_down = False
        self.backup_begun = asyncio.Event()
        self.backups_may_end = asyncio.Event()
        self.backups_may_end.set()

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        if self.keys_down and key.startswith(("keys/", "meta/instance")):
            raise StorageUnavailable("injected outage")
        if key.startswith("backups/"):
            if self.backups_down:
                raise StorageUnavailable("injected outage")
            body = self._halfway(iter_body(body))
        return await super().put(
            key, body, size=size, content_type=content_type, if_absent=if_absent
        )

    async def _halfway(self, body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        async for piece in body:
            yield piece
            self.backup_begun.set()
            await self.backups_may_end.wait()

    def names(self, prefix: str = "") -> list[str]:
        return sorted(k for k in self._objects if k.startswith(prefix))

    def data(self, key: str) -> bytes:
        return self._objects[key][0]

    # The bucket inspector of the connection checks: nothing to complain about.
    async def bucket_checks(self) -> list[CheckResult]:
        return [CheckResult.of("public_access", "public_access", Outcome("ok", "private"))]

    async def anonymous_read(self, key: str) -> bool | None:
        return False


async def originals(bucket: Bucket, kit: str) -> set[bytes]:
    """Decrypt every original with nothing but the bucket and the recovery kit."""
    master = MasterKey.from_kit(kit)
    marker = await read_marker(bucket)
    assert marker is not None and marker.master_key_id == master.key_id_hex
    found: set[bytes] = set()
    for name in bucket.names("o/"):
        data = bucket.data(name)
        header = Header.parse(data[:HEADER_LEN])
        if header.role is not Role.ORIGINAL:
            continue
        envelope = await read_envelope(
            bucket, KekKind.LIBRARY, header.owner_id, header.kek_version, master.key_id_hex
        )
        assert envelope is not None, "the bucket has no copy of the key this photo needs"
        kek = unwrap_kek(
            master,
            envelope.wrapped,
            instance_id=marker.instance_id,
            kind=KekKind.LIBRARY,
            owner_id=header.owner_id,
            version=header.kek_version,
        )
        expect = Expect.for_kek(kek, role=Role.ORIGINAL, object_id=uuid.UUID(name[-36:]))
        found.add(decrypt_object(data, kek, expect))
    return found


class Site:
    """One deployment: a kit, a bucket, and any number of server processes on one database."""

    def __init__(self, settings: Settings, seed: Seeder, bucket: Bucket) -> None:
        self.settings = settings
        self.seed = seed
        self.bucket = bucket
        self.master, self.kit = MasterKey.generate()
        self.apps: list[FastAPI] = []
        self.clients: list[httpx.AsyncClient] = []
        self.owner = seed.session(seed.user("owner"))

    def process(self) -> httpx.AsyncClient:
        app = create_app(self.settings)
        app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY": self.kit})
        app.state.connect = lambda _settings, _credentials: Connection(self.bucket, self.bucket)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver", timeout=60
        )
        self.apps.append(app)
        self.clients.append(client)
        return client

    @property
    def api(self) -> httpx.AsyncClient:
        return self.clients[0]

    async def aclose(self) -> None:
        for app, client in zip(self.apps, self.clients, strict=True):
            await client.aclose()
            await app.state.storage.aclose()
            await app.state.engine.dispose()

    async def call(
        self, method: str, path: str, who: str | None = None, **kw: Any
    ) -> httpx.Response:
        api = kw.pop("api", self.api)
        headers = {CSRF_HEADER: "1", **cookie(who or self.owner)}
        return await api.request(method, path, headers=headers, **kw)

    async def confirm_kit(self) -> None:
        assert (await self.call("GET", "/api/me")).status_code == 200
        setup = await self.call("POST", "/api/admin/keys/setup")
        assert setup.status_code == 201, setup.text
        await self.confirm_challenge(setup.json()["challenge"]["groups"])

    async def confirm_challenge(self, asked: list[int]) -> None:
        groups = kit_groups(self.kit)
        answers = [groups[n - 1] for n in asked]
        done = await self.call("POST", "/api/admin/keys/confirm", json={"groups": answers})
        assert done.status_code == 200, done.text

    async def save_bucket(self) -> httpx.Response:
        return await self.call("PUT", "/api/admin/storage", json=BUCKET)

    async def wizard(self) -> None:
        await self.confirm_kit()
        saved = await self.save_bucket()
        assert saved.status_code == 200, saved.text

    async def begin(
        self,
        who: str,
        data: bytes,
        *,
        name: str = "IMG_1.jpg",
        mime: str = "image/jpeg",
        **kw: Any,
    ) -> httpx.Response:
        body = {
            "fileName": name,
            "mime": mime,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        return await self.call("POST", "/api/uploads", who, json=body, **kw)

    async def send(self, who: str, upload_id: str, data: bytes, **kw: Any) -> None:
        for n in range(-(-len(data) // PART)):
            part = await self.call(
                "PUT",
                f"/api/uploads/{upload_id}/parts/{n + 1}",
                who,
                content=data[n * PART : (n + 1) * PART],
                **kw,
            )
            assert part.status_code == 200, part.text

    async def upload(
        self,
        who: str,
        data: bytes,
        *,
        name: str = "IMG_1.jpg",
        mime: str = "image/jpeg",
        **kw: Any,
    ) -> None:
        begun = await self.begin(who, data, name=name, mime=mime, **kw)
        assert begun.status_code == 201, begun.text
        upload_id = begun.json()["upload"]["id"]
        await self.send(who, upload_id, data, **kw)
        done = await self.call("POST", f"/api/uploads/{upload_id}/complete", who, **kw)
        assert done.status_code in (200, 202), done.text

    async def copies(self) -> dict[str, Any]:
        """``bucketKeys`` of the key status, as the owner's storage page gets it."""
        status = await self.call("GET", "/api/admin/keys")
        assert status.status_code == 200, status.text
        return status.json()["bucketKeys"]

    async def library(self, who: str) -> uuid.UUID:
        me = await self.call("GET", "/api/me", who)
        return uuid.UUID(me.json()["libraryId"])

    async def worker_check(self) -> None:
        """What the worker does every 15 minutes for the key copies."""
        await self.run_periodic(STAGE_KEY_COPIES, after=timedelta(minutes=16))

    async def run_periodic(self, stage: str, *, after: timedelta) -> None:
        """Arm a periodic job as a worker does ``after`` from now, and run it."""
        app = self.apps[0]
        async with app.state.sessionmaker() as db:
            later = queue.utcnow() + after
            assert await schedule_due(db, self.settings, [stage], now=later) == 1
            assert await schedule_due(db, self.settings, [stage], now=later) == 0  # one is enough
            jobs = await queue.claim(db, worker_id="w", stages=[stage], now=later)
            await db.commit()
        await self._run(jobs[0])

    async def work(self, stage: str) -> int:
        """Run every job of a stage that waits, as the worker would. Returns their number."""
        done = 0
        while True:
            async with self.apps[0].state.sessionmaker() as db:
                jobs = await queue.claim(db, worker_id="w", stages=[stage])
                await db.commit()
            if not jobs:
                return done
            await self._run(jobs[0])
            done += 1

    async def _run(self, job: queue.ClaimedJob) -> None:
        app = self.apps[0]
        async with app.state.sessionmaker() as db:
            context = JobContext(
                job=job,
                session=db,
                settings=self.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: self.bucket,
                _storage=app.state.storage.get,
            )
            try:
                await load_handlers()[job.stage].handler(context)
            except BaseException:
                await db.rollback()
                raise
            finally:  # with what the handler wrote, like the worker
                await queue.complete(db, job.id, "w")
                await db.commit()


def photo(seed: int, size: int = 2 * PART + 999) -> bytes:
    return hashlib.shake_256(f"photo {seed}".encode()).digest(size)
