"""Rotating the master key of a server whose key is a secret, the way the owner does it: real
sessions, routes and Postgres, one API and one worker, a bucket in memory.

``originals`` opens the uploaded files with the bucket and a kit alone; ``opens`` asks the same of
a kit whose key the bucket's marker does not name any more.
"""

import logging
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sitekit import BUCKET, Site, originals, photo

from openphotos.api.keygate import run_key_checks
from openphotos.crypto.master import ENV_KEY, ENV_KEY_NEXT, MasterKey
from openphotos.keys.keyring import Keyring
from openphotos.keys.kit import kit_groups
from openphotos.keys.rotation import WORKER
from openphotos.keys.sql import SqlKeyRepository
from openphotos.recovery.bucket import NoKeys, load_keys

pytestmark = pytest.mark.anyio

ROTATION = "/api/admin/keys/rotation"
REPAIR = "/api/admin/keys/repair"


async def restart(site: Site, main: str, nxt: str | None = None, *, worker: bool = True) -> None:
    """The secrets changed and the containers started again."""
    environ = {ENV_KEY: main} | ({ENV_KEY_NEXT: nxt} if nxt else {})
    app = site.apps[0]
    app.state.keyring = Keyring(environ)
    app.state.storage.reload()
    await run_key_checks(app)
    if worker:
        async with app.state.sessionmaker() as db:
            await Keyring(environ, name=WORKER).check(SqlKeyRepository(db))


async def ok(site: Site, method: str, path: str, **kw: Any) -> httpx.Response:
    answer = await site.call(method, path, **kw)
    assert answer.status_code in (200, 201), answer.text
    return answer


async def refused(site: Site, status: int, method: str, path: str, **kw: Any) -> str:
    answer = await site.call(method, path, **kw)
    assert answer.status_code == status, answer.text
    return answer.json()["detail"]["code"]


async def prepare(site: Site, new_kit: str) -> dict[str, list[str]]:
    """Returns what the owner types to confirm."""
    prepared = (await ok(site, "POST", ROTATION)).json()
    assert prepared["external"] is True and prepared["kit"] is None
    groups = kit_groups(new_kit)
    return {"groups": [groups[n - 1] for n in prepared["challenge"]["groups"]]}


async def rotate(site: Site, new_kit: str) -> None:
    await restart(site, site.kit, new_kit)
    await ok(site, "POST", f"{ROTATION}/confirm", json=await prepare(site, new_kit))
    await restart(site, new_kit)
    await ok(site, "POST", f"{ROTATION}/finish")


async def opens(site: Site, kit: str) -> bool:
    library = await site.library(site.owner)
    try:
        keys = await load_keys(site.bucket, MasterKey.from_kit(kit))
    except NoKeys:
        return False
    return keys.library(library, 1) is not None and keys.system(1) is not None


async def test_the_owners_steps(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    await site.wizard()
    before, during, after = photo(1), photo(2), photo(3)
    await site.upload(site.owner, before)
    new, new_kit = MasterKey.generate()
    bodies: list[str] = []

    async def status() -> dict[str, Any]:
        answer = await ok(site, "GET", "/api/admin/keys")
        bodies.append(answer.text)
        return answer.json()

    now = await status()
    assert now["externalKeys"]["api"]["keyId"] == site.master.key_id_hex
    assert now["externalKeys"]["worker"] is None and now["rotation"] is None
    assert await refused(site, 409, "POST", ROTATION) == "master_key_external"

    await restart(site, site.kit, new_kit, worker=False)
    now = await status()
    assert now["externalKeys"]["api"]["nextKeyId"] == new.key_id_hex
    answers = await prepare(site, new_kit)
    confirm = f"{ROTATION}/confirm"
    assert await refused(site, 409, "POST", confirm, json=answers) == "worker_key_old"
    await restart(site, site.kit, new_kit)
    now = await status()
    assert now["rotation"] == "prepared"
    assert now["externalKeys"]["worker"]["nextKeyId"] == new.key_id_hex

    done = await ok(site, "POST", confirm, json=answers)
    bodies.append(done.text)
    assert done.json()["rotation"] == "committed"
    assert done.json()["masterKeyId"] == new.key_id_hex
    await site.upload(site.owner, during)  # no restart yet: it goes on with the second secret
    assert await originals(site.bucket, new_kit) == {before, during}
    assert await opens(site, site.kit)
    assert await refused(site, 409, "POST", f"{ROTATION}/finish") == "main_key_old"

    await restart(site, new_kit)
    finished = await ok(site, "POST", f"{ROTATION}/finish")
    bodies.append(finished.text)
    assert finished.json()["rotation"] is None
    await site.upload(site.owner, after)
    assert await originals(site.bucket, new_kit) == {before, during, after}
    assert not await opens(site, site.kit)

    with site.seed.engine.connect() as conn:
        audit = conn.execute(sa.text("SELECT a.action, row_to_json(a)::text FROM audit_log a"))
        events = [(action, text) for action, text in audit]
        settings = conn.execute(sa.text("SELECT row_to_json(s)::text FROM settings s")).scalars()
        stored = "\n".join([*settings, *(text for _, text in events)])
    steps = {f"keys.rotation.{s}" for s in ("prepared", "committed", "finished")}
    assert steps <= {action for action, _ in events}
    haystack = "\n".join([caplog.text, *bodies, stored])
    for kit in (site.kit, new_kit):
        assert not [n for n, g in enumerate(kit_groups(kit)) if g in haystack]


async def test_only_the_owner_rotates(site: Site) -> None:
    await site.wizard()
    for role in ("member", "admin"):
        who = site.seed.session(site.seed.user(role))
        for method, path in (
            ("POST", ROTATION),
            ("POST", f"{ROTATION}/finish"),
            ("DELETE", ROTATION),
            ("GET", REPAIR),
        ):
            assert (await site.call(method, path, who)).status_code == 403


async def test_a_bucket_outage_leaves_the_old_key_in_use(site: Site) -> None:
    await site.wizard()
    data = photo(4)
    await site.upload(site.owner, data)
    _, new_kit = MasterKey.generate()
    await restart(site, site.kit, new_kit)
    answers = await prepare(site, new_kit)
    site.bucket.keys_down = True
    await refused(site, 503, "POST", f"{ROTATION}/confirm", json=answers)
    status = (await ok(site, "GET", "/api/admin/keys")).json()
    assert status["masterKeyId"] == site.master.key_id_hex and status["rotation"] == "prepared"
    assert await originals(site.bucket, site.kit) == {data}
    site.bucket.keys_down = False
    await ok(site, "POST", f"{ROTATION}/confirm", json=answers)
    assert await originals(site.bucket, new_kit) == {data}


async def test_an_api_process_that_missed_it_wraps_nothing_with_the_old_key(site: Site) -> None:
    await site.wizard()
    _, new_kit = MasterKey.generate()
    late = site.process()  # it runs on, and has not heard of the second secret
    await run_key_checks(site.apps[1])
    await restart(site, site.kit, new_kit)
    await ok(site, "POST", f"{ROTATION}/confirm", json=await prepare(site, new_kit))
    held, _ = site.apps[1].state.keyring.require_master()
    assert held.key_id_hex == site.master.key_id_hex

    def sealed() -> bytes:
        with site.seed.engine.connect() as conn:
            return conn.execute(sa.text("SELECT credentials_enc FROM storage_config")).scalar_one()

    before = sealed()
    answer = await site.call("PUT", "/api/admin/storage", json=BUCKET, api=late)
    assert answer.status_code == 503, answer.text
    assert answer.json()["detail"]["code"] == "master_key_changed"
    assert sealed() == before
    # Nor the key of somebody who signs in for the first time.
    await site.call("GET", "/api/me", site.seed.session(site.seed.user("member")), api=late)
    owner = await site.library(site.owner)
    with site.seed.engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT library_id, master_key_id FROM library_keys")).all()
    assert all(k != site.master.key_id for library, k in rows if library != owner)


# --- the database host restored its own older copy ------------------------------------------------

KEY_TABLES = ("settings", "system_keys", "library_keys", "storage_config")


def copy_of(site: Site) -> dict[str, list[dict[str, Any]]]:
    with site.seed.engine.connect() as conn:
        found: dict[str, list[dict[str, Any]]] = {}
        for table in KEY_TABLES:
            query = f"SELECT * FROM {table} ORDER BY 1, 2"  # noqa: S608 -- a fixed list
            rows = conn.execute(sa.text(query)).mappings()
            found[table] = [dict(r) for r in rows]
        return found


def put_back(site: Site, copied: dict[str, list[dict[str, Any]]]) -> None:
    meta = sa.MetaData()
    meta.reflect(site.seed.engine, only=KEY_TABLES)
    with site.seed.engine.begin() as conn:
        for name in KEY_TABLES:
            table = meta.tables[name]
            conn.execute(table.delete())
            if copied[name]:
                conn.execute(table.insert(), copied[name])


async def test_an_older_database_is_repaired_from_the_error_page(site: Site) -> None:
    await site.wizard()
    data = photo(5)
    await site.upload(site.owner, data)
    older = copy_of(site)
    new, new_kit = MasterKey.generate()
    await rotate(site, new_kit)
    assert await refused(site, 409, "GET", REPAIR) == "repair_not_needed"

    put_back(site, older)
    await restart(site, new_kit)
    health = await site.call("GET", "/api/health")
    assert health.status_code == 503 and health.json()["code"] == "master_key_mismatch"
    assert await refused(site, 503, "GET", "/api/me") == "master_key_mismatch"
    member = site.seed.session(site.seed.user("member"))
    assert (await site.call("GET", REPAIR, member)).status_code == 403

    info = (await ok(site, "GET", REPAIR)).json()
    assert info["bucket"] == "photos" and info["needsCredentials"] is True
    assert info["databaseKeyId"] == site.master.key_id_hex
    assert await refused(site, 400, "POST", REPAIR, json={}) == "credentials_required"
    objects = {k: site.bucket.data(k) for k in site.bucket.names()}
    entered = {"credentials": BUCKET["credentials"]}
    repaired = await ok(site, "POST", REPAIR, json=entered)
    assert repaired.json()["status"] == "ready"
    assert repaired.json()["masterKeyId"] == new.key_id_hex
    assert "example-secret" not in repaired.text
    assert {k: site.bucket.data(k) for k in site.bucket.names()} == objects

    # Everything works again, also after a restart, with the credentials that were entered.
    await restart(site, new_kit)
    more = photo(6)
    await site.upload(site.owner, more)
    assert await originals(site.bucket, new_kit) == {data, more}
    status = (await ok(site, "GET", "/api/admin/keys")).json()
    assert status["kitReminderDue"] is True and status["rotation"] is None


async def test_a_repair_with_a_missing_copy_changes_nothing(site: Site) -> None:
    await site.wizard()
    await site.upload(site.owner, photo(7))
    older = copy_of(site)
    _, new_kit = MasterKey.generate()
    await rotate(site, new_kit)
    put_back(site, older)
    await restart(site, new_kit)
    before = copy_of(site)
    await site.bucket.delete(site.bucket.names("keys/lib/"))
    entered = {"credentials": BUCKET["credentials"]}
    assert await refused(site, 409, "POST", REPAIR, json=entered) == "envelope_missing"
    assert copy_of(site) == before
