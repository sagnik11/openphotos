"""The bare pixels of a picture, from the decoder child (``openphotos.media.pixels``)."""

import random

import imagekit as ik
import pytest
import pyvips

from openphotos.media.sandbox import SandboxError, SandboxLimits, fitted, pixels, shrunk, webps

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _picture(width: int, height: int, colour: tuple[int, ...]) -> bytes:
    image = pyvips.Image.black(width, height, bands=len(colour)) + list(colour)
    return image.cast("uchar").copy(interpretation="srgb").webpsave_buffer(lossless=True)


async def test_the_decoder_hands_over_pixels() -> None:
    data = _picture(300, 150, (200, 100, 50))
    exact = await pixels(data, SandboxLimits(), width=224, height=224, squash=True)
    assert (exact.width, exact.height, len(exact.rgb)) == (224, 224, 224 * 224 * 3)
    assert exact.rgb[:3] == bytes([200, 100, 50])
    inside = await pixels(data, SandboxLimits(), width=100, height=100)
    assert (inside.width, inside.height) == (100, 50)
    as_it_is = await pixels(data, SandboxLimits(), width=1000, height=1000)
    assert (as_it_is.width, as_it_is.height) == (300, 150)
    small = await pixels(data, SandboxLimits(), width=400, height=600, squash=True)
    assert (small.width, small.height) == (400, 600)


async def test_transparent_becomes_white_and_grey_becomes_colour() -> None:
    clear = await pixels(_picture(8, 8, (9, 9, 9, 0)), SandboxLimits(), width=8, height=8)
    assert clear.rgb == bytes([255]) * 192
    grey = (pyvips.Image.black(8, 8) + 128).cast("uchar").pngsave_buffer()
    assert (await pixels(grey, SandboxLimits(), width=8, height=8)).rgb == bytes([128]) * 192


@pytest.mark.parametrize("squash", [False, True])
async def test_pixels_are_upright(squash: bool) -> None:
    plain = await pixels(ik.oriented_jpeg(1), SandboxLimits(), width=64, height=64, squash=squash)
    turned = await pixels(ik.oriented_jpeg(6), SandboxLimits(), width=64, height=64, squash=squash)
    assert (plain.width, plain.height) == (turned.width, turned.height)
    for x, y in ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
        at = 3 * (int(y * plain.height) * plain.width + int(x * plain.width))
        assert ik.close(tuple(plain.rgb[at : at + 3]), tuple(turned.rgb[at : at + 3]))


@pytest.mark.parametrize(
    ("data", "limits", "code"),
    [
        (b"not a picture", SandboxLimits(), "unsupported"),
        (_picture(300, 150, (0, 0, 0)), SandboxLimits(max_pixels=100), "pixel_limit"),
        (_picture(300, 150, (9, 9, 9))[:60], SandboxLimits(), "corrupt"),
    ],
)
async def test_what_cannot_be_opened_says_why(
    data: bytes, limits: SandboxLimits, code: str
) -> None:
    with pytest.raises(SandboxError) as caught:
        await pixels(data, limits, width=224, height=224, squash=True)
    assert caught.value.code == code


async def test_a_size_out_of_range_is_refused() -> None:
    with pytest.raises(SandboxError):
        await pixels(_picture(8, 8, (0, 0, 0)), SandboxLimits(), width=4096, height=8)


async def test_pixels_become_small_pictures() -> None:
    red, blue = bytes([200, 0, 0]) * 64, bytes([0, 0, 200]) * 64
    made = await webps([red, blue], SandboxLimits(), width=8, height=8)
    assert len(made) == 2
    for data, colour in zip(made, ((200, 0, 0), (0, 0, 200)), strict=True):
        back = await pixels(data, SandboxLimits(), width=8, height=8)
        assert (back.width, back.height) == (8, 8)
        assert ik.close(tuple(back.rgb[:3]), colour)
    assert await webps([], SandboxLimits(), width=8, height=8) == []


async def test_pixels_of_another_size_are_refused() -> None:
    with pytest.raises(SandboxError) as caught:
        await webps([b"\0" * 100], SandboxLimits(), width=8, height=8)
    assert caught.value.code == "unsupported"


@pytest.mark.parametrize("jpeg", [False, True])
async def test_a_picture_fits_into_the_bytes_there_are(jpeg: bool) -> None:
    noise = random.Random(3).randbytes(400 * 300 * 3)  # noqa: S311
    sizes: list[int] = []
    for room in (500_000, 60_000, 10_000):
        width, data = await fitted(
            noise, SandboxLimits(), width=400, height=300, max_bytes=room, jpeg=jpeg
        )
        assert len(data) <= room
        assert data.startswith(b"\xff\xd8\xff" if jpeg else b"RIFF")
        sizes.append(width)
    assert sizes[0] == 400 and sizes[-1] < 400
    with pytest.raises(SandboxError):
        await fitted(noise, SandboxLimits(), width=400, height=301, max_bytes=10_000)


def _noise(width: int, height: int) -> bytes:
    """What compresses worst."""
    image = pyvips.Image.gaussnoise(width, height, mean=128, sigma=60).cast("uchar")
    return image.copy(interpretation="b-w").webpsave_buffer(Q=95)


async def test_pictures_are_made_to_fit_into_so_many_bytes() -> None:
    wide, noise = _picture(2048, 1024, (200, 100, 50)), _noise(1600, 1200)
    first, second, broken = await shrunk(
        [wide, noise, b"no picture"], SandboxLimits(), side=900, max_bytes=30_000
    )
    assert first is not None and second is not None and broken is None
    assert (first.width, first.height) == (900, 450)
    assert max(second.width, second.height) <= 900
    assert len(first.webp) <= 30_000 and len(second.webp) <= 30_000
    back = await pixels(first.webp, SandboxLimits(), width=16, height=16)
    assert ik.close(tuple(back.rgb[:3]), (200, 100, 50))
    small = (
        await shrunk([_picture(40, 30, (1, 2, 3))], SandboxLimits(), side=900, max_bytes=9000)
    )[0]
    assert small is not None and (small.width, small.height) == (40, 30)
    assert await shrunk([], SandboxLimits(), side=900, max_bytes=9000) == []


async def test_a_picture_that_was_made_to_fit_holds_nothing_but_pixels() -> None:
    image = pyvips.Image.black(64, 48, bands=3).copy(interpretation="srgb")
    image = image.copy()
    image.set_type(pyvips.GValue.gstr_type, "exif-ifd3-GPSLatitude", "38/1 42/1 0/1")
    data = image.jpegsave_buffer(Q=90)
    assert b"Exif" in data
    (made,) = await shrunk([data], SandboxLimits(), side=64, max_bytes=9000)
    assert made is not None
    assert b"EXIF" not in made.webp and b"Exif" not in made.webp and b"XMP" not in made.webp
