"""External key mode (CF-2, design cloudflare-native.md section 4): the master key is the secret
``OPENPHOTOS_MASTER_KEY``, made before deploy with ``openphotos keys init``. No key file exists
and OpenPhotos never writes one.

Runs against the in-memory repository and, with a test database, Postgres (``harness``).
"""

import io
import os
import uuid
from pathlib import Path

import pytest
from keykit import Env, Harness, answers_for, wrong_answers

from openphotos import cli
from openphotos.crypto.errors import MasterKeyError
from openphotos.crypto.master import (
    ENV_KEY,
    ENV_KEY_FILE,
    ENV_KEY_NEXT,
    MasterKey,
    check_key_config,
)
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.keys import lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import KIT_UNCONFIRMED, READY, SETUP_REQUIRED, Keyring
from openphotos.keys.kit import Challenge
from openphotos.keys.repo import S_INSTANCE_ID, S_KIT_CHALLENGE, S_MASTER_KEY_ID
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio


def init_value() -> tuple[str, str]:
    """A key as ``openphotos keys init`` prints it: (the env value, the whole output)."""
    out = io.StringIO()
    assert cli.keys_init(out) == cli.EXIT_OK
    text = out.getvalue()
    values = [line for line in text.splitlines() if not line.startswith("#")]
    assert len(values) == 1 and values[0].startswith(f"{ENV_KEY}=")
    return values[0].split("=", 1)[1], text


def external_env(tmp_path: Path, value: str) -> Env:
    env = Env(tmp_path / "master.key")
    env.inline(value)
    return env


async def test_first_run_with_an_external_key_is_setup_not_a_refusal(
    harness: Harness, tmp_path: Path
) -> None:
    value, _ = init_value()
    env = external_env(tmp_path, value)
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.code == SETUP_REQUIRED
    assert not status.refused
    mkid = MasterKey.from_kit(value).key_id_hex
    assert status.master_key_id == mkid  # public: the wizard shows it to compare with keys init
    assert ENV_KEY in status.message and value not in status.message
    # A key FILE without an instance is still not adopted (restoring without the database).
    file_env = Env(tmp_path / "other.key")
    from openphotos.keys import keyfile

    keyfile.write_kit_file(file_env.key_file, value, instance_id="x", master_key_id=mkid)
    assert (await Keyring(file_env.mapping).check(harness.repo)).code == "master_key_unregistered"


async def test_wizard_flow_registers_the_key_and_confirms_the_saved_kit(
    harness: Harness, tmp_path: Path, store: MemoryStore
) -> None:
    value, printed = init_value()
    env = external_env(tmp_path, value)
    library_id = await harness.add_library()
    keyring = Keyring(env.mapping)
    await keyring.check(harness.repo)

    issued = await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert issued.external is True
    assert issued.shown_kit is None and issued.key_file is None  # nothing to show, nothing written
    assert issued.master_key_id == MasterKey.from_kit(value).key_id_hex
    assert os.listdir(tmp_path) == []  # no key file, no .next, nothing
    assert keyring.status.code == KIT_UNCONFIRMED
    assert await harness.setting(S_MASTER_KEY_ID) == issued.master_key_id
    assert await harness.setting(S_INSTANCE_ID) == str(issued.instance_id)
    report = await lifecycle.report(keyring, harness.repo, reminder_days=182, backup_warn_hours=48)
    assert report.key_source == "environment" and report.key_file is None
    assert report.disk_encryption_ack_required is False

    # The owner types two groups of the kit keys init printed; a wrong group is refused.
    groups = issued.challenge.groups
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.confirm_kit(
            keyring, harness.repo, wrong_answers(value, groups), actor_id=None
        )
    assert caught.value.code == "kit_mismatch"
    challenge = Challenge.from_json(await harness.setting(S_KIT_CHALLENGE))
    assert challenge is not None
    # The groups as a person reads them off the printed output (lower case is fine).
    typed = [a.lower() for a in answers_for(value, challenge.groups)]
    assert all(t.upper() in printed for t in typed)
    await lifecycle.confirm_kit(keyring, harness.repo, typed, actor_id=None, store=store)
    assert keyring.status.code == READY

    # Setup is complete: the library has its key, envelopes are published.
    lk = await keyring.library_kek(harness.repo, library_id)
    await harness.repo.rollback()
    assert [o.key async for o in store.list("keys/")]

    # A restarted process (fresh keyring, same secret) reads what this one wrote.
    object_id = uuid.uuid4()
    key = f"o/{object_id.hex[-2:]}/{object_id}"
    written = await EncryptedStore(store).put(
        key, b"photo bytes", kek=lk, role=Role.ORIGINAL, object_id=object_id
    )
    restarted = Keyring(dict(env.mapping))
    assert (await restarted.check(harness.repo)).code == READY
    lk2 = await restarted.library_kek(harness.repo, library_id)
    await harness.repo.rollback()
    stream = await EncryptedStore(store).get(
        key,
        kek=lk2,
        expect=Expect.for_kek(lk2, role=Role.ORIGINAL, object_id=object_id),
        header=written.header,
        plaintext_bytes=written.plaintext_bytes,
    )
    assert b"".join([chunk async for chunk in stream]) == b"photo bytes"

    # Another secret (a different keys init) is refused, not silently used.
    other, _ = init_value()
    assert (await Keyring(external_env(tmp_path, other).mapping).check(harness.repo)).code == (
        "master_key_mismatch"
    )


@pytest.mark.parametrize(
    "mangle",
    [
        pytest.param(lambda v: v[:-5], id="truncated"),
        pytest.param(lambda v: v[:20], id="half"),
        pytest.param(lambda v: v[:-1] + ("A" if v[-1] != "A" else "B"), id="typo"),
        pytest.param(lambda v: v.replace("OPK1", "OPK2"), id="prefix"),
        pytest.param(lambda v: "0" * 64, id="hex"),
        pytest.param(lambda v: "   ", id="blank"),
        pytest.param(lambda v: v + "\n" + v, id="two-lines"),
    ],
)
async def test_a_wrong_truncated_or_garbled_secret_is_refused(
    harness: Harness, tmp_path: Path, mangle
) -> None:
    value, _ = init_value()
    bad = mangle(value)
    env = external_env(tmp_path, bad)
    status = await Keyring(env.mapping).check(harness.repo)
    assert status.refused
    assert status.code == "master_key_damaged"
    assert value not in status.message
    assert not bad.strip() or bad.strip() not in status.message
    with pytest.raises(KeyLifecycleError):
        await lifecycle.setup_keys(Keyring(env.mapping), harness.repo, actor_id=None)
    assert await harness.setting(S_MASTER_KEY_ID) is None


async def test_without_a_second_key_nothing_rotates(harness: Harness, tmp_path: Path) -> None:
    value, _ = init_value()
    env = external_env(tmp_path, value)
    keyring = Keyring(env.mapping)
    await keyring.check(harness.repo)
    issued = await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring, harness.repo, answers_for(value, issued.challenge.groups), actor_id=None
    )
    args = (keyring, harness.repo)
    for code, call in (
        ("master_key_external", lambda: lifecycle.prepare_master_rotation(*args, actor_id=None)),
        (
            "rotation_not_prepared",
            lambda: lifecycle.commit_master_rotation(*args, ["a", "b"], actor_id=None),
        ),
        ("no_rotation", lambda: lifecycle.finish_master_rotation(*args, actor_id=None)),
        ("no_rotation", lambda: lifecycle.abandon_master_rotation(*args, actor_id=None)),
        ("master_key_external", lambda: lifecycle.cleanup_previous_key(*args, actor_id=None)),
        ("master_key_external", lambda: lifecycle.restore_key_file(*args, value)),
    ):
        with pytest.raises(KeyLifecycleError) as caught:
            await call()
        assert (caught.value.code, caught.value.status) == (code, 409)
        assert value not in caught.value.message
        if code == "master_key_external":
            assert ENV_KEY_NEXT in caught.value.message
    assert os.listdir(tmp_path) == []
    assert keyring.status.code == READY


def test_both_variables_set_is_a_startup_error(tmp_path: Path) -> None:
    value, _ = init_value()
    environ = {ENV_KEY: value, ENV_KEY_FILE: str(tmp_path / "master.key")}
    with pytest.raises(MasterKeyError) as caught:
        check_key_config(environ)
    assert caught.value.code == "master_key_conflict"
    assert value not in str(caught.value)
    # One of them, or empty values, is fine.
    check_key_config({ENV_KEY: value})
    check_key_config({ENV_KEY: value, ENV_KEY_FILE: ""})
    check_key_config({ENV_KEY_FILE: str(tmp_path / "master.key")})
    check_key_config({})


def test_api_and_worker_refuse_to_start_with_both_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphotos import worker
    from openphotos.api import main as api_main

    value, _ = init_value()
    monkeypatch.setenv(ENV_KEY, value)
    monkeypatch.setenv(ENV_KEY_FILE, str(tmp_path / "master.key"))
    monkeypatch.setattr(api_main, "configure_logging", lambda *a: None)
    monkeypatch.setattr(worker, "configure_logging", lambda *a: None)

    def never(*_a: object, **_k: object) -> None:
        raise AssertionError("must stop before serving")

    monkeypatch.setattr(api_main, "create_app", never)
    with pytest.raises(SystemExit) as stopped:
        api_main.run()
    assert stopped.value.code == api_main.EXIT_KEY_ERROR == 3

    monkeypatch.setattr(worker.asyncio, "run", never)
    assert worker.main() == worker.EXIT_KEY_ERROR == 3
