"""The ``thumb`` stage end to end: an encrypted original in a MemoryStore, a real session.

Skipped without Postgres (run in CI). The decoder child is the real sandboxed process.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import imagekit as ik
import pytest
import pyvips
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.limits import Decoders, Limits
from openphotos.jobs.queue import ClaimedJob
from openphotos.jobs.registry import JobContext, PermanentError, load_handlers
from openphotos.jobs.stages import STAGE_PREVIEW, STAGE_THUMB
from openphotos.keys.keyring import Keyring
from openphotos.media.derive import DERIVE_VERSION, from_signed64
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]
UPLOADED = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)


class FakeKeyring:
    def __init__(self, kek: Kek) -> None:
        self.kek = kek

    async def library_kek(
        self, repo: Any, library_id: uuid.UUID, version: int | None = None
    ) -> Kek:
        assert library_id == self.kek.owner_id and version in (None, self.kek.version)
        return self.kek


@dataclass
class World:
    sm: SM
    library_id: uuid.UUID
    store: MemoryStore
    kek: Kek

    async def add(
        self, data: bytes, *, name: str = "a.jpg", kind: str = "photo", raw: bool = False
    ) -> uuid.UUID:
        asset_id, object_id = uuid7(), uuid7()
        key = f"o/ab/{object_id}"
        stored = await EncryptedStore(self.store).put(
            key, data, kek=self.kek, role=Role.ORIGINAL, object_id=object_id, size=len(data)
        )
        async with self.sm() as db:
            db.add(
                Asset(
                    id=asset_id,
                    library_id=self.library_id,
                    sha256=asset_id.hex + uuid7().hex[:32],
                    file_name=name,
                    mime="image/jpeg" if kind == "photo" else "video/mp4",
                    kind=kind,
                    is_raw=raw,
                    bytes=len(data),
                    uploaded_at=UPLOADED,
                )
            )
            await db.flush()
            db.add(
                StoredObject(
                    id=object_id,
                    library_id=self.library_id,
                    asset_id=asset_id,
                    role="original",
                    key=key,
                    bytes=stored.ciphertext_bytes,
                    crypto_header=stored.header,
                    plaintext_bytes=stored.plaintext_bytes,
                    library_key_version=self.kek.version,
                )
            )
            await db.commit()
        return asset_id

    async def run(
        self,
        asset_id: uuid.UUID,
        settings: Settings | None = None,
        *,
        stage: str = STAGE_THUMB,
        limits: Limits | None = None,
        **payload: Any,
    ) -> None:
        job = ClaimedJob(
            id=uuid7(),
            library_id=self.library_id,
            asset_id=asset_id,
            stage=stage,
            payload=payload,
            priority=0,
            attempts=1,
            max_attempts=4,
            version=None,
            worker_id="w",
            lease_expires_at=UPLOADED,
        )
        async with self.sm() as db:
            ctx = JobContext(
                job=job,
                session=db,
                settings=settings or Settings(log_format="console"),
                keyring=cast(Keyring, FakeKeyring(self.kek)),
                log=logging.LoggerAdapter(logging.getLogger("test"), {}),
                _store=lambda: self.store,
                limits=limits or Limits(),
            )
            try:
                await load_handlers()[stage].handler(ctx)
                await db.commit()
            except BaseException:
                await db.rollback()
                await ctx.settle(committed=False)
                raise
            await ctx.settle(committed=True)

    async def asset(self, asset_id: uuid.UUID) -> Asset:
        async with self.sm() as db:
            return (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()

    async def derivatives(self, asset_id: uuid.UUID) -> dict[str, StoredObject]:
        async with self.sm() as db:
            rows = (
                (
                    await db.execute(
                        select(StoredObject).where(
                            StoredObject.asset_id == asset_id, StoredObject.role != "original"
                        )
                    )
                )
                .scalars()
                .all()
            )
        return {r.role: r for r in rows}

    async def read(self, row: StoredObject) -> bytes:
        expect = Expect.for_kek(
            self.kek,
            role=Role.from_label(row.role),
            object_id=uuid.UUID(row.key.rsplit("/", 1)[-1]),
        )
        stream = await EncryptedStore(self.store).get(
            row.key,
            kek=self.kek,
            expect=expect,
            header=row.crypto_header,
            plaintext_bytes=row.plaintext_bytes,
        )
        return b"".join([c async for c in stream])


@pytest.fixture
def world(sessionmaker: SM, library_id: uuid.UUID) -> World:
    kek = Kek(KekKind.LIBRARY, library_id, 1, bytes(range(32)))
    return World(sessionmaker, library_id, MemoryStore(), kek)


def test_stage_is_registered_with_the_derivative_version() -> None:
    spec = load_handlers()[STAGE_THUMB]
    assert spec.version == DERIVE_VERSION
    assert STAGE_THUMB == "thumb"


async def test_encrypted_original_becomes_encrypted_webp_derivatives(world: World) -> None:
    data = ik.with_orientation(ik.noise_picture(5, 3000, 4000), 6).jpegsave_buffer(Q=85)
    asset_id = await world.add(data)
    await world.run(asset_id)

    asset = await world.asset(asset_id)
    assert (asset.width, asset.height) == (4000, 3000)  # after orientation
    assert asset.preview_status == "ready" and asset.preview_error is None
    assert asset.thumbhash is not None and 15 <= len(asset.thumbhash) <= 40
    assert asset.phash is not None and -(1 << 63) <= asset.phash < 1 << 63
    assert from_signed64(asset.phash) < 1 << 64
    assert asset.dominant_color is not None and len(asset.dominant_color) == 3

    derived = await world.derivatives(asset_id)
    assert set(derived) == {"thumb256", "thumb_s", "thumb_m", "preview2048"}
    for role, longest in (("thumb256", 256), ("preview2048", 2048)):
        row = derived[role]
        assert row.key.startswith("d/") and row.key.endswith(str(row.id))
        assert row.library_key_version == 1 and len(row.crypto_header) == 108
        assert row.bytes > row.plaintext_bytes  # ciphertext is larger: header and tags
        stored = await world.store.head(row.key)
        assert stored is not None and stored.size == row.bytes
        raw_bucket = b"".join([c async for c in await world.store.get(row.key)])
        assert b"RIFF" not in raw_bucket[:200] and b"WEBP" not in raw_bucket  # encrypted at rest
        plain = await world.read(row)
        image = pyvips.Image.new_from_buffer(plain, "")
        assert image.get("vips-loader") == "webpload_buffer"
        assert (image.width, image.height) == (longest, longest * 3 // 4)
        assert not {b"EXIF", b"XMP ", b"ICCP"} & set(ik.webp_chunks(plain))


async def test_rerun_replaces_derivatives_and_deletes_the_old_objects(world: World) -> None:
    asset_id = await world.add(ik.oriented_jpeg(1))
    await world.run(asset_id)
    first = await world.derivatives(asset_id)
    await world.run(asset_id)
    second = await world.derivatives(asset_id)
    assert set(second) == {"thumb256", "thumb_s", "thumb_m", "preview2048"}
    for role in second:
        assert second[role].id != first[role].id
        assert second[role].key != first[role].key
        assert await world.store.head(first[role].key) is None
        assert await world.store.head(second[role].key) is not None
    async with world.sm() as db:
        count = len((await db.execute(select(StoredObject))).scalars().all())
    assert count == 5  # the original and the four current derivatives


async def test_lazy_previews_make_the_thumbnail_first_and_the_preview_on_request(
    world: World,
) -> None:
    lazy = Settings(log_format="console", previews="lazy")
    asset_id = await world.add(ik.oriented_jpeg(1))
    await world.run(asset_id, lazy)
    assert set(await world.derivatives(asset_id)) == {"thumb256", "thumb_s", "thumb_m"}
    assert (await world.asset(asset_id)).preview_status == "ready"
    await world.run(asset_id, lazy, preview=True)
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "preview2048",
    }


async def test_corrupt_original_is_recorded_and_fails_permanently(world: World) -> None:
    asset_id = await world.add(ik.oriented_jpeg(1)[:400])
    with pytest.raises(PermanentError, match="corrupt"):
        await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("failed", "corrupt")
    assert await world.derivatives(asset_id) == {}


async def test_unreadable_formats_and_limits_set_a_reason(world: World) -> None:
    not_image = await world.add(b"%PDF-1.4 hello", name="x.pdf")
    with pytest.raises(PermanentError, match="unsupported"):
        await world.run(not_image)
    assert (await world.asset(not_image)).preview_error == "unsupported"

    bomb = await world.add(ik.bomb_png(60_000, 60_000), name="bomb.png")
    with pytest.raises(PermanentError, match="pixel_limit"):
        await world.run(bomb)
    assert (await world.asset(bomb)).preview_error == "pixel_limit"

    big = await world.add(ik.oriented_jpeg(1))
    with pytest.raises(PermanentError, match="too_large"):
        await world.run(big, _with(decode_max_original_bytes=100, decode_max_scratch_bytes=100))
    assert (await world.asset(big)).preview_error == "too_large"


def _with(**values: Any) -> Settings:
    """Settings with values below the validated minimums (``model_copy`` skips validation)."""
    return Settings(log_format="console").model_copy(update=values)


async def test_a_slow_decoder_is_recorded_as_a_timeout(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from openphotos.media import sandbox

    monkeypatch.setattr(
        sandbox, "CHILD_COMMAND", (sys.executable, "-I", "-c", "import time; time.sleep(120)")
    )
    asset_id = await world.add(ik.oriented_jpeg(1))
    with pytest.raises(PermanentError, match="timeout"):
        await world.run(asset_id, _with(decode_timeout_seconds=1.0))
    assert (await world.asset(asset_id)).preview_error == "timeout"


async def test_failed_rerun_keeps_the_derivatives_it_has(world: World) -> None:
    asset_id = await world.add(ik.oriented_jpeg(1))
    await world.run(asset_id)
    before = await world.derivatives(asset_id)
    tight = _with(decode_max_pixels=100)  # every image is now a "bomb"
    with pytest.raises(PermanentError, match="pixel_limit"):
        await world.run(asset_id, tight)
    after = await world.derivatives(asset_id)
    assert {k: v.id for k, v in after.items()} == {k: v.id for k, v in before.items()}
    assert (await world.asset(asset_id)).preview_status == "ready"


async def test_videos_are_left_to_the_video_stage(world: World) -> None:
    video = await world.add(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40, name="v.mp4", kind="video")
    await world.run(video)
    assert (await world.asset(video)).preview_status is None  # the video stage decides (OP-028)
    assert await world.derivatives(video) == {}


async def test_missing_asset_or_original_fail_permanently(world: World) -> None:
    with pytest.raises(PermanentError, match="no longer exists"):
        await world.run(uuid7())
    async with world.sm() as db:
        asset_id = uuid7()
        db.add(
            Asset(
                id=asset_id,
                library_id=world.library_id,
                sha256=asset_id.hex + "0" * 32,
                file_name="x.jpg",
                mime="image/jpeg",
                kind="photo",
                bytes=1,
            )
        )
        await db.commit()
    with pytest.raises(PermanentError, match="no stored original"):
        await world.run(asset_id)


class BusyDecoders(Decoders):
    """Other photos wait for the decoder all the time."""

    def waiting(self, priority: int) -> int:
        return 5


async def test_while_photos_wait_the_preview_is_left_to_a_job_of_its_own(world: World) -> None:
    busy = Limits(BusyDecoders(2))
    asset_id = await world.add(ik.oriented_jpeg(1))
    await world.run(asset_id, limits=busy)
    thumbs = await world.derivatives(asset_id)
    assert set(thumbs) == {"thumb256", "thumb_s", "thumb_m"}
    assert (await world.asset(asset_id)).preview_status == "ready"
    async with world.sm() as db:
        job = (await db.scalars(select(Job).where(Job.stage == STAGE_PREVIEW))).one()
    assert job.asset_id == asset_id and job.status == "queued"
    assert job.priority == queue.PRIORITY_PREVIEW

    await world.run(asset_id, stage=STAGE_PREVIEW, limits=busy)
    both = await world.derivatives(asset_id)
    assert set(both) == {"thumb256", "thumb_s", "thumb_m", "preview2048"}
    assert {r: both[r].id for r in thumbs} == {r: thumbs[r].id for r in thumbs}  # left alone


class ThirdPutFails(MemoryStore):
    puts = 0

    async def put(self, *args: Any, **kwargs: Any) -> Any:
        self.puts += 1
        if self.puts == 3:
            raise ConnectionError("bucket gone")
        return await super().put(*args, **kwargs)


async def test_a_job_that_does_not_commit_takes_its_new_files_back(world: World) -> None:
    asset_id = await world.add(ik.oriented_jpeg(1))
    await world.run(asset_id)
    before, rows = set(world.store._objects), await world.derivatives(asset_id)
    broken = ThirdPutFails()
    broken._objects = world.store._objects
    world.store = broken
    with pytest.raises(ConnectionError):
        await world.run(asset_id)
    assert set(world.store._objects) == before
    after = await world.derivatives(asset_id)
    assert {r: o.id for r, o in after.items()} == {r: o.id for r, o in rows.items()}
