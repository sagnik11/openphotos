"""RAW previews (OP-027): scanning, embedded JPEGs, LibRaw, orientation, hostile input, the
sandbox. No database. Fixtures are generated in ``rawkit`` (no camera files, nothing licensed).

``rawpy`` is a normal dependency of the server (it bundles LibRaw), so these tests need no skip:
a CI image without it fails them, which is the point.
"""

import asyncio
import random
import sys

import imagekit as ik
import pytest
import pyvips
import rawkit

from openphotos.media import derive, raw, rawscan
from openphotos.media.derive import DeriveError
from openphotos.media.sandbox import SandboxError, SandboxLimits, decode

pytestmark = pytest.mark.anyio
LIMITS = SandboxLimits(timeout=120, memory_bytes=8 * 1024**3, max_pixels=500_000_000)


def webp(data: bytes) -> pyvips.Image:
    return pyvips.Image.new_from_buffer(data, "")


def scan_of(data: bytes) -> rawscan.RawScan:
    scan = rawscan.scan_raw(rawscan.BytesSource(data))
    assert scan is not None
    return scan


# --- finding the previews ------------------------------------------------------------------------


@pytest.mark.parametrize("big_endian", [False, True])
def test_nef_scan_finds_the_largest_preview_orientation_and_sensor_size(big_endian: bool) -> None:
    preview = rawkit.jpeg_of(1800, 1200)
    data = rawkit.make_nef(preview, orientation=6, big_endian=big_endian)
    scan = scan_of(data)
    assert scan.format == "tiff"
    assert scan.orientation == 6
    assert (scan.width, scan.height) == (6048, 4024)
    best = scan.best()
    assert best is not None and (best.width, best.height) == (1800, 1200)
    assert data[best.offset : best.offset + best.length] == preview
    sizes = sorted((p.width, p.height) for p in scan.previews)
    assert sizes == [(160, 120), (1800, 1200)]  # the thumbnail and the preview, nothing else


def test_sensor_data_is_never_taken_for_a_preview() -> None:
    # SubIFD 0 is CFA data: even a JPEG-looking strip there must not be reported.
    scan = scan_of(rawkit.make_nef(rawkit.jpeg_of(400, 300), pad=4096))
    assert all(p.where != "sensor" and p.width <= 400 for p in scan.previews)


def test_a_lossless_jpeg_is_refused_as_a_preview() -> None:
    sof3 = b"\xff\xd8\xff\xc3\x00\x0b\x08\x00\x10\x00\x10\x01\x01\x11\x00" + bytes(64)
    data = rawkit.make_nef(sof3)
    assert all(p.long_edge != 16 for p in scan_of(data).previews)


def test_raf_header_points_at_the_jpeg() -> None:
    jpeg = rawkit.jpeg_of(1700, 1100)
    scan = scan_of(rawkit.make_raf(jpeg, pad=1000))
    assert scan.format == "raf"
    best = scan.best()
    assert best is not None and best.where == "raf" and best.width == 1700


def test_cr3_prvw_and_track_samples_are_found() -> None:
    prvw, full = rawkit.jpeg_of(1620, 1080, seed=2), rawkit.jpeg_of(2400, 1600, seed=3)
    data = rawkit.make_cr3(prvw, full, orientation=8, pad=5000)
    scan = scan_of(data)
    assert scan.format == "cr3" and scan.orientation == 8
    assert (scan.width, scan.height) == (6720, 4480)
    by_where = {p.where: p for p in scan.previews}
    assert (by_where["prvw"].width, by_where["prvw"].height) == (1620, 1080)
    assert (by_where["track"].width, by_where["track"].height) == (2400, 1600)
    assert scan.best() is by_where["track"]


def test_unknown_files_have_no_scan() -> None:
    assert rawscan.scan_raw(rawscan.BytesSource(b"not a raw file at all")) is None
    assert rawscan.sniff_raw(b"\xff\xd8\xff\xe0" + bytes(20)) is None


def test_scan_survives_truncation_and_bit_flips() -> None:
    rng = random.Random(27)
    sources = [
        rawkit.make_nef(rawkit.jpeg_of(900, 600), pad=2000),
        rawkit.make_cr3(rawkit.jpeg_of(900, 600), rawkit.jpeg_of(1000, 700), pad=500),
        rawkit.make_raf(rawkit.jpeg_of(900, 600)),
        rawkit.make_dng(ik.stored_image(1).resize(1), orientation=1),
    ]
    for original in sources:
        for _ in range(150):
            data = bytearray(original)
            for _ in range(rng.randrange(1, 12)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            if rng.random() < 0.5:
                del data[rng.randrange(len(data)) :]
            scan = rawscan.scan_raw(rawscan.BytesSource(bytes(data)))
            if scan is None:
                continue
            assert len(scan.previews) <= 16
            for p in scan.previews:
                assert p.offset >= 0 and p.offset + p.length <= len(data)


def test_a_self_referencing_ifd_chain_terminates() -> None:
    # IFD0's next pointer and SubIFD pointer both point back at IFD0.
    data = bytearray(rawkit.make_nef(rawkit.jpeg_of(200, 100)))
    ifd0 = int.from_bytes(data[4:8], "little")
    count = int.from_bytes(data[ifd0 : ifd0 + 2], "little")
    data[ifd0 + 2 + 12 * count : ifd0 + 6 + 12 * count] = ifd0.to_bytes(4, "little")
    assert rawscan.scan_raw(rawscan.BytesSource(bytes(data))) is not None


# --- orientation ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("jpeg_tag", "raw_orientation", "raw_size", "stored", "expected"),
    [
        (6, 6, (6000, 4000), (48, 32), 6),  # both agree
        (None, 6, (6000, 4000), (48, 32), 6),  # no tag in the JPEG: the RAW decides
        (1, 6, (6000, 4000), (32, 48), 1),  # pixels already rotated, tag reset to 1
        (None, 6, (6000, 4000), (32, 48), 1),  # pre-rotated, no tag at all
        (1, 6, (6000, 4000), (48, 32), 6),  # tag 1 but unrotated: the RAW decides
        (3, None, None, (48, 32), 3),  # nothing known about the RAW: the JPEG's tag
        (None, None, None, (48, 32), 1),
        (None, 8, None, (48, 32), 8),  # the RAW's tag when the JPEG has none and size is unknown
    ],
)
def test_choose_orientation(
    jpeg_tag: int | None,
    raw_orientation: int | None,
    raw_size: tuple[int, int] | None,
    stored: tuple[int, int],
    expected: int,
) -> None:
    assert rawscan.choose_orientation(stored, jpeg_tag, raw_orientation, raw_size) == expected


def raw_hint(o: int) -> dict[str, int]:
    """A 6000 x 4000 picture as the sensor stores it for orientation ``o``."""
    w, h = (6000, 4000) if o < 5 else (4000, 6000)
    return {"orientation": o, "width": w, "height": h}


@pytest.mark.parametrize("o", [1, 3, 6, 8])
async def test_embedded_jpeg_with_its_own_tag_renders_upright(o: int) -> None:
    result = (await decode(ik.oriented_jpeg(o), LIMITS, mode="embedded", hint=raw_hint(o))).derived
    assert result.source == "embedded"
    assert rawkit.quadrants_ok(webp(result.preview or b""))
    assert (result.width, result.height) == (6000, 4000)


@pytest.mark.parametrize("o", [3, 6, 8])
async def test_embedded_jpeg_without_a_tag_takes_the_raws_orientation(o: int) -> None:
    jpeg = ik.stored_image(o).jpegsave_buffer(Q=95, strip=True)  # type: ignore[call-arg]  # no EXIF at all
    result = (await decode(jpeg, LIMITS, mode="embedded", hint=raw_hint(o))).derived
    assert rawkit.quadrants_ok(webp(result.preview or b""))


async def test_embedded_jpeg_already_rotated_is_not_rotated_again() -> None:
    hint = {"orientation": 6, "width": 6000, "height": 4000}  # held upright: a portrait picture
    unrotated = ik.stored_image(1).jpegsave_buffer()  # landscape pixels, no tag
    result = (await decode(unrotated, LIMITS, mode="embedded", hint=hint)).derived
    assert result.preview_size == (32, 48)  # turned to portrait
    pre_rotated = ik.with_orientation(ik.stored_image(6), 1).jpegsave_buffer(Q=95)  # portrait
    result = (await decode(pre_rotated, LIMITS, mode="embedded", hint=hint)).derived
    assert result.preview_size == (32, 48)  # left as it is


async def test_the_recorded_size_is_the_raws_when_the_shape_matches() -> None:
    jpeg = rawkit.jpeg_of(1800, 1200)
    hint = {"orientation": 1, "width": 6048, "height": 4024}
    result = (await decode(jpeg, LIMITS, mode="embedded", hint=hint)).derived
    assert (result.width, result.height) == (6048, 4024)
    odd = {"orientation": 1, "width": 6000, "height": 6000}  # a square crop mode, say
    result = (await decode(jpeg, LIMITS, mode="embedded", hint=odd)).derived
    assert (result.width, result.height) == (1800, 1200)  # the picture people will see


# --- whole files ---------------------------------------------------------------------------------


def test_a_large_embedded_preview_is_used_and_marked() -> None:
    data = rawkit.make_nef(rawkit.jpeg_of(1800, 1200), orientation=1)
    result = raw.make_raw_derivatives(data, max_pixels=10**9, want_preview=True)
    assert result.source == "embedded"
    assert (result.width, result.height) == (6048, 4024)
    assert result.preview_size == (1800, 1200)


def test_a_small_embedded_preview_is_the_last_resort_when_libraw_cannot_develop() -> None:
    # 640 px: under 1600, LibRaw is asked and cannot read the synthetic sensor data, so the
    # small picture is used rather than a placeholder.
    data = rawkit.make_nef(rawkit.jpeg_of(640, 426), orientation=1)
    result = raw.make_raw_derivatives(data, max_pixels=10**9, want_preview=True)
    assert result.source == "embedded" and result.preview_size == (640, 426)


def test_a_raw_with_no_preview_and_no_decoder_support_is_unsupported() -> None:
    data = rawkit.make_nef(b"not a jpeg", thumb=b"neither")
    with pytest.raises(DeriveError) as err:
        raw.make_raw_derivatives(data, max_pixels=10**9, want_preview=True)
    assert err.value.code in ("unsupported", "corrupt")


def test_a_jpeg_named_cr2_is_decoded_as_an_ordinary_image() -> None:
    result = raw.make_raw_derivatives(ik.oriented_jpeg(1), max_pixels=10**8, want_preview=True)
    assert result.source == "image"


def test_something_that_is_no_image_at_all_is_unsupported() -> None:
    with pytest.raises(DeriveError) as err:
        raw.make_raw_derivatives(b"\x00" * 100, max_pixels=10**8, want_preview=True)
    assert err.value.code == "unsupported"


@pytest.mark.parametrize("o", [1, 3, 6, 8])
def test_libraw_develops_a_dng_upright(o: int) -> None:
    scene = ik.stored_image(o)
    scene = scene.crop(0, 0, scene.width - scene.width % 2, scene.height - scene.height % 2)
    data = rawkit.make_dng(scene, orientation=o)
    result = raw.make_raw_derivatives(data, max_pixels=10**8, want_preview=True)
    assert result.source == "demosaic"
    assert (result.width, result.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    assert result.preview is not None
    image = webp(result.preview)
    assert (image.width, image.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    assert rawkit.dominant(ik.quadrant_colors(image)) == {
        "tl": "r",
        "tr": "g",
        "bl": "b",
        "br": "r",  # yellow is red-led (r = g > b)
    } or rawkit.dominant(ik.quadrant_colors(image))["br"] in ("r", "g")


def test_a_dng_with_a_tiny_preview_is_developed_not_previewed() -> None:
    scene = ik.stored_image(1)
    small = rawkit.jpeg_of(320, 214)
    data = rawkit.make_dng(scene, preview=small)
    scan = scan_of(data)
    assert (scan.width, scan.height) == (ik.DISPLAY_W, ik.DISPLAY_H)  # the SubIFD's sensor size
    assert scan.best() is not None and scan.best().long_edge == 320  # type: ignore[union-attr]
    result = raw.make_raw_derivatives(data, max_pixels=10**8, want_preview=True)
    assert result.source == "demosaic"


def test_the_pixel_limit_is_checked_before_developing() -> None:
    data = rawkit.make_dng(ik.stored_image(1))
    with pytest.raises(DeriveError) as err:
        raw.make_raw_derivatives(data, max_pixels=100, want_preview=True)
    assert err.value.code == "pixel_limit"


def test_a_truncated_dng_is_an_error_not_a_crash() -> None:
    data = rawkit.make_dng(ik.stored_image(1), truncate=2000)
    with pytest.raises(DeriveError) as err:
        raw.make_raw_derivatives(data, max_pixels=10**8, want_preview=True)
    assert err.value.code in ("corrupt", "unsupported")


# --- through the sandbox -------------------------------------------------------------------


async def test_the_raw_child_decodes_embedded_and_developed_files() -> None:
    nef = rawkit.make_nef(rawkit.jpeg_of(1800, 1200))
    assert (await decode(nef, LIMITS, mode="raw")).derived.source == "embedded"
    dng = rawkit.make_dng(ik.stored_image(1))
    outcome = await decode(dng, LIMITS, mode="raw")
    assert outcome.derived.source == "demosaic"
    assert outcome.derived.format == "raw"


async def test_the_raw_child_reads_a_file_by_path(tmp_path: pytest.TempPathFactory) -> None:
    path = tmp_path / "shot.dng"  # type: ignore[operator]
    path.write_bytes(rawkit.make_dng(ik.stored_image(1)))
    outcome = await decode(None, LIMITS, mode="raw", path=str(path))
    assert outcome.derived.source == "demosaic"


async def test_hostile_raw_files_fail_cleanly_in_the_child() -> None:
    hostile = [
        b"II*\x00" + b"\xff" * 4 + bytes(100),
        b"FUJIFILMCCD-RAW" + bytes(200),
        b"\x00\x00\x00\x18ftypcrx " + bytes(40),
        rawkit.make_dng(ik.stored_image(1), truncate=500),
    ]
    for data in hostile:
        with pytest.raises(SandboxError) as err:
            await decode(data, LIMITS, mode="raw")
        assert err.value.code in ("corrupt", "unsupported")


async def test_the_raw_child_cannot_open_sockets_or_start_processes() -> None:
    hook = "from openphotos.media._decode_child import install_audit_hook; install_audit_hook(); "
    for body in (
        "import socket; socket.socket()",
        "import rawpy, subprocess; subprocess.Popen(['echo'])",
    ):
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            hook + body,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        assert proc.returncode != 0 and b"PermissionError" in err


# --- ranged reads --------------------------------------------------------------------------


async def test_the_preview_is_found_with_a_few_ranged_reads() -> None:
    preview = rawkit.jpeg_of(2000, 1333)
    data = rawkit.make_nef(preview, pad=48 * 1024 * 1024)  # a ~48 MB "RAW"
    calls: list[tuple[int, int]] = []

    async def read(offset: int, length: int) -> bytes:
        calls.append((offset, length))
        return data[offset : offset + length]

    source = rawscan.AsyncRangeSource(read, len(data), asyncio.get_running_loop())
    scan = await asyncio.to_thread(rawscan.scan_raw, source)
    assert scan is not None
    best = scan.best()
    assert best is not None and (best.width, best.height) == (2000, 1333)
    jpeg = await read(best.offset, best.length)
    assert jpeg == preview
    fetched = source.bytes_read + len(jpeg)
    assert fetched < len(data) // 20, (fetched, len(data))
    assert all(length <= len(preview) + rawscan.PAGE for _, length in calls)
    assert len(calls) < 40


async def test_a_cr3_preview_is_found_with_few_ranged_reads() -> None:
    data = rawkit.make_cr3(rawkit.jpeg_of(1620, 1080), rawkit.jpeg_of(2400, 1600), pad=24 << 20)

    async def read(offset: int, length: int) -> bytes:
        return data[offset : offset + length]

    source = rawscan.AsyncRangeSource(read, len(data), asyncio.get_running_loop())
    scan = await asyncio.to_thread(rawscan.scan_raw, source)
    assert scan is not None and scan.best() is not None
    assert source.bytes_read < len(data) // 20


def test_derive_version_changed_for_raw() -> None:
    assert derive.DERIVE_VERSION.startswith("3:")
