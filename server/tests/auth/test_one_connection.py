"""A request never waits for a second database connection while it holds one.

If enough requests did, all of them would wait for each other until the pool gives up. What a
browser sends at once to a server that has just started, on the pool of the real server.
"""

import asyncio
import base64
import collections
import hashlib
import json
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pipelinekit import DistantDatabase
from sessionkit import cookie
from sitekit import Site, photo
from sqlalchemy import select

from openphotos.api import keygate
from openphotos.api.keygate import run_key_checks
from openphotos.api.main import create_app
from openphotos.api.uploads import FILE_INFO_HEADER
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, StoredObject
from openphotos.ids import uuid7
from openphotos.keys.keyring import _UNREACHABLE, KEYSTORE_UNAVAILABLE, Keyring
from openphotos.keys.sql import SqlKeyRepository

pytestmark = pytest.mark.anyio

#: What the app asks for when it opens (all but the live stream, which does not end), and the map.
START: list[tuple[str, str]] = [
    ("GET", "/api/me"),
    ("GET", "/api/admin/keys/state"),
    ("GET", "/api/library"),
    ("POST", "/api/timeline/index"),
    ("POST", "/api/assets/query"),
    ("POST", "/api/facets"),
    ("GET", "/api/albums"),
    ("GET", "/api/shared-albums"),
    ("GET", "/api/storage/usage"),
    ("GET", "/api/changes?since=0"),
    ("GET", "/api/uploads"),
    ("GET", "/api/maps/style.json"),
]

Answer = tuple[str, int]


class Browser:
    def __init__(self, api: httpx.AsyncClient, who: str) -> None:
        self.api, self.who = api, who

    async def ask(self, method: str, path: str, **kw: Any) -> Answer:
        headers = {CSRF_HEADER: "1", **cookie(self.who), **kw.pop("headers", {})}
        if method == "POST":
            kw.setdefault("json", {})
        answer = await self.api.request(method, path, headers=headers, **kw)
        return path.partition("?")[0], answer.status_code

    def start(self) -> list[Coroutine[Any, Any, Answer]]:
        return [self.ask(method, path) for method, path in START]

    def upload(self, seed: int) -> Coroutine[Any, Any, Answer]:
        data = photo(seed, 5000)
        info = {
            "fileName": f"IMG_{seed}.jpg",
            "mime": "image/jpeg",
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        header = base64.b64encode(json.dumps(info).encode()).decode()
        return self.ask(
            "PUT", "/api/uploads/file", content=data, headers={FILE_INFO_HEADER: header}
        )


async def with_thumbnail(site: Site) -> str:
    """A photo of the owner with a small thumbnail. Returns the path of the thumbnail."""
    await site.upload(site.owner, photo(1))
    app = site.apps[0]
    library_id = await site.library(site.owner)
    object_id, role = uuid7(), "thumb256"
    key = f"d/{object_id.hex[-2:]}/{object_id}"
    async with app.state.sessionmaker() as db:
        asset_id = (await db.scalars(select(Asset.id))).one()
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library_id)
        written = await EncryptedStore(site.bucket).put(
            key, photo(2, 5000), kek=kek, role=Role.from_label(role), object_id=object_id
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
    return f"/api/assets/{asset_id}/thumb"


@asynccontextmanager
async def started(
    site: Site, database_url: str, **settings: Any
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    """A server that has just started: its keys are checked, nothing else was asked yet."""
    update = {"database_url": database_url, **settings}
    app = create_app(site.settings.model_copy(update=update))
    app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY": site.kit})
    await run_key_checks(app)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://testserver", timeout=300
    ) as api:
        yield app, api
    await app.state.storage.aclose()
    await app.state.engine.dispose()


@pytest.mark.parametrize("uploads", [0, 8, 16])
async def test_everything_a_browser_asks_for_at_once_is_answered(
    site: Site, migrated_url: str, uploads: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """40 requests together: the start of the app, uploads (a browser sends up to 8 at once, so 16
    are two people) and thumbnails."""
    await site.wizard()
    thumb = await with_thumbnail(site)
    async with (
        DistantDatabase(migrated_url, 0.05) as far,
        started(site, far.url) as (_, api),
    ):
        browser = Browser(api, site.owner)
        asked = [*browser.start(), *(browser.upload(100 + n) for n in range(uploads))]
        asked += [browser.ask("GET", thumb) for _ in range(40 - len(asked))]
        begun = asyncio.get_running_loop().time()
        answers = await asyncio.gather(*asked)
        took = asyncio.get_running_loop().time() - begun
    counts = dict(collections.Counter(status for _, status in answers))
    with capsys.disabled():
        print(f"\n40 at once, {uploads} of them uploads: {counts} in {took:.1f} s")
    failed = collections.Counter(a for a in answers if a[1] >= 400)
    assert not failed, f"{failed} in {took:.1f} s"


async def test_one_connection_is_enough(site: Site, migrated_url: str) -> None:
    """Each request alone, with nothing kept from the one before, then all of them together."""
    await site.wizard()
    thumb = await with_thumbnail(site)
    single = {"db_pool_size": 1, "db_max_overflow": 0, "db_pool_timeout_seconds": 5.0}
    async with started(site, migrated_url, **single) as (app, api):
        browser = Browser(api, site.owner)

        def everything(seed: int) -> list[Coroutine[Any, Any, Answer]]:
            return [*browser.start(), browser.ask("GET", thumb), browser.upload(seed)]

        answers: list[Answer] = []
        for request in everything(200):
            app.state.storage.reload()
            answers.append(await request)
        app.state.storage.reload()
        together = await asyncio.gather(*everything(201))
    failed = [a for a in answers if a[1] >= 400], [a for a in together if a[1] >= 400]
    assert failed == ([], [])


async def test_a_key_check_has_its_connection_before_others_wait_for_it(site: Site) -> None:
    await site.wizard()
    single = {"db_pool_size": 1, "db_max_overflow": 0, "db_pool_timeout_seconds": 5.0}
    async with started(site, site.settings.database_url, **single) as (app, _):
        async with app.state.sessionmaker() as db:
            await db.connection()
            checking = asyncio.create_task(run_key_checks(app))
            await asyncio.sleep(0.2)
            async with asyncio.timeout(3):
                await app.state.keyring.check(SqlKeyRepository(db))
        await checking
        assert app.state.keyring.status.code == "ready"


async def test_a_key_check_without_a_connection_ends_after_one_attempt(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.wizard()
    single = {"db_pool_size": 1, "db_max_overflow": 0, "db_pool_timeout_seconds": 30.0}
    async with started(site, site.settings.database_url, **single) as (app, _):
        keyring: Keyring = app.state.keyring
        keyring._status = _UNREACHABLE
        monkeypatch.setattr(keygate, "CONNECT_LIMIT", 0.5)
        async with app.state.sessionmaker() as db:
            await db.connection()
            async with asyncio.timeout(3):
                await run_key_checks(app)
            assert keyring.status.code == KEYSTORE_UNAVAILABLE
            assert not keyring.recheck_due()  # not at once again
        # The attempt that was given up left nothing behind: the only connection works.
        await run_key_checks(app)
        assert keyring.status.code == "ready"
