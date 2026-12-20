"""No key material in logs, errors, reprs or audit rows across the whole key lifecycle."""

import base64
import copy
import logging
import uuid
from pathlib import Path

import pytest
from keyharness import MemoryHarness
from keykit import Env, answers_for, master_bytes, wrong_answers
from test_backups import TOOLS, MemoryTarget

from openphotos.backups import service as backups
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.master import MasterKey
from openphotos.keys import keyfile, lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import KeyRow
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio


def _forms(secret: bytes) -> list[str]:
    return [
        secret.hex(),
        secret.hex().upper(),
        base64.b64encode(secret).decode(),
        base64.urlsafe_b64encode(secret).decode().rstrip("="),
        repr(secret),
    ]


async def test_lifecycle_leaks_no_key_material(
    env: Env, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    h = MemoryHarness()
    store = MemoryStore()
    keyring = Keyring(env.mapping)
    texts: list[str] = []
    secrets: list[bytes] = []
    kits: list[str] = []

    def collect(exc: BaseException) -> None:
        texts.extend([str(exc), repr(exc)])
        for linked in (exc.__cause__, exc.__context__):
            if linked is not None:
                texts.extend([str(linked), repr(linked)])

    library_id = await h.add_library()
    await keyring.check(h.repo)
    issued = await lifecycle.setup_keys(keyring, h.repo, actor_id=None)
    kits.append(issued.kit)
    texts.append(repr(issued))
    try:
        await lifecycle.confirm_kit(
            keyring, h.repo, wrong_answers(issued.kit, issued.challenge.groups), actor_id=None
        )
    except KeyLifecycleError as exc:
        collect(exc)
    await lifecycle.confirm_kit(
        keyring,
        h.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=store,
    )
    lk = await keyring.library_kek(h.repo, library_id)
    sk = await keyring.system_kek(h.repo)
    secrets += [lk.key, sk.key]
    texts += [repr(lk), repr(sk), repr(keyring), str(keyring)]
    master = MasterKey.from_kit(issued.kit)
    secrets += [master_bytes(issued.kit), master.k_wrap, master.k_secrets]
    rows = await h.repo.key_rows(lk.kind)
    texts += [repr(r) for r in rows]

    await lifecycle.rotate_library_key(keyring, h.repo, library_id, actor_id=None, store=store)
    secrets.append((await keyring.library_kek(h.repo, library_id)).key)

    environ = {"FAKE_PG_RECORD": str(tmp_path / "rec"), "FAKE_PG_OUT": str(tmp_path / "out")}
    seed = copy.deepcopy(h.memory)
    row = await backups.create_backup(
        keyring,
        h.repo,
        store,
        database_url="postgresql+psycopg://u:dbpass@localhost/db",
        tools=TOOLS,
        environ=environ,
    )
    texts.append(repr(row))

    rotation = await lifecycle.prepare_master_rotation(keyring, h.repo, actor_id=None)
    kits.append(rotation.kit)
    try:
        await lifecycle.commit_master_rotation(
            keyring, h.repo, wrong_answers(rotation.kit, rotation.challenge.groups), actor_id=None
        )
    except KeyLifecycleError as exc:
        collect(exc)
    await lifecycle.commit_master_rotation(
        keyring,
        h.repo,
        answers_for(rotation.kit, rotation.challenge.groups),
        actor_id=None,
        store=store,
    )
    new_master = MasterKey.from_kit(rotation.kit)
    secrets += [master_bytes(rotation.kit), new_master.k_wrap, new_master.k_secrets]

    result = await backups.restore_backup(
        store,
        new_master,
        MemoryTarget(seed),
        tools=TOOLS,
        keyring_environ=env.mapping,
        environ=environ,
        backup_id=row.id,
    )
    texts.append(repr(result))

    # Error paths: wrong key, damaged key, restore with the old kit.
    statuses = []
    saved = env.key_file.read_text()
    env.key_file.write_text(saved.replace(rotation.kit, issued.kit))
    statuses.append(await Keyring(env.mapping).check(h.repo))
    env.key_file.write_text(saved.replace(rotation.kit, rotation.kit[:-4] + "AAAA"))
    statuses.append(await Keyring(env.mapping).check(h.repo))
    env.key_file.write_text(saved)
    texts += [s.message for s in statuses] + [repr(s) for s in statuses]
    try:
        await backups.restore_backup(
            store,
            MasterKey.from_kit(issued.kit),
            MemoryTarget(None),
            tools=TOOLS,
            keyring_environ=env.mapping,
        )
    except backups.BackupError as exc:
        collect(exc)
    try:
        keyfile.read_master_key(Path(env.key_file).with_name("missing"))
    except KeyLifecycleError as exc:
        collect(exc)

    audit = repr(h.memory.committed.audit)
    settings = repr(h.memory.committed.settings)
    haystack = "\n".join([caplog.text, *texts, audit, settings])
    for kit in kits:
        assert kit not in haystack
        assert kit.replace("-", "") not in haystack
        assert kit[5:].replace("-", "") not in haystack
    for secret in secrets:
        for form in _forms(secret):
            assert form not in haystack, "key material leaked"
    # Sanity: the haystack does contain the public ids.
    assert issued.master_key_id in haystack


def test_key_objects_cannot_be_pickled_or_printed() -> None:
    import pickle

    master, kit = MasterKey.generate()
    keyring = Keyring({})
    for obj in (keyring, master, Kek.generate(KekKind.LIBRARY, uuid.uuid4(), 1)):
        with pytest.raises(TypeError):
            pickle.dumps(obj)
    row = KeyRow(KekKind.SYSTEM, None, 1, b"\x00" * 8, b"\x11" * 69, "active")
    assert "1111" not in repr(row)
    assert kit not in repr(keyring)
