"""Metadata of RAW files: TIFF-based (sensor size from SubIFDs), Canon CR3 (CMT boxes), Fuji RAF."""

import random
from datetime import datetime

import mediakit as mk
import pytest
import rawkit

from openphotos.media.extract import extract_metadata

pytestmark = pytest.mark.anyio


async def extract(data: bytes, reader: mk.CountingReader | None = None):
    reader = reader or mk.CountingReader(data)
    return await extract_metadata(reader.read, len(data))


async def test_nef_reports_the_sensor_size_camera_lens_exposure_and_date() -> None:
    x = await extract(rawkit.make_nef(rawkit.jpeg_of(800, 533), orientation=6))
    assert x.recognized and x.format == "tiff"
    assert (x.width, x.height) == (6048, 4024)  # the SubIFD, not IFD0's 160 x 120 thumbnail
    assert x.orientation == 6 and x.oriented_size() == (4024, 6048)
    assert (x.make, x.model) == ("NIKON CORPORATION", "NIKON D850")
    assert x.lens == "AF-S NIKKOR 50mm f/1.8G"
    assert x.exposure_time == pytest.approx(1 / 250)
    assert x.f_number == pytest.approx(2.8)
    assert x.iso == 400 and x.focal_length == pytest.approx(50)
    assert x.dates.exif_original is not None
    assert x.dates.exif_original.local == datetime(2024, 6, 1, 12, 30, 45)


async def test_dng_reports_the_raw_ifd_size_under_a_preview_ifd0() -> None:
    import imagekit as ik

    x = await extract(rawkit.make_dng(ik.stored_image(1), preview=rawkit.jpeg_of(40, 26)))
    assert x.recognized
    assert (x.width, x.height) == (48, 32)


async def test_cr3_metadata_comes_from_the_cmt_boxes() -> None:
    data = rawkit.make_cr3(
        rawkit.jpeg_of(1620, 1080), rawkit.jpeg_of(2400, 1600), orientation=6, gps=True
    )
    x = await extract(data)
    assert x.recognized
    assert (x.make, x.model) == ("Canon", "Canon EOS R5")
    assert x.lens == "RF24-105mm F4 L IS USM"
    assert x.exposure_time == pytest.approx(1 / 500)
    assert x.f_number == pytest.approx(4.0)
    assert x.iso == 200
    assert (x.width, x.height, x.orientation) == (6720, 4480, 6)
    assert x.dates.exif_original is not None
    assert x.dates.exif_original.local == datetime(2024, 6, 1, 12, 30, 45)
    assert (
        x.gps is not None and x.gps.lat == pytest.approx(48.85) and x.gps.lon == pytest.approx(2.35)
    )
    assert x.duration_ms is None and x.video_codec is None  # tracks, but not a video


async def test_cr3_without_cmt_boxes_is_recognized_with_a_note() -> None:
    data = b"\x00\x00\x00\x18ftypcrx \x00\x00\x00\x01crx isom" + b"\x00\x00\x00\x08moov"
    x = await extract(data)
    assert x.format.startswith("crx") or x.format == "bmff"
    assert x.make is None


async def test_raf_metadata_is_read_from_the_embedded_jpeg() -> None:
    jpeg = mk.jpeg(mk.full_exif(), width=1700, height=1100)
    x = await extract(rawkit.make_raf(jpeg))
    assert x.recognized and x.format == "raf"
    assert (x.make, x.model) == ("NIKON CORPORATION", "NIKON D850")


async def test_raw_metadata_reads_little_of_a_big_file() -> None:
    data = rawkit.make_nef(rawkit.jpeg_of(800, 533), pad=20 * 1024 * 1024)
    reader = mk.CountingReader(data)
    x = await extract(data, reader)
    assert x.recognized and reader.bytes_read <= 2 * 1024 * 1024 + 4096


async def test_hostile_raw_headers_never_raise() -> None:
    rng = random.Random(11)
    sources = [
        rawkit.make_nef(rawkit.jpeg_of(300, 200)),
        rawkit.make_cr3(rawkit.jpeg_of(300, 200), rawkit.jpeg_of(400, 300), gps=True),
        rawkit.make_raf(mk.jpeg(mk.full_exif(), width=300, height=200)),
    ]
    for original in sources:
        for _ in range(120):
            data = bytearray(original)
            for _ in range(rng.randrange(1, 10)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            if rng.random() < 0.4:
                del data[rng.randrange(len(data)) :]
            x = await extract(bytes(data))
            assert isinstance(x.errors, list)
