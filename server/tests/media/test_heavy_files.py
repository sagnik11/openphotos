"""Very large originals (60 to 400 MP, 300 MB and more): generated on the fly, never committed.

The decoder must stay inside its memory limit however many pixels a file has: libvips decodes
JPEGs with DCT shrink-on-load and everything else sequentially, and a big original is opened by
path from scratch space instead of being read into memory. ``RLIMIT_AS`` is enforced on Linux (CI),
so a decoder that loaded the pixels would be killed there; on Windows the limit is a no-op and
these tests only check the results.
"""

import time
from pathlib import Path

import imagekit as ik
import pytest
import pyvips

from openphotos.media import derive
from openphotos.media.sandbox import SandboxError, SandboxLimits, decode

pytestmark = pytest.mark.anyio
GIB = 1024**3


def wave(width: int, height: int) -> pyvips.Image:
    """A smooth picture built lazily: nothing is held in memory until it is written."""
    base = (pyvips.Image.xyz(width, height)[0] * 0.01).sin() * 100 + 128
    return base.bandjoin([base * 0.7, base * 0.4]).cast("uchar").copy(interpretation="srgb")


async def test_a_250_megapixel_jpeg_decodes_within_two_gib(tmp_path: Path) -> None:
    path = tmp_path / "huge.jpg"
    wave(20000, 12500).jpegsave(str(path), Q=80)  # 250 MP, over the old 200 MP limit
    limits = SandboxLimits(timeout=120, memory_bytes=2 * GIB, max_pixels=500_000_000)
    started = time.monotonic()
    outcome = await decode(None, limits, path=str(path))
    elapsed = time.monotonic() - started
    derived = outcome.derived
    assert (derived.width, derived.height) == (20000, 12500)
    assert derived.preview_size is not None and max(derived.preview_size) == derive.PREVIEW_SIZE
    assert elapsed < 60  # shrink-on-load: seconds, not minutes


async def test_the_same_jpeg_from_memory_gives_the_same_derivatives(tmp_path: Path) -> None:
    image = wave(4000, 3000)
    path = tmp_path / "a.jpg"
    image.jpegsave(str(path), Q=80)
    limits = SandboxLimits(timeout=60, memory_bytes=2 * GIB, max_pixels=500_000_000)
    from_path = (await decode(None, limits, path=str(path))).derived
    from_memory = (await decode(path.read_bytes(), limits)).derived
    assert from_path.thumb == from_memory.thumb
    assert from_path.preview == from_memory.preview
    assert from_path.phash == from_memory.phash


async def test_a_300_megabyte_tiff_decodes_by_path_within_the_limit(tmp_path: Path) -> None:
    path = tmp_path / "scan.tif"
    wave(10000, 10000).tiffsave(str(path))  # 8-bit RGB, uncompressed: 300 MB
    size = path.stat().st_size
    assert size >= 300 * 1000 * 1000
    # The file is mapped by libvips, so the limit grows with it (what the job does).
    limits = SandboxLimits(timeout=120, memory_bytes=1 * GIB + size, max_pixels=500_000_000)
    outcome = await decode(None, limits, path=str(path))
    assert (outcome.derived.width, outcome.derived.height) == (10000, 10000)
    assert outcome.derived.thumb_size == (256, 256)


async def test_a_16_bit_tiff_export_is_converted(tmp_path: Path) -> None:
    path = tmp_path / "export16.tif"
    (wave(3000, 2000).cast("ushort") * 257).copy(interpretation="rgb16").tiffsave(str(path))
    limits = SandboxLimits(timeout=60, memory_bytes=2 * GIB, max_pixels=500_000_000)
    derived = (await decode(None, limits, path=str(path))).derived
    assert (derived.width, derived.height) == (3000, 2000)


async def test_declared_pixels_over_the_limit_are_refused_before_any_decoding() -> None:
    bomb = ik.bomb_png(30000, 30000)  # 900 MP declared, a kilobyte of data
    limits = SandboxLimits(timeout=30, memory_bytes=1 * GIB)  # default limit: 500 MP
    with pytest.raises(SandboxError) as err:
        await decode(bomb, limits)
    assert err.value.code == "pixel_limit"


def test_the_default_limits_allow_big_cameras_and_pixel_shift() -> None:
    assert SandboxLimits().max_pixels == 500_000_000  # 400 MP pixel-shift composites fit
    from openphotos.config import Settings

    settings = Settings(log_format="console")
    assert settings.decode_max_pixels == 500_000_000
    assert settings.decode_max_original_bytes == 256 * 1024 * 1024
    assert settings.decode_max_scratch_bytes >= 2 * GIB  # a 2 GB TIFF export
