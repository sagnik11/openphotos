"""/api/admin/keys against Postgres with real sessions: owner only, and the library-key hook."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from authkit import ClientFactory, join, setup_owner
from fastapi import FastAPI
from sqlalchemy import select

from openphotos.db.models import LibraryKey
from openphotos.keys.keyring import Keyring
from openphotos.keys.kit import kit_groups

pytestmark = pytest.mark.anyio


@pytest.fixture
def keyed_app(app: FastAPI, tmp_path: Path, migrated_url: str) -> Iterator[FastAPI]:
    app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY_FILE": str(tmp_path / "master.key")})
    app.state.store = None
    app.state.store_failed = True  # no bucket in this test
    yield app
    # Migration 0003 refuses to downgrade while wrapped keys exist (tests/test_migrations.py).
    engine = sa.create_engine(migrated_url)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("TRUNCATE library_keys, system_keys, settings CASCADE"))
    finally:
        engine.dispose()


async def _library_key_owners(app: FastAPI) -> set[object]:
    async with app.state.sessionmaker() as db:
        rows = await db.scalars(select(LibraryKey.library_id))
        return set(rows)


async def test_keys_routes_are_owner_only_and_libraries_get_keys(
    keyed_app: FastAPI, api: httpx.AsyncClient, clients: ClientFactory
) -> None:
    owner_me = await setup_owner(api)
    member = clients(ip="203.0.113.20")
    await join(api, member)

    assert (await member.get("/api/admin/keys")).status_code == 403
    assert (await member.post("/api/admin/keys/setup")).status_code == 403
    anonymous = clients(ip="203.0.113.30")
    assert (await anonymous.get("/api/admin/keys")).status_code == 401

    status = await api.get("/api/admin/keys")
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "setup_required"

    setup = await api.post("/api/admin/keys/setup")
    assert setup.status_code == 201, setup.text
    kit = setup.json()["kit"]
    groups = setup.json()["challenge"]["groups"]
    # Before confirmation no library has a key.
    assert await _library_key_owners(keyed_app) == set()

    g = kit_groups(kit)
    confirm = await api.post(
        "/api/admin/keys/confirm", json={"groups": [g[groups[0] - 1], g[groups[1] - 1]]}
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "ready"
    owners = await _library_key_owners(keyed_app)
    assert str(owner_me["libraryId"]) in {str(o) for o in owners}
    assert len(owners) == 2  # the owner's and the member's library

    # A library created after setup gets its key in the same transaction.
    late = clients(ip="203.0.113.40")
    await join(api, late, email="late@example.test", password="quartz-meadow-signal-57")
    assert len(await _library_key_owners(keyed_app)) == 3

    # The audit log records key operations, never the kit.
    async with keyed_app.state.sessionmaker() as db:
        from openphotos.db.models import AuditLog

        entries = list(await db.scalars(select(AuditLog)))
    actions = {e.action for e in entries}
    assert {"keys.setup", "keys.kit.confirmed", "keys.library.created"} <= actions
    assert kit not in repr([(e.action, e.detail) for e in entries])
