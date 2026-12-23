"""The ``metadata`` stage end to end: an encrypted original in a MemoryStore, a real session.

Skipped without Postgres (run in CI).
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import mediakit as mk
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, AssetMetadata, Camera, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.metadata import metadata
from openphotos.jobs.queue import ClaimedJob
from openphotos.jobs.registry import JobContext, PermanentError, load_handlers
from openphotos.jobs.stages import STAGE_METADATA, STAGE_PLACE
from openphotos.keys.keyring import Keyring
from openphotos.places.gazetteer import PLACE_VERSION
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
        assert library_id == self.kek.owner_id and version == self.kek.version
        return self.kek


@dataclass
class World:
    sm: SM
    library_id: uuid.UUID
    store: MemoryStore
    kek: Kek

    async def add(
        self, data: bytes, *, name: str = "a.jpg", kind: str = "photo", source: str | None = None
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
                    bytes=len(data),
                    uploaded_at=UPLOADED,
                    taken_at_source=source,
                    taken_at_local=datetime(1999, 9, 9, 9, 9) if source else None,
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

    async def run(self, asset_id: uuid.UUID, **payload: Any) -> None:
        job = ClaimedJob(
            id=uuid7(),
            library_id=self.library_id,
            asset_id=asset_id,
            stage=STAGE_METADATA,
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
                settings=Settings(log_format="console"),
                keyring=cast(Keyring, FakeKeyring(self.kek)),
                log=logging.LoggerAdapter(logging.getLogger("test"), {}),
                _store=lambda: self.store,
            )
            try:
                await metadata(ctx)
                await db.commit()
            except BaseException:
                await db.rollback()
                await ctx.settle(committed=False)
                raise
            await ctx.settle(committed=True)

    async def asset(self, asset_id: uuid.UUID) -> Asset:
        async with self.sm() as db:
            return (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()


@pytest.fixture
def world(sessionmaker: SM, library_id: uuid.UUID) -> World:
    kek = Kek(KekKind.LIBRARY, library_id, 1, bytes(range(32)))
    return World(sessionmaker, library_id, MemoryStore(), kek)


def test_stage_is_registered() -> None:
    assert STAGE_METADATA == "metadata"
    assert STAGE_METADATA in load_handlers()


async def test_jpeg_fields_land_in_assets_and_asset_metadata(world: World) -> None:
    gps = mk.gps_ifd(15.4909, 73.8278, alt=12.5, direction=90)
    data = mk.jpeg(mk.full_exif(gps=gps), width=6000, height=4000)
    asset_id = await world.add(data)
    await world.run(asset_id)

    asset = await world.asset(asset_id)
    assert asset.taken_at_local == datetime(2023, 12, 24, 18, 15, 0, 250000)
    assert asset.tz_offset_min == 330
    assert asset.taken_at_utc == datetime(2023, 12, 24, 12, 45, 0, 250000, tzinfo=UTC)
    assert (asset.taken_at_source, asset.taken_at_confidence) == ("exif", "high")
    assert asset.orientation == 6
    assert (asset.width, asset.height) == (4000, 6000)
    assert asset.gps_lat == pytest.approx(15.4909, abs=1e-4)
    assert (asset.gps_source, asset.gps_alt) == ("exif", pytest.approx(12.5))

    async with world.sm() as db:
        meta = (await db.execute(select(AssetMetadata))).scalar_one()
        assert meta.parser_version
        assert (meta.iso, meta.lens) == (400, "AF-S NIKKOR 24-70mm f/2.8E ED VR")
        assert meta.exposure_time_s == pytest.approx(0.004)
        assert meta.gps_direction == pytest.approx(90)
        assert (meta.width, meta.height) == (6000, 4000)
        assert meta.raw["exif"]["IFD0"]["Make"] == "NIKON CORPORATION"
        assert "SERIAL123" not in str(meta.raw)
        camera = (await db.execute(select(Camera))).scalar_one()
        assert (camera.make, camera.model) == ("Nikon", "D850")
        assert asset.camera_id == camera.id


async def test_a_photo_with_a_position_gets_a_place_job(world: World) -> None:
    located = await world.add(mk.jpeg(mk.full_exif(gps=mk.gps_ifd(15.4909, 73.8278))), name="1.jpg")
    plain = await world.add(mk.jpeg(mk.full_exif()), name="2.jpg")
    for asset_id in (located, plain, located):  # a re-run queues it again, once
        await world.run(asset_id)
    async with world.sm() as db:
        (job,) = (await db.scalars(select(Job).where(Job.stage == STAGE_PLACE))).all()
    assert (job.asset_id, job.status) == (located, "queued")
    assert (job.model_version, job.priority) == (PLACE_VERSION, queue.PRIORITY_DERIVED)


async def test_cameras_are_shared_and_rerunning_is_idempotent(world: World) -> None:
    first = await world.add(mk.jpeg(mk.full_exif()), name="1.jpg")
    second = await world.add(mk.jpeg(mk.full_exif(original="2022:01:02 03:04:05")), name="2.jpg")
    await world.run(first)
    await world.run(second)
    await world.run(first)
    async with world.sm() as db:
        assert len((await db.execute(select(Camera))).scalars().all()) == 1
        assert len((await db.execute(select(AssetMetadata))).scalars().all()) == 2
    assert (await world.asset(first)).camera_id == (await world.asset(second)).camera_id


async def test_png_without_metadata_uses_the_file_name_then_the_client_mtime(world: World) -> None:
    named = await world.add(mk.png(), name="Screenshot_2023-12-24-18-15-00.png")
    await world.run(named)
    asset = await world.asset(named)
    assert (asset.taken_at_source, asset.taken_at_confidence) == ("filename", "medium")
    assert asset.taken_at_local == datetime(2023, 12, 24, 18, 15)
    assert asset.taken_at_utc is None

    plain = await world.add(mk.png(), name="holiday.png")
    mtime = (UPLOADED - timedelta(days=400)).isoformat()
    await world.run(plain, client_modified_at=mtime)
    asset = await world.asset(plain)
    assert asset.taken_at_source == "file-mtime"
    assert asset.taken_at_utc == UPLOADED - timedelta(days=400)

    none = await world.add(mk.png(), name="holiday2.png")
    await world.run(none, client_modified_at="1970-01-01T00:00:00Z")
    asset = await world.asset(none)
    assert (asset.taken_at_source, asset.taken_at_utc) == ("upload-time", UPLOADED)


@pytest.mark.parametrize("moov_at_end", [False, True])
async def test_mp4_video_fields(world: World, moov_at_end: bool) -> None:
    created = datetime(2023, 12, 24, 12, 45, tzinfo=UTC)
    data = mk.mp4(
        mk.moov(created, duration_s=9, rotation=90), moov_at_end=moov_at_end, mdat_size=200_000
    )
    asset_id = await world.add(data, name="clip.mp4", kind="video")
    await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert asset.taken_at_source == "video-meta"
    assert asset.taken_at_utc == created
    assert asset.tz_offset_min is None
    assert (asset.duration_ms, asset.video_codec, asset.has_audio) == (9000, "h264", True)
    assert (asset.width, asset.height) == (1080, 1920)


async def test_a_user_edited_date_is_kept(world: World) -> None:
    asset_id = await world.add(mk.jpeg(mk.full_exif()), source="user")
    await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.taken_at_source, asset.taken_at_local) == ("user", datetime(1999, 9, 9, 9, 9))
    assert asset.orientation == 6  # other fields still update
    # What the file says now is what "Revert to original" restores (OP-042).
    assert asset.taken_at_original is not None
    assert asset.taken_at_original["local"].startswith("2023-12-24T18:15:00")
    assert (asset.taken_at_original["source"], asset.taken_at_original["tzOffsetMin"]) == (
        "exif",
        330,
    )


async def test_bogus_exif_date_falls_back(world: World) -> None:
    blob = mk.tiff({0x010F: mk.ascii_("Acme")}, {0x9003: mk.ascii_("2000:01:01 00:00:12")})
    asset_id = await world.add(mk.jpeg(blob), name="IMG_20190102_030405.jpg")
    await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert asset.taken_at_source == "filename"
    assert asset.taken_at_local == datetime(2019, 1, 2, 3, 4, 5)


async def test_unparseable_file_records_the_fallback_date_then_fails_permanently(
    world: World,
) -> None:
    asset_id = await world.add(b"definitely not an image" * 10, name="broken.jpg")
    with pytest.raises(PermanentError):
        await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.taken_at_source, asset.taken_at_utc) == ("upload-time", UPLOADED)
    assert asset.taken_at_confidence == "low"


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("00001.MTS", b"".join(bytes(4) + b"\x47" + bytes(187) for _ in range(5))),
        ("C0001.MXF", bytes.fromhex("060e2b34020501010d01020101020400") + bytes(200)),
        ("A001.R3D", bytes(4) + b"RED2" + bytes(200)),
        ("MOV001.MPG", b"\x00\x00\x01\xba" + bytes(200)),
    ],
)
async def test_a_format_without_a_metadata_reader_gets_the_fallback_date_and_succeeds(
    world: World, name: str, data: bytes
) -> None:
    asset_id = await world.add(data, name=name, kind="video")
    await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.taken_at_source, asset.taken_at_utc) == ("upload-time", UPLOADED)


async def test_hostile_exif_does_not_fail_the_job(world: World) -> None:
    good = mk.jpeg(mk.full_exif())
    corrupt = bytearray(good)
    for i in range(30, 120):
        corrupt[i] = 0xFF
    asset_id = await world.add(bytes(corrupt), name="IMG_20230102_030405.jpg")
    await world.run(asset_id)  # recognized as JPEG: succeeds with whatever could be read
    assert (await world.asset(asset_id)).taken_at_local is not None


async def test_missing_asset_or_original_is_permanent(world: World) -> None:
    with pytest.raises(PermanentError):
        await world.run(uuid7())
    async with world.sm() as db:
        asset_id = uuid7()
        db.add(
            Asset(
                id=asset_id,
                library_id=world.library_id,
                sha256=uuid7().hex + uuid7().hex,
                file_name="x.jpg",
                mime="image/jpeg",
                kind="photo",
                bytes=1,
            )
        )
        await db.commit()
    with pytest.raises(PermanentError):
        await world.run(asset_id)


async def test_a_location_the_user_set_or_removed_is_kept(world: World) -> None:
    located = await world.add(mk.jpeg(mk.full_exif(gps=mk.gps_ifd(15.4909, 73.8278))), name="1.jpg")
    plain = await world.add(mk.jpeg(mk.full_exif()), name="2.jpg")

    async def originals() -> dict[uuid.UUID, Any]:
        async with world.sm() as db:
            rows = await db.execute(select(AssetMetadata.asset_id, AssetMetadata.gps_original))
            return dict(rows.tuples().all())

    await world.run(located)
    await world.run(plain)
    before = await originals()
    assert before[located]["lat"] == pytest.approx(15.4909, abs=1e-4)
    assert before[plain] is None
    for position in ((48.8584, 2.2945), (None, None)):
        async with world.sm() as db:
            values = {"gps_lat": position[0], "gps_lon": position[1], "gps_source": "user"}
            await db.execute(update(Asset).values(**values))
            await db.commit()
        for asset_id in (located, plain):  # a re-run, as after a parser update
            await world.run(asset_id)
            asset = await world.asset(asset_id)
            assert (asset.gps_lat, asset.gps_lon, asset.gps_source) == (*position, "user")
        assert await originals() == before  # what "Reset to original" restores
