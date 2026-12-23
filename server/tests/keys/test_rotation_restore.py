"""Backups made before, during and after a master key rotation, restored at every later moment.

Fake pg tools, a bucket in memory, the master key as a secret. What counts is that the restored
server is ready and opens the photo key, with every kit that should still work.
"""

import copy
import os
import sys
import uuid
from pathlib import Path

import pytest
from keyharness import MemoryHarness
from keykit import answers_for
from test_backups import FAKE, SOURCE_URL, MemoryTarget

from openphotos.backups import service as backups
from openphotos.backups.pg import PgTools
from openphotos.crypto.master import ENV_KEY, ENV_KEY_NEXT, MasterKey
from openphotos.keys import lifecycle
from openphotos.keys.keyring import READY, Keyring
from openphotos.keys.repo import S_MASTER_KEY_ID, BackupRow, MemoryKeyRepository
from openphotos.keys.rotation import WORKER
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio

TOOLS = PgTools((sys.executable, FAKE, "dump"), (sys.executable, FAKE, "restore"))


class Rotating:
    """An instance that is rotated step by step and backed up at each one."""

    def __init__(self, tmp: Path) -> None:
        self.h = MemoryHarness()
        self.store = MemoryStore()
        self.old, self.old_kit = MasterKey.generate()
        self.new, self.new_kit = MasterKey.generate()
        self.made: dict[str, tuple[BackupRow, MemoryKeyRepository]] = {}
        self.photo_keys: dict[uuid.UUID, bytes] = {}
        self.environ = {"FAKE_PG_RECORD": str(tmp / "record"), "FAKE_PG_OUT": str(tmp / "out.bin")}
        for name in ("SYSTEMROOT", "SystemRoot", "PATH", "TEMP", "TMP"):
            if name in os.environ:
                self.environ[name] = os.environ[name]

    async def start(self, main: str, nxt: str | None = None) -> None:
        environ = {ENV_KEY: main} | ({ENV_KEY_NEXT: nxt} if nxt else {})
        await Keyring(environ, name=WORKER).check(self.h.repo)
        self.keyring = Keyring(environ)
        await self.keyring.check(self.h.repo)

    async def setup(self) -> None:
        self.library_id = await self.h.add_library()
        await self.start(self.old_kit)
        issued = await lifecycle.setup_keys(self.keyring, self.h.repo, actor_id=None)
        answers = answers_for(self.old_kit, issued.challenge.groups)
        await lifecycle.confirm_kit(
            self.keyring, self.h.repo, answers, actor_id=None, store=self.store
        )
        await self.note_photo_key(self.library_id)

    async def note_photo_key(self, library_id: uuid.UUID) -> None:
        kek = await self.keyring.library_kek(self.h.repo, library_id)
        self.photo_keys[library_id] = bytes(kek.key)
        await self.h.repo.rollback()

    async def add_library(self) -> uuid.UUID:
        """Someone joins: their library's key is made and copied to the bucket."""
        library_id = await self.h.add_library()
        await lifecycle.create_library_key(self.keyring, self.h.repo, library_id, actor_id=None)
        await self.h.repo.commit()
        await lifecycle.publish_keys(self.keyring, self.h.repo, self.store)
        await self.note_photo_key(library_id)
        return library_id

    def copies_under(self, master: MasterKey) -> list[str]:
        return [k for k in self.store._objects if k.endswith(f".{master.key_id_hex}.json")]

    async def rotate_again(self) -> None:
        """The new key becomes the old one, and there is another new one."""
        self.old, self.old_kit = self.new, self.new_kit
        self.new, self.new_kit = MasterKey.generate()
        await self.prepare()
        await self.commit()
        await self.finish()

    async def prepare(self) -> None:
        await self.start(self.old_kit, self.new_kit)
        self.issued = await lifecycle.prepare_master_rotation(
            self.keyring, self.h.repo, actor_id=None
        )

    async def commit(self) -> None:
        await lifecycle.commit_master_rotation(
            self.keyring,
            self.h.repo,
            answers_for(self.new_kit, self.issued.challenge.groups),
            actor_id=None,
            store=self.store,
        )

    async def finish(self) -> None:
        await self.start(self.new_kit)
        await lifecycle.finish_master_rotation(
            self.keyring, self.h.repo, actor_id=None, store=self.store
        )

    async def backup(self, name: str) -> None:
        seed = copy.deepcopy(self.h.memory)  # the database as the dump holds it
        row = await backups.create_backup(
            self.keyring,
            self.h.repo,
            self.store,
            database_url=SOURCE_URL,
            tools=TOOLS,
            environ=self.environ,
        )
        self.made[name] = (row, seed)

    async def restores(self, name: str, kit: str) -> bool:
        """A new, empty database from this backup and this kit; the server then runs with it."""
        row, seed = self.made[name]
        environ = {ENV_KEY: kit}
        target = MemoryTarget(seed)
        try:
            result = await backups.restore_backup(
                self.store,
                MasterKey.from_kit(kit),
                target,
                tools=TOOLS,
                keyring_environ=environ,
                backup_id=row.id,
                environ=self.environ,
            )
        except backups.BackupError as exc:
            assert exc.code == "master_key_mismatch"
            assert kit not in str(exc)
            return False
        assert result.status.code == READY, result.status.message
        repo = target.repos[-1]
        assert repo.committed.settings[S_MASTER_KEY_ID] == MasterKey.from_kit(kit).key_id_hex
        keyring = Keyring(environ)
        assert (await keyring.check(repo)).code == READY
        for library_id, photo_key in self.photo_keys.items():
            if await repo.library_key_version(library_id) is not None:
                kek = await keyring.library_kek(repo, library_id)
                assert bytes(kek.key) == photo_key
        return True


async def test_every_backup_restores_at_every_moment(tmp_path: Path) -> None:
    site = Rotating(tmp_path)
    await site.setup()

    async def all_restore_with(*kits: str) -> None:
        for name in site.made:
            for kit in kits:
                assert await site.restores(name, kit), f"backup from {name}"

    await site.backup("before")
    await all_restore_with(site.old_kit)
    await site.prepare()
    await site.backup("prepared")
    await all_restore_with(site.old_kit)
    await site.commit()
    await site.backup("committed")
    # Until the owner ends the rotation both kits work, for every backup.
    await all_restore_with(site.old_kit, site.new_kit)
    await site.finish()
    await site.backup("finished")
    await all_restore_with(site.new_kit)
    for name in site.made:
        assert not await site.restores(name, site.old_kit)
    assert site.copies_under(site.old) == []

    await site.rotate_again()  # the backups are now one or two master keys old
    await all_restore_with(site.new_kit)
    assert site.copies_under(site.old) == []


async def test_a_backup_from_before_an_older_copy_restores_after_a_rotation(
    tmp_path: Path,
) -> None:
    """The host of the database put an older copy back. Someone who joined after that copy has
    their key in the bucket and in a backup, and nowhere in the database that is rotated."""
    site = Rotating(tmp_path)
    await site.setup()
    older = copy.deepcopy(site.h.memory._committed)
    joined = await site.add_library()
    await site.backup("with both")
    site.h.memory._committed = older
    site.h.memory._work = None
    await site.start(site.old_kit)
    assert await site.h.repo.library_key_version(joined) is None

    await site.prepare()
    await site.commit()
    for kit in (site.old_kit, site.new_kit):
        assert await site.restores("with both", kit)
    await site.finish()
    assert await site.restores("with both", site.new_kit)
    assert site.copies_under(site.old) == []  # the old kit opens nothing any more
    await site.rotate_again()
    assert await site.restores("with both", site.new_kit)


async def test_backups_are_not_rewritten(tmp_path: Path) -> None:
    site = Rotating(tmp_path)
    await site.setup()
    await site.backup("before")
    before = {k: v[0] for k, v in site.store._objects.items() if k.startswith("backups/")}
    await site.prepare()
    await site.commit()
    await site.finish()
    after = {k: v[0] for k, v in site.store._objects.items() if k.startswith("backups/")}
    assert before == after


async def test_copies_the_database_does_not_know_are_never_lost(tmp_path: Path) -> None:
    site = Rotating(tmp_path)
    await site.setup()
    older = copy.deepcopy(site.h.memory._committed)
    await site.add_library()
    site.h.memory._committed = older
    site.h.memory._work = None
    damaged = f"keys/lib/{uuid.uuid4()}/v1.{site.old.key_id_hex}.json"
    await site.store.put(damaged, b"not a key")
    before = sorted(site.copies_under(site.old))

    await site.prepare()
    await lifecycle.abandon_master_rotation(site.keyring, site.h.repo, actor_id=None)
    assert sorted(site.copies_under(site.old)) == before
    assert site.copies_under(site.new) == []

    await site.prepare()
    await site.commit()
    assert sorted(site.copies_under(site.old)) == before  # nothing goes before the end
    assert len(site.copies_under(site.new)) == len(before) - 1
    await site.finish()
    assert site.copies_under(site.old) == [damaged]  # nobody can say what it is
    assert len(site.copies_under(site.new)) == len(before) - 1
