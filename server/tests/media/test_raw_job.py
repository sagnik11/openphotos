"""The ``thumb`` stage for RAW files and for originals too big to hold in memory (OP-027).

Skipped without Postgres (run in CI). The decoder child is the real sandboxed process.
"""

import contextlib
import uuid
from pathlib import Path
from typing import Any

import imagekit as ik
import pytest
import pyvips
import rawkit
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_thumb_job import World

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.store import EncryptedStore
from openphotos.jobs import thumbs
from openphotos.jobs.registry import PermanentError
from openphotos.media.sandbox import SandboxError
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]


@pytest.fixture
def world(sessionmaker: SM, library_id: uuid.UUID) -> World:
    kek = Kek(KekKind.LIBRARY, library_id, 1, bytes(range(32)))
    return World(sessionmaker, library_id, MemoryStore(), kek)


def _with(**values: Any) -> Settings:
    return Settings(log_format="console").model_copy(update=values)


def _leftovers(root: Path) -> list[str]:
    return [p.name for p in root.glob("job-*")]  # noqa: ASYNC240 - a tiny local directory


def _forbid_whole_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the whole original was read")

    monkeypatch.setattr(EncryptedStore, "get", refuse)


async def test_a_raw_with_a_big_embedded_jpeg_is_read_by_ranges_only(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = rawkit.make_nef(rawkit.jpeg_of(2000, 1333), orientation=1, pad=8 * 1024 * 1024)
    asset_id = await world.add(data, name="DSC_0001.NEF", raw=True)
    _forbid_whole_reads(monkeypatch)  # the preview comes from get_range alone
    await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_source) == ("ready", "embedded")
    assert (asset.width, asset.height) == (6048, 4024)
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "preview2048",
    }


async def test_the_raw_original_is_not_touched(world: World) -> None:
    data = rawkit.make_nef(rawkit.jpeg_of(1800, 1200))
    asset_id = await world.add(data, name="a.nef", raw=True)
    await world.run(asset_id)
    async with world.sm() as db:
        from sqlalchemy import select

        from openphotos.db.models import StoredObject

        original = (
            await db.execute(
                select(StoredObject).where(
                    StoredObject.asset_id == asset_id, StoredObject.role == "original"
                )
            )
        ).scalar_one()
    assert await world.read(original) == data  # byte for byte what was uploaded


async def test_a_raw_without_a_big_preview_is_developed(world: World) -> None:
    asset_id = await world.add(rawkit.make_dng(ik.stored_image(1)), name="a.dng", raw=True)
    await world.run(asset_id)
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_source) == ("ready", "demosaic")
    derived = await world.derivatives(asset_id)
    preview = pyvips.Image.new_from_buffer(await world.read(derived["preview2048"]), "")
    assert rawkit.dominant(ik.quadrant_colors(preview))["tl"] == "r"


async def test_a_raw_marked_by_the_upload_payload_alone_is_handled_as_raw(world: World) -> None:
    asset_id = await world.add(rawkit.make_dng(ik.stored_image(1)), name="a.dng")
    await world.run(asset_id, raw=True)
    assert (await world.asset(asset_id)).preview_source == "demosaic"


async def test_an_ordinary_photo_records_the_image_source(world: World) -> None:
    asset_id = await world.add(ik.oriented_jpeg(1))
    await world.run(asset_id)
    assert (await world.asset(asset_id)).preview_source == "image"


async def test_an_undecodable_raw_is_stored_flagged_and_succeeds(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_supported(*args: Any, **kwargs: Any) -> Any:
        raise SandboxError("unsupported", "LibRaw does not support this file")

    monkeypatch.setattr(thumbs, "decode", not_supported)
    asset_id = await world.add(rawkit.make_nef(b"junk", thumb=b"junk"), name="a.nef", raw=True)
    await world.run(asset_id)  # no exception: nothing to retry
    asset = await world.asset(asset_id)
    assert (asset.preview_status, asset.preview_error) == ("unsupported", "raw_undecodable")
    assert asset.preview_source is None
    assert await world.derivatives(asset_id) == {}


async def test_a_truncated_raw_fails_permanently_with_a_reason(world: World) -> None:
    data = rawkit.make_dng(ik.stored_image(1), truncate=800)
    asset_id = await world.add(data, name="a.dng", raw=True)
    try:
        await world.run(asset_id)
    except PermanentError:
        asset = await world.asset(asset_id)
        assert asset.preview_status == "failed" and asset.preview_error in (
            "corrupt",
            "unsupported",
        )
    else:  # LibRaw judged the truncated file "unsupported": flagged, not failed
        assert (await world.asset(asset_id)).preview_error == "raw_undecodable"


async def test_a_hostile_raw_is_a_permanent_error_or_a_flag_never_a_crash(world: World) -> None:
    for body in (b"II*\x00" + b"\xff" * 64, b"FUJIFILMCCD-RAW" + bytes(120)):
        asset_id = await world.add(body, name="x.raf", raw=True)
        with contextlib.suppress(PermanentError):
            await world.run(asset_id)
        asset = await world.asset(asset_id)
        assert asset.preview_status in ("failed", "unsupported")


async def test_an_original_over_the_memory_cap_is_decoded_from_scratch(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = ik.with_orientation(ik.noise_picture(5, 3000, 4000), 6).jpegsave_buffer(Q=85)
    asset_id = await world.add(data)
    settings = _with(decode_max_original_bytes=len(data) - 1, scratch_dir=tmp_path)

    async def refuse(*args: Any, **kwargs: Any) -> bytes:
        raise AssertionError("the original was read into memory")

    monkeypatch.setattr(thumbs, "_read_original", refuse)
    await world.run(asset_id, settings)
    asset = await world.asset(asset_id)
    assert (asset.width, asset.height) == (4000, 3000)
    assert asset.preview_status == "ready"
    assert set(await world.derivatives(asset_id)) == {
        "thumb256",
        "thumb_s",
        "thumb_m",
        "preview2048",
    }
    assert _leftovers(tmp_path) == []  # the decrypted copy is gone


async def test_scratch_is_cleaned_up_when_the_decoder_fails(world: World, tmp_path: Path) -> None:
    asset_id = await world.add(b"not an image " * 1000)
    settings = _with(decode_max_original_bytes=100, scratch_dir=tmp_path)
    with pytest.raises(PermanentError):
        await world.run(asset_id, settings)
    assert _leftovers(tmp_path) == []


async def test_an_original_over_the_scratch_cap_is_too_large(world: World, tmp_path: Path) -> None:
    asset_id = await world.add(ik.oriented_jpeg(1))
    settings = _with(
        decode_max_original_bytes=100, decode_max_scratch_bytes=200, scratch_dir=tmp_path
    )
    with pytest.raises(PermanentError, match="too_large"):
        await world.run(asset_id, settings)
    assert (await world.asset(asset_id)).preview_error == "too_large"


async def test_a_big_raw_without_a_preview_is_developed_from_scratch(
    world: World, tmp_path: Path
) -> None:
    asset_id = await world.add(rawkit.make_dng(ik.stored_image(1)), name="a.dng", raw=True)
    settings = _with(decode_max_original_bytes=1000, scratch_dir=tmp_path)
    await world.run(asset_id, settings)
    assert (await world.asset(asset_id)).preview_source == "demosaic"
    assert _leftovers(tmp_path) == []
