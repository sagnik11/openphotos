"""First-run setup, kit confirmation and every startup state of encryption design 5.3."""

import os
import sys
import uuid

import pytest
from keykit import Env, Harness, answers_for, setup_and_confirm, wrong_answers

from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey, kit_encode
from openphotos.keys import keyfile, lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.kit import MAX_FAILURES
from openphotos.keys.repo import (
    S_INSTANCE_ID,
    S_KIT_CHALLENGE,
    S_KIT_CONFIRMED_AT,
    S_MASTER_KEY_ID,
    KeyRow,
)

pytestmark = pytest.mark.anyio


async def test_fresh_instance_without_key_is_in_setup_mode(
    harness: Harness, keyring: Keyring, env: Env
) -> None:
    status = await keyring.check(harness.repo)
    assert status.code == "setup_required"
    assert not status.refused
    assert "key setup" in status.message
    with pytest.raises(KeyLifecycleError) as caught:
        keyring.require_master(allow_unconfirmed=True)
    assert caught.value.code == "setup_incomplete"
    assert not env.key_file.exists()  # checks never create a key


async def test_setup_mode_explains_the_missing_path(harness: Harness) -> None:
    keyring = Keyring({})
    status = await keyring.check(harness.repo)
    assert status.code == "setup_required"
    assert "OPENPHOTOS_MASTER_KEY_FILE" in status.message
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert caught.value.code == "master_key_file_unset"


async def test_setup_writes_the_key_file_and_returns_the_kit_once(
    harness: Harness, keyring: Keyring, env: Env
) -> None:
    await keyring.check(harness.repo)
    issued = await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert issued.key_file == env.key_file
    assert env.key_file.read_text().count(issued.kit) == 1
    assert MasterKey.from_kit(issued.kit).key_id_hex == issued.master_key_id
    assert issued.kit not in repr(issued)
    assert keyring.status.code == "kit_unconfirmed"
    assert await harness.setting(S_MASTER_KEY_ID) == issued.master_key_id
    assert await harness.setting(S_INSTANCE_ID) == str(issued.instance_id)
    assert await harness.setting(S_KIT_CONFIRMED_AT) is None
    sys_rows = await harness.repo.key_rows(KekKind.SYSTEM)
    await harness.repo.rollback()
    assert [(r.version, r.state) for r in sys_rows] == [(1, "active")]
    # The kit is stored nowhere in the database.
    stored = repr(await harness.setting(S_KIT_CHALLENGE))
    assert issued.kit not in stored
    # A fresh process sees the same state.
    again = Keyring(env.mapping)
    assert (await again.check(harness.repo)).code == "kit_unconfirmed"
    assert "keys.setup" in await harness.audit_actions()


async def test_setup_runs_only_once(harness: Harness, keyring: Keyring, env: Env) -> None:
    await keyring.check(harness.repo)
    await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    before = env.key_file.read_bytes()
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert caught.value.code in ("keys_already_set_up", "master_key_file_exists")
    assert env.key_file.read_bytes() == before


async def test_setup_never_overwrites_an_existing_file(
    harness: Harness, keyring: Keyring, env: Env
) -> None:
    env.key_file.write_text("not mine")
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert caught.value.code == "master_key_file_exists"
    assert env.key_file.read_text() == "not mine"
    assert await harness.setting(S_MASTER_KEY_ID) is None


async def test_setup_failure_before_commit_removes_the_new_file(keyring: Keyring, env: Env) -> None:
    from keyharness import MemoryHarness

    h = MemoryHarness()

    def crash(op: str) -> None:
        if op == "insert_key_row":
            raise RuntimeError("simulated crash")

    h.memory.fault = crash
    with pytest.raises(RuntimeError):
        await lifecycle.setup_keys(keyring, h.repo, actor_id=None)
    assert not env.key_file.exists()
    assert h.memory.committed.settings == {}


async def test_setup_is_not_complete_until_the_kit_is_confirmed(
    harness: Harness, keyring: Keyring, env: Env
) -> None:
    library_id = await harness.add_library()
    await keyring.check(harness.repo)
    issued = await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)

    # Before confirmation: no library key exists and none can be used or created by hooks.
    with pytest.raises(KeyLifecycleError) as caught:
        await keyring.library_kek(harness.repo, library_id)
    assert caught.value.code == "setup_incomplete"
    await lifecycle.on_library_created(keyring, harness.repo, library_id, actor_id=None)
    assert await harness.repo.key_rows(KekKind.LIBRARY) == []
    await harness.repo.rollback()

    # A wrong answer is refused and counted; nothing is confirmed.
    groups = issued.challenge.groups
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.confirm_kit(
            keyring, harness.repo, wrong_answers(issued.kit, groups), actor_id=None
        )
    assert caught.value.code == "kit_mismatch"
    assert caught.value.status == 400
    assert keyring.status.code == "kit_unconfirmed"
    assert (await harness.setting(S_KIT_CHALLENGE))["failures"] == 1
    assert await harness.setting(S_KIT_CONFIRMED_AT) is None

    # The right groups complete setup and create the library key.
    await lifecycle.confirm_kit(
        keyring, harness.repo, answers_for(issued.kit, groups), actor_id=None
    )
    assert keyring.status.code == "ready"
    assert await harness.setting(S_KIT_CONFIRMED_AT) is not None
    assert await harness.setting(S_KIT_CHALLENGE) is None
    kek = await keyring.library_kek(harness.repo, library_id)
    assert (kek.kind, kek.owner_id, kek.version) == (KekKind.LIBRARY, library_id, 1)
    actions = await harness.audit_actions()
    assert "keys.kit.confirm_failed" in actions
    assert "keys.kit.confirmed" in actions
    assert "keys.library.created" in actions
    # Once ready, new libraries get their key from the hook.
    second = await harness.add_library()
    await lifecycle.on_library_created(keyring, harness.repo, second, actor_id=None)
    await harness.repo.commit()
    assert (await keyring.library_kek(harness.repo, second)).owner_id == second


async def test_repeated_wrong_answers_pick_new_groups(harness: Harness, keyring: Keyring) -> None:
    await keyring.check(harness.repo)
    issued = await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    for _ in range(MAX_FAILURES):
        with pytest.raises(KeyLifecycleError):
            await lifecycle.confirm_kit(keyring, harness.repo, ["AAAAA", "AAAAA"], actor_id=None)
    challenge = await harness.setting(S_KIT_CHALLENGE)
    assert challenge["failures"] == 0
    groups = (challenge["groups"][0], challenge["groups"][1])
    await lifecycle.confirm_kit(
        keyring, harness.repo, answers_for(issued.kit, groups), actor_id=None
    )
    assert keyring.status.code == "ready"


async def test_reminder_check(harness: Harness, keyring: Keyring) -> None:
    await keyring.check(harness.repo)
    issued = await setup_and_confirm(keyring, harness.repo)
    challenge = await lifecycle.current_challenge(keyring, harness.repo, actor_id=None)
    assert challenge.purpose == "reminder"
    with pytest.raises(KeyLifecycleError):
        await lifecycle.confirm_kit(
            keyring, harness.repo, wrong_answers(issued.kit, challenge.groups), actor_id=None
        )
    challenge = await lifecycle.current_challenge(keyring, harness.repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring, harness.repo, answers_for(issued.kit, challenge.groups), actor_id=None
    )
    report = await lifecycle.report(keyring, harness.repo, reminder_days=182, backup_warn_hours=48)
    assert report.status == "ready"
    assert not report.kit_reminder_due
    assert report.backup_overdue  # no backup yet


# --- startup states (design 5.3) ----------------------------------------------------------


async def _ready_instance(harness: Harness, env: Env) -> lifecycle.KitIssued:
    keyring = Keyring(env.mapping)
    await keyring.check(harness.repo)
    return await setup_and_confirm(keyring, harness.repo)


async def test_restart_with_the_right_key_is_ready(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    keyring = Keyring(env.mapping)
    status = await keyring.check(harness.repo)
    assert status.code == "ready"
    assert status.master_key_id == issued.master_key_id


async def test_missing_key_file_refuses_and_never_creates_a_key(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    env.key_file.unlink()
    keyring = Keyring(env.mapping)
    status = await keyring.check(harness.repo)
    assert status.code == "master_key_missing"
    assert status.refused
    assert issued.master_key_id in status.message
    assert "restore-file" in status.message
    assert not env.key_file.exists()
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert caught.value.code == "keys_already_set_up"
    assert not env.key_file.exists()


async def test_no_key_configured_for_an_existing_instance(harness: Harness, env: Env) -> None:
    await _ready_instance(harness, env)
    status = await Keyring({}).check(harness.repo)
    assert status.code == "master_key_missing"


async def test_wrong_key_fails_closed(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    env.key_file.unlink()
    other, other_kit = MasterKey.generate()
    keyfile.write_kit_file(env.key_file, other_kit, instance_id="x", master_key_id="y")
    keyring = Keyring(env.mapping)
    status = await keyring.check(harness.repo)
    assert status.code == "master_key_mismatch"
    assert status.refused
    assert other.key_id_hex in status.message and issued.master_key_id in status.message
    assert "wrong kit" in status.message
    assert other_kit not in status.message
    with pytest.raises(KeyLifecycleError) as caught:
        keyring.require_master(allow_unconfirmed=True)
    assert caught.value.code == "master_key_mismatch"
    # Nothing was created for the wrong key.
    assert await harness.setting(S_MASTER_KEY_ID) == issued.master_key_id
    rows = await harness.repo.key_rows(KekKind.SYSTEM)
    await harness.repo.rollback()
    assert {r.master_key_id.hex() for r in rows} == {issued.master_key_id}


async def test_damaged_key_file(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    text = env.key_file.read_text().replace(issued.kit, issued.kit[:-3] + "AAA")
    env.key_file.write_text(text)
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == "master_key_damaged"
    assert issued.kit[:20] not in status.message


async def test_both_key_variables_set(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    env.values["OPENPHOTOS_MASTER_KEY"] = issued.kit
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == "master_key_conflict"
    assert issued.kit not in status.message


async def test_inline_key_variable_works(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    env.inline(issued.kit)
    assert (await Keyring(env.mapping).check(harness.repo)).code == "ready"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
async def test_group_writable_key_file(harness: Harness, env: Env) -> None:
    await _ready_instance(harness, env)
    os.chmod(env.key_file, 0o660)
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == "master_key_permissions"


async def test_key_without_an_instance_is_not_adopted(harness: Harness, env: Env) -> None:
    _, kit = MasterKey.generate()
    keyfile.write_kit_file(env.key_file, kit, instance_id="x", master_key_id="y")
    keyring = Keyring(env.mapping)
    status = await keyring.check(harness.repo)
    assert status.code == "master_key_unregistered"
    assert status.refused
    assert await harness.setting(S_MASTER_KEY_ID) is None


async def test_system_key_that_fails_to_unwrap(harness: Harness, env: Env) -> None:
    await _ready_instance(harness, env)
    master = keyfile.read_master_key(env.key_file)
    # Replace the system key row with one wrapped for another instance id: right MKID, bad tag.
    from openphotos.crypto.keks import Kek, wrap_kek

    stranger = uuid.uuid4()
    forged = wrap_kek(master, Kek.generate(KekKind.SYSTEM, stranger, 2), instance_id=stranger)
    await harness.repo.update_key_state(KekKind.SYSTEM, None, 1, master.key_id, state="retired")
    await harness.repo.insert_key_row(
        KeyRow(KekKind.SYSTEM, None, 2, master.key_id, forged, "active")
    )
    await harness.repo.commit()
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == "keystore_auth_failed"
    assert status.refused


async def test_missing_system_key(harness: Harness, env: Env) -> None:
    await _ready_instance(harness, env)
    master = keyfile.read_master_key(env.key_file)
    await harness.repo.update_key_state(KekKind.SYSTEM, None, 1, master.key_id, state="retired")
    await harness.repo.commit()
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == "keystore_auth_failed"


async def test_incomplete_settings(harness: Harness, env: Env) -> None:
    await harness.repo.set_setting(S_MASTER_KEY_ID, "00" * 8)
    await harness.repo.commit()
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == "keystore_auth_failed"


async def test_restore_key_file_from_kit(harness: Harness, env: Env) -> None:
    issued = await _ready_instance(harness, env)
    env.key_file.unlink()
    keyring = Keyring(env.mapping)
    assert (await keyring.check(harness.repo)).code == "master_key_missing"
    # A kit for another key is refused; a typo fails the checksum.
    _, other = MasterKey.generate()
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.restore_key_file(keyring, harness.repo, other)
    assert caught.value.code == "master_key_mismatch"
    # Change one checksum character to a different one: always detected, never a valid kit.
    # (Overwriting the end with a fixed "AA" left the kit unchanged 1 time in 1024.)
    pos = len(issued.kit) - 3
    swapped = "B" if issued.kit[pos] != "B" else "C"
    typo = issued.kit[:pos] + swapped + issued.kit[pos + 1 :]
    assert typo != issued.kit
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.restore_key_file(keyring, harness.repo, typo)
    assert caught.value.code == "kit_invalid"
    assert not env.key_file.exists()
    # Lower case without hyphens is accepted and written canonically.
    sloppy = issued.kit.lower().replace("-", " ")
    assert await lifecycle.restore_key_file(keyring, harness.repo, sloppy) == issued.master_key_id
    assert issued.kit in env.key_file.read_text()
    assert (await Keyring(env.mapping).check(harness.repo)).code == "ready"


def test_kit_encode_is_canonical() -> None:
    assert kit_encode(bytes(32)).startswith("OPK1-")
