"""The bucket copies of the keys: read back, repaired, never overwritten or deleted on a guess."""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from keykit import Env, Harness, setup_and_confirm

from openphotos.crypto.keks import Kek, KekKind, wrap_kek
from openphotos.ids import uuid7
from openphotos.keys import envelopes, lifecycle, publish
from openphotos.keys.copies import KeyCopies
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.publish import publish_envelopes
from openphotos.keys.repo import S_MASTER_KEY_ID
from openphotos.storage import StorageUnavailable
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import Body, ByteRange, ObjectInfo

pytestmark = pytest.mark.anyio


class Bucket(MemoryStore):
    """Counts reads, can lose writes silently, and can hang."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0
        self.lose_writes = False
        self.down = False
        self.hang = False

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        self.reads += 1
        if self.down:
            raise StorageUnavailable("down")
        if self.hang:
            await asyncio.sleep(60)
        return await super().get(key, byte_range=byte_range)

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        info = await super().put(
            key, body, size=size, content_type=content_type, if_absent=if_absent
        )
        if self.lose_writes:
            await self.delete([key])
        return info

    async def names(self, prefix: str = "keys/") -> set[str]:
        return {info.key async for info in self.list(prefix)}


class World:
    def __init__(self, harness: Harness, env: Env) -> None:
        self.repo = harness.repo
        self.harness = harness
        self.keyring = Keyring(env.mapping)
        self.bucket = Bucket()

    async def build(self) -> "World":
        self.library_id = await self.harness.add_library()
        await self.keyring.check(self.repo)
        await setup_and_confirm(self.keyring, self.repo)  # no bucket yet, as in the wizard
        self.master, self.instance_id = self.keyring.require_master()
        return self

    def name(self, version: int = 1, library_id: uuid.UUID | None = None) -> str:
        return envelopes.envelope_key(
            KekKind.LIBRARY, library_id or self.library_id, version, self.master.key_id_hex
        )

    async def run(self, **kw: object) -> publish.PublishReport:
        report = await publish_envelopes(
            self.master,
            self.instance_id,
            self.repo,
            self.bucket,
            **kw,  # type: ignore[arg-type]
        )
        await self.repo.commit()
        return report

    async def put_copy(self, kek: Kek) -> envelopes.Envelope:
        """Write a valid copy of ``kek`` to the bucket, as another server would have."""
        envelope = envelopes.Envelope(
            KekKind.LIBRARY,
            self.instance_id,
            kek.owner_id,
            kek.version,
            self.master.key_id_hex,
            wrap_kek(self.master, kek, instance_id=self.instance_id),
        )
        await self.bucket.put(envelope.key, envelope.to_bytes())
        return envelope

    async def status(self) -> publish.BucketKeys:
        report = await lifecycle.report(
            self.keyring, self.repo, reminder_days=7, backup_warn_hours=48
        )
        assert report.bucket_keys is not None
        return report.bucket_keys


@pytest.fixture
async def world(harness: Harness, env: Env) -> World:
    return await World(harness, env).build()


async def test_publishing_writes_reads_back_and_is_idempotent(world: World) -> None:
    first = await world.run()
    assert world.name() in first.written and set(first.confirmed) == set(first.written)
    second = await world.run()
    assert second.written == () and set(second.confirmed) == set(first.confirmed)
    assert (await world.status()).state == "ok"


async def test_a_write_that_did_not_arrive_is_noticed(world: World) -> None:
    world.bucket.lose_writes = True
    with pytest.raises(StorageUnavailable):
        await lifecycle.publish_keys(world.keyring, world.repo, world.bucket)
    status = await world.status()
    assert (status.state, status.problem, status.missing) == ("error", "storage_unavailable", 2)


async def test_a_damaged_copy_is_replaced(world: World) -> None:
    await world.run()
    await world.bucket.put(world.name(), b"{}")
    report = await world.run()
    assert report.repaired == (world.name(),)


async def test_a_copy_wrapped_at_another_time_is_as_good(world: World) -> None:
    kek = await world.keyring.library_kek(world.repo, world.library_id)
    envelope = await world.put_copy(kek)
    report = await world.run()
    assert world.name() in report.confirmed and world.name() not in report.written
    data = await envelopes.read_object(world.bucket, world.name())
    assert data == envelope.to_bytes()


async def test_a_different_key_is_never_overwritten(world: World) -> None:
    """The database was restored to an earlier time, and version 1 is another key there."""
    envelope = await world.put_copy(Kek.generate(KekKind.LIBRARY, world.library_id, 1))
    report = await world.run()
    assert report.problems == {world.name(): "envelope_conflict"}
    assert len(report.confirmed) == 1  # the system key: one bad key does not stop the others
    data = await envelopes.read_object(world.bucket, world.name())
    assert data == envelope.to_bytes()
    status = await world.status()
    assert (status.state, status.problem, status.missing) == ("missing", "envelope_conflict", 1)
    with pytest.raises(KeyLifecycleError) as refused:
        await world.keyring.copies.ensure(
            world.master,
            world.instance_id,
            world.repo,
            world.bucket,
            library_id=world.library_id,
            version=1,
        )
    assert refused.value.code == "envelope_conflict"
    # The way out the message names: a new key version, stored under its own name.
    await lifecycle.rotate_library_key(world.keyring, world.repo, world.library_id, actor_id=None)
    report = await world.run()
    assert world.name(2) in report.confirmed


async def test_a_key_the_database_does_not_know_is_kept(world: World) -> None:
    unknown = await world.put_copy(Kek.generate(KekKind.LIBRARY, uuid7(), 1))
    report = await world.run()
    assert report.unknown == (unknown.key,)
    assert unknown.key in await world.bucket.names()


async def test_copies_under_an_older_master_key_go_once_the_new_one_is_confirmed(
    world: World,
) -> None:
    await world.run()
    old = world.name().replace(world.master.key_id_hex, "00000000000000ff")
    await world.bucket.put(old, b"wrapped under the previous master key")
    await world.run()
    assert old not in await world.bucket.names()


async def test_a_bucket_of_another_instance_is_left_alone(world: World) -> None:
    await envelopes.write_marker(
        world.bucket, envelopes.InstanceMarker(uuid7(), "00000000000000ff")
    )
    with pytest.raises(KeyLifecycleError) as refused:
        await world.run()
    assert refused.value.code == "bucket_instance_mismatch"
    await world.repo.rollback()
    assert await world.bucket.names() == set()


async def test_a_damaged_marker_is_replaced_only_when_the_bucket_is_provably_ours(
    world: World,
) -> None:
    await world.bucket.put(envelopes.META_KEY, b"nonsense")
    with pytest.raises(KeyLifecycleError) as refused:
        await world.run()
    assert refused.value.code == "bucket_marker_damaged"
    await world.repo.rollback()

    await world.put_copy(await world.keyring.library_kek(world.repo, world.library_id))
    await world.run()
    marker = await envelopes.read_marker(world.bucket)
    assert marker is not None and marker.instance_id == world.instance_id


async def test_a_process_with_the_previous_master_key_does_not_publish(world: World) -> None:
    await world.repo.set_setting(S_MASTER_KEY_ID, "00000000000000ff")
    await world.repo.commit()
    with pytest.raises(KeyLifecycleError) as refused:
        await world.run()
    assert refused.value.code == "master_key_changed"
    await world.repo.rollback()
    assert await world.bucket.names("") == set()


async def test_a_bucket_that_hangs_does_not_hold_the_key_lock(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(publish, "PUBLISH_SECONDS_PER_KEY", 0.0)
    world.bucket.hang = True
    with pytest.raises(StorageUnavailable):
        await world.run(seconds=0.05)
    await world.repo.rollback()


async def test_confirmations_are_remembered_per_bucket_and_failures_briefly(world: World) -> None:
    now = [0.0]
    copies = KeyCopies(clock=lambda: now[0])

    async def ensure(bucket: Bucket) -> None:
        await copies.ensure(
            world.master,
            world.instance_id,
            world.repo,
            bucket,
            library_id=world.library_id,
            version=1,
        )

    await ensure(world.bucket)
    assert world.name() in await world.bucket.names()
    reads = world.bucket.reads
    await ensure(world.bucket)
    assert world.bucket.reads == reads  # remembered
    now[0] = 301.0
    await ensure(world.bucket)
    assert world.bucket.reads > reads  # and checked again later

    other = Bucket()
    other.down = True
    with pytest.raises(StorageUnavailable):
        await ensure(other)  # another bucket: nothing counts there yet
    other.down = False
    with pytest.raises(StorageUnavailable):
        await ensure(other)
    now[0] += 6.0
    await ensure(other)
    assert world.name() in await other.names()


async def test_the_status_says_when_the_check_is_overdue(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await world.status()).state == "unchecked"
    await world.run()
    later = publish.utcnow() + lifecycle.KEY_COPIES_OVERDUE * 2
    monkeypatch.setattr(publish, "utcnow", lambda: later)
    assert (await world.status()).state == "overdue"
