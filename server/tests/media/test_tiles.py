"""Deep-zoom tiles from the real decoder child (OP-039): geometry against ``media.pyramid``,
orientation, colour, metadata, RAW sources, failures and the memory limit. No database.

The memory test makes a 12000 x 8000 (96 MP) picture; ``RLIMIT_AS`` is enforced on Linux (CI),
so a child that held more than its limit would be killed there.
"""

import sys
import time
import warnings
from collections.abc import AsyncIterator
from pathlib import Path

import imagekit as ik
import mediakit as mk
import pytest
import pyvips
import rawkit as rk

from openphotos.media.pyramid import Pyramid, level_size, scale_exponent
from openphotos.media.sandbox import SandboxError, SandboxLimits, TileHeader, make_tiles
from openphotos.media.tiles import TileParams

pytestmark = pytest.mark.anyio
GIB = 1024**3
LIMITS = SandboxLimits(timeout=120, memory_bytes=8 * GIB, max_pixels=500_000_000)


async def collect(header: TileHeader, body: AsyncIterator[bytes]) -> bytes:
    data = bytearray()
    async for piece in body:
        data += piece
    assert len(data) == header.total
    return bytes(data)


def split(header: TileHeader, pack: bytes) -> list[bytes]:
    out, at = [], 0
    for n in header.lengths:
        out.append(pack[at : at + n])
        at += n
    return out


async def tiles_of(
    data: bytes | None,
    *,
    params: TileParams | None = None,
    limits: SandboxLimits = LIMITS,
    mode: str = "image",
    path: str | None = None,
) -> tuple[TileHeader, list[bytes]]:
    header, pack = await make_tiles(
        data, limits, params or TileParams(), collect, mode=mode, path=path
    )
    return header, split(header, pack)


def picture(data: bytes) -> pyvips.Image:
    return pyvips.Image.new_from_buffer(data, "")


@pytest.mark.parametrize(("w", "h"), [(1500, 1000), (700, 2600), (3000, 520)])
async def test_every_tile_is_where_the_pyramid_says(w: int, h: int) -> None:
    source = ik.noise_picture(4, w, h).jpegsave_buffer(Q=90)
    header, tiles = await tiles_of(source)
    assert (header.width, header.height, header.source) == (w, h, "image")
    assert (header.tile_size, header.overlap, header.format) == (512, 1, "webp")
    pyramid = Pyramid(w, h)
    assert len(tiles) == pyramid.count
    for blob, (level, x, y) in zip(tiles, pyramid.tiles(), strict=True):
        assert blob[:4] == b"RIFF" and blob[8:12] == b"WEBP"
        _, _, tw, th = pyramid.tile_rect(level, x, y)
        image = picture(blob)
        assert (image.width, image.height) == (tw, th), (level, x, y)


async def test_tiles_show_the_picture_and_its_colours() -> None:
    """The one-tile level is the whole picture, downscaled: the quadrant colours survive."""
    big = ik.stored_image(1).resize(20)  # the four-colour test card, at 1800 x 1200
    header, tiles = await tiles_of(big.jpegsave_buffer(Q=95))
    smallest = picture(tiles[0])
    assert (smallest.width, smallest.height) == level_size(header.width, header.height, 1)
    assert rk.quadrants_ok(smallest)


@pytest.mark.parametrize("o", [2, 3, 6, 8])
async def test_orientation_is_applied(o: int) -> None:
    stored = ik.stored_image(o).resize(30, kernel="nearest")  # displays as 1440 x 960
    source = ik.with_orientation(stored, o).jpegsave_buffer(Q=95)
    header, tiles = await tiles_of(source)
    assert (header.width, header.height) == (ik.DISPLAY_W * 30, ik.DISPLAY_H * 30)
    assert rk.quadrants_ok(picture(tiles[0]))


async def test_tiles_carry_no_metadata() -> None:
    exif = mk.full_exif(gps=mk.gps_ifd(15.4909, 73.8278, alt=12.5))
    jpeg = ik.noise_picture(2, 1200, 800).jpegsave_buffer(Q=90, profile="srgb")
    _, tiles = await tiles_of(ik.jpeg_with_app1(jpeg, exif))
    for blob in tiles:
        assert not {b"EXIF", b"XMP ", b"ICCP"} & set(ik.webp_chunks(blob))
        assert b"NIKON" not in blob and b"Exif" not in blob


async def test_16_bit_grey_and_alpha_inputs_become_8_bit_srgb() -> None:
    deep = (ik.stored_image(1).resize(12) * 257).cast("ushort").copy(interpretation="rgb16")
    _, tiles = await tiles_of(deep.tiffsave_buffer())
    assert rk.quadrants_ok(picture(tiles[0]))
    grey = ik.gradient(1100, 600)[0].copy(interpretation="b-w")
    _, tiles = await tiles_of(grey.pngsave_buffer())
    assert picture(tiles[0]).bands >= 3


async def test_the_tile_cap_halves_the_picture() -> None:
    params = TileParams(max_tiles=16)
    w, h = 3000, 2000  # 129 tiles at full size
    header, tiles = await tiles_of(ik.noise_picture(5, w, h).jpegsave_buffer(), params=params)
    k = scale_exponent(w, h, max_tiles=16)
    assert k > 0 and (header.width, header.height) == level_size(w, h, k)
    assert len(tiles) == Pyramid(header.width, header.height).count <= 16


async def test_a_large_file_by_path(tmp_path: Path) -> None:
    path = tmp_path / "scan.tif"
    ik.noise_picture(7, 2400, 1600).tiffsave(str(path))
    header, tiles = await tiles_of(None, path=str(path))
    assert (header.width, header.height) == (2400, 1600)
    assert len(tiles) == Pyramid(2400, 1600).count


async def test_a_raw_with_a_full_size_jpeg_tiles_the_jpeg() -> None:
    jpeg = rk.jpeg_of(2400, 1600, seed=3)
    nef = rk.make_nef(jpeg, raw_size=(2448, 1632))
    header, tiles = await tiles_of(nef, mode="raw")
    assert header.source == "embedded"
    assert (header.width, header.height) == (2400, 1600)
    assert len(tiles) == Pyramid(2400, 1600).count


async def test_a_raw_with_only_a_small_preview_is_developed() -> None:
    scene = ik.stored_image(1).resize(4)  # 360 x 240, even sides
    dng = rk.make_dng(scene, preview=rk.jpeg_of(160, 120))
    header, tiles = await tiles_of(dng, mode="raw")
    assert header.source == "demosaic"
    assert len(tiles) == Pyramid(header.width, header.height).count
    assert rk.dominant(ik.quadrant_colors(picture(tiles[-1]))) == {
        "tl": "r",
        "tr": "g",
        "bl": "b",
        "br": "r",  # yellow: red leads green slightly
    } or rk.quadrants_ok(picture(tiles[-1]))


async def test_a_raw_with_nothing_big_enough_is_unsupported() -> None:
    nef = rk.make_nef(rk.jpeg_of(640, 426), raw_size=(6048, 4024))  # LibRaw cannot develop it
    with pytest.raises(SandboxError) as info:
        await tiles_of(nef, mode="raw")
    assert info.value.code == "unsupported"


async def test_bad_input_is_refused_with_a_code() -> None:
    for data, code in [
        (b"%PDF-1.7 not an image", "unsupported"),
        (ik.oriented_jpeg(1)[:300], "corrupt"),
    ]:
        with pytest.raises(SandboxError) as info:
            await tiles_of(data)
        assert info.value.code == code
    tight = SandboxLimits(timeout=60, memory_bytes=LIMITS.memory_bytes, max_pixels=1_000_000)
    with pytest.raises(SandboxError) as info:
        await tiles_of(ik.noise_picture(1, 1500, 1000).jpegsave_buffer(), limits=tight)
    assert info.value.code == "pixel_limit"


# --- The streaming protocol, with fake children ------------------------------------------------


def fake(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


GOOD_HEADER = (
    '{"ok": true, "network": false, "width": 600, "height": 400, "source": "image", '
    '"tile_size": 512, "overlap": 1, "format": "webp", "parts": [3, 4, 5]}'
)


async def test_a_well_formed_stream_reaches_the_sink() -> None:
    code = (
        f"import sys; sys.stdout.write({GOOD_HEADER!r} + '\\n'); sys.stdout.write('aaabbbbccccc')"
    )
    header, pack = await make_tiles(b"x", LIMITS, TileParams(), collect, command=fake(code))
    assert header.lengths == [3, 4, 5] and pack == b"aaabbbbccccc"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("sys.stdout.write(HEADER + '\\n'); sys.stdout.write('short')", "output"),
        ("sys.stdout.write(HEADER + '\\n'); sys.stdout.write('aaabbbbccccc' + 'extra')", "output"),
        ("sys.stdout.write('not json\\n')", "output"),
        ("sys.stdout.write(HEADER.replace('webp', 'png') + '\\n')", "output"),
        ("sys.stdout.write(HEADER + '\\n'); sys.stdout.flush(); os._exit(3)", "crashed"),
        ("time.sleep(120)", "timeout"),
    ],
)
async def test_a_bad_stream_is_refused(body: str, code: str) -> None:
    script = f"import os, sys, time; HEADER = {GOOD_HEADER!r}; {body}"
    limits = SandboxLimits(timeout=3, memory_bytes=LIMITS.memory_bytes)
    with pytest.raises(SandboxError) as info:
        await make_tiles(b"x", limits, TileParams(), collect, command=fake(script))
    assert info.value.code == code


async def test_a_child_error_response_is_reported() -> None:
    code = 'import sys; sys.stdout.write(\'{"ok": false, "code": "corrupt", "message": "bad"}\\n\')'
    with pytest.raises(SandboxError) as info:
        await make_tiles(b"x", LIMITS, TileParams(), collect, command=fake(code))
    assert info.value.code == "corrupt"


# --- Memory ------------------------------------------------------------------------------------


# The real decoder child, which leaves its own peak resident size in a file (Linux). Not
# ``ru_maxrss``: a child starts with the peak of the process that started it, so that reported the
# size of the whole test run. ``VmHWM`` belongs to the program itself and starts afresh.
MEASURED_CHILD = """
import sys
from openphotos.media._decode_child import main

code = main(sys.argv)
if sys.platform.startswith("linux"):
    with open("/proc/self/status") as status, open({report!r}, "w") as report:
        report.write(next(line.split()[1] for line in status if line.startswith("VmHWM:")))
sys.exit(code)
"""


def own_peak_rss() -> int:
    """Peak resident bytes of this test run (Linux reports KiB); 0 off POSIX."""
    if sys.platform == "win32":
        return 0
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def wave(width: int, height: int) -> pyvips.Image:
    base = (pyvips.Image.xyz(width, height)[0] * 0.01).sin() * 100 + 128
    noise = pyvips.Image.gaussnoise(width, height, mean=0, sigma=12, seed=1)
    return (
        (base + noise).bandjoin([base * 0.7, base * 0.4]).cast("uchar").copy(interpretation="srgb")
    )


async def test_a_96_megapixel_photo_tiles_within_the_worker_limit(tmp_path: Path) -> None:
    """12000 x 8000 from scratch space under the default address-space limit (decode_memory_mb,
    3 GiB, plus the mapped file). On Linux the limit is enforced; the child's peak resident size
    is printed for the PR notes."""
    path = tmp_path / "big.jpg"
    wave(12000, 8000).jpegsave(str(path), Q=85)
    size = path.stat().st_size
    limits = SandboxLimits(timeout=600, memory_bytes=3 * GIB + size, max_pixels=500_000_000)
    params = TileParams(memory_budget=2 * GIB)
    started = time.monotonic()
    report = tmp_path / "peak-kib"
    child = fake(MEASURED_CHILD.format(report=str(report)))
    command = [*child, str(limits.memory_bytes), str(limits.cpu_seconds)]
    header, pack = await make_tiles(None, limits, params, collect, path=str(path), command=command)
    elapsed = time.monotonic() - started
    assert (header.width, header.height) == (12000, 8000)
    assert len(header.lengths) == Pyramid(12000, 8000).count
    linux = sys.platform.startswith("linux")
    peak = int(report.read_text()) * 1024 if linux else 0
    # A warning, so the numbers show in the CI log's summary (output is captured).
    warnings.warn(
        f"deep-zoom measurement, 96 MP: {len(header.lengths)} tiles, {len(pack) / 1e6:.1f} MB, "
        f"{elapsed:.1f} s, peak RSS of the child {peak / 2**20:.0f} MiB "
        f"(of the test run {own_peak_rss() / 2**20:.0f} MiB)",
        stacklevel=1,
    )
    if linux:
        assert 0 < peak < 3 * GIB
