"""Library keys: creation, lazy unwrap with a bounded cache, and library-key rotation (5.6)."""

import pytest
from keykit import Env, Harness, setup_and_confirm

from openphotos.crypto.keks import KekKind
from openphotos.crypto.ophe import Expect, Header, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.ids import uuid7
from openphotos.keys import envelopes, lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import KeyRepository
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio


class CountingRepo:
    """Wraps a repository and counts key-row reads (to observe the cache)."""

    def __init__(self, inner: KeyRepository) -> None:
        self.inner = inner
        self.reads = 0

    def __getattr__(self, name: str):  # delegate everything else
        return getattr(self.inner, name)

    async def key_rows(self, *args, **kwargs):
        self.reads += 1
        return await self.inner.key_rows(*args, **kwargs)


async def _ready(harness: Harness, keyring: Keyring) -> None:
    await keyring.check(harness.repo)
    await setup_and_confirm(keyring, harness.repo)


async def test_unwrapped_keys_are_cached_for_a_bounded_time(harness: Harness, env: Env) -> None:
    now = [0.0]
    keyring = Keyring(env.mapping, cache_ttl=60, cache_size=2, clock=lambda: now[0])
    library_id = await harness.add_library()
    await _ready(harness, keyring)
    keyring.forget_keys()
    repo = CountingRepo(harness.repo)

    first = await keyring.library_kek(repo, library_id)  # type: ignore[arg-type]
    assert repo.reads == 1
    again = await keyring.library_kek(repo, library_id)  # type: ignore[arg-type]
    assert again is first and repo.reads == 1  # cached

    now[0] = 61.0  # past the lifetime: unwrapped again from the database
    await keyring.library_kek(repo, library_id)  # type: ignore[arg-type]
    assert repo.reads == 2

    # At most cache_size keys are kept: two more libraries push the first one out.
    others = [await harness.add_library() for _ in range(2)]
    for other in others:
        await lifecycle.create_library_key(keyring, harness.repo, other, actor_id=None)
    await harness.repo.commit()
    keyring.forget_keys()
    for other in others:
        await keyring.library_kek(repo, other)  # type: ignore[arg-type]
    reads = repo.reads
    await keyring.library_kek(repo, library_id)  # type: ignore[arg-type]
    assert repo.reads == reads + 1


async def test_create_library_key_is_idempotent(harness: Harness, keyring: Keyring) -> None:
    library_id = await harness.add_library()
    await _ready(harness, keyring)
    assert (
        await lifecycle.create_library_key(keyring, harness.repo, library_id, actor_id=None) is None
    )
    await harness.repo.rollback()
    rows = await harness.repo.key_rows(KekKind.LIBRARY, owner_id=library_id)
    await harness.repo.rollback()
    assert [(r.version, r.state) for r in rows] == [(1, "active")]


async def test_unknown_library(harness: Harness, keyring: Keyring) -> None:
    await _ready(harness, keyring)
    with pytest.raises(KeyLifecycleError) as caught:
        await keyring.library_kek(harness.repo, uuid7())
    assert caught.value.code == "library_not_found"
    assert caught.value.status == 404


async def test_library_key_rotation_new_writes_use_the_new_version(
    harness: Harness, keyring: Keyring
) -> None:
    library_id = await harness.add_library()
    await _ready(harness, keyring)
    store = MemoryStore()
    encrypted = EncryptedStore(store)

    old_kek = await keyring.library_kek(harness.repo, library_id)
    old_id = uuid7()
    old_obj = await encrypted.put(
        f"o/{old_id.hex[:2]}/{old_id}",
        b"before rotation",
        kek=old_kek,
        role=Role.ORIGINAL,
        object_id=old_id,
    )
    await harness.repo.rollback()

    version = await lifecycle.rotate_library_key(
        keyring, harness.repo, library_id, actor_id=None, store=store
    )
    assert version == 2
    rows = await harness.repo.key_rows(KekKind.LIBRARY, owner_id=library_id)
    await harness.repo.rollback()
    assert [(r.version, r.state) for r in rows] == [(1, "retiring"), (2, "active")]
    assert await harness.repo.library_key_version(library_id) == 2
    await harness.repo.rollback()

    # New writes take the active key, which is now v2.
    new_kek = await keyring.library_kek(harness.repo, library_id)
    assert new_kek.version == 2
    new_id = uuid7()
    new_obj = await encrypted.put(
        f"o/{new_id.hex[:2]}/{new_id}",
        b"after rotation",
        kek=new_kek,
        role=Role.ORIGINAL,
        object_id=new_id,
    )
    assert Header.parse(new_obj.header).kek_version == 2
    assert Header.parse(old_obj.header).kek_version == 1

    # The old object still decrypts with v1, which stays readable while retiring.
    v1 = await keyring.library_kek(harness.repo, library_id, version=1)
    out = await encrypted.get(
        old_obj.key,
        kek=v1,
        expect=Expect.for_kek(v1, role=Role.ORIGINAL, object_id=old_id),
        header=old_obj.header,
        plaintext_bytes=old_obj.plaintext_bytes,
    )
    assert b"".join([piece async for piece in out]) == b"before rotation"

    # Both versions are in the bucket.
    master_id = keyring.status.master_key_id
    assert master_id is not None
    for v in (1, 2):
        env_ = await envelopes.read_envelope(store, KekKind.LIBRARY, library_id, v, master_id)
        assert env_ is not None and env_.version == v
    assert "keys.library.rotated" in await harness.audit_actions()

    # A second rotation continues the sequence.
    assert (
        await lifecycle.rotate_library_key(keyring, harness.repo, library_id, actor_id=None)
    ) == 3


async def test_library_rotation_needs_a_ready_instance(harness: Harness, keyring: Keyring) -> None:
    library_id = await harness.add_library()
    await keyring.check(harness.repo)
    await lifecycle.setup_keys(keyring, harness.repo, actor_id=None)
    with pytest.raises(KeyLifecycleError) as caught:
        await lifecycle.rotate_library_key(keyring, harness.repo, library_id, actor_id=None)
    assert caught.value.code == "setup_incomplete"
