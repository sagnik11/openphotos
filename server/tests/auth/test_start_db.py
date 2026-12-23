"""The start of the app: what it asks this server, and that asking it disturbs nothing.

The database can be 230 ms away (``tests/media/test_pipeline_cost.py``), so the start is as slow as
the number of its round trips. Real sessions, routes and Postgres; the bucket is in memory.
"""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pipelinekit import DistantDatabase
from sessionkit import cookie
from sitekit import Site, photo
from sqlalchemy import select

from openphotos.api.main import create_app
from openphotos.crypto.keks import KekKind
from openphotos.db.models import Asset
from openphotos.ids import uuid7
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository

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


async def test_the_start_takes_few_round_trips(
    site: Site, migrated_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The start used to wait for the full key status, 6 s with the database 230 ms away.
    Finding out who asks, with its transaction, takes three of each number."""
    await site.wizard()
    async with DistantDatabase(migrated_url, 0.0) as far:
        app = create_app(site.settings.model_copy(update={"database_url": far.url}))
        app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY": site.kit})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver", timeout=60
        ) as api:

            async def trips(path: str) -> tuple[int, str]:
                far.round_trips = 0
                far.statements.clear()
                answer = await api.get(path, headers=cookie(site.owner))
                assert answer.status_code == 200, answer.text
                return far.round_trips, "\n".join(
                    f"{n:4d}  {text}" for text, n in far.statements.most_common()
                )

            for path in ("/api/me", STATE):  # opens the connection, and checks the keys once
                await trips(path)
            me, me_detail = await trips("/api/me")
            state, state_detail = await trips(STATE)
            full, full_detail = await trips("/api/admin/keys")
        await app.state.engine.dispose()
    with capsys.disabled():
        print(f"\nround trips: /api/me {me}, the key state {state}, the full key status {full}")
    assert me <= 4, f"/api/me takes {me}:\n{me_detail}"
    assert state <= 3, f"the key state takes {state}:\n{state_detail}"
    assert full <= 10, f"the full key status takes {full}:\n{full_detail}"
