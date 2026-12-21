"""/api/admin/keys against Postgres with real sessions (owner only, CSRF), and libraries: each
user's library is created by this server on first use, with its key once keys are set up."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import anyio
import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from sessionkit import Seeder, cookie

from openphotos.auth.csrf import CSRF_HEADER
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


def _libraries(engine: sa.Engine) -> dict[uuid.UUID, bool]:
    """owner id -> whether that library has a key."""
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT l.owner_id, EXISTS (SELECT 1 FROM library_keys k "
                "WHERE k.library_id = l.id) FROM libraries l"
            )
        ).all()
    return {row[0]: row[1] for row in rows}


def _post(owner: str) -> dict[str, str]:
    return {CSRF_HEADER: "1", **cookie(owner)}


async def _set_up_keys(api: httpx.AsyncClient, owner: str) -> str:
    setup = await api.post("/api/admin/keys/setup", headers=_post(owner))
    assert setup.status_code == 201, setup.text
    kit = setup.json()["kit"]
    groups = setup.json()["challenge"]["groups"]
    g = kit_groups(kit)
    confirm = await api.post(
        "/api/admin/keys/confirm",
        json={"groups": [g[groups[0] - 1], g[groups[1] - 1]]},
        headers=_post(owner),
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "ready"
    return kit


async def test_keys_routes_are_owner_only_and_libraries_get_keys(
    keyed_app: FastAPI, api: httpx.AsyncClient, seed: Seeder, engine: sa.Engine
) -> None:
    owner_id = seed.user("owner")
    member_id = seed.user("member")
    owner, member = seed.session(owner_id), seed.session(member_id)

    assert (await api.get("/api/admin/keys", headers=cookie(member))).status_code == 403
    assert (await api.post("/api/admin/keys/setup", headers=_post(member))).status_code == 403
    assert (await api.get("/api/admin/keys")).status_code == 401
    # Without the CSRF header the owner is refused too.
    refused = await api.post("/api/admin/keys/setup", headers=cookie(owner))
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "csrf_failed"

    status = await api.get("/api/admin/keys", headers=cookie(owner))
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "setup_required"

    # Before key setup, a user's first request creates their library without a key.
    me = await api.get("/api/me", headers=cookie(owner))
    assert me.status_code == 200, me.text
    assert (await api.get("/api/me", headers=cookie(member))).status_code == 200
    assert _libraries(engine) == {owner_id: False, member_id: False}

    kit = await _set_up_keys(api, owner)
    # Kit confirmation gives every existing library its key.
    assert _libraries(engine) == {owner_id: True, member_id: True}

    # After setup, a new user's library is created together with its key.
    late_id = seed.user("member")
    assert late_id not in _libraries(engine)
    late_me = await api.get("/api/me", headers=cookie(seed.session(late_id)))
    assert late_me.status_code == 200, late_me.text
    libraries = _libraries(engine)
    assert libraries[late_id] is True
    assert all(libraries.values())
    # The same library on every later request.
    again = await api.get("/api/me", headers=cookie(seed.session(late_id)))
    assert again.json()["libraryId"] == late_me.json()["libraryId"]

    with engine.connect() as conn:
        entries = conn.execute(sa.text("SELECT action, detail::text FROM audit_log")).all()
    actions = {row[0] for row in entries}
    assert {"keys.setup", "keys.kit.confirmed", "keys.library.created", "library.created"} <= (
        actions
    )
    assert kit not in repr(entries)


async def test_concurrent_first_requests_create_one_library(
    keyed_app: FastAPI, api: httpx.AsyncClient, seed: Seeder, engine: sa.Engine
) -> None:
    owner_id = seed.user("owner")
    await _set_up_keys(api, seed.session(owner_id))
    user_id = seed.user("member")
    value = seed.session(user_id)
    statuses: list[int] = []

    async def first_request() -> None:
        statuses.append((await api.get("/api/me", headers=cookie(value))).status_code)

    async with anyio.create_task_group() as tg:
        for _ in range(5):
            tg.start_soon(first_request)
    assert statuses == [200] * 5
    with engine.connect() as conn:
        count = conn.execute(
            sa.text("SELECT count(*) FROM libraries WHERE owner_id = :u"), {"u": user_id}
        ).scalar_one()
    assert count == 1
    assert _libraries(engine)[user_id] is True


async def test_no_library_without_a_key_when_the_master_key_is_missing(
    keyed_app: FastAPI, api: httpx.AsyncClient, seed: Seeder, engine: sa.Engine, tmp_path: Path
) -> None:
    owner_id = seed.user("owner")
    await _set_up_keys(api, seed.session(owner_id))
    # The process restarts without its master key file: keys are set up in the database, but
    # this server cannot wrap a new library key.
    keyed_app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY_FILE": str(tmp_path / "gone.key")})
    user_id = seed.user("member")
    response = await api.get("/api/me", headers=cookie(seed.session(user_id)))
    assert response.status_code == 503, response.text
    assert user_id not in _libraries(engine)
    assert all(_libraries(engine).values())


async def test_no_library_key_under_a_superseded_master_key(
    keyed_app: FastAPI, api: httpx.AsyncClient, seed: Seeder, engine: sa.Engine
) -> None:
    owner_id = seed.user("owner")
    await _set_up_keys(api, seed.session(owner_id))
    # Another process rotated the master key: the database names a key this process does not
    # hold. A library key wrapped under the old key would be lost at cleanup, so nothing is made.
    seed.execute(
        "UPDATE settings SET value = to_jsonb('00000000000000ff'::text) "
        "WHERE key = 'crypto.master_key_id'"
    )
    user_id = seed.user("member")
    response = await api.get("/api/me", headers=cookie(seed.session(user_id)))
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "master_key_changed"
    assert user_id not in _libraries(engine)


async def test_uploads_need_keys_and_create_the_library_with_its_key(
    keyed_app: FastAPI, api: httpx.AsyncClient, seed: Seeder, engine: sa.Engine
) -> None:
    owner_id = seed.user("owner")
    owner = seed.session(owner_id)
    check = {"sha256": ["a" * 64]}
    before = await api.post("/api/uploads/check", headers=_post(owner), json=check)
    assert before.status_code == 409, before.text
    assert before.json()["detail"]["code"] == "setup_incomplete"
    assert owner_id not in _libraries(engine)

    await _set_up_keys(api, owner)
    # A user whose first request is an upload call (no /api/me before) gets a keyed library.
    user_id = seed.user("member")
    member = seed.session(user_id)
    response = await api.post("/api/uploads/check", headers=_post(member), json=check)
    assert response.status_code == 200, response.text
    assert response.json() == {"known": {}}
    assert _libraries(engine)[user_id] is True
    listed = await api.get("/api/uploads", headers=cookie(member))
    assert listed.status_code == 200, listed.text
    assert listed.json() == []
    assert (await api.get("/api/uploads")).status_code == 401
