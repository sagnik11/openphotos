"""Extraction from generated JPEG, PNG, WebP, HEIC and MP4/MOV fixtures, and hostile input."""

import json
import random
import struct
from datetime import UTC, datetime

import mediakit as mk
import pytest

from openphotos.media.cameras import normalize_camera, normalize_make
from openphotos.media.dates import DateSource, Stamp, resolve_capture_date
from openphotos.media.extract import RAW_JSON_LIMIT, extract_metadata, sanitize_raw

pytestmark = pytest.mark.anyio

UPLOADED = datetime(2024, 6, 1, tzinfo=UTC)


async def extract(data: bytes, reader: mk.CountingReader | None = None):
    reader = reader or mk.CountingReader(data)
    return await extract_metadata(reader.read, len(data))


def resolve(x, name: str = "x.bin"):
    return resolve_capture_date(
        x.dates, file_name=name, client_modified_at=None, uploaded_at=UPLOADED
    )


# --- JPEG -------------------------------------------------------------------------------------


async def test_jpeg_with_full_exif_and_offset() -> None:
    gps = mk.gps_ifd(
        15.4909, 73.8278, alt=12.5, utc=datetime(2023, 12, 24, 12, 45, tzinfo=UTC), direction=270
    )
    x = await extract(mk.jpeg(mk.full_exif(gps=gps), width=6000, height=4000))
    assert x.recognized and x.format == "jpeg"
    assert (x.make, x.model, x.lens) == (
        "NIKON CORPORATION",
        "NIKON D850",
        "AF-S NIKKOR 24-70mm f/2.8E ED VR",
    )
    assert x.exposure_time == pytest.approx(1 / 250)
    assert x.f_number == pytest.approx(2.8)
    assert x.iso == 400
    assert x.focal_length == pytest.approx(50.0)
    assert x.focal_length_35mm == 50
    assert (x.width, x.height, x.orientation) == (6000, 4000, 6)
    assert x.oriented_size() == (4000, 6000)
    assert x.gps is not None
    assert x.gps.lat == pytest.approx(15.4909, abs=1e-4)
    assert x.gps.lon == pytest.approx(73.8278, abs=1e-4)
    assert x.gps.alt == pytest.approx(12.5)
    assert x.gps.direction == pytest.approx(270)
    date = resolve(x)
    assert date.source is DateSource.EXIF
    assert date.tz_offset_min == 330
    assert date.taken_at_local == datetime(2023, 12, 24, 18, 15, 0, 250000)
    assert date.taken_at_utc == datetime(2023, 12, 24, 12, 45, 0, 250000, tzinfo=UTC)


async def test_jpeg_without_offset_but_with_gps_infers_the_zone() -> None:
    gps = mk.gps_ifd(35.68, 139.69, utc=datetime(2023, 12, 24, 9, 14, 52, tzinfo=UTC))
    x = await extract(mk.jpeg(mk.full_exif(offset=None, subsec=None, gps=gps)))
    date = resolve(x)
    assert date.source is DateSource.EXIF
    assert date.tz_offset_min == 540  # the camera says 18:15, GPS says 09:14:52 UTC: UTC+9
    assert date.taken_at_utc == datetime(2023, 12, 24, 9, 15, tzinfo=UTC)


async def test_jpeg_without_offset_or_gps_keeps_local_time() -> None:
    x = await extract(mk.jpeg(mk.full_exif(offset=None, subsec=None)))
    date = resolve(x)
    assert date.source is DateSource.EXIF_NO_TZ
    assert date.taken_at_utc is None and date.tz_offset_min is None
    assert x.gps is None


async def test_jpeg_with_only_gps_time_uses_it() -> None:
    exif = mk.tiff(
        {0x010F: mk.ascii_("Acme")},
        None,
        mk.gps_ifd(1.5, 2.5, utc=datetime(2023, 5, 6, 7, 8, 9, tzinfo=UTC)),
    )
    x = await extract(mk.jpeg(exif))
    date = resolve(x, "DSC_0001.jpg")
    assert date.source is DateSource.GPS
    assert date.taken_at_utc == datetime(2023, 5, 6, 7, 8, 9, tzinfo=UTC)


async def test_jpeg_xmp_and_iptc_dates() -> None:
    xmp = mk.xmp_packet(xmp_CreateDate="2021-07-08T09:10:11+02:00", tiff_Make="Acme")
    x = await extract(mk.jpeg(xmp=xmp))
    assert resolve(x).source is DateSource.XMP
    assert resolve(x).taken_at_utc == datetime(2021, 7, 8, 7, 10, 11, tzinfo=UTC)
    assert x.make == "Acme"
    x = await extract(mk.jpeg(iptc=mk.iptc_block("20210708", "091011+0200", ("a", "b"))))
    date = resolve(x)
    assert date.source is DateSource.IPTC
    assert date.tz_offset_min == 120
    assert x.raw["iptc"]["Keywords"] == ["a", "b"]


async def test_jpeg_without_metadata_has_dimensions_only() -> None:
    x = await extract(mk.jpeg(width=320, height=200))
    assert x.recognized
    assert (x.width, x.height) == (320, 200)
    assert resolve(x, "DSC_9.jpg").source is DateSource.UPLOAD_TIME


async def test_jpeg_exif_is_found_in_the_first_bytes_only() -> None:
    data = mk.jpeg(mk.full_exif(), scan=b"\x00" * 3_000_000)
    reader = mk.CountingReader(data)
    x = await extract(data, reader)
    assert x.model == "NIKON D850"
    assert reader.bytes_read <= 2 * 1024 * 1024 + 64  # the head, not the 3 MB of scan data


async def test_big_endian_exif() -> None:
    blob = mk.tiff(
        {0x010F: mk.ascii_("Canon"), 0x0110: mk.ascii_("Canon EOS 5D")},
        {0x9003: mk.ascii_("2019:01:02 03:04:05")},
        order=">",
    )
    x = await extract(mk.jpeg(blob))
    assert (x.make, x.model) == ("Canon", "Canon EOS 5D")
    assert resolve(x).taken_at_local == datetime(2019, 1, 2, 3, 4, 5)


async def test_raw_dump_drops_binary_and_serials() -> None:
    x = await extract(mk.jpeg(mk.full_exif()))
    dump = json.dumps(sanitize_raw(x.raw))
    assert "maker note" not in dump and "SERIAL123" not in dump
    assert "0x927C" not in dump and "BodySerialNumber" not in dump
    assert json.loads(dump)["exif"]["IFD0"]["Make"] == "NIKON CORPORATION"


# --- PNG, WebP, TIFF, GIF ---------------------------------------------------------------------


async def test_png_without_metadata() -> None:
    x = await extract(mk.png(width=10, height=7))
    assert x.recognized and x.format == "png"
    assert (x.width, x.height) == (10, 7)
    assert x.make is None and x.gps is None
    assert resolve(x, "Screenshot_2023-12-24-18-15-00.png").source is DateSource.FILENAME


async def test_png_with_exif_and_xmp_chunks() -> None:
    blob = mk.tiff({0x010F: mk.ascii_("Acme")}, {0x9003: mk.ascii_("2018:02:03 04:05:06")})
    x = await extract(mk.png(exif=blob))
    assert x.make == "Acme"
    assert resolve(x).taken_at_local == datetime(2018, 2, 3, 4, 5, 6)
    x = await extract(mk.png(xmp=mk.xmp_packet(xmp_CreateDate="2017-01-02T03:04:05Z")))
    assert resolve(x).source is DateSource.XMP


async def test_webp_with_exif() -> None:
    blob = mk.tiff({0x0110: mk.ascii_("Cam")}, {0x9003: mk.ascii_("2016:02:03 04:05:06")})
    x = await extract(mk.webp(exif=blob, width=50, height=40))
    assert x.format == "webp" and (x.width, x.height) == (50, 40)
    assert x.model == "Cam"


async def test_tiff_based_raw_is_read_from_the_head() -> None:
    blob = mk.tiff(
        {0x010F: mk.ascii_("SONY"), 0x0110: mk.ascii_("ILCE-7M3")},
        {0x9003: mk.ascii_("2022:08:09 10:11:12"), 0x8827: ("short", [100])},
    )
    x = await extract(blob + b"\x00" * 1000)
    assert x.format == "tiff" and x.iso == 100 and x.model == "ILCE-7M3"


async def test_gif_dimensions() -> None:
    x = await extract(b"GIF89a" + struct.pack("<HH", 12, 34) + b"\x00" * 10)
    assert x.recognized and (x.width, x.height) == (12, 34)


# --- video ------------------------------------------------------------------------------------

CREATED = datetime(2023, 12, 24, 12, 45, 0, tzinfo=UTC)


@pytest.mark.parametrize("moov_at_end", [False, True], ids=["moov-first", "moov-last"])
async def test_mp4_creation_time_duration_codec(moov_at_end: bool) -> None:
    data = mk.mp4(mk.moov(CREATED, duration_s=7), moov_at_end=moov_at_end, mdat_size=3_000_000)
    reader = mk.CountingReader(data)
    x = await extract(data, reader)
    assert x.recognized
    assert x.duration_ms == 7000
    assert x.video_codec == "h264"
    assert x.has_audio is True
    assert (x.width, x.height) == (1920, 1080)
    date = resolve(x, "MOV_0001.mp4")
    assert date.source is DateSource.VIDEO_META
    assert date.taken_at_utc == CREATED
    # Only box headers and the moov were read, not the 3 MB of media data.
    assert reader.bytes_read < 5_000


async def test_video_rotation_swaps_dimensions_and_audio_is_optional() -> None:
    x = await extract(mk.mp4(mk.moov(CREATED, rotation=90, audio=False), moov_at_end=True))
    assert (x.width, x.height) == (1080, 1920)
    assert x.has_audio is False


async def test_quicktime_apple_creationdate_and_location() -> None:
    apple = {
        "com.apple.quicktime.creationdate": "2023-12-24T18:15:00+0530",
        "com.apple.quicktime.location.ISO6709": "+15.4909+073.8278+012.500/",
        "com.apple.quicktime.make": "Apple",
        "com.apple.quicktime.model": "iPhone 15 Pro",
    }
    data = mk.mp4(mk.moov(CREATED, apple=apple), moov_at_end=True, brand=b"qt  ")
    x = await extract(data)
    date = resolve(x)
    assert date.source is DateSource.VIDEO_META
    assert date.taken_at_local == datetime(2023, 12, 24, 18, 15)
    assert date.tz_offset_min == 330
    assert date.taken_at_utc == CREATED
    assert (x.make, x.model) == ("Apple", "iPhone 15 Pro")
    assert (
        x.gps is not None
        and x.gps.lat == pytest.approx(15.4909)
        and x.gps.alt == pytest.approx(12.5)
    )


async def test_udta_xyz_location() -> None:
    x = await extract(mk.mp4(mk.moov(CREATED, xyz="+37.5090-122.3330/"), moov_at_end=False))
    assert x.gps is not None
    assert (x.gps.lat, x.gps.lon) == (37.509, -122.333)


async def test_zero_creation_time_falls_back() -> None:
    x = await extract(mk.mp4(mk.moov(None), moov_at_end=False))
    assert x.recognized and x.dates.container_utc is None
    assert resolve(x, "clip.mp4").source is DateSource.UPLOAD_TIME


async def test_mp4_without_moov_is_unrecognized() -> None:
    data = mk.box(b"ftyp", b"isom\x00\x00\x02\x00isom") + mk.box(b"mdat", b"\x00" * 100)
    x = await extract(data)
    assert not x.recognized
    assert "moov" in " ".join(x.errors)


# --- HEIC -------------------------------------------------------------------------------------


async def test_heic_exif_item_dimensions_and_rotation() -> None:
    gps = mk.gps_ifd(48.8584, 2.2945)
    blob = mk.full_exif(orientation=1, gps=gps, make="Apple", model="iPhone 14")
    data = mk.heic(blob, width=4032, height=3024)
    reader = mk.CountingReader(data)
    x = await extract(data, reader)
    assert x.recognized and x.format == "heic"
    assert (x.width, x.height) == (4032, 3024)
    assert x.model == "iPhone 14"
    assert x.gps is not None and x.gps.lat == pytest.approx(48.8584, abs=1e-4)
    assert resolve(x).source is DateSource.EXIF
    assert resolve(x).tz_offset_min == 330


async def test_heic_irot_gives_orientation_when_exif_has_none() -> None:
    blob = mk.tiff({0x010F: mk.ascii_("Apple")}, {0x9003: mk.ascii_("2020:01:02 03:04:05")})
    x = await extract(mk.heic(blob, rotation=1))
    assert x.orientation == 8  # one counter-clockwise quarter turn


# --- hostile input ----------------------------------------------------------------------------


async def test_xmp_with_entities_is_refused() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        '<x:xmpmeta><rdf:Description xmp:CreateDate="2020-01-02T03:04:05"/></x:xmpmeta>'
    )
    x = await extract(mk.jpeg(xmp=bomb))
    assert "xmp" not in x.raw
    assert x.dates.xmp is None


async def test_oversized_xmp_is_capped() -> None:
    padding = "x" * 400_000
    xmp = mk.xmp_packet(xmp_CreateDate="2020-01-02T03:04:05") + padding
    x = await extract(mk.jpeg(xmp=xmp[:60000]))  # segment limit; still parses
    assert x.dates.xmp is not None


async def test_exif_loop_and_giant_counts_do_not_hang_or_crash() -> None:
    # IFD0 whose next-IFD pointer and Exif pointer both point back at itself.
    header = b"II" + struct.pack("<HI", 42, 8)
    entry = struct.pack("<HHI", 0x8769, 4, 1) + struct.pack("<I", 8)
    big = struct.pack("<HHI", 0x010F, 2, 0xFFFFFFFF) + struct.pack("<I", 0x100)
    ifd = struct.pack("<H", 2) + entry + big + struct.pack("<I", 8)
    x = await extract(mk.jpeg(header + ifd))
    assert x.recognized
    assert x.make is None


async def test_huge_ifd_entry_count_is_bounded() -> None:
    header = b"II" + struct.pack("<HI", 42, 8)
    ifd = struct.pack("<H", 65535) + b"\x00" * 120
    x = await extract(mk.jpeg(header + ifd))
    assert x.recognized


async def test_giant_box_sizes_are_ignored() -> None:
    data = mk.box(b"ftyp", b"isom\x00\x00\x02\x00") + struct.pack(">I4sQ", 1, b"moov", 1 << 62)
    x = await extract(data)
    assert x.duration_ms is None and x.dates.container_utc is None  # nothing usable, no crash


async def test_unknown_bytes_are_unrecognized() -> None:
    x = await extract(b"this is not a media file at all, just some text" * 4)
    assert not x.recognized
    assert x.errors


async def test_empty_file() -> None:
    x = await extract(b"")
    assert not x.recognized


@pytest.mark.parametrize(
    "build",
    [
        lambda: mk.jpeg(
            mk.full_exif(gps=mk.gps_ifd(1.0, 2.0)),
            xmp=mk.xmp_packet(xmp_CreateDate="2020-01-02T03:04:05"),
        ),
        lambda: mk.png(
            exif=mk.full_exif(), xmp=mk.xmp_packet(xmp_CreateDate="2020-01-02T03:04:05")
        ),
        lambda: mk.mp4(
            mk.moov(
                CREATED, apple={"com.apple.quicktime.creationdate": "2023-12-24T18:15:00+0530"}
            ),
            moov_at_end=True,
            mdat_size=500,
        ),
        lambda: mk.heic(mk.full_exif()),
        lambda: mk.webp(exif=mk.full_exif()),
    ],
    ids=["jpeg", "png", "mp4", "heic", "webp"],
)
async def test_truncated_and_corrupted_files_never_raise(build) -> None:
    data = build()
    rng = random.Random(1234)  # noqa: S311 - deterministic fuzzing
    cases = [data[:n] for n in range(0, len(data), max(1, len(data) // 60))]
    for _ in range(150):
        mutated = bytearray(data)
        for _ in range(rng.randint(1, 8)):
            mutated[rng.randrange(len(mutated))] = rng.randrange(256)
        cases.append(bytes(mutated))
    for case in cases:
        x = await extract(case)
        resolve(x)  # whatever was extracted still resolves to a date
        json.dumps(sanitize_raw(x.raw))


# --- raw dump and cameras ---------------------------------------------------------------------


def test_sanitize_caps_size_and_drops_binary() -> None:
    raw = {
        "small": {"a": 1, "blob": b"\x00\x01", "nan": float("nan"), "s": "x" * 10_000},
        "huge": {f"k{i}": "y" * 500 for i in range(500)},
        "tuple": (1, 2, 3),
    }
    out = sanitize_raw(raw)
    assert len(json.dumps(out)) <= RAW_JSON_LIMIT
    assert out["_truncated"] == ["huge"]
    assert out["small"] == {"a": 1, "s": "x" * 512}
    assert out["tuple"] == [1, 2, 3]


@pytest.mark.parametrize(
    ("make", "model", "expected"),
    [
        ("NIKON CORPORATION", "NIKON D850", ("Nikon", "D850")),
        ("Canon", "Canon EOS 5D Mark IV", ("Canon", "EOS 5D Mark IV")),
        ("SONY", "ILCE-7M3", ("Sony", "ILCE-7M3")),
        ("OLYMPUS IMAGING CORP.", "E-M1", ("Olympus", "E-M1")),
        ("EASTMAN KODAK COMPANY", "KODAK EASYSHARE", ("Kodak", "EASYSHARE")),
        ("samsung", "SM-G991B", ("Samsung", "SM-G991B")),
        ("Apple", "iPhone 15 Pro", ("Apple", "iPhone 15 Pro")),
        ("FUJIFILM", "X-T4", ("Fujifilm", "X-T4")),
        ("DJI", "FC3582", ("DJI", "FC3582")),
        ("RICOH IMAGING COMPANY, LTD.", "PENTAX K-1", ("Ricoh", "PENTAX K-1")),
        (None, "Mystery", ("", "Mystery")),
        ("  Acme   Inc ", " X\x00 ", ("Acme", "X")),
    ],
)
def test_camera_normalization(
    make: str | None, model: str | None, expected: tuple[str, str]
) -> None:
    assert normalize_camera(make, model) == expected


def test_normalize_make_is_idempotent() -> None:
    for make in ("NIKON CORPORATION", "Canon", "OLYMPUS IMAGING CORP."):
        assert normalize_make(normalize_make(make)) == normalize_make(make)


def test_stamp_type_is_exported_for_tests() -> None:
    assert Stamp(datetime(2020, 1, 1)).offset_min is None
