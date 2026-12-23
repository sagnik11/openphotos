"""Rotating a master key that is a secret of the platform (``openphotos.keys.rotation``), and what
holds for every rotation: the bucket and a kit the owner confirmed are enough to open every photo,
whatever stops the server and whenever.
"""

import contextlib
import copy
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from keyharness import MemoryHarness
from keykit import Env, Harness, answers_for, wrong_answers
from pydantic import SecretStr

from openphotos.backups.repair import repair_keys
from openphotos.backups.restores import MARGIN
from openphotos.backups.service import BackupError
from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import ENV_KEY, ENV_KEY_NEXT, MasterKey
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.sealed import open_secret, seal_secret, storage_credentials_name
from openphotos.crypto.store import EncryptedObject, EncryptedStore
from openphotos.ids import uuid7
from openphotos.keys import envelopes, keyfile, lifecycle, publish
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import READY, Keyring
from openphotos.keys.repo import (
    S_KIT_CONFIRMED_KEY,
    S_MASTER_KEY_ID,
    S_PROCESS,
    S_RESTORES,
    S_ROTATION,
    MemoryKeyRepository,
    parse_time,
    utcnow,
)
from openphotos.keys.rotation import API, WORKER
from openphotos.recovery.bucket import NoKeys, load_keys
from openphotos.storage import StorageUnavailable
from openphotos.storage.connection import Credentials
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import ByteRange, ObjectInfo

pytestmark = pytest.mark.anyio

CREDENTIALS = Credentials(
    access_key_id=SecretStr("rotation-test-id"),
    secret_access_key=SecretStr("rotation-test-secret"),
).to_bytes()
PHOTO = b"photo bytes " * 1000


class Died(Exception):
    """The process is gone."""


class Bucket(MemoryStore):
    """Stops at a chosen call."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.stop_at: int | None = None
        self.error: Callable[[], Exception] = Died

    def _call(self) -> None:
        self.calls += 1
        if self.stop_at is not None and self.calls >= self.stop_at:
            raise self.error()

    async def put(self, key: str, *args, **kwargs) -> ObjectInfo:  # type: ignore[override]
        self._call()
        return await super().put(key, *args, **kwargs)

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        self._call()
        return await super().get(key, byte_range=byte_range)

    async def delete(self, keys) -> None:  # type: ignore[override]
        self._call()
        return await super().delete(keys)

    def names(self, prefix: str) -> set[str]:
        return {k for k in self._objects if k.startswith(prefix)}


class Site:
    """A server that is set up, with a photo and something under the system key in the bucket."""

    def __init__(self, harness: Harness, tmp: Path, *, external: bool) -> None:
        self.harness = harness
        self.repo = harness.repo
        self.external = external
        self.store = Bucket()
        self.old, self.old_kit = MasterKey.generate()
        self.new, self.new_kit = MasterKey.generate()
        self.env = Env(tmp / "master.key")
        if external:
            self.env.inline(self.old_kit)

    async def build(self) -> "Site":
        self.library_id = await self.harness.add_library()
        self.api = Keyring(dict(self.env.mapping), name=API)
        await self.api.check(self.repo)
        issued = await lifecycle.setup_keys(self.api, self.repo, actor_id=None)
        if not self.external:
            self.old_kit = issued.kit
            self.old = MasterKey.from_kit(issued.kit)
        await lifecycle.confirm_kit(
            self.api,
            self.repo,
            answers_for(self.old_kit, issued.challenge.groups),
            actor_id=None,
            store=self.store,
        )
        self.instance_id = issued.instance_id
        self.config_id = await self.harness.add_credentials(None)
        name = storage_credentials_name(self.config_id)
        sealed = seal_secret(self.old, CREDENTIALS, instance_id=self.instance_id, name=name)
        await self.repo.set_sealed_credentials(self.config_id, sealed)
        await self.repo.commit()
        self.objects: dict[Role, EncryptedObject] = {}
        self.ids = {Role.ORIGINAL: uuid7(), Role.DB_BACKUP: uuid7()}
        lk = await self.api.library_kek(self.repo, self.library_id)
        sk = await self.api.system_kek(self.repo)
        await self.repo.rollback()
        for role, kek in ((Role.ORIGINAL, lk), (Role.DB_BACKUP, sk)):
            object_id = self.ids[role]
            self.objects[role] = await EncryptedStore(self.store).put(
                f"o/{object_id.hex[-2:]}/{object_id}",
                PHOTO,
                kek=kek,
                role=role,
                object_id=object_id,
            )
        return self

    # --- processes -----------------------------------------------------------------------

    async def start(self, main: str, nxt: str | None = None, *, name: str = API) -> Keyring:
        """A process started with these secrets."""
        environ = {ENV_KEY: main} | ({ENV_KEY_NEXT: nxt} if nxt else {})
        keyring = Keyring(environ, name=name)
        await keyring.check(self.repo)
        if name == API:
            self.api = keyring
        return keyring

    async def offer(self) -> None:
        """The owner added the second secret, and both processes restarted."""
        if self.external:
            await self.start(self.old_kit, self.new_kit, name=WORKER)
            await self.start(self.old_kit, self.new_kit)

    async def prepare(self) -> lifecycle.KitIssued:
        issued = await lifecycle.prepare_master_rotation(self.api, self.repo, actor_id=None)
        if not self.external:
            self.new_kit = issued.kit
            self.new = MasterKey.from_kit(issued.kit)
        return issued

    async def commit(self, issued: lifecycle.KitIssued, store: MemoryStore | None = None) -> str:
        return await lifecycle.commit_master_rotation(
            self.api,
            self.repo,
            answers_for(self.new_kit, issued.challenge.groups),
            actor_id=None,
            store=store or self.store,
        )

    async def replace_secret(self) -> None:
        """The new key is the main secret, the second one is gone, both processes restarted."""
        await self.start(self.new_kit, name=WORKER)
        await self.start(self.new_kit)

    async def finish(self) -> None:
        await lifecycle.finish_master_rotation(self.api, self.repo, actor_id=None, store=self.store)

    async def rotate(self) -> None:
        await self.offer()
        await self.commit(await self.prepare())
        if self.external:
            await self.replace_secret()
            await self.finish()

    # --- what must hold ------------------------------------------------------------------

    async def read(self, kek, role: Role) -> bytes:
        stored = self.objects[role]
        out = await EncryptedStore(self.store).get(
            stored.key,
            kek=kek,
            expect=Expect.for_kek(kek, role=role, object_id=self.ids[role]),
            header=stored.header,
            plaintext_bytes=stored.plaintext_bytes,
        )
        return b"".join([piece async for piece in out])

    async def bucket_opens_with(self, kit: str) -> bool:
        """With the bucket and this kit alone: no database, no server."""
        try:
            keys = await load_keys(self.store, MasterKey.from_kit(kit))
        except NoKeys:
            return False
        lk, sk = keys.library(self.library_id, 1), keys.system(1)
        if lk is None or sk is None:
            return False
        assert await self.read(lk, Role.ORIGINAL) == PHOTO
        assert await self.read(sk, Role.DB_BACKUP) == PHOTO
        return True

    async def server_reads(self, keyring: Keyring) -> None:
        assert keyring.status.code == READY, keyring.status.message
        kek = await keyring.library_kek(self.repo, self.library_id)
        await self.repo.rollback()
        assert await self.read(kek, Role.ORIGINAL) == PHOTO
        master, instance_id = keyring.require_master()
        [(config_id, blob)] = await self.harness.credentials()
        assert blob is not None
        name = storage_credentials_name(config_id)
        assert open_secret(master, blob, instance_id=instance_id, name=name) == CREDENTIALS

    def copies_under(self, master: MasterKey) -> set[str]:
        return {
            n for n in self.store.names("keys/") if envelopes.envelope_mkid(n) == master.key_id_hex
        }


@pytest.fixture
async def site(harness: Harness, tmp_path: Path) -> Site:
    return await Site(harness, tmp_path, external=True).build()


# --- the owner's steps ----------------------------------------------------------------------


async def test_the_whole_rotation_step_by_step(site: Site) -> None:
    before = {k: v[0] for k, v in site.store._objects.items() if k.startswith("o/")}
    await site.offer()
    issued = await site.prepare()
    assert issued.external and issued.shown_kit is None and issued.key_file is None
    assert issued.master_key_id == site.new.key_id_hex
    assert await site.bucket_opens_with(site.old_kit)

    assert await site.commit(issued) == site.new.key_id_hex
    # Both kits open the bucket until the owner ends it, and the server goes on by itself.
    assert await site.bucket_opens_with(site.old_kit)
    assert await site.bucket_opens_with(site.new_kit)
    await site.server_reads(site.api)
    marker = await envelopes.read_marker(site.store)
    assert marker is not None and marker.master_key_id == site.new.key_id_hex
    assert (await site.harness.setting(S_ROTATION))["state"] == "committed"
    # The check of the copies every 15 minutes leaves the old ones alone too.
    await lifecycle.publish_keys(site.api, site.repo, site.store)
    assert await site.bucket_opens_with(site.old_kit)

    await site.replace_secret()
    await site.server_reads(site.api)
    await site.finish()
    assert await site.harness.setting(S_ROTATION) is None
    assert await site.harness.setting(S_PROCESS + WORKER) is None
    assert not site.copies_under(site.old)
    assert await site.bucket_opens_with(site.new_kit)
    assert not await site.bucket_opens_with(site.old_kit)
    for kind in (KekKind.SYSTEM, KekKind.LIBRARY):
        rows = await site.repo.key_rows(kind)
        assert {r.master_key_id for r in rows} == {site.new.key_id}
    await site.repo.rollback()
    await site.server_reads(site.api)
    after = {k: v[0] for k, v in site.store._objects.items() if k.startswith("o/")}
    assert after == before  # no photo was rewritten
    actions = await site.harness.audit_actions()
    for action in ("prepared", "committed", "finished"):
        assert f"keys.rotation.{action}" in actions
    # The next rotation works from here.
    site.old, site.old_kit = site.new, site.new_kit
    site.new, site.new_kit = MasterKey.generate()
    await site.rotate()
    assert await site.bucket_opens_with(site.new_kit)


async def test_a_restart_does_not_lose_a_prepared_rotation(site: Site) -> None:
    await site.offer()
    issued = await site.prepare()
    await site.offer()  # containers restart at any time
    await site.api.check(site.repo)
    assert (await site.harness.setting(S_ROTATION))["state"] == "prepared"
    await site.commit(issued)
    await site.server_reads(site.api)


async def test_wrong_groups_change_nothing(site: Site) -> None:
    await site.offer()
    issued = await site.prepare()
    copies = site.store.names("keys/")
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.commit_master_rotation(
            site.api,
            site.repo,
            wrong_answers(site.new_kit, issued.challenge.groups),
            actor_id=None,
            store=site.store,
        )
    assert caught.value.code == "kit_mismatch"
    assert await site.harness.setting(S_MASTER_KEY_ID) == site.old.key_id_hex
    assert site.store.names("keys/") == copies


@pytest.mark.parametrize(
    ("nxt", "code"),
    [
        ("missing", "master_key_external"),
        ("blank", "master_key_external"),
        ("same", "next_key_same"),
        ("damaged", "next_key_damaged"),
    ],
)
async def test_a_bad_second_secret_is_refused_and_does_no_harm(
    site: Site, nxt: str, code: str
) -> None:
    value = {"missing": None, "blank": " ", "same": site.old_kit, "damaged": site.new_kit[:-6]}[nxt]
    await site.start(site.old_kit, value)
    await site.server_reads(site.api)  # a normal start does not care
    with pytest.raises(KeyLifecycleError) as caught:
        await site.prepare()
    assert (caught.value.code, caught.value.status) == (code, 409)
    assert await site.harness.setting(S_ROTATION) is None
    for kit in (site.old_kit, site.new_kit):
        assert kit not in caught.value.message and kit[:-6] not in caught.value.message


async def test_the_worker_must_have_the_second_secret_first(site: Site) -> None:
    await site.start(site.old_kit, site.new_kit)  # only the API restarted
    issued = await site.prepare()
    with pytest.raises(KeyLifecycleError) as caught:
        await site.commit(issued)
    assert caught.value.code == "worker_key_old"
    assert await site.harness.setting(S_MASTER_KEY_ID) == site.old.key_id_hex
    await site.start(site.old_kit, site.new_kit, name=WORKER)
    await site.commit(issued)


async def test_finishing_is_refused_until_every_process_runs_with_the_new_key_alone(
    site: Site,
) -> None:
    await site.offer()
    await site.commit(await site.prepare())
    old, new = site.old_kit, site.new_kit

    async def refused() -> str:
        with pytest.raises(KeyLifecycleError) as caught:
            await site.finish()
        assert await site.bucket_opens_with(old) and await site.bucket_opens_with(new)
        assert (await site.harness.setting(S_ROTATION))["state"] == "committed"
        return caught.value.code

    assert await refused() == "main_key_old"
    await site.start(new, old)  # the main one is right, the other is still there
    assert await refused() == "next_key_present"
    await site.start(new)
    assert await refused() == "worker_key_old"
    await site.start(new, name=WORKER)
    await site.finish()
    assert not await site.bucket_opens_with(old)


async def test_every_pair_of_secrets_is_used_or_refused_and_never_deletes(site: Site) -> None:
    _, stray = MasterKey.generate()
    old, new = site.old_kit, site.new_kit

    async def usable() -> set[tuple[str, str]]:
        found = set()
        names = {old: "old", new: "new", stray: "stray", None: "-"}
        for main in (old, new, stray):
            for nxt in (None, old, new, stray):
                keyring = await site.start(main, nxt, name=WORKER)
                if keyring.status.code == READY:
                    await site.server_reads(keyring)
                    found.add((names[main], names[nxt]))
                else:
                    assert keyring.status.code == "master_key_mismatch"
                    current = await site.harness.setting(S_MASTER_KEY_ID)
                    assert current in keyring.status.message  # which key id it needs
        return found

    everything = {(m, n) for m in ("old", "new", "stray") for n in ("-", "old", "new", "stray")}
    assert await usable() == {p for p in everything if "old" in p}
    await site.offer()
    await site.commit(await site.prepare())
    copies = site.store.names("keys/")
    assert await usable() == {p for p in everything if "new" in p}
    assert site.store.names("keys/") == copies


async def test_without_the_bucket_nothing_is_committed(site: Site) -> None:
    await site.offer()
    issued = await site.prepare()
    answers = answers_for(site.new_kit, issued.challenge.groups)
    with pytest.raises(KeyLifecycleError) as caught:  # it cannot be opened
        await lifecycle.commit_master_rotation(site.api, site.repo, answers, actor_id=None)
    assert (caught.value.code, caught.value.status) == ("rotation_needs_bucket", 503)
    site.store.error = lambda: StorageUnavailable("down")
    site.store.stop_at = 0  # it does not answer
    with pytest.raises(StorageUnavailable):
        await site.commit(issued)
    site.store.stop_at = None
    assert await site.harness.setting(S_MASTER_KEY_ID) == site.old.key_id_hex
    await site.server_reads(site.api)
    await site.commit(issued)  # the same kit check goes on


async def test_a_copy_that_opens_to_another_key_stops_the_rotation(site: Site) -> None:
    """Photos may need the bucket's version, and only the old kit opens it."""
    [name] = [n for n in site.copies_under(site.old) if "/lib/" in n]
    from openphotos.crypto.keks import Kek, wrap_kek

    other = Kek.generate(KekKind.LIBRARY, site.library_id, 1)
    envelope = envelopes.Envelope(
        KekKind.LIBRARY,
        site.instance_id,
        site.library_id,
        1,
        site.old.key_id_hex,
        wrap_kek(site.old, other, instance_id=site.instance_id),
    )
    assert envelope.key == name
    data = envelope.to_bytes()
    await site.store.put(name, data, size=len(data), content_type="application/json")
    await site.offer()
    issued = await site.prepare()
    with pytest.raises(KeyLifecycleError) as caught:
        await site.commit(issued)
    assert caught.value.code == "envelope_conflict"
    assert await site.harness.setting(S_MASTER_KEY_ID) == site.old.key_id_hex
    assert site.store._objects[name][0] == data


# --- right before the point of no return ------------------------------------------------------


async def test_old_keys_stay_unless_the_confirmed_kit_is_the_current_one(site: Site) -> None:
    await site.offer()
    await site.commit(await site.prepare())
    await site.replace_secret()
    await site.repo.set_setting(S_KIT_CONFIRMED_KEY, site.old.key_id_hex)
    await site.repo.commit()
    with pytest.raises(KeyLifecycleError) as caught:
        await site.finish()
    assert caught.value.code == "kit_not_confirmed"
    # Not even once the rotation is no longer noted.
    await site.repo.delete_setting(S_ROTATION)
    await site.repo.commit()
    await lifecycle.publish_keys(site.api, site.repo, site.store)
    assert await site.bucket_opens_with(site.old_kit)
    report = await lifecycle.report(site.api, site.repo, reminder_days=182, backup_warn_hours=48)
    assert report.kit_reminder_due
    challenge = await lifecycle.current_challenge(site.api, site.repo, actor_id=None)
    answers = answers_for(site.new_kit, challenge.groups)
    await lifecycle.confirm_kit(site.api, site.repo, answers, actor_id=None, store=site.store)
    await lifecycle.publish_keys(site.api, site.repo, site.store)
    assert not site.copies_under(site.old)


async def test_old_keys_stay_while_a_copy_under_the_new_key_cannot_be_read_back(
    site: Site,
) -> None:
    await site.offer()
    await site.commit(await site.prepare())
    await site.replace_secret()
    site.store.error = lambda: StorageUnavailable("down")
    site.store.stop_at = 0
    with pytest.raises(StorageUnavailable):
        await site.finish()
    site.store.stop_at = None
    assert (await site.harness.setting(S_ROTATION))["state"] == "committed"
    rows = await site.repo.key_rows(KekKind.LIBRARY)
    await site.repo.rollback()
    assert {r.master_key_id for r in rows} == {site.old.key_id, site.new.key_id}
    assert await site.bucket_opens_with(site.old_kit)
    # A copy that is gone is made again first, from the database.
    for name in site.copies_under(site.new):
        del site.store._objects[name]
    await site.finish()
    assert await site.bucket_opens_with(site.new_kit)


async def test_old_keys_stay_while_a_live_key_exists_only_under_the_old_one(site: Site) -> None:
    await site.offer()
    await site.commit(await site.prepare())
    await site.replace_secret()
    rows = await site.repo.key_rows(KekKind.LIBRARY, master_key_id=site.old.key_id)
    extra = copy.copy(rows[0])
    extra.version = 9  # as if a process with the old key had added one
    await site.repo.insert_key_row(extra)
    await site.repo.commit()
    with pytest.raises(KeyLifecycleError) as caught:
        await site.finish()
    assert caught.value.code == "key_not_rewrapped"
    assert await site.bucket_opens_with(site.old_kit)


# --- stopped anywhere -------------------------------------------------------------------------


class Trial:
    """One rotation that is stopped at call number ``step``, and then goes on."""

    def __init__(self, site: Site, harness: MemoryHarness, where: str, step: int) -> None:
        self.site = site
        self.memory = harness.memory
        self.where = where
        self.step = step
        self.writes = 0
        self.stopped = False

    def _write(self, _op: str) -> None:
        self.writes += 1
        if self.writes >= self.step:
            raise Died

    async def attempt(self, call: Callable[[], Awaitable[object]]) -> None:
        """The process dies, or the bucket goes away, in the middle of ``call``."""
        store = self.site.store
        self.writes = store.calls = 0
        if self.where == "database":
            self.memory.fault = self._write
        else:
            store.stop_at = self.step
            down = self.where == "outage"
            store.error = (lambda: StorageUnavailable("down")) if down else Died
        with contextlib.suppress(Died, StorageUnavailable):
            await call()
        self.stopped |= max(self.writes, store.calls if store.stop_at else 0) >= self.step
        self.memory.fault = store.stop_at = None
        await self.memory.rollback()
        await self.kits_open()

    async def kits_open(self) -> None:
        """The kit of the key the database names is a confirmed one, and it is enough."""
        site, settings = self.site, self.memory.committed.settings
        named = settings[S_MASTER_KEY_ID]
        assert settings[S_KIT_CONFIRMED_KEY] == named
        kit = site.old_kit if named == site.old.key_id_hex else site.new_kit
        assert await site.bucket_opens_with(kit), f"step {self.step}"
        if S_ROTATION in settings:
            assert await site.bucket_opens_with(site.old_kit), f"step {self.step}"

    async def run(self) -> None:
        site, settings = self.site, lambda: self.memory.committed.settings
        await site.offer()
        issued = await site.prepare()
        await self.attempt(lambda: site.commit(issued))
        # The next start goes on with whatever the database names.
        if site.external:
            await site.offer()
        else:
            site.api = Keyring(dict(site.env.mapping))
            await site.api.check(site.repo, site.store)
        await site.server_reads(site.api)
        await self.kits_open()
        # And the owner gets it done.
        if settings()[S_MASTER_KEY_ID] == site.old.key_id_hex:
            await site.commit(issued if S_ROTATION in settings() else await site.prepare())
        if site.external:
            await site.replace_secret()
            await self.attempt(site.finish)
            await site.replace_secret()
            await site.server_reads(site.api)
            if S_ROTATION in settings():
                await site.finish()
        await lifecycle.publish_keys(site.api, site.repo, site.store)
        assert S_ROTATION not in settings()
        assert await site.bucket_opens_with(site.new_kit)
        assert not site.copies_under(site.old), f"step {self.step}"
        await site.server_reads(site.api)


@pytest.mark.parametrize("external", [True, False], ids=["secret", "file"])
@pytest.mark.parametrize("where", ["database", "bucket", "outage"])
async def test_stopped_at_any_step_every_photo_opens_with_a_confirmed_kit(
    tmp_path: Path, external: bool, where: str
) -> None:
    """At the first call, then at the second, and so on until nothing is left to stop."""
    for step in range(1, 200):
        folder = tmp_path / str(step)
        folder.mkdir()
        harness = MemoryHarness()
        site = await Site(harness, folder, external=external).build()
        trial = Trial(site, harness, where, step)
        await trial.run()
        if not trial.stopped:
            break
    else:
        pytest.fail("it never got through")
    assert step > 10


async def test_a_key_file_rotation_is_finished_by_the_check_of_the_copies(tmp_path: Path) -> None:
    site = await Site(MemoryHarness(), tmp_path, external=False).build()
    issued = await site.prepare()
    real = lifecycle.finish_rotation

    async def no_answer(*_: object) -> bool:
        return False

    lifecycle.finish_rotation = no_answer  # type: ignore[assignment]
    try:
        await site.commit(issued)
    finally:
        lifecycle.finish_rotation = real  # type: ignore[assignment]
    assert (await site.harness.setting(S_ROTATION))["state"] == "committed"
    assert await site.bucket_opens_with(site.old_kit)
    worker = Keyring(dict(site.env.mapping), name=WORKER)
    await worker.check(site.repo)  # without the bucket it cannot finish
    assert await site.bucket_opens_with(site.old_kit)
    await lifecycle.publish_keys(worker, site.repo, site.store)
    assert await site.harness.setting(S_ROTATION) is None
    assert not await site.bucket_opens_with(site.old_kit)


async def test_a_prepared_rotation_outlasts_page_views_and_restarts(tmp_path: Path) -> None:
    """The owner has just saved the new kit: it must not silently stop working."""
    site = await Site(MemoryHarness(), tmp_path, external=False).build()
    issued = await site.prepare()
    await site.api.check(site.repo)  # the status in another tab
    site.api.announce()
    await site.api.check(site.repo)
    restarted = Keyring(dict(site.env.mapping))
    assert (await restarted.check(site.repo)).master_key_id == site.old.key_id_hex
    worker = Keyring(dict(site.env.mapping), name=WORKER)
    await worker.check(site.repo)
    await worker.refresh(site.repo)
    assert keyfile.next_path(site.env.key_file).exists()
    await site.commit(issued)


async def test_a_prepared_rotation_whose_key_is_gone_is_void_and_says_so(tmp_path: Path) -> None:
    site = await Site(MemoryHarness(), tmp_path, external=False).build()
    issued = await site.prepare()
    keyfile.next_path(site.env.key_file).unlink()
    await site.api.check(site.repo)
    worker = Keyring(dict(site.env.mapping), name=WORKER)
    await worker.check(site.repo)  # it may just not see the file
    assert (await site.harness.setting(S_ROTATION))["state"] == "prepared"
    site.api = Keyring(dict(site.env.mapping))
    assert (await site.api.check(site.repo)).code == "ready"
    assert await site.harness.setting(S_ROTATION) is None
    with pytest.raises(KeyLifecycleError) as caught:
        await site.commit(issued)
    assert caught.value.code == "rotation_not_prepared"


# --- a process that missed it ------------------------------------------------------------------


async def test_a_process_with_the_old_key_wraps_nothing_new(site: Site) -> None:
    """Between the commit and the moment it hears about it."""
    await site.offer()
    issued = await site.prepare()
    late = [await site.start(site.old_kit, site.new_kit, name="late") for _ in range(4)]
    assert all(k.status.master_key_id == site.old.key_id_hex for k in late)
    await site.commit(issued)
    library_id = await site.harness.add_library()

    async def new_version() -> None:
        await lifecycle.rotate_library_key(late[1], site.repo, site.library_id, actor_id=None)

    for call in (
        lambda: lifecycle.create_library_key(late[0], site.repo, library_id, actor_id=None),
        new_version,
        lambda: late[2].hold_master(site.repo),  # what sealing bucket credentials uses
        lambda: lifecycle.prepare_master_rotation(late[3], site.repo, actor_id=None),
    ):
        with pytest.raises(KeyLifecycleError) as caught:
            await call()
        assert caught.value.code == "master_key_changed"
        await site.repo.rollback()
    rows = await site.repo.key_rows(KekKind.LIBRARY)
    await site.repo.rollback()
    assert {(r.owner_id, r.version) for r in rows} == {(site.library_id, 1)}
    # It finds the new key at its next check.
    assert (await late[0].check(site.repo)).master_key_id == site.new.key_id_hex
    await lifecycle.create_library_key(late[0], site.repo, library_id, actor_id=None)
    await site.repo.commit()


async def test_an_upload_begun_before_a_rotation_ends_after_it(site: Site) -> None:
    """It holds the library key, which stays the same."""
    kek = await site.api.library_kek(site.repo, site.library_id)
    await site.repo.rollback()
    await site.offer()
    issued = await site.prepare()
    object_id = uuid7()

    async def body() -> AsyncIterator[bytes]:
        yield PHOTO[:100]
        await site.commit(issued)
        yield PHOTO[100:]

    stored = await EncryptedStore(site.store).put(
        f"o/{object_id.hex[-2:]}/{object_id}",
        body(),
        kek=kek,
        role=Role.ORIGINAL,
        object_id=object_id,
        size=len(PHOTO),
    )
    site.objects[Role.ORIGINAL], site.ids[Role.ORIGINAL] = stored, object_id
    await site.replace_secret()
    await site.finish()
    assert await site.bucket_opens_with(site.new_kit)
    await site.server_reads(site.api)


async def test_requests_keep_a_working_key_during_the_switch(site: Site) -> None:
    await site.offer()
    issued = await site.prepare()
    seen: list[str] = []

    class Watching(Bucket):
        def _call(self) -> None:  # every time the rotation waits for the bucket
            master, _ = site.api.require_master()
            seen.append(master.key_id_hex)

    watching = Watching()
    watching._objects = site.store._objects
    await site.commit(issued, watching)
    assert set(seen) == {site.old.key_id_hex, site.new.key_id_hex}


async def test_requests_keep_a_working_key_while_another_process_catches_up(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its check takes several round trips. Until it has a verdict the old key still opens
    everything, because the old wraps stay until the rotation is finished."""
    await site.offer()
    issued = await site.prepare()
    late = await site.start(site.old_kit, site.new_kit, name="late")
    await site.commit(issued)
    held: list[str] = []
    for name in ("get_settings", "key_rows", "rollback"):
        real = getattr(site.repo, name)

        def watched(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            held.append(late.require_master()[0].key_id_hex)
            return _real(*args, **kwargs)

        monkeypatch.setattr(site.repo, name, watched)
    await late.check(site.repo)
    monkeypatch.undo()
    assert set(held) == {site.old.key_id_hex}
    await site.server_reads(late)
    assert late.require_master()[0].key_id_hex == site.new.key_id_hex


# --- nothing changes for anyone else -------------------------------------------------------------


@pytest.mark.parametrize("external", [True, False], ids=["secret", "file"])
async def test_a_normal_start_and_a_normal_publish_write_nothing_new(
    tmp_path: Path, external: bool
) -> None:
    harness = MemoryHarness()
    site = await Site(harness, tmp_path, external=external).build()
    before = copy.deepcopy(harness.memory.committed)
    ops: list[str] = []
    harness.memory.fault = ops.append
    for name in (API, WORKER):
        keyring = Keyring(dict(site.env.mapping), name=name)
        assert (await keyring.check(harness.repo)).code == READY
        await keyring.refresh(harness.repo)
        await site.server_reads(keyring)
    await lifecycle.report(site.api, harness.repo, reminder_days=182, backup_warn_hours=48)
    assert ops == []
    assert harness.memory.committed == before
    objects = {k: v[0] for k, v in site.store._objects.items()}
    await lifecycle.publish_keys(site.api, harness.repo, site.store)
    assert ops == ["set_setting"]  # crypto.bucket_keys, as always
    assert {k: v[0] for k, v in site.store._objects.items()} == objects


async def test_the_status_says_which_keys_each_process_has(site: Site) -> None:
    async def report() -> lifecycle.ExternalKeys:
        found = await lifecycle.report(site.api, site.repo, reminder_days=182, backup_warn_hours=48)
        assert found.external is not None
        return found.external

    keys = await report()
    assert keys.api.key_id == site.old.key_id_hex and keys.api.next_key_id is None
    assert keys.worker is None
    await site.start(site.old_kit, site.new_kit)
    assert (await report()).worker is None  # not restarted yet
    await site.offer()
    keys = await report()
    assert keys.worker is not None and keys.worker.next_key_id == site.new.key_id_hex
    assert keys.worker.seen_at is not None
    damaged = site.new_kit[:-6]
    await site.start(site.old_kit, damaged)
    keys = await report()
    assert keys.api.next_problem is not None and damaged not in keys.api.next_problem


# --- an older copy of the database --------------------------------------------------------------


async def _put_back(site: Site, old: MemoryKeyRepository) -> None:
    """What a database host does when it restores its own copy."""
    assert isinstance(site.repo, MemoryKeyRepository)
    site.repo._committed = copy.deepcopy(old.committed)
    site.repo._work = None


@pytest.mark.parametrize("copied", ["before", "prepared", "committed"])
async def test_an_older_database_is_repaired_from_the_bucket(tmp_path: Path, copied: str) -> None:
    harness = MemoryHarness()
    site = await Site(harness, tmp_path, external=True).build()
    copies = {"before": copy.deepcopy(harness.memory)}
    await site.offer()
    issued = await site.prepare()
    copies["prepared"] = copy.deepcopy(harness.memory)
    await site.commit(issued)
    copies["committed"] = copy.deepcopy(harness.memory)
    await site.replace_secret()
    await site.finish()
    objects = dict(site.store._objects)

    await _put_back(site, copies[copied])
    keyring = await site.start(site.new_kit)
    if copied == "committed":  # it knows the new key already
        await site.server_reads(keyring)
        await site.start(site.new_kit, name=WORKER)
        await site.finish()
        assert await site.bucket_opens_with(site.new_kit)
        return
    assert keyring.status.code == "master_key_mismatch"
    assert "older copy of the database" in keyring.status.message

    entered = Credentials.from_bytes(CREDENTIALS)
    await repair_keys(
        site.repo, site.store, site.new, actor_id=None, credentials=(site.config_id, entered)
    )
    assert site.store._objects == objects  # the bucket was only read
    keyring = await site.start(site.new_kit)
    assert keyring.status.code == READY
    kek = await keyring.library_kek(site.repo, site.library_id)
    assert await site.read(kek, Role.ORIGINAL) == PHOTO
    [(config_id, blob)] = await harness.credentials()
    name = storage_credentials_name(config_id)
    assert blob is not None
    opened = open_secret(site.new, blob, instance_id=site.instance_id, name=name)
    assert Credentials.from_bytes(opened) == entered
    assert await harness.setting(S_ROTATION) is None
    assert "keys.repaired" in await harness.audit_actions()
    # Photos uploaded since that copy have no row now. They are not swept away.
    [window] = await harness.setting(S_RESTORES)
    since, until = parse_time(window["backed_up_at"]), parse_time(window["restored_at"])
    assert since is not None and until is not None and since - MARGIN < utcnow() <= until + MARGIN
    # The owner confirms the kit of this key before anything is ever deleted for it.
    report = await lifecycle.report(keyring, site.repo, reminder_days=182, backup_warn_hours=48)
    assert report.kit_reminder_due


async def test_a_repair_that_cannot_be_complete_changes_nothing(tmp_path: Path) -> None:
    harness = MemoryHarness()
    site = await Site(harness, tmp_path, external=True).build()
    old = copy.deepcopy(harness.memory)
    await site.rotate()
    await _put_back(site, old)
    before = copy.deepcopy(harness.memory.committed)

    async def refused(master: MasterKey, store: MemoryStore) -> str:
        with pytest.raises(BackupError) as caught:
            await repair_keys(site.repo, store, master, actor_id=None)
        assert harness.memory.committed == before
        return caught.value.code

    stray, _ = MasterKey.generate()
    assert await refused(stray, site.store) == "master_key_mismatch"
    assert await refused(site.new, MemoryStore()) == "bucket_marker_missing"
    folder = tmp_path / "other"
    folder.mkdir()
    other = await Site(MemoryHarness(), folder, external=True).build()
    assert await refused(site.new, other.store) == "bucket_instance_mismatch"
    [name] = [n for n in site.copies_under(site.new) if "/lib/" in n]
    data, info = site.store._objects.pop(name)
    assert await refused(site.new, site.store) == "envelope_missing"
    text = data.replace(b'"', b"'")
    site.store._objects[name] = (text, info)
    with pytest.raises(KeyLifecycleError):
        await repair_keys(site.repo, site.store, site.new, actor_id=None)
    assert harness.memory.committed == before


# --- no key anywhere -----------------------------------------------------------------------------


async def test_no_key_in_logs_messages_or_the_database(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await site.offer()
    issued = await site.prepare()
    texts = [repr(issued), repr(site.api), site.api.status.message]
    await site.commit(issued)
    with pytest.raises(KeyLifecycleError) as caught:
        await site.finish()
    texts += [caught.value.message]
    await site.replace_secret()
    await site.finish()
    texts += [repr(await site.harness.setting(k)) for k in (S_ROTATION, S_PROCESS + WORKER)]
    if isinstance(site.repo, MemoryKeyRepository):
        texts += [repr(site.repo.committed.settings), repr(site.repo.committed.audit)]
    stray = str(uuid.uuid4())
    texts.append(stray)
    haystack = "\n".join([caplog.text, *texts])
    assert stray in haystack
    for kit in (site.old_kit, site.new_kit):
        for group in kit.split("-")[1:]:
            assert group not in haystack


async def test_the_publish_check_keeps_the_copies_of_a_rotation(site: Site) -> None:
    await site.offer()
    await site.commit(await site.prepare())
    assert await publish._still_needed(site.repo, site.new.key_id_hex) == {
        site.old.key_id_hex,
        site.new.key_id_hex,
    }
    await site.repo.rollback()
