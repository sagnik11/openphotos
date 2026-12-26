"""The ``video`` stage end to end: an encrypted video in a MemoryStore, a real session, the real
ffmpeg, ffprobe and decoder children. Needs Postgres and ffmpeg (skipped without either; CI
requires both)."""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import pyvips
import videokit as vk
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, AssetVideo, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs.limits import Limits
from openphotos.jobs.queue import PRIORITY_VIDEO, ClaimedJob
from openphotos.jobs.registry import JobContext, PermanentError, load_handlers
from openphotos.jobs.stages import STAGE_VIDEO
from openphotos.jobs.video import VIDEO_VERSION, video
from openphotos.keys.keyring import Keyring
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
    scratch: Path

    def settings(self, **over: Any) -> Settings:
        base = Settings(log_format="console", scratch_dir=self.scratch)
        return base.model_copy(update=over)

    async def add(
        self, data: bytes, *, name: str = "clip.mp4", mime: str = "video/mp4"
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
                    mime=mime,
                    kind="video",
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
        limits: Limits | None = None,
    ) -> None:
        job = ClaimedJob(
            id=uuid7(),
            library_id=self.library_id,
            asset_id=asset_id,
            stage=STAGE_VIDEO,
            payload={},
            priority=PRIORITY_VIDEO,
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
                settings=settings or self.settings(),
                keyring=cast(Keyring, FakeKeyring(self.kek)),
                log=logging.LoggerAdapter(logging.getLogger("test"), {}),
                _store=lambda: self.store,
                limits=limits or Limits(),
            )
            await video(ctx)
            await db.commit()

    async def asset(self, asset_id: uuid.UUID) -> Asset:
        async with self.sm() as db:
            return (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()

    async def facts(self, asset_id: uuid.UUID) -> AssetVideo:
        async with self.sm() as db:
            return (
                await db.execute(select(AssetVideo).where(AssetVideo.asset_id == asset_id))
            ).scalar_one()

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

    def leftovers(self) -> list[Path]:
        return list(self.scratch.glob("job-*")) if self.scratch.exists() else []


@pytest.fixture(scope="module")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    vk.require_ffmpeg()
    return vk.standard(tmp_path_factory.mktemp("job-clips"))


@pytest.fixture
def world(sessionmaker: SM, library_id: uuid.UUID, tmp_path: Path) -> World:
    vk.require_ffmpeg()
    kek = Kek(KekKind.LIBRARY, library_id, 1, bytes(range(32)))
    return World(sessionmaker, library_id, MemoryStore(), kek, tmp_path / "scratch")


def test_stage_is_registered_with_one_slot_and_a_long_lease() -> None:
    spec = load_handlers()[STAGE_VIDEO]
    assert spec.version == VIDEO_VERSION
    assert spec.concurrency == 1  # at most one transcode at a time per worker
    assert spec.lease.total_seconds() >= 2 * 3600


async def test_a_video_becomes_a_poster_thumbnails_and_an_encrypted_proxy(
    world: World, clips: dict[str, Path], tmp_path: Path
) -> None:
    asset_id = await world.add(clips["rotated"].read_bytes())
    await world.run(asset_id)

    asset = await world.asset(asset_id)
    assert (asset.width, asset.height) == (240, 320)  # rotation applied
    assert asset.duration_ms is not None and 1800 <= asset.duration_ms <= 2400
    assert (asset.video_codec, asset.has_audio) == ("h264", True)
    assert (asset.preview_status, asset.preview_error) == ("ready", None)
    assert asset.thumbhash is not None and asset.phash is not None
    assert asset.dominant_color is not None and len(asset.dominant_color) == 3

    facts = await world.facts(asset_id)
    assert facts.proxy_status == "ready" and facts.proxy_reason is None
    assert facts.audio_codec == "aac" and facts.rotation in (90, 270) and not facts.hdr
    assert facts.fps is not None and 14 <= facts.fps <= 16

    derived = await world.derivatives(asset_id)
    assert set(derived) == {"thumb256", "thumb_s", "thumb_m", "poster", "preview2048", "video720"}
    for row in derived.values():
        assert row.key.startswith("d/") and len(row.crypto_header) == 108
        raw = b"".join([c async for c in await world.store.get(row.key)])
        assert b"ftyp" not in raw[:64] and b"WEBP" not in raw[:64]  # ciphertext in the bucket

    for role, size in (("thumb256", (192, 256)), ("poster", (240, 320))):
        image = pyvips.Image.new_from_buffer(await world.read(derived[role]), "")
        assert image.get("vips-loader") == "webpload_buffer"
        assert (image.width, image.height) == size  # upright

    proxy = tmp_path / "proxy.mp4"
    proxy.write_bytes(await world.read(derived["video720"]))  # decrypts to a valid MP4
    doc = vk.ffprobe(proxy)
    v, a = vk.stream(doc, "video"), vk.stream(doc, "audio")
    assert v and a and (v["codec_name"], v["pix_fmt"]) == ("h264", "yuv420p")
    assert (v["width"], v["height"]) == (240, 320)
    assert a["codec_name"] == "aac"
    assert world.leftovers() == []  # nothing decrypted stays behind


async def test_the_proxy_has_no_gps_or_title(
    world: World, clips: dict[str, Path], tmp_path: Path
) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    await world.run(asset_id)
    derived = await world.derivatives(asset_id)
    for role in ("video720", "poster", "thumb256"):
        plain = await world.read(derived[role])
        assert b"CANARY-TITLE-4711" not in plain and b"+12.3456" not in plain, role
    assert not {b"EXIF", b"XMP ", b"ICCP"} & set(_webp_chunks(await world.read(derived["poster"])))


def _webp_chunks(data: bytes) -> list[bytes]:
    out, pos = [], 12
    while pos + 8 <= len(data):
        out.append(data[pos : pos + 4])
        pos += 8 + int.from_bytes(data[pos + 4 : pos + 8], "little") + (data[pos + 4] & 1)
    return out


async def test_rerun_replaces_everything_and_deletes_the_old_objects(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    await world.run(asset_id)
    first = await world.derivatives(asset_id)
    await world.run(asset_id)
    second = await world.derivatives(asset_id)
    assert (
        set(second)
        == set(first)
        == {"thumb256", "thumb_s", "thumb_m", "poster", "preview2048", "video720"}
    )
    for role in second:
        assert second[role].id != first[role].id
        assert await world.store.head(first[role].key) is None
        assert await world.store.head(second[role].key) is not None
    async with world.sm() as db:
        assert len((await db.execute(select(StoredObject))).scalars().all()) == 7
        assert len((await db.execute(select(AssetVideo))).scalars().all()) == 1
    assert (await world.facts(asset_id)).proxy_status == "ready"


async def test_an_mp4_that_already_plays_is_not_transcoded(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["faststart"].read_bytes())
    await world.run(asset_id)
    facts = await world.facts(asset_id)
    assert (facts.proxy_status, facts.proxy_reason) == ("direct", "browser_playable")
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "poster",
        "preview2048",
    }
    assert (await world.asset(asset_id)).preview_status == "ready"


async def test_an_old_proxy_is_dropped_when_the_original_now_plays_directly(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["faststart"].read_bytes())
    off_threshold = world.settings(video_direct_max_kbps=1)  # too fast for "direct": transcode
    await world.run(asset_id, off_threshold)
    assert "video720" in await world.derivatives(asset_id)
    await world.run(asset_id)
    assert "video720" not in await world.derivatives(asset_id)
    assert (await world.facts(asset_id)).proxy_status == "direct"


async def test_switching_the_proxy_off_keeps_poster_and_probe(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    await world.run(asset_id, world.settings(video_proxy="off"))
    facts = await world.facts(asset_id)
    assert (facts.proxy_status, facts.proxy_reason) == ("off", "disabled")
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "poster",
        "preview2048",
    }
    assert (await world.asset(asset_id)).duration_ms is not None


async def test_a_video_over_the_duration_limit_keeps_its_poster_but_gets_no_proxy(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["long"].read_bytes())
    await world.run(asset_id, world.settings(video_max_duration_seconds=60))
    facts = await world.facts(asset_id)
    assert (facts.proxy_status, facts.proxy_reason) == ("skipped", "duration")
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "poster",
        "preview2048",
    }
    assert (await world.asset(asset_id)).preview_status == "ready"


async def _assert_stored_only(world: World, asset_id: uuid.UUID) -> None:
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("unsupported", "too_large")
    facts = await world.facts(asset_id)
    assert (facts.proxy_status, facts.proxy_reason) == ("skipped", "size")  # the original plays
    assert await world.derivatives(asset_id) == {}
    assert world.leftovers() == []


async def test_a_video_over_the_size_limit_is_stored_with_a_reason_and_no_failure(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    await world.run(asset_id, world.settings(video_max_original_bytes=100))
    await _assert_stored_only(world, asset_id)


async def test_a_video_that_can_never_fit_the_scratch_disk_is_not_downloaded(
    world: World, clips: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    monkeypatch.setattr("openphotos.jobs.video.capacity", lambda _settings: 1024 * 1024)

    async def never(*_args: object, **_kwargs: object) -> None:
        pytest.fail("it must not be written to the disk")

    monkeypatch.setattr("openphotos.jobs.video.write_stream", never)
    await world.run(asset_id)
    await _assert_stored_only(world, asset_id)


async def test_a_video_that_fits_without_a_proxy_gets_its_poster_only(
    world: World, clips: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = clips["long"].read_bytes()
    asset_id = await world.add(data)
    room = 64 * 1024 * 1024 + len(data) + len(data) // 2
    monkeypatch.setattr("openphotos.jobs.video.capacity", lambda _settings: room)
    await world.run(asset_id)
    asset, facts = await world.asset(asset_id), await world.facts(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("ready", None)
    assert (facts.proxy_status, facts.proxy_reason) == ("skipped", "size")
    assert "poster" in await world.derivatives(asset_id)
    assert "video720" not in await world.derivatives(asset_id)
    assert world.leftovers() == []


async def test_a_video_claims_no_scratch_space_while_it_waits_for_its_turn(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["faststart"].read_bytes())
    limits = Limits()
    async with limits.decoders.slot(0):
        running = asyncio.create_task(world.run(asset_id, limits=limits))
        for _ in range(3000):
            if limits.decoders.waiting(PRIORITY_VIDEO) or running.done():
                break
            await asyncio.sleep(0.01)
        assert limits.decoders.waiting(PRIORITY_VIDEO) == 1
        assert not running.done()
        assert not list(world.scratch.glob("job-*"))  # large photos can use it meanwhile
    await running
    assert (await world.asset(asset_id)).preview_status == "ready"


async def test_no_audio_matroska_and_variable_frame_rate(
    world: World, clips: dict[str, Path], tmp_path: Path
) -> None:
    quiet = await world.add(clips["noaudio"].read_bytes())
    await world.run(quiet)
    assert (await world.asset(quiet)).has_audio is False
    proxy = tmp_path / "q.mp4"
    proxy.write_bytes(await world.read((await world.derivatives(quiet))["video720"]))
    assert vk.stream(vk.ffprobe(proxy), "audio") is None

    mkv = await world.add(clips["mkv"].read_bytes(), name="clip.mkv", mime="video/x-matroska")
    await world.run(mkv)
    assert (await world.facts(mkv)).proxy_status == "ready"

    vfr = await world.add(clips["vfr"].read_bytes())
    await world.run(vfr)
    assert (await world.facts(vfr)).fps_variable is True


async def test_an_iphone_video_with_spatial_sound_can_be_played(
    world: World, tmp_path: Path
) -> None:
    (tmp_path / "src").mkdir()
    asset_id = await world.add(vk.spatial(tmp_path / "src").read_bytes())
    await world.run(asset_id)
    facts = await world.facts(asset_id)
    assert (facts.proxy_status, facts.audio_codec) == ("ready", "aac")
    assert (await world.asset(asset_id)).has_audio is True
    out = tmp_path / "out.mp4"
    out.write_bytes(await world.read((await world.derivatives(asset_id))["video720"]))
    assert vk.stream(vk.ffprobe(out), "audio")


async def test_hevc_is_transcoded_to_h264(world: World, tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    hevc = vk.hevc(tmp_path / "src")
    if hevc is None:
        pytest.skip("this ffmpeg has no HEVC encoder")
    asset_id = await world.add(hevc.read_bytes())
    await world.run(asset_id)
    assert (await world.asset(asset_id)).video_codec == "hevc"
    out = tmp_path / "out.mp4"
    out.write_bytes(await world.read((await world.derivatives(asset_id))["video720"]))
    v = vk.stream(vk.ffprobe(out), "video")
    assert v and v["codec_name"] == "h264"


async def test_an_hdr_video_is_flagged_and_gets_an_sdr_proxy(world: World, tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    ten = vk.hdr(tmp_path / "src")
    if ten is None:
        pytest.skip("this ffmpeg cannot encode 10-bit H.264")
    asset_id = await world.add(ten.read_bytes())
    await world.run(asset_id)
    assert (await world.facts(asset_id)).hdr is True
    out = tmp_path / "out.mp4"
    out.write_bytes(await world.read((await world.derivatives(asset_id))["video720"]))
    v = vk.stream(vk.ffprobe(out), "video")
    assert v and v["pix_fmt"] == "yuv420p" and v.get("color_transfer") != "smpte2084"


async def test_a_truncated_file_fails_permanently_with_a_reason(
    world: World, clips: dict[str, Path]
) -> None:
    whole = clips["plain"].read_bytes()
    asset_id = await world.add(whole[: len(whole) // 2])
    with pytest.raises(PermanentError, match="corrupt"):
        await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("failed", "corrupt")
    assert await world.derivatives(asset_id) == {}
    assert world.leftovers() == []


async def test_a_playlist_posing_as_a_video_is_refused_without_ffmpeg_or_network(
    world: World,
) -> None:
    hls = b"#EXTM3U\n#EXTINF:10,\nhttp://127.0.0.1:9/segment.ts\n#EXT-X-ENDLIST\n"
    asset_id = await world.add(hls, name="evil.mp4")
    with pytest.raises(PermanentError, match="unsupported"):
        await world.run(asset_id)
    assert (await world.asset(asset_id)).preview_error == "unsupported"
    assert world.leftovers() == []


async def test_mxf_and_mpeg_videos_get_a_poster_and_a_proxy(world: World, tmp_path: Path) -> None:
    clips = vk.camcorder(tmp_path)
    types = {"mxf": "video/mxf", "mpg": "video/mpeg", "mts": "video/mp2t"}
    for name, mime in types.items():
        asset_id = await world.add(clips[name].read_bytes(), name=f"C0001.{name}", mime=mime)
        await world.run(asset_id)
        asset, facts = await world.asset(asset_id), await world.facts(asset_id)
        assert (asset.preview_status, asset.preview_error) == ("ready", None), name
        assert (asset.width, asset.height, asset.video_codec) == (320, 240, "mpeg2video"), name
        assert asset.has_audio and asset.duration_ms and 1500 < asset.duration_ms < 2500, name
        assert facts.proxy_status == "ready", name
        assert {"thumb256", "poster", "video720"} <= set(await world.derivatives(asset_id)), name


async def test_another_name_does_not_open_these_containers(world: World, tmp_path: Path) -> None:
    clips = vk.camcorder(tmp_path)
    for name in ("mxf", "mpg"):
        asset_id = await world.add(clips[name].read_bytes(), name="clip.mp4", mime="video/mp4")
        with pytest.raises(PermanentError, match="unsupported"):
            await world.run(asset_id)
        assert (await world.asset(asset_id)).preview_status == "failed"


async def _assert_no_preview_for_the_format(world: World, asset_id: uuid.UUID) -> None:
    asset, facts = await world.asset(asset_id), await world.facts(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("unsupported", "format")
    assert (facts.proxy_status, facts.proxy_reason) == ("skipped", "format")
    assert await world.derivatives(asset_id) == {}
    assert world.leftovers() == []


async def test_a_codec_without_a_decoder_is_stored_flagged_and_succeeds(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(
        vk.without_decoder(clips["plain"]), name="A001.mov", mime="video/quicktime"
    )
    await world.run(asset_id)  # no exception: the job is done, not dead
    await _assert_no_preview_for_the_format(world, asset_id)
    asset = await world.asset(asset_id)  # what the container says is kept
    assert (asset.width, asset.height, asset.video_codec) == (320, 240, None)
    assert asset.duration_ms and 1500 < asset.duration_ms < 2500


@pytest.mark.parametrize(
    ("name", "mime", "head"),
    [
        ("A001_C001.R3D", "video/x-r3d", b"\x00\x00\x01\x00RED2"),
        ("A001.braw", "video/x-braw", b"\x00\x00\x00\x08wide\x00\x00\x10\x00mdat"),
        ("A001.crm", "video/x-canon-crm", b"\x00\x00\x00\x18ftypcrx \x00\x00\x00\x01"),
        ("DSC_0001.NEV", "video/x-nikon-nev", b"\x00\x00\x00\x18ftypniko\x00\x00\x00\x00"),
    ],
)
async def test_cinema_raw_is_kept_without_being_downloaded(
    world: World, monkeypatch: pytest.MonkeyPatch, name: str, mime: str, head: bytes
) -> None:
    async def never(*_args: object, **_kwargs: object) -> None:
        pytest.fail("only its first bytes are needed")

    monkeypatch.setattr("openphotos.jobs.video.write_stream", never)
    monkeypatch.setattr(EncryptedStore, "get", never)
    asset_id = await world.add(head + bytes(300_000), name=name, mime=mime)
    await world.run(asset_id)
    await _assert_no_preview_for_the_format(world, asset_id)


async def test_cinema_raw_is_checked_by_its_content_too(world: World) -> None:
    asset_id = await world.add(b"<html>not a film</html>", name="a.r3d", mime="video/x-r3d")
    with pytest.raises(PermanentError, match="unsupported"):
        await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("failed", "unsupported")


async def test_a_proxy_that_cannot_be_made_keeps_the_poster_and_says_why(
    world: World, clips: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphotos.media import ffmpeg as ff

    real = ff.run_tool

    async def failing(argv: Any, **kw: Any) -> ff.ToolResult:
        if "proxy.mp4" in list(argv):
            raise ff.ToolError("timeout", "ffmpeg did not finish in 1 s")
        return await real(argv, **kw)

    monkeypatch.setattr(ff, "run_tool", failing)
    asset_id = await world.add(clips["plain"].read_bytes())
    with pytest.raises(PermanentError, match="timeout"):
        await world.run(asset_id)
    facts = await world.facts(asset_id)
    assert (facts.proxy_status, facts.proxy_reason) == ("failed", "timeout")
    assert (await world.asset(asset_id)).preview_status == "ready"
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "poster",
        "preview2048",
    }
    assert world.leftovers() == []


async def test_a_missing_ffmpeg_retries_instead_of_marking_the_file(
    world: World, clips: dict[str, Path]
) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    with pytest.raises(RuntimeError, match="not installed"):
        await world.run(asset_id, world.settings(ffmpeg_path="no-such-ffmpeg"))
    assert (await world.asset(asset_id)).preview_status is None


async def test_lazy_previews_still_give_a_poster(world: World, clips: dict[str, Path]) -> None:
    asset_id = await world.add(clips["plain"].read_bytes())
    await world.run(asset_id, world.settings(previews="lazy"))
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "poster",
        "video720",
    }
