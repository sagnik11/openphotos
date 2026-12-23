"""The start of the app: what it asks this server, and that asking it disturbs nothing.

The database can be 230 ms away (``tests/media/test_pipeline_cost.py``), so the start is as slow as
the number of its round trips. Real sessions, routes and Postgres; the bucket is in memory.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pipelinekit import DistantDatabase
from sessionkit import cookie
from sitekit import Site, photo
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.crypto.keks import KekKind
from openphotos.db import session as db_session
from openphotos.db.models import Asset, Camera
from openphotos.db.session import SCAN_SETTINGS
from openphotos.ids import uuid7
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import listing
from openphotos.library.filters import no_jit

pytestmark = pytest.mark.anyio

STATE = "/api/admin/keys/state"


async def _until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not done():  # noqa: ASYNC110 - nothing announces it
            await asyncio.sleep(0.02)


class HeldCheck:
    """Holds the first key check halfway, where it reads the system key."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.halfway = asyncio.Event()
        self.may_end = asyncio.Event()
        read = SqlKeyRepository.key_rows

        async def key_rows(repo: SqlKeyRepository, kind: KekKind, **where: Any) -> Any:
            if kind is KekKind.SYSTEM and not self.halfway.is_set():
                self.halfway.set()
                await self.may_end.wait()
            return await read(repo, kind, **where)

        monkeypatch.setattr(SqlKeyRepository, "key_rows", key_rows)


async def test_photos_open_and_upload_while_the_keys_are_checked(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.wizard()
    data = photo(1)
    await site.upload(site.owner, data)
    app = site.apps[0]
    async with app.state.sessionmaker() as db:
        asset_id = (await db.scalars(select(Asset.id))).one()

    held = HeldCheck(monkeypatch)
    checking = asyncio.create_task(site.call("GET", "/api/admin/keys"))
    await held.halfway.wait()
    app.state.keyring.forget_keys()  # nothing cached: both requests have to unwrap the key
    try:
        opened = await site.call("GET", f"/api/assets/{asset_id}/original")
        assert opened.status_code == 200, opened.text
        assert opened.content == data
        await site.upload(site.owner, photo(2))
        assert not checking.done()
    finally:
        held.may_end.set()
    status = await checking
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "ready"


async def test_the_state_follows_the_setup_in_another_process(site: Site) -> None:
    other = site.process()

    async def state() -> dict[str, Any]:
        answer = await site.call("GET", STATE, api=other)
        assert answer.status_code == 200, answer.text
        return answer.json()

    assert (await state())["status"] == "setup_required"
    assert (await site.call("GET", "/api/me")).status_code == 200
    setup = await site.call("POST", "/api/admin/keys/setup")
    assert setup.status_code == 201, setup.text
    assert await state() == {
        "status": "kit_unconfirmed",
        "masterKeyId": site.master.key_id_hex,
        "keyFile": None,
        "keySource": "environment",
    }
    await site.confirm_challenge(setup.json()["challenge"]["groups"])
    assert (await state())["status"] == "ready"


async def test_an_announced_key_change_is_checked_before_ready_is_told_again(site: Site) -> None:
    await site.wizard()
    app = site.apps[0]
    keyring, hub = app.state.keyring, app.state.events
    async with hub.subscribe(uuid7()):
        await _until(hub.listening.is_set)
        assert not keyring.vouched(listening=True)  # a change may have been missed until now
        assert (await site.call("GET", STATE)).json()["status"] == "ready"
        assert keyring.vouched(listening=True)

        async with app.state.sessionmaker() as db:  # another process
            await SqlKeyRepository(db).notify_changed("rotation_committed")
            await db.commit()
        await _until(lambda: not keyring.vouched(listening=True))
        keyring.require_master()  # the key works until a check says otherwise
        assert (await site.call("GET", STATE)).json()["status"] == "ready"
        assert keyring.vouched(listening=True)
    await hub.aclose()


async def test_only_a_freshly_signed_in_owner_gets_the_state(site: Site) -> None:
    await site.confirm_kit()
    member = site.seed.session(site.seed.user("member"))
    refused = await site.call("GET", STATE, member)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "forbidden")
    stale = site.seed.session(site.seed.user("owner"), age=timedelta(hours=13))
    refused = await site.call("GET", STATE, stale)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "reauth_required")
    assert (await site.api.get(STATE)).status_code == 401


async def test_an_owner_of_an_old_session_learns_whether_the_keys_are_ready_and_no_more(
    site: Site,
) -> None:
    """The app asks this instead of the state, so that looking at photos needs no new sign-in."""
    stale = site.seed.session(site.seed.user("owner"), age=timedelta(hours=13))

    async def refused() -> str:
        answer = await site.call("GET", "/api/uploads", stale)
        assert answer.status_code == 409
        assert set(answer.json()["detail"]) == {"code", "message"}
        return answer.json()["detail"]["code"]

    assert await refused() == "setup_incomplete"  # no keys
    setup = await site.call("POST", "/api/admin/keys/setup")
    assert setup.status_code == 201
    assert (await site.call("GET", STATE)).json()["status"] == "kit_unconfirmed"
    assert await refused() == "setup_incomplete"  # the kit is not confirmed
    await site.confirm_challenge(setup.json()["challenge"]["groups"])
    ready = await site.call("GET", "/api/uploads", stale)
    assert (ready.status_code, ready.json()) == (200, [])
    # The rules for everything else are as before.
    for path in (STATE, "/api/admin/keys", "/api/admin/storage", "/api/admin/audit-log"):
        answer = await site.call("GET", path, stale)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (403, "reauth_required")


class Counted:
    """The API on a database whose round trips are counted."""

    def __init__(self, far: DistantDatabase, api: httpx.AsyncClient, who: str) -> None:
        self.far, self.api, self.who = far, api, who
        self.counts: dict[str, int] = {}

    async def ask(self, method: str, path: str, **kw: Any) -> httpx.Response:
        self.far.round_trips = 0
        self.far.statements.clear()
        headers = {CSRF_HEADER: "1", **cookie(self.who), **kw.pop("headers", {})}
        answer = await self.api.request(method, path, headers=headers, **kw)
        assert answer.status_code in (200, 304), answer.text
        return answer

    async def at_most(self, limit: int, method: str, path: str, **kw: Any) -> httpx.Response:
        answer = await self.ask(method, path, **kw)
        trips = self.far.round_trips
        self.counts[f"{path.partition('?')[0]} {answer.status_code}"] = trips
        detail = "\n".join(f"{n:4d}  {t}" for t, n in self.far.statements.most_common())
        assert trips <= limit, f"{path} takes {trips}:\n{detail}"
        return answer


@pytest.fixture
async def counted(
    site: Site, migrated_url: str, capsys: pytest.CaptureFixture[str]
) -> AsyncIterator[Counted]:
    await site.wizard()
    async with DistantDatabase(migrated_url, 0.0) as far:
        app = create_app(site.settings.model_copy(update={"database_url": far.url}))
        app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY": site.kit})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver", timeout=60
        ) as api:
            counted = Counted(far, api, site.owner)
            # Opens the connection, checks the keys and the bucket's settings once.
            for path in ("/api/me", STATE, "/api/library"):
                await counted.ask("GET", path)
            yield counted
        await app.state.storage.aclose()
        await app.state.engine.dispose()
    with capsys.disabled():
        print(f"\nround trips: {counted.counts}")


async def test_the_start_takes_few_round_trips(counted: Counted) -> None:
    """The start used to wait for the full key status, 6 s with the database 230 ms away."""
    await counted.at_most(1, "GET", "/api/me")
    await counted.at_most(1, "GET", STATE)
    await counted.at_most(2, "GET", "/api/uploads")  # what everyone but the owner asks instead
    await counted.at_most(10, "GET", "/api/admin/keys")


async def test_the_first_pictures_take_few_round_trips(site: Site, counted: Counted) -> None:
    """The timeline index, the page of rows asked for with it, and what else the app asks for when
    it opens. The rows include all that takes a look at another table: a camera, a RAW+JPEG pair
    and an album cover."""
    for n in range(4):
        await site.upload(site.owner, photo(n), name=f"IMG_{n}.jpg")
    async with site.apps[0].state.sessionmaker() as db:
        jpeg, raw, *_ = ids = list(await db.scalars(select(Asset.id).order_by(Asset.id)))
        library = (await db.scalars(select(Asset.library_id).limit(1))).one()
        camera = Camera(library_id=library, make="Nikon", model="Z 8")
        db.add(camera)
        await db.flush()
        await db.execute(update(Asset).values(camera_id=camera.id))
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg, is_raw=True))
        await db.commit()
    made = await site.call(
        "POST", "/api/albums", json={"name": "Trip", "assetIds": [str(i) for i in ids]}
    )
    assert made.status_code == 201, made.text

    index = await counted.at_most(3, "POST", "/api/timeline/index", json={})
    tag = {"If-None-Match": index.headers["etag"]}
    same = await counted.at_most(2, "POST", "/api/timeline/index", json={}, headers=tag)
    assert same.status_code == 304

    listed = await counted.at_most(3, "GET", "/api/assets?limit=100")
    page = listed.json()
    # Compressed already here, for the way to the edge as well as to the browser.
    assert index.headers["content-encoding"] == listed.headers["content-encoding"] == "gzip"
    assert page["syncToken"] == index.headers["x-openphotos-sync-token"]
    row = next(r for r in page["items"] if r["id"] == str(jpeg))
    assert (row["cameraModel"], row["pair"]["id"]) == ("Z 8", str(raw))
    assert row["pair"]["original"] and "original" in row["variants"]
    asked = {"ids": [r["id"] for r in page["items"]]}
    rows = (await counted.at_most(3, "POST", "/api/assets/rows", json=asked)).json()
    assert rows["items"] == page["items"] and rows["syncToken"] == page["syncToken"]

    changes = f"/api/changes?since={page['syncToken']}"
    assert (await counted.at_most(3, "GET", changes)).json()["assets"] == []
    summary = (await counted.at_most(2, "GET", "/api/library")).json()
    assert (summary["assets"], summary["albums"]) == (3, 1)
    assert summary["syncToken"] == page["syncToken"]
    await counted.at_most(3, "GET", "/api/albums")
    await counted.at_most(2, "GET", "/api/shared-albums")
    facets = (await counted.at_most(3, "POST", "/api/facets", json={})).json()
    assert facets["syncToken"] == page["syncToken"]
    assert facets["facets"]["cameraModel"] == [{"make": "Nikon", "value": "Z 8", "count": 3}]
    assert [u["count"] for u in facets["facets"]["uploadedBy"]] == [3]
    usage = (await counted.at_most(2, "GET", "/api/storage/usage")).json()
    assert usage["library"]["photos"] == usage["server"]["photos"] == 3
    assert usage["server"]["libraries"] == 1


async def test_a_new_member_starts_with_an_empty_library(site: Site) -> None:
    await site.wizard()
    member = site.seed.session(site.seed.user("member"))
    # Their very first request only reads, and still makes their library.
    first = await site.call("POST", "/api/timeline/index", member, json={})
    assert first.status_code == 200, first.text
    page = await site.call("GET", "/api/assets", member)
    assert (page.json()["items"], page.json()["syncToken"]) == ([], "0")
    rows = await site.call("POST", "/api/assets/rows", member, json={"ids": [str(uuid7())]})
    assert rows.json()["items"] == [] and len(rows.json()["missing"]) == 1
    await site.upload(member, photo(1))  # the library has its key


async def test_a_new_member_can_start_with_a_single_connection(site: Site) -> None:
    await site.wizard()
    single = {"db_pool_size": 1, "db_max_overflow": 0, "db_pool_timeout_seconds": 5.0}
    site.settings = site.settings.model_copy(update=single)
    process = site.process()
    ready = await site.call("GET", STATE, api=process)  # checks the keys, as a server that starts
    assert ready.json()["status"] == "ready", ready.text
    member = site.seed.session(site.seed.user("member"))
    first = await site.call("GET", "/api/library", member, api=process)
    assert first.status_code == 200, first.text
    assert first.json()["assets"] == 0


async def test_a_photo_that_arrives_while_an_empty_library_is_read_is_not_missed(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.wizard()
    read = listing.last_seq

    async def and_then_a_photo(db: AsyncSession, library_id: uuid.UUID) -> int:
        seq = await read(db, library_id)
        await site.upload(site.owner, photo(1))
        return seq

    monkeypatch.setattr(listing, "last_seq", and_then_a_photo)
    page = (await site.call("GET", "/api/assets")).json()
    assert len(page["items"]) == 1
    changes = await site.call("GET", f"/api/changes?since={page['syncToken']}")
    assert changes.json()["assets"] == []


async def test_the_connections_are_ready_for_large_scans(site: Site) -> None:
    async with site.apps[0].state.reader() as db:
        for name, value in SCAN_SETTINGS.items():
            assert await db.scalar(text(f"SHOW {name}")) == value


async def test_behind_a_transaction_pooler_each_scan_brings_its_settings(
    site: Site, migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.wizard()
    port = make_url(migrated_url).port or 5432
    monkeypatch.setattr(db_session, "POOLER_PORTS", frozenset({port}))
    process = site.process()
    async with site.apps[-1].state.reader() as db:
        await no_jit(db)
        for name, value in SCAN_SETTINGS.items():
            assert await db.scalar(text(f"SHOW {name}")) == value
        await db.rollback()  # the next transaction may be on another connection
        assert await db.scalar(text("SHOW work_mem")) != SCAN_SETTINGS["work_mem"]
    assert (await site.call("GET", STATE, api=process)).json()["status"] == "ready"
    index = await site.call("POST", "/api/timeline/index", api=process, json={})
    assert index.status_code == 200, index.text
