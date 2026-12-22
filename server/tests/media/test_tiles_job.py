"""The ``tiles`` stage and its backfill end to end (OP-039): an encrypted original in a
MemoryStore, a real session, the real sandboxed decoder child.

Skipped without Postgres (run in CI). The pictures are small (the threshold is lowered to 1024 px
for speed); what large pictures cost is ``test_tiles.py``'s memory test.
"""

import logging
import uuid
from typing import cast

import imagekit as ik
import pytest
import pyvips
from sqlalchemy import func, select, update
from test_thumb_job import SM, UPLOADED, FakeKeyring, World

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, AssetTile, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.queue import ClaimedJob
from openphotos.jobs.registry import JobContext, PermanentError, load_handlers
from openphotos.jobs.stages import STAGE_TILES, STAGE_TILES_BACKFILL
from openphotos.jobs.tiles import TILES_VERSION, backfill, tiles
from openphotos.keys.keyring import Keyring
from openphotos.media.pyramid import Pyramid, span
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import ByteRange

pytestmark = pytest.mark.anyio
SETTINGS = Settings(log_format="console", tiles_min_long_edge=1024)


@pytest.fixture
def world(sessionmaker: SM, library_id: uuid.UUID) -> World:
    kek = Kek(KekKind.LIBRARY, library_id, 1, bytes(range(32)))
    return World(sessionmaker, library_id, MemoryStore(), kek)


async def run_tiles(world: World, asset_id: uuid.UUID, settings: Settings = SETTINGS) -> None:
    job = ClaimedJob(
        id=uuid7(),
        library_id=world.library_id,
        asset_id=asset_id,
        stage=STAGE_TILES,
        payload={},
        priority=0,
        attempts=1,
        max_attempts=4,
        version=TILES_VERSION,
        worker_id="w",
        lease_expires_at=UPLOADED,
    )
    async with world.sm() as db:
        ctx = JobContext(
            job=job,
            session=db,
            settings=settings,
            keyring=cast(Keyring, FakeKeyring(world.kek)),
            log=logging.LoggerAdapter(logging.getLogger("test"), {}),
            _store=lambda: world.store,
        )
        try:
            await tiles(ctx)
            await db.commit()
        except BaseException:
            await db.rollback()
            await ctx.settle(committed=False)
            raise
        await ctx.settle(committed=True)


async def pack_of(world: World, asset_id: uuid.UUID) -> tuple[StoredObject, AssetTile] | None:
    async with world.sm() as db:
        row = (
            await db.execute(
                select(StoredObject, AssetTile)
                .join(AssetTile, AssetTile.object_id == StoredObject.id)
                .where(AssetTile.asset_id == asset_id)
            )
        ).first()
    return None if row is None else row.tuple()


async def read_tile(world: World, stored: StoredObject, tiles_row: AssetTile, index: int) -> bytes:
    start, end = span(bytes(tiles_row.offsets), index)
    expect = Expect.for_kek(world.kek, role=Role.TILES, object_id=stored.id)
    stream = await EncryptedStore(world.store).get_range(
        stored.key,
        ByteRange(start, end - 1),
        kek=world.kek,
        expect=expect,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
    )
    return b"".join([c async for c in stream])


async def jobs_of(world: World, asset_id: uuid.UUID, stage: str = STAGE_TILES) -> list[Job]:
    async with world.sm() as db:
        return list(
            await db.scalars(select(Job).where(Job.asset_id == asset_id, Job.stage == stage))
        )


def test_stages_are_registered() -> None:
    handlers = load_handlers()
    assert handlers[STAGE_TILES].version == TILES_VERSION
    assert STAGE_TILES_BACKFILL in handlers


async def test_thumb_queues_tiles_and_tiles_makes_an_encrypted_pack(world: World) -> None:
    data = ik.with_orientation(ik.noise_picture(5, 1000, 1600), 6).jpegsave_buffer(Q=85)
    asset_id = await world.add(data)
    await world.run(asset_id, SETTINGS)  # the thumb stage
    (job,) = await jobs_of(world, asset_id)
    assert job.status == "queued" and job.model_version == TILES_VERSION
    assert job.priority == queue.PRIORITY_TILES

    await run_tiles(world, asset_id)
    found = await pack_of(world, asset_id)
    assert found is not None
    stored, row = found
    assert stored.role == "tiles" and stored.key == f"d/{stored.id.hex[-2:]}/{stored.id}"
    assert (row.width, row.height, row.source, row.format) == (1600, 1000, "image", "webp")
    assert row.version == TILES_VERSION and row.library_id == world.library_id
    pyramid = Pyramid(1600, 1000)
    assert len(bytes(row.offsets)) == 4 * (pyramid.count + 1)
    raw_bucket = b"".join([c async for c in await world.store.get(stored.key)])
    assert b"RIFF" not in raw_bucket and b"WEBP" not in raw_bucket  # encrypted at rest
    for index, (level, x, y) in enumerate(pyramid.tiles()):
        tile = pyvips.Image.new_from_buffer(await read_tile(world, stored, row, index), "")
        assert (tile.width, tile.height) == pyramid.tile_rect(level, x, y)[2:]


async def test_a_rerun_replaces_the_pack_and_deletes_the_old_object(world: World) -> None:
    asset_id = await world.add(ik.noise_picture(2, 1400, 900).jpegsave_buffer(Q=85))
    await world.run(asset_id, SETTINGS)
    await run_tiles(world, asset_id)
    first = await pack_of(world, asset_id)
    await run_tiles(world, asset_id)
    second = await pack_of(world, asset_id)
    assert first is not None and second is not None
    assert first[0].id != second[0].id
    assert await world.store.head(first[0].key) is None
    assert await world.store.head(second[0].key) is not None
    async with world.sm() as db:
        count = await db.scalar(
            select(func.count()).select_from(StoredObject).where(StoredObject.role == "tiles")
        )
    assert count == 1


async def test_small_photos_videos_and_purged_assets_get_no_tiles(world: World) -> None:
    small = await world.add(ik.noise_picture(1, 1000, 700).jpegsave_buffer())
    await world.run(small, SETTINGS)
    assert await jobs_of(world, small) == []  # not queued by thumb
    await run_tiles(world, small)  # and a stray job does nothing
    assert await pack_of(world, small) is None

    big = await world.add(ik.noise_picture(1, 1400, 900).jpegsave_buffer())
    await world.run(big, SETTINGS)
    async with world.sm() as db:
        await db.execute(update(Asset).where(Asset.id == big).values(purge_requested_at=func.now()))
        await db.commit()
    await run_tiles(world, big)
    assert await pack_of(world, big) is None
    assert [o async for o in world.store.list("d/") if "tiles" in o.key] == []


async def test_an_undecodable_original_fails_for_good_and_leaves_nothing(world: World) -> None:
    asset_id = await world.add(b"\xff\xd8\xff" + b"\x00" * 5000)
    async with world.sm() as db:
        await db.execute(update(Asset).where(Asset.id == asset_id).values(width=3000, height=2000))
        await db.commit()
    before = sorted([o.key async for o in world.store.list("")])
    with pytest.raises(PermanentError):
        await run_tiles(world, asset_id)
    assert sorted([o.key async for o in world.store.list("")]) == before  # no stray pack
    assert await pack_of(world, asset_id) is None


async def test_tiles_off_means_no_tiles(world: World) -> None:
    asset_id = await world.add(ik.noise_picture(1, 1400, 900).jpegsave_buffer())
    off = Settings(log_format="console", tiles="off", tiles_min_long_edge=1024)
    await world.run(asset_id, off)
    assert await jobs_of(world, asset_id) == []
    await run_tiles(world, asset_id, off)
    assert await pack_of(world, asset_id) is None


# --- Backfill ----------------------------------------------------------------------------------


async def add_ready(world: World, width: int, height: int, **columns: object) -> uuid.UUID:
    asset_id = await world.add(b"x" * 100)
    async with world.sm() as db:
        await db.execute(
            update(Asset)
            .where(Asset.id == asset_id)
            .values(width=width, height=height, preview_status="ready", **columns)
        )
        await db.commit()
    return asset_id


async def test_backfill_queues_large_photos_a_batch_at_a_time(world: World) -> None:
    settings = Settings(log_format="console", tiles_backfill_batch=3)
    large = [await add_ready(world, 6000, 4000) for _ in range(4)]
    tall = await add_ready(world, 3000, 9000)
    small = await add_ready(world, 4096, 3000)  # at the threshold: no
    trashed = await add_ready(world, 6000, 4000, trashed_at=func.now())
    pending = await world.add(b"y" * 10)  # no preview yet: thumb will queue it
    async with world.sm() as db:
        first = await backfill(db, settings, world.library_id)
        await db.commit()
    assert (first.pending, first.queued) == (0, 3)
    async with world.sm() as db:
        again = await backfill(db, settings, world.library_id)
        await db.commit()
    assert (again.pending, again.queued) == (3, 0)  # the batch is full: rate-limited
    async with world.sm() as db:
        await db.execute(update(Job).where(Job.stage == STAGE_TILES).values(status="succeeded"))
        await db.commit()
        third = await backfill(db, settings, world.library_id)
        await db.commit()
    assert third.queued == 2
    async with world.sm() as db:
        rows = (
            await db.execute(select(Job.asset_id, Job.priority).where(Job.stage == STAGE_TILES))
        ).all()
    assert {a for a, _ in rows} == {*large, tall}
    assert {p for _, p in rows} == {queue.PRIORITY_BACKFILL}
    assert not {small, trashed, pending} & {a for a, _ in rows}
    async with world.sm() as db:
        assert (await backfill(db, settings, world.library_id)).queued == 0  # all done


async def test_backfill_does_not_retry_dead_jobs_but_does_redo_old_versions(world: World) -> None:
    dead = await add_ready(world, 6000, 4000)
    old = await add_ready(world, 6000, 4000)
    async with world.sm() as db:
        for asset_id, status, version in ((dead, "dead", TILES_VERSION), (old, "succeeded", "0")):
            await queue.enqueue(
                db,
                library_id=world.library_id,
                stage=STAGE_TILES,
                asset_id=asset_id,
                version=version,
            )
            await db.execute(update(Job).where(Job.asset_id == asset_id).values(status=status))
        await db.commit()
        result = await backfill(db, SETTINGS, world.library_id)
        await db.commit()
    assert result.queued == 1
    (job,) = await jobs_of(world, old)
    assert job.status == "queued" and job.model_version == TILES_VERSION
    assert (await jobs_of(world, dead))[0].status == "dead"
