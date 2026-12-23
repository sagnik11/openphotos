"""How a long-running process follows key changes made by another while it goes on using the keys:
``Keyring.check`` (``refresh`` in the worker) and the lifecycle's ``notify_changed`` events."""

import asyncio
from collections.abc import Collection
from types import SimpleNamespace
from typing import Any

import pytest
from keykit import Env, Harness, answers_for, wrong_answers
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from openphotos.api import keygate
from openphotos.ids import uuid7
from openphotos.keys import lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import (
    KEYSTORE_UNAVAILABLE,
    KIT_UNCONFIRMED,
    READY,
    SETUP_REQUIRED,
    Keyring,
)
from openphotos.keys.repo import S_INSTANCE_ID, MemoryKeyRepository

pytestmark = pytest.mark.anyio


async def test_refresh_follows_setup_and_confirmation_by_another_process(
    harness: Harness, keyring: Keyring, env: Env
) -> None:
    library_id = await harness.add_library()
    worker = Keyring(env.mapping)
    assert (await worker.refresh(harness.repo)).code == SETUP_REQUIRED

    await keyring.check(harness.repo)
    issued = await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    assert (await worker.refresh(harness.repo)).code == KIT_UNCONFIRMED
    with pytest.raises(KeyLifecycleError) as refused:
        await worker.library_kek(harness.repo, library_id)
    assert refused.value.code == "setup_incomplete"

    await lifecycle.confirm_kit(
        keyring, harness.repo, answers_for(issued.kit, issued.challenge.groups), actor_id=None
    )
    assert worker.status.code == KIT_UNCONFIRMED  # nothing changes until it looks again
    assert (await worker.refresh(harness.repo)).code == READY
    kek = await worker.library_kek(harness.repo, library_id)
    assert kek.owner_id == library_id


class GatedRepo(MemoryKeyRepository):
    """Reading the instance id (the first read of the checks proper) waits for ``gate`` while it
    is set: a slow database."""

    def __init__(self) -> None:
        super().__init__()
        self.gate: asyncio.Event | None = None

    async def get_setting(self, key: str) -> Any:
        if self.gate is not None and key == S_INSTANCE_ID:
            await self.gate.wait()
        return await super().get_setting(key)


async def test_refresh_keeps_the_key_usable_while_the_checks_run(
    keyring: Keyring, env: Env
) -> None:
    repo = GatedRepo()
    library_id = uuid7()
    repo.add_library(library_id)
    issued = await lifecycle.setup_keys(keyring, repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring, repo, answers_for(issued.kit, issued.challenge.groups), actor_id=None
    )
    worker = Keyring(env.mapping)
    assert (await worker.refresh(repo)).code == READY

    repo.gate = asyncio.Event()
    refreshing = asyncio.create_task(worker.refresh(repo))
    await asyncio.sleep(0.05)
    assert not refreshing.done()
    # A job asking for keys in the middle of a re-check still gets them.
    worker.require_master()
    assert worker.status.code == READY
    await worker.library_kek(repo, library_id)

    # The same while ``check`` runs, which the API does when the owner opens the app. The cache is
    # empty here, so the key a photo is read with and the one an upload writes with are unwrapped.
    checking = asyncio.create_task(worker.check(repo))
    await asyncio.sleep(0.05)
    assert not checking.done()
    worker.forget_keys()
    assert (await worker.library_kek(repo, library_id, 1)).version == 1
    assert (await worker.library_kek(repo, library_id)).version == 1
    await worker.system_kek(repo)

    repo.gate.set()
    assert (await refreshing).code == READY
    assert (await checking).code == READY


async def test_key_changes_are_announced_when_they_commit(keyring: Keyring, env: Env) -> None:
    repo = MemoryKeyRepository()
    library_id = uuid7()
    repo.add_library(library_id)

    def events() -> list[str]:
        return list(repo.committed.notifications)

    issued = await lifecycle.setup_keys(keyring, repo, actor_id=None)
    assert events() == ["setup"]

    with pytest.raises(KeyLifecycleError):
        await lifecycle.confirm_kit(
            keyring, repo, wrong_answers(issued.kit, issued.challenge.groups), actor_id=None
        )
    assert events() == ["setup"]  # a wrong answer changes no key state

    challenge = await lifecycle.current_challenge(keyring, repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring, repo, answers_for(issued.kit, challenge.groups), actor_id=None
    )
    assert events() == ["setup", "kit_confirmed"]

    reminder = await lifecycle.current_challenge(keyring, repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring, repo, answers_for(issued.kit, reminder.groups), actor_id=None
    )
    assert events() == ["setup", "kit_confirmed"]  # the 6-monthly check changes nothing

    await lifecycle.rotate_library_key(keyring, repo, library_id, actor_id=None)
    assert events()[-1] == "library_rotated"

    rotation = await lifecycle.prepare_master_rotation(keyring, repo, actor_id=None)
    await lifecycle.commit_master_rotation(
        keyring, repo, answers_for(rotation.kit, rotation.challenge.groups), actor_id=None
    )
    assert events()[-2:] == ["rotation_committed", "rotation_finished"]


class FailingRepo(MemoryKeyRepository):
    """A database that stops answering while ``down``."""

    down = False

    async def get_setting(self, key: str) -> Any:
        if self.down:
            raise OperationalError("SELECT", {}, Exception("connection lost"))
        return await super().get_setting(key)


async def _ready(keyring: Keyring, repo: MemoryKeyRepository) -> lifecycle.KitIssued:
    issued = await lifecycle.setup_keys(keyring, repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring, repo, answers_for(issued.kit, issued.challenge.groups), actor_id=None
    )
    return issued


async def test_a_database_hiccup_does_not_take_a_working_key(keyring: Keyring) -> None:
    repo = FailingRepo()
    await _ready(keyring, repo)
    repo.down = True
    assert (await keyring.check(repo)).code == READY
    keyring.require_master()

    # A key that was dropped on purpose does not come back that way.
    keyring.invalidate()
    assert (await keyring.check(repo)).code == KEYSTORE_UNAVAILABLE
    with pytest.raises(KeyLifecycleError) as refused:
        keyring.require_master()
    assert refused.value.code == "keys_not_checked"
    repo.down = False
    assert (await keyring.check(repo)).code == READY
    keyring.require_master()


async def test_a_real_key_problem_still_takes_the_key(keyring: Keyring, env: Env) -> None:
    repo = MemoryKeyRepository()
    await _ready(keyring, repo)
    env.key_file.unlink()
    assert (await keyring.check(repo)).code == "master_key_missing"
    with pytest.raises(KeyLifecycleError) as refused:
        keyring.require_master()
    assert refused.value.code == "master_key_missing"


async def test_a_verdict_stands_when_the_database_fails_right_after_it(
    keyring: Keyring, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = MemoryKeyRepository()
    await _ready(keyring, repo)
    env.key_file.unlink()

    async def lost() -> None:
        raise OperationalError("ROLLBACK", {}, Exception("connection lost"))

    monkeypatch.setattr(repo, "rollback", lost)
    assert (await keyring.check(repo)).code == "master_key_missing"
    with pytest.raises(KeyLifecycleError):
        keyring.require_master()


async def test_a_check_does_not_undo_a_change_made_while_it_ran(keyring: Keyring, env: Env) -> None:
    """The check has read the old state when this process adopts a new key."""
    repo = MemoryKeyRepository()
    await _ready(keyring, repo)

    class Halfway(MemoryKeyRepository):
        def __init__(self) -> None:
            super().__init__()
            self._committed = repo.committed
            self.reads = 0

        async def get_settings(self, keys: Collection[str]) -> dict[str, Any]:
            found = await super().get_settings(keys)
            self.reads += 1
            if self.reads == 1:
                rotation = await lifecycle.prepare_master_rotation(keyring, repo, actor_id=None)
                await lifecycle.commit_master_rotation(
                    keyring,
                    repo,
                    answers_for(rotation.kit, rotation.challenge.groups),
                    actor_id=None,
                )
                self.new_key = rotation.master_key_id
            self._committed, self._work = repo.committed, None
            return found

    other = Halfway()
    status = await keyring.check(other)
    assert other.reads == 2  # what the first reading found was out of date
    assert (status.code, status.master_key_id) == (READY, other.new_key)
    assert keyring.require_master()[0].key_id_hex == other.new_key


async def test_ready_is_told_from_memory_only_while_nothing_can_have_changed(env: Env) -> None:
    now = 0.0
    keyring = Keyring(env.mapping, clock=lambda: now)
    repo = FailingRepo()
    assert not keyring.vouched(listening=True)  # never checked
    await _ready(keyring, repo)
    await keyring.check(repo)
    assert keyring.vouched(listening=True) and keyring.vouched(listening=False)
    now = 61.0
    assert keyring.vouched(listening=True)
    assert not keyring.vouched(listening=False)  # nobody would have heard of a change

    keyring.announce()
    assert not keyring.vouched(listening=True)
    keyring.require_master()
    repo.down = True
    await keyring.check(repo)
    assert not keyring.vouched(listening=True)  # that check has not seen the change
    repo.down = False
    await keyring.check(repo)
    assert keyring.vouched(listening=True)


@pytest.mark.parametrize("fault", ["refused", "silent"])
async def test_a_check_without_a_database_connection_asks_for_it_once(
    env: Env, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    attempts = 0

    class NoConnection:
        async def __aenter__(self) -> "NoConnection":
            return self

        async def __aexit__(self, *_: object) -> None: ...

        async def connection(self) -> None:
            nonlocal attempts
            attempts += 1
            if fault == "refused":
                raise PoolTimeout("the pool is full")
            await asyncio.Event().wait()

    monkeypatch.setattr(keygate, "CONNECT_LIMIT", 0.05)
    keyring = Keyring(env.mapping)
    app = SimpleNamespace(state=SimpleNamespace(keyring=keyring, sessionmaker=NoConnection))
    async with asyncio.timeout(2):
        await keygate.run_key_checks(app)
    assert attempts == 1
    assert keyring.status.code == KEYSTORE_UNAVAILABLE
    assert not keyring.recheck_due()  # in a few seconds


async def test_a_verdict_stands_when_another_check_finds_no_connection(
    keyring: Keyring, harness: Harness
) -> None:
    assert (await keyring.check(harness.repo)).code == SETUP_REQUIRED
    assert keyring.database_unreachable().code == SETUP_REQUIRED
