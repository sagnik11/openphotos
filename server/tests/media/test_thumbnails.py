"""Derivatives of an image: orientation, formats, metadata stripping, hashes, the sandbox.

No database. The decoder child is the real one (``python -I -m openphotos.media._decode_child``)
unless a test says it injects a command.
"""

import os
import sys

import imagekit as ik
import mediakit as mk
import pytest
import pyvips

from openphotos.media import derive, sandbox
from openphotos.media.derive import make_derivatives
from openphotos.media.sandbox import SandboxError, SandboxLimits, decode
from openphotos.media.thumbhash import rgba_to_thumbhash, thumbhash_average_rgba

pytestmark = pytest.mark.anyio
LIMITS = SandboxLimits(timeout=60, memory_bytes=8 * 1024**3, max_pixels=50_000_000)


def webp(data: bytes) -> pyvips.Image:
    return pyvips.Image.new_from_buffer(data, "")


# --- orientation -------------------------------------------------------------------------------


@pytest.mark.parametrize("o", range(1, 9))
def test_every_orientation_renders_upright(o: int) -> None:
    result = make_derivatives(ik.oriented_jpeg(o), max_pixels=10**8)
    assert (result.width, result.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    assert result.preview is not None
    for data in (result.preview, result.thumb):
        image = webp(data)
        assert (image.width, image.height) == (ik.DISPLAY_W, ik.DISPLAY_H)  # never enlarged
        colors = ik.quadrant_colors(image)
        assert ik.close(colors["tl"], ik.RED), (o, colors)
        assert ik.close(colors["tr"], ik.GREEN), (o, colors)
        assert ik.close(colors["bl"], ik.BLUE), (o, colors)
        assert ik.close(colors["br"], ik.YELLOW), (o, colors)


@pytest.mark.parametrize("o", [1, 6, 8])
def test_big_oriented_photo_gets_oriented_dimensions_and_sizes(o: int) -> None:
    # Sideways orientations store a portrait picture that displays as 4000 x 3000.
    stored = ik.noise_picture(1, 4000, 3000) if o == 1 else ik.noise_picture(1, 3000, 4000)
    data = ik.with_orientation(stored, o).jpegsave_buffer(Q=80)
    result = make_derivatives(data, max_pixels=10**8)
    assert (result.width, result.height) == (4000, 3000)
    assert result.preview_size is not None
    assert max(result.preview_size) == derive.PREVIEW_SIZE
    assert max(result.thumb_size) == derive.THUMB_SIZE
    assert result.thumb_size[0] > result.thumb_size[1]  # upright: landscape
    ratio = result.width / result.height
    assert result.thumb_size[0] / result.thumb_size[1] == pytest.approx(ratio, rel=0.02)


def test_oriented_size_ignores_which_loader_rotated() -> None:
    assert derive.oriented_size((4000, 3000), (2048, 1536), 1) == (4000, 3000)
    assert derive.oriented_size((3000, 4000), (2048, 1536), 6) == (4000, 3000)
    assert derive.oriented_size((3000, 4000), (1536, 2048), 1) == (3000, 4000)
    assert derive.oriented_size((50, 50), (50, 50), 6) == (50, 50)
    assert derive.oriented_size((60, 40), (60, 40), 1) == (60, 40)


# --- formats -----------------------------------------------------------------------------------


def _formats() -> dict[str, bytes | None]:
    picture = ik.stored_image(1)
    formats: dict[str, bytes | None] = {
        "jpeg": picture.jpegsave_buffer(Q=95),
        "png": picture.pngsave_buffer(),
        "webp": picture.webpsave_buffer(Q=95),
        "tiff": picture.tiffsave_buffer(),
        "avif": ik.avif_fixture(picture),
        "heif": ik.heic_fixture(picture),
    }
    try:
        formats["gif"] = picture.gifsave_buffer()
    except pyvips.Error:
        formats["gif"] = None
    return formats


FORMATS = _formats()


@pytest.mark.parametrize("name", ["jpeg", "png", "webp", "tiff", "gif", "avif", "heif"])
async def test_formats_decode_in_the_sandbox(name: str) -> None:
    data = FORMATS[name]
    if data is None and name == "heif":
        ik.require_or_skip(
            "OPENPHOTOS_REQUIRE_HEIC", "this libheif has no HEVC encoder to make a HEIC fixture"
        )
    if data is None and name == "avif":
        ik.require_or_skip("OPENPHOTOS_REQUIRE_HEIC", "this libheif has no AV1 encoder")
    if data is None:
        pytest.skip(f"cannot generate a {name} fixture with this libvips")
    assert derive.sniff_format(data) == ("heif" if name == "heif" else name)
    result = (await decode(data, LIMITS)).derived
    assert (result.width, result.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    colors = ik.quadrant_colors(webp(result.thumb))
    tol = 60 if name in ("avif", "heif", "gif") else 40  # lossy chroma, palette
    assert ik.close(colors["tl"], ik.RED, tol), (name, colors)
    assert ik.close(colors["br"], ik.YELLOW, tol), (name, colors)


async def test_animated_gif_uses_the_first_frame() -> None:
    first = ik.stored_image(1)
    other = pyvips.Image.black(ik.DISPLAY_W, ik.DISPLAY_H, bands=3).copy(interpretation="srgb")
    frames = pyvips.Image.arrayjoin([first, other], across=1)
    frames = frames.copy()
    frames.set_type(pyvips.GValue.gint_type, "page-height", ik.DISPLAY_H)
    try:
        data = frames.gifsave_buffer()
    except pyvips.Error:
        pytest.skip("this libvips cannot write GIF")
    result = (await decode(data, LIMITS)).derived
    assert (result.width, result.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    assert ik.close(ik.quadrant_colors(webp(result.thumb))["tl"], ik.RED, 60)


async def test_heic_decodes_or_is_reported_as_missing() -> None:
    """HEIC decode needs an HEVC decoder (libde265) behind libheif; CI has it, wheels may not."""
    data = FORMATS["heif"]
    if data is None:
        ik.require_or_skip(
            "OPENPHOTOS_REQUIRE_HEIC", "this libheif has no HEVC encoder to make a HEIC fixture"
        )
    assert data is not None
    result = (await decode(data, LIMITS)).derived
    assert result.format == "heif"
    assert max(result.thumb_size) <= derive.THUMB_SIZE


async def test_alpha_grey_and_16_bit_inputs() -> None:
    rgba = ik.stored_image(1).bandjoin(128)
    assert webp((await decode(rgba.pngsave_buffer(), LIMITS)).derived.thumb).hasalpha()
    grey = ik.gradient()[0].copy(interpretation="b-w")
    result = (await decode(grey.pngsave_buffer(), LIMITS)).derived
    assert webp(result.thumb).bands >= 3
    deep = (ik.stored_image(1).cast("ushort") * 257).copy(interpretation="rgb16")
    result = (await decode(deep.pngsave_buffer(), LIMITS)).derived
    assert ik.close(ik.quadrant_colors(webp(result.thumb))["tl"], ik.RED, 50)


async def test_unknown_and_corrupt_files_are_refused_with_a_code() -> None:
    for data, code in [
        (b"", "unsupported"),
        (b"%PDF-1.7 not an image", "unsupported"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "unsupported"),
        (b"\xff\xd8\xff" + b"\x00" * 200, "corrupt"),
        (ik.oriented_jpeg(1)[:300], "corrupt"),
        (ik.stored_image(1).pngsave_buffer()[:100], "corrupt"),
    ]:
        with pytest.raises(SandboxError) as info:
            await decode(data, LIMITS)
        assert info.value.code == code, (data[:12], info.value.message)


# --- metadata is stripped ----------------------------------------------------------------------


async def test_derivatives_carry_no_exif_gps_xmp_or_icc() -> None:
    gps = mk.gps_ifd(15.4909, 73.8278, alt=12.5)
    exif = mk.full_exif(gps=gps)
    source = ik.jpeg_with_app1(ik.oriented_jpeg(1), exif)
    assert b"NIKON" in source
    with_profile = ik.stored_image(1).jpegsave_buffer(profile="srgb")
    for data in (source, with_profile):
        result = (await decode(data, LIMITS)).derived
        assert result.preview is not None
        for blob in (result.thumb, result.preview):
            assert not {b"EXIF", b"XMP ", b"ICCP"} & set(ik.webp_chunks(blob))
            assert b"NIKON" not in blob and b"Exif" not in blob
            fields = webp(blob).get_fields()
            assert not [f for f in fields if f.startswith(("exif", "xmp", "icc", "gps"))]


# --- placeholder and hashes --------------------------------------------------------------------


def test_thumbhash_is_stable_and_decodes_to_the_average_colour() -> None:
    result = make_derivatives(ik.oriented_jpeg(1), max_pixels=10**8)
    again = make_derivatives(ik.oriented_jpeg(1), max_pixels=10**8)
    assert result.thumbhash == again.thumbhash
    assert result.phash == again.phash and result.color == again.color
    assert 15 <= len(result.thumbhash) <= 40
    r, g, b, a = thumbhash_average_rgba(result.thumbhash)
    mean = [sum(c) / 4 for c in zip(ik.RED, ik.GREEN, ik.BLUE, ik.YELLOW, strict=True)]
    assert a == 1.0
    for got, want in zip((r, g, b), mean, strict=True):
        assert got * 255 == pytest.approx(want, abs=12)
    assert all(abs(c - m) <= 12 for c, m in zip(result.color, mean, strict=True))


def test_thumbhash_handles_alpha_and_small_sizes() -> None:
    clear = bytes([10, 200, 30, 0]) * 16
    opaque = bytes([10, 200, 30, 255]) * 16
    assert thumbhash_average_rgba(rgba_to_thumbhash(4, 4, clear))[3] == 0.0
    assert thumbhash_average_rgba(rgba_to_thumbhash(4, 4, opaque))[3] == 1.0
    assert len(rgba_to_thumbhash(1, 1, bytes([1, 2, 3, 255]))) >= 5
    with pytest.raises(ValueError):
        rgba_to_thumbhash(101, 1, bytes(101 * 4))
    with pytest.raises(ValueError):
        rgba_to_thumbhash(2, 2, bytes(3))


def test_dhash_of_a_horizontal_ramp_is_known() -> None:
    rising = make_derivatives(ik.gradient().jpegsave_buffer(Q=95), max_pixels=10**8)
    falling = make_derivatives(ik.gradient(reverse=True).jpegsave_buffer(Q=95), max_pixels=10**8)
    assert rising.phash == 0  # every pixel is darker than its right neighbour: no bit set
    assert falling.phash == (1 << 64) - 1
    assert derive.hamming(rising.phash, falling.phash) == 64
    assert derive.to_signed64(falling.phash) == -1
    assert derive.from_signed64(-1) == falling.phash


def test_near_identical_images_are_close_and_different_images_are_far() -> None:
    base = ik.noise_picture(7)
    original = make_derivatives(base.jpegsave_buffer(Q=92), max_pixels=10**8)
    recompressed = make_derivatives(base.jpegsave_buffer(Q=40), max_pixels=10**8)
    shrunk = make_derivatives(base.resize(0.6).jpegsave_buffer(Q=85), max_pixels=10**8)
    brighter = make_derivatives(
        (base * 1.08 + 4).cast("uchar").jpegsave_buffer(Q=90), max_pixels=10**8
    )
    for similar in (recompressed, shrunk, brighter):
        assert derive.hamming(original.phash, similar.phash) <= 6
    other = [
        make_derivatives(ik.noise_picture(seed).jpegsave_buffer(Q=90), max_pixels=10**8)
        for seed in (11, 12, 13, 14)
    ]
    assert min(derive.hamming(original.phash, o.phash) for o in other) >= 12


# --- limits and the sandbox --------------------------------------------------------------------


async def test_decompression_bomb_is_refused_before_decoding() -> None:
    bomb = ik.bomb_png(60_000, 60_000)  # 3.6 gigapixels in a few dozen bytes
    assert len(bomb) < 200
    with pytest.raises(SandboxError) as info:
        await decode(bomb, LIMITS)
    assert info.value.code == "pixel_limit"
    # The same file under a generous limit is not a bomb for the limit check (it fails later).
    small = ik.noise_picture(3, 3000, 2000).jpegsave_buffer()
    tight = SandboxLimits(timeout=60, memory_bytes=LIMITS.memory_bytes, max_pixels=5_000_000)
    with pytest.raises(SandboxError) as info:
        await decode(small, tight)
    assert info.value.code == "pixel_limit"


async def test_a_slow_decoder_is_killed_at_the_deadline() -> None:
    code = "import time; time.sleep(120)"
    limits = SandboxLimits(timeout=1.5, memory_bytes=LIMITS.memory_bytes)
    with pytest.raises(SandboxError) as info:
        await decode(b"x", limits, command=[sys.executable, "-I", "-c", code])
    assert info.value.code == "timeout"


async def test_a_crashing_decoder_is_reported() -> None:
    with pytest.raises(SandboxError) as info:
        await decode(b"x", LIMITS, command=[sys.executable, "-I", "-c", "import os; os._exit(3)"])
    assert info.value.code == "crashed"
    assert "status 3" in info.value.message
    with pytest.raises(SandboxError) as info:
        await decode(b"x", LIMITS, command=[sys.executable, "-I", "-c", "print('not a response')"])
    assert info.value.code == "output"


@pytest.mark.skipif(sys.platform == "win32", reason="signals and RLIMIT_AS are POSIX")
async def test_a_child_killed_by_a_signal_is_reported() -> None:
    code = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    with pytest.raises(SandboxError) as info:
        await decode(b"x", LIMITS, command=[sys.executable, "-I", "-c", code])
    assert info.value.code == "crashed"
    assert "SIGKILL" in info.value.message


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_AS is enforced on Linux")
async def test_the_memory_limit_stops_a_runaway_decoder() -> None:
    code = (
        "from openphotos.media._decode_child import apply_limits; "
        "apply_limits(400 * 2**20, 60); data = bytearray(2 * 2**30)"
    )
    with pytest.raises(SandboxError) as info:
        await decode(b"x", LIMITS, command=[sys.executable, "-I", "-c", code])
    assert info.value.code == "memory"


async def test_the_child_cannot_open_sockets_or_start_processes() -> None:
    hook = "from openphotos.media._decode_child import install_audit_hook; install_audit_hook(); "
    for body in (
        "import socket; socket.socket()",
        "import socket; socket.create_connection(('127.0.0.1', 9))",
        "import subprocess; subprocess.run(['whoami'])",
        "import os; os.system('whoami')",
    ):
        returncode, _out, err, _overflow = await sandbox.run_child(
            [sys.executable, "-I", "-c", hook + body], b"", timeout=30
        )
        assert returncode != 0 and b"PermissionError" in err, body


async def test_the_child_environment_has_no_server_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHOTOS_DATABASE_URL", "postgresql://user:hunter2@db/x")
    monkeypatch.setenv("OPENPHOTOS_MASTER_KEY", "deadbeef")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    code = "import os, sys; sys.stdout.write(repr(sorted(os.environ)))"
    _rc, out, _err, _o = await sandbox.run_child(
        [sys.executable, "-I", "-c", code], b"", timeout=30
    )
    names = out.decode()
    assert "OPENPHOTOS" not in names and "PROXY" not in names
    assert "VIPS_BLOCK_UNTRUSTED" in names


async def test_an_oversized_response_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "MAX_RESPONSE_BYTES", 1000)
    code = "import sys; sys.stdout.write('x' * 100000)"
    with pytest.raises(SandboxError) as info:
        await decode(b"x", LIMITS, command=[sys.executable, "-I", "-c", code])
    assert info.value.code == "output"


async def test_lazy_mode_makes_only_the_thumbnail() -> None:
    result = (await decode(ik.oriented_jpeg(6), LIMITS, want_preview=False)).derived
    assert result.preview is None and result.preview_size is None
    assert (result.width, result.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    assert ik.close(ik.quadrant_colors(webp(result.thumb))["tl"], ik.RED)


async def test_limits_helper_does_nothing_off_posix() -> None:
    from openphotos.media._decode_child import apply_limits

    if os.name == "posix":
        pytest.skip("applies for real on POSIX (see the memory limit test)")
    apply_limits(1, 1)  # documented no-op on Windows: must not raise or limit this process
    bytearray(10**7)
