"""How a long-running process (the worker) follows key changes made by another (the API):
``Keyring.refresh`` and the ``notify_changed`` events the lifecycle sends."""

import asyncio
from typing import Any

import pytest
from keykit import Env, Harness, answers_for, wrong_answers

from openphotos.ids import uuid7
from openphotos.keys import lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import KIT_UNCONFIRMED, READY, SETUP_REQUIRED, Keyring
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

    # ``check`` (used at start-up) does drop the key while it runs; that is why the worker
    # re-checks with ``refresh``.
    checking = asyncio.create_task(worker.check(repo))
    await asyncio.sleep(0.05)
    with pytest.raises(KeyLifecycleError):
        worker.require_master()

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
