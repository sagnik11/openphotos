"""Every library key has a copy in the bucket, in the order the setup wizard really works: the
master key is a secret, the owner confirms the kit first and connects the bucket afterwards.

Real sessions, routes and Postgres; the bucket is in memory and can fail. What counts at the end
is ``originals``: it reads the uploaded files with the bucket and the recovery kit alone.
"""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from pydantic import SecretStr
from sessionkit import SECRET, Seeder, cookie

from openphotos.api.keygate import run_key_checks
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
from openphotos.keys import lifecycle
from openphotos.keys.envelopes import read_envelope, read_marker
from openphotos.keys.keyring import Keyring
from openphotos.keys.kit import kit_groups
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage import MemoryStore, StorageUnavailable, runtime
from openphotos.storage.checks import CheckResult, Outcome
from openphotos.storage.connection import Connection
from openphotos.storage.factory import StorageConfigError
from openphotos.storage.types import Body, ObjectInfo

pytestmark = pytest.mark.anyio

PART = 128 * 1024
BUCKET = {
    "provider": "s3",
    "bucket": "photos",
    "region": "us-east-1",
    "credentials": {"accessKeyId": "AKIDEXAMPLE", "secretAccessKey": "example-secret"},
}


class Bucket(MemoryStore):
    """Can refuse to store the key copies while everything else works."""

    def __init__(self) -> None:
        super().__init__()
        self.keys_down = False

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
        return await super().put(
            key, body, size=size, content_type=content_type, if_absent=if_absent
        )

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
        groups = kit_groups(self.kit)
        answers = [groups[n - 1] for n in setup.json()["challenge"]["groups"]]
        done = await self.call("POST", "/api/admin/keys/confirm", json={"groups": answers})
        assert done.status_code == 200, done.text

    async def save_bucket(self) -> httpx.Response:
        return await self.call("PUT", "/api/admin/storage", json=BUCKET)

    async def wizard(self) -> None:
        await self.confirm_kit()
        saved = await self.save_bucket()
        assert saved.status_code == 200, saved.text

    async def begin(self, who: str, data: bytes, **kw: Any) -> httpx.Response:
        body = {
            "fileName": "IMG_1.jpg",
            "mime": "image/jpeg",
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

    async def upload(self, who: str, data: bytes, **kw: Any) -> None:
        begun = await self.begin(who, data, **kw)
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
        """What the worker does every 15 minutes: arm the periodic job and run it."""
        app = self.apps[0]
        async with app.state.sessionmaker() as db:
            later = queue.utcnow() + timedelta(minutes=16)
            assert await schedule_due(db, self.settings, [STAGE_KEY_COPIES], now=later) == 1
            jobs = await queue.claim(db, worker_id="w", stages=[STAGE_KEY_COPIES], now=later)
            await db.commit()
        async with app.state.sessionmaker() as db:
            context = JobContext(
                job=jobs[0],
                session=db,
                settings=self.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: self.bucket,
                _storage=app.state.storage.get,
            )
            try:
                await load_handlers()[STAGE_KEY_COPIES].handler(context)
            finally:
                await db.rollback()
                await queue.complete(db, jobs[0].id, "w")
                await db.commit()


def photo(seed: int, size: int = 2 * PART + 999) -> bytes:
    return hashlib.shake_256(f"photo {seed}".encode()).digest(size)


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        auth_secret=SecretStr(SECRET),
        upload_part_size_bytes=PART,
    )


@pytest.fixture
async def site(
    settings: Settings, seed: Seeder, engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Site]:
    site = Site(settings, seed, Bucket())

    def unusable(_settings: Settings) -> None:  # as in production: no bucket until one is saved
        raise StorageConfigError("no bucket in the environment")

    monkeypatch.setattr(runtime, "create_store", unusable)
    monkeypatch.setattr(runtime, "build_store", lambda _settings, _credentials: site.bucket)
    site.process()
    yield site
    await site.aclose()
    # Migration 0003 refuses to downgrade while wrapped keys exist (tests/test_migrations.py).
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE library_keys, system_keys, settings CASCADE"))


async def test_the_wizard_leaves_every_key_in_the_bucket(site: Site) -> None:
    await site.confirm_kit()
    assert (await site.copies())["state"] == "unchecked"
    assert site.bucket.names() == []

    assert (await site.save_bucket()).status_code == 200
    library = await site.library(site.owner)
    mkid = site.master.key_id_hex
    assert site.bucket.names() == [
        f"keys/lib/{library}/v1.{mkid}.json",
        f"keys/sys/v1.{mkid}.json",
        "meta/instance.json",
    ]
    copies = await site.copies()
    assert copies["state"] == "ok" and copies["missing"] == 0 and copies["checkedAt"]


async def test_photos_can_be_read_with_only_the_bucket_and_the_kit(site: Site) -> None:
    await site.wizard()
    data = photo(1)
    await site.upload(site.owner, data)
    # No database from here on.
    assert await originals(site.bucket, site.kit) == {data}


async def test_saving_the_bucket_fails_when_the_keys_cannot_be_stored(site: Site) -> None:
    await site.confirm_kit()
    site.bucket.keys_down = True
    refused = await site.save_bucket()
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "storage_keys_not_saved"
    assert (await site.call("GET", "/api/admin/storage")).json()["configured"] is False

    site.bucket.keys_down = False
    assert (await site.save_bucket()).status_code == 200
    assert (await site.copies())["state"] == "ok"


async def test_a_bucket_of_another_server_is_refused(site: Site) -> None:
    await site.confirm_kit()
    other = b'{"format": 1, "instance_id": "%s", "master_key_id": "00000000000000ff"}'
    await site.bucket.put("meta/instance.json", other % str(uuid.uuid4()).encode())
    refused = await site.save_bucket()
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "bucket_instance_mismatch"
    assert site.bucket.names() == ["meta/instance.json"]
    assert (await site.call("GET", "/api/admin/storage")).json()["configured"] is False


async def test_an_invited_members_first_upload_publishes_their_key(site: Site) -> None:
    await site.wizard()
    member = site.seed.session(site.seed.user("member"))
    data = photo(2)
    await site.upload(member, data)  # their very first request
    assert await originals(site.bucket, site.kit) == {data}
    assert (await site.copies())["state"] == "ok"


async def test_a_member_without_a_key_copy_shows_in_the_status(site: Site) -> None:
    await site.wizard()
    await site.library(site.seed.session(site.seed.user("member")))  # signed in, nothing uploaded
    copies = await site.copies()
    assert copies["state"] == "missing" and copies["missing"] == 1
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"


async def test_uploads_after_a_library_key_rotation(site: Site) -> None:
    await site.wizard()
    before, after = photo(3), photo(4)
    await site.upload(site.owner, before)
    library = await site.library(site.owner)
    app = site.apps[0]
    async with app.state.sessionmaker() as db:  # as the CLI does while the bucket is away
        repo = SqlKeyRepository(db)
        version = await lifecycle.rotate_library_key(
            app.state.keyring, repo, library, actor_id=None
        )
    assert version == 2
    assert (await site.copies())["missing"] == 1

    site.bucket.keys_down = True
    refused = await site.begin(site.owner, after)
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "key_copy_unavailable"

    site.bucket.keys_down = False
    app.state.keyring.copies = type(app.state.keyring.copies)()  # skip the 5 s pause
    await site.upload(site.owner, after)
    assert len(site.bucket.names(f"keys/lib/{library}/")) == 2
    assert await originals(site.bucket, site.kit) == {before, after}


async def test_an_outage_refuses_uploads_and_stores_nothing(site: Site) -> None:
    await site.wizard()
    member = site.seed.session(site.seed.user("member"))
    site.bucket.keys_down = True
    for _ in range(2):  # the second one is answered from memory
        refused = await site.begin(member, photo(5))
        assert refused.status_code == 503, refused.text
        assert refused.json()["detail"]["code"] == "key_copy_unavailable"
        assert int(refused.headers["Retry-After"]) > 0
    assert (await site.call("GET", "/api/uploads", member)).json() == []
    assert site.bucket.names("o/") == []
    assert (await site.copies())["missing"] == 1


async def test_a_session_from_before_does_not_complete_without_the_copy(site: Site) -> None:
    await site.wizard()
    data = photo(6)
    begun = await site.begin(site.owner, data)
    upload_id = begun.json()["upload"]["id"]
    await site.send(site.owner, upload_id, data)
    # The copy vanishes, and the server restarts (it remembers nothing).
    await site.bucket.delete(site.bucket.names("keys/"))
    site.bucket.keys_down = True
    site.apps[0].state.keyring.copies = type(site.apps[0].state.keyring.copies)()
    path = f"/api/uploads/{upload_id}/complete"
    refused = await site.call("POST", path)
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "key_copy_unavailable"

    site.bucket.keys_down = False
    site.apps[0].state.keyring.copies = type(site.apps[0].state.keyring.copies)()
    assert (await site.call("POST", path)).status_code in (200, 202)
    assert await originals(site.bucket, site.kit) == {data}


async def test_two_processes_at_once(site: Site) -> None:
    await site.wizard()
    site.process()
    await run_key_checks(site.apps[1])  # as at its start
    members = [site.seed.session(site.seed.user("member")) for _ in range(4)]
    files = [photo(10 + n) for n in range(8)]
    await asyncio.gather(
        *(
            site.upload(members[n % 4], data, api=site.clients[n // 4])
            for n, data in enumerate(files)
        ),
        site.worker_check(),
    )
    assert await originals(site.bucket, site.kit) == set(files)
    assert len(site.bucket.names("keys/lib/")) == 5  # four members and the owner
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"


async def test_the_worker_repairs_missing_and_damaged_copies(site: Site) -> None:
    await site.wizard()
    data = photo(7)
    await site.upload(site.owner, data)
    library = await site.library(site.owner)
    (name,) = site.bucket.names(f"keys/lib/{library}/")
    (system,) = site.bucket.names("keys/sys/")
    await site.bucket.put(name, b"damaged")
    await site.bucket.delete([system])

    site.bucket.keys_down = True
    with pytest.raises(StorageUnavailable):  # the job fails and is retried
        await site.worker_check()
    copies = await site.copies()
    assert (copies["state"], copies["problem"]) == ("error", "storage_unavailable")

    site.bucket.keys_down = False
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"
    assert site.bucket.names("keys/sys/") == [system]
    assert await originals(site.bucket, site.kit) == {data}


async def test_a_changed_bucket_gets_the_keys(site: Site) -> None:
    """The connection now leads to another, empty bucket (possible while nothing is stored)."""
    await site.wizard()
    site.bucket = Bucket()
    assert (await site.save_bucket()).status_code == 200
    data = photo(8)
    await site.upload(site.owner, data)
    assert await originals(site.bucket, site.kit) == {data}


async def test_recheck_restores_the_copies(site: Site) -> None:
    await site.wizard()
    names = site.bucket.names("keys/")
    await site.bucket.delete(names)
    assert (await site.call("POST", "/api/admin/storage/recheck")).status_code == 200
    assert site.bucket.names("keys/") == names


async def test_without_a_bucket_the_worker_check_does_nothing(site: Site) -> None:
    await site.confirm_kit()
    await site.worker_check()
    assert (await site.copies())["state"] == "unchecked"


@pytest.fixture(autouse=True)
def _quiet(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No key material in any log line of these flows."""
    caplog.set_level(logging.DEBUG, logger="openphotos")
    yield
    assert "wrapped_key" not in caplog.text and "example-secret" not in caplog.text
