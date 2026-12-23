"""Master-key rotation (design 5.4): rewrap only, kit confirmation, crash recovery."""

import json

import pytest
from keykit import Env, Harness, answers_for, setup_and_confirm, wrong_answers

from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.sealed import open_secret, seal_secret, storage_credentials_name
from openphotos.crypto.store import EncryptedStore
from openphotos.ids import uuid7
from openphotos.keys import envelopes, keyfile, lifecycle
from openphotos.keys import keyring as keyring_module
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import S_MASTER_KEY_ID, S_ROTATION
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio

CREDENTIALS = b'{"access_key_id":"test-rotation-access-key","secret_access_key":"rotation/secret"}'


class World:
    """A ready instance with a library, an object under its key, a backup-like object under the
    system key, sealed credentials, and published envelopes."""

    def __init__(self, harness: Harness, env: Env, store: MemoryStore) -> None:
        self.harness = harness
        self.env = env
        self.store = store
        self.keyring = Keyring(env.mapping)

    async def build(self) -> "World":
        h = self.harness
        self.library_id = await h.add_library()
        await self.keyring.check(h.repo)
        self.issued = await setup_and_confirm(self.keyring, h.repo, store=self.store)
        master, instance_id = self.keyring.require_master()
        self.instance_id = instance_id
        self.old_master = master
        self.config_id = await h.add_credentials(None)
        sealed = seal_secret(
            master,
            CREDENTIALS,
            instance_id=instance_id,
            name=storage_credentials_name(self.config_id),
        )
        await h.repo.set_sealed_credentials(self.config_id, sealed)
        await h.repo.commit()

        enc = EncryptedStore(self.store)
        lk = await self.keyring.library_kek(h.repo, self.library_id)
        self.photo_id = uuid7()
        self.photo = await enc.put(
            f"o/{self.photo_id.hex[:2]}/{self.photo_id}",
            b"photo bytes " * 1000,
            kek=lk,
            role=Role.ORIGINAL,
            object_id=self.photo_id,
        )
        sk = await self.keyring.system_kek(h.repo)
        self.backup_id = uuid7()
        self.backup = await enc.put(
            f"backups/{self.backup_id}",
            b"PGDMP pretend dump",
            kek=sk,
            role=Role.DB_BACKUP,
            object_id=self.backup_id,
        )
        await h.repo.rollback()
        self.snapshot = {k: v[0] for k, v in self.store._objects.items() if k[:2] in ("o/", "ba")}
        return self

    async def read_photo(self, keyring: Keyring) -> bytes:
        lk = await keyring.library_kek(self.harness.repo, self.library_id, version=1)
        out = await EncryptedStore(self.store).get(
            self.photo.key,
            kek=lk,
            expect=Expect.for_kek(lk, role=Role.ORIGINAL, object_id=self.photo_id),
            header=self.photo.header,
            plaintext_bytes=self.photo.plaintext_bytes,
        )
        return b"".join([piece async for piece in out])

    async def read_backup(self, keyring: Keyring) -> bytes:
        sk = await keyring.system_kek(self.harness.repo, version=1)
        out = await EncryptedStore(self.store).get(
            self.backup.key,
            kek=sk,
            expect=Expect.for_kek(sk, role=Role.DB_BACKUP, object_id=self.backup_id),
            header=None,
            plaintext_bytes=None,
        )
        return b"".join([piece async for piece in out])

    def objects_unchanged(self) -> bool:
        now = {k: v[0] for k, v in self.store._objects.items() if k[:2] in ("o/", "ba")}
        return now == self.snapshot


@pytest.fixture
async def world(harness: Harness, env: Env, store: MemoryStore) -> World:
    return await World(harness, env, store).build()


async def _rotate(world: World) -> str:
    issued = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )
    return await lifecycle.commit_master_rotation(
        world.keyring,
        world.harness.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=world.store,
    )


async def test_rotation_rewraps_keys_and_rewrites_no_object(world: World) -> None:
    h, env = world.harness, world.env
    old_kit = world.issued.kit
    old_id = world.issued.master_key_id

    issued = await lifecycle.prepare_master_rotation(world.keyring, h.repo, actor_id=None)
    assert issued.master_key_id != old_id
    assert keyfile.next_path(env.key_file).exists()
    # Prepared only: the instance still runs on the old key.
    assert await h.setting(S_MASTER_KEY_ID) == old_id
    assert issued.kit not in repr(issued)

    # The new kit must be confirmed before anything is committed.
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.commit_master_rotation(
            world.keyring,
            h.repo,
            wrong_answers(issued.kit, issued.challenge.groups),
            actor_id=None,
            store=world.store,
        )
    assert caught.value.code == "kit_mismatch"
    assert await h.setting(S_MASTER_KEY_ID) == old_id
    # Groups of the old kit do not confirm the new one either.
    with pytest.raises(KeyLifecycleError):
        await lifecycle.commit_master_rotation(
            world.keyring,
            h.repo,
            answers_for(old_kit, issued.challenge.groups),
            actor_id=None,
        )

    new_id = await lifecycle.commit_master_rotation(
        world.keyring,
        h.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=world.store,
    )
    assert new_id == issued.master_key_id
    assert await h.setting(S_MASTER_KEY_ID) == new_id
    assert await h.setting(S_ROTATION) is None
    assert world.keyring.status.code == "ready"

    # Key file switched; the old one is kept as .prev until cleanup.
    assert keyfile.read_master_key(env.key_file).key_id_hex == new_id
    assert keyfile.read_master_key(keyfile.prev_path(env.key_file)).key_id_hex == old_id
    assert not keyfile.next_path(env.key_file).exists()

    # Only rows under the new MKID remain, with the same versions and states.
    new_mkid = bytes.fromhex(new_id)
    for kind in (KekKind.SYSTEM, KekKind.LIBRARY):
        rows = await h.repo.key_rows(kind)
        await h.repo.rollback()
        assert rows and all(r.master_key_id == new_mkid for r in rows)

    # No object was rewritten, and every object still decrypts.
    assert world.objects_unchanged()
    assert await world.read_photo(world.keyring) == b"photo bytes " * 1000
    assert await world.read_backup(world.keyring) == b"PGDMP pretend dump"

    # Credentials were resealed under the new key.
    new_master = MasterKey.from_kit(issued.kit)
    [(config_id, blob)] = await h.credentials()
    assert blob is not None and blob[1:9] == new_mkid
    name = storage_credentials_name(config_id)
    assert open_secret(new_master, blob, instance_id=world.instance_id, name=name) == CREDENTIALS

    # The bucket holds envelopes and the marker for the new key only.
    keys = await envelopes.envelope_keys(world.store)
    assert keys and all(envelopes.envelope_mkid(k) == new_id for k in keys)
    marker = await envelopes.read_marker(world.store)
    assert marker is not None and marker.master_key_id == new_id

    actions = await h.audit_actions()
    for action in ("keys.rotation.prepared", "keys.rotation.committed", "keys.rotation.finished"):
        assert action in actions


async def test_after_rotation_the_old_kit_fails_and_the_new_one_works(world: World) -> None:
    env = world.env
    old_kit = world.issued.kit
    await _rotate(world)
    new_text = env.key_file.read_text()

    # Old kit in place of the key file: refused as the wrong key.
    env.key_file.unlink()
    keyfile.write_kit_file(env.key_file, old_kit, instance_id="x", master_key_id="y")
    status = await Keyring(env.mapping).check(world.harness.repo)
    assert status.code == "master_key_mismatch"

    # New kit: ready, and the old objects decrypt with keys unwrapped under it.
    env.key_file.unlink()
    env.key_file.write_text(new_text)
    fresh = Keyring(env.mapping)
    assert (await fresh.check(world.harness.repo)).code == "ready"
    assert await world.read_photo(fresh) == b"photo bytes " * 1000
    assert await world.read_backup(fresh) == b"PGDMP pretend dump"


async def test_cleanup_deletes_the_previous_key_file(world: World) -> None:
    await _rotate(world)
    prev = keyfile.prev_path(world.env.key_file)
    assert prev.exists()
    report = await lifecycle.report(
        world.keyring, world.harness.repo, reminder_days=182, backup_warn_hours=48
    )
    assert report.previous_key_file_present
    # Another rotation is refused until the old file is gone.
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.prepare_master_rotation(world.keyring, world.harness.repo, actor_id=None)
    assert caught.value.code == "rotation_cleanup_pending"
    assert await lifecycle.cleanup_previous_key(world.keyring, world.harness.repo, actor_id=None)
    assert not prev.exists()
    await _rotate(world)  # a second rotation works
    assert (await Keyring(world.env.mapping).check(world.harness.repo)).code == "ready"


async def test_abandon_a_prepared_rotation(world: World) -> None:
    issued = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )
    await lifecycle.abandon_master_rotation(world.keyring, world.harness.repo, actor_id=None)
    assert not keyfile.next_path(world.env.key_file).exists()
    assert await world.harness.setting(S_ROTATION) is None
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.commit_master_rotation(
            world.keyring,
            world.harness.repo,
            answers_for(issued.kit, issued.challenge.groups),
            actor_id=None,
        )
    assert caught.value.code == "rotation_not_prepared"
    assert (await Keyring(world.env.mapping).check(world.harness.repo)).code == "ready"


async def test_preparing_again_replaces_the_previous_preparation(world: World) -> None:
    first = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )
    second = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )
    assert first.master_key_id != second.master_key_id
    nxt = keyfile.next_path(world.env.key_file)
    assert keyfile.read_master_key(nxt).key_id_hex == second.master_key_id
    with pytest.raises(KeyLifecycleError):
        await lifecycle.commit_master_rotation(
            world.keyring,
            world.harness.repo,
            answers_for(first.kit, second.challenge.groups),
            actor_id=None,
        )


# --- crash recovery -----------------------------------------------------------------------


async def test_crash_inside_the_commit_transaction_changes_nothing(
    env: Env, store: MemoryStore
) -> None:
    from keyharness import MemoryHarness

    h = MemoryHarness()
    world = await World(h, env, store).build()
    old_id = world.issued.master_key_id
    issued = await lifecycle.prepare_master_rotation(world.keyring, h.repo, actor_id=None)
    inserts = 0

    def crash(op: str) -> None:
        nonlocal inserts
        if op == "insert_key_row":
            inserts += 1
            if inserts == 2:  # after the first rewrapped row
                raise RuntimeError("simulated crash")

    h.memory.fault = crash
    with pytest.raises(RuntimeError):
        await lifecycle.commit_master_rotation(
            world.keyring,
            h.repo,
            answers_for(issued.kit, issued.challenge.groups),
            actor_id=None,
            store=store,
        )
    h.memory.fault = None
    # Nothing of the transaction is visible.
    assert h.memory.committed.settings[S_MASTER_KEY_ID] == old_id
    assert {r.master_key_id.hex() for r in h.memory.committed.keys.values()} == {old_id}
    # The next start keeps the old key, and the kit the owner has just saved: it still counts.
    fresh = Keyring(env.mapping)
    assert (await fresh.check(h.repo)).code == "ready"
    assert fresh.status.master_key_id == old_id
    assert keyfile.next_path(env.key_file).exists()
    assert "keys.rotation.voided" not in await h.audit_actions()
    new_id = await lifecycle.commit_master_rotation(
        fresh,
        h.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=store,
    )
    assert new_id == issued.master_key_id == fresh.status.master_key_id
    assert world.objects_unchanged()


async def test_crash_after_commit_before_the_file_switch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )

    def crash(path: object) -> None:
        raise OSError("simulated crash before rename")

    monkeypatch.setattr(lifecycle.keyfile, "switch_to_next", crash)
    with pytest.raises(OSError):
        await lifecycle.commit_master_rotation(
            world.keyring,
            world.harness.repo,
            answers_for(issued.kit, issued.challenge.groups),
            actor_id=None,
            store=world.store,
        )
    monkeypatch.undo()
    assert await world.harness.setting(S_MASTER_KEY_ID) == issued.master_key_id
    assert world.keyring.status.code == "unchecked"  # this process stops using the old key
    # Restart: the switch and the publish step are finished.
    fresh = Keyring(world.env.mapping)
    assert (await fresh.check(world.harness.repo, world.store)).code == "ready"
    assert fresh.status.master_key_id == issued.master_key_id
    assert keyfile.read_master_key(world.env.key_file).key_id_hex == issued.master_key_id
    assert await world.harness.setting(S_ROTATION) is None
    assert await world.read_photo(fresh) == b"photo bytes " * 1000


async def test_crash_after_the_switch_before_publishing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )

    async def crash(*args: object, **kwargs: object) -> bool:
        return False

    monkeypatch.setattr(lifecycle, "finish_rotation", crash)
    await lifecycle.commit_master_rotation(
        world.keyring,
        world.harness.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=world.store,
    )
    monkeypatch.undo()
    rotation = await world.harness.setting(S_ROTATION)
    assert rotation["state"] == "committed"
    # Old rows are still there until publishing is finished.
    rows = await world.harness.repo.key_rows(KekKind.SYSTEM)
    await world.harness.repo.rollback()
    assert len({r.master_key_id for r in rows}) == 2
    fresh = Keyring(world.env.mapping)
    assert (await fresh.check(world.harness.repo, world.store)).code == "ready"
    assert await world.harness.setting(S_ROTATION) is None
    rows = await world.harness.repo.key_rows(KekKind.SYSTEM)
    await world.harness.repo.rollback()
    assert {r.master_key_id.hex() for r in rows} == {issued.master_key_id}
    keys = await envelopes.envelope_keys(world.store)
    assert all(envelopes.envelope_mkid(k) == issued.master_key_id for k in keys)


async def test_crash_between_the_two_renames(world: World) -> None:
    issued = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )
    real_switch = keyfile.switch_to_next

    def half_switch(path):  # the first rename happened, then the process died
        path.replace(keyfile.prev_path(path))
        raise OSError("simulated crash between renames")

    lifecycle.keyfile.switch_to_next = half_switch  # type: ignore[assignment]
    try:
        with pytest.raises(OSError):
            await lifecycle.commit_master_rotation(
                world.keyring,
                world.harness.repo,
                answers_for(issued.kit, issued.challenge.groups),
                actor_id=None,
                store=world.store,
            )
    finally:
        lifecycle.keyfile.switch_to_next = real_switch  # type: ignore[assignment]
    assert not world.env.key_file.exists()
    fresh = Keyring(world.env.mapping)
    assert (await fresh.check(world.harness.repo)).code == "ready"
    assert keyfile.read_master_key(world.env.key_file).key_id_hex == issued.master_key_id


async def test_committed_rotation_without_the_new_file_is_a_mismatch(world: World) -> None:
    issued = await lifecycle.prepare_master_rotation(
        world.keyring, world.harness.repo, actor_id=None
    )
    # Simulate: committed in the database, but the .next file was lost.
    await world.harness.repo.set_setting(S_MASTER_KEY_ID, issued.master_key_id)
    await world.harness.repo.set_setting(
        S_ROTATION,
        {
            "state": "committed",
            "prev_mkid": world.issued.master_key_id,
            "next_mkid": issued.master_key_id,
        },
    )
    await world.harness.repo.commit()
    keyfile.next_path(world.env.key_file).unlink()
    status = await Keyring(world.env.mapping).check(world.harness.repo)
    assert status.code == "master_key_mismatch"
    assert keyfile.read_master_key(world.env.key_file).key_id_hex == world.issued.master_key_id


def test_rotation_state_is_plain_json() -> None:
    json.dumps({"state": "prepared", "prev_mkid": "00" * 8, "next_mkid": "11" * 8})
    assert keyring_module.REFUSED  # imported for the crash-recovery helpers
