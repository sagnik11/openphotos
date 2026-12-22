"""Taking the location out of a file in place (OP-063, ``media/scrub.py``), format by format.

Every fixture carries a position; the copy must have the same length, no position in any reader
here, and the same compressed picture, byte for byte."""

import random
import re
import struct
import zlib
from collections.abc import AsyncIterator

import imagekit as ik
import mediakit as mk
import pytest
import pyvips
import rawkit as rk

from openphotos.media import scrub, tiff
from openphotos.media.extract import Extracted, extract_metadata
from openphotos.media.rawscan import BytesSource

LAT, LON = 37.8199, -122.4783
GPS = mk.gps_ifd(LAT, LON, 67.0, direction=12.0)
EXIF = mk.full_exif(gps=GPS)
XMP = mk.xmp_packet(
    exif_GPSLatitude="37,49.194N",
    exif_GPSLongitude="122,28.698W",
    photoshop_City="San Francisco",
    xmp_CreatorTool="Camera 1.0",
)
DJI = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description '
    "drone-dji:GpsLatitude='+37.8199' drone-dji:GpsLongtitude='-122.4783' "
    "drone-dji:AbsoluteAltitude='+67.1' drone-dji:GimbalYawDegree='12'>"
    "<Iptc4xmpExt:LocationCreated><rdf:Bag><rdf:li Iptc4xmpExt:City='Sausalito'/></rdf:Bag>"
    "</Iptc4xmpExt:LocationCreated><tiff:Make>DJI</tiff:Make>"
    "</rdf:Description></rdf:RDF></x:xmpmeta>"
)
# How the position could still show: decimal text, XMP's degrees, place names, EXIF rationals.
LEAK = re.compile(
    rb"37\.81|122\.47|37,49|122,28|San Francisco|Sausalito|"
    + re.escape(struct.pack("<IIII", 37, 1, 49, 1))
    + rb"|"
    + re.escape(struct.pack("<IIII", 122, 1, 28, 1))
)


def clean(data: bytes) -> bytes:
    patches = scrub.plan(BytesSource(data))
    assert scrub.decode(scrub.encode(patches)) == patches
    out = scrub.patch_bytes(data, 0, patches)
    assert len(out) == len(data)
    assert not LEAK.search(out)
    assert scrub.plan(BytesSource(out)) == []  # nothing left to do
    return out


async def read_back(data: bytes) -> Extracted:
    return await extract_metadata(mk.CountingReader(data).read, len(data))


async def check(data: bytes, *, had: bool = True) -> bytes:
    before = await read_back(data)
    assert (before.gps is not None) == had
    out = clean(data)
    after = await read_back(out)
    assert after.gps is None and after.dates.gps_utc is None
    assert after.recognized and after.errors == before.errors
    for name in ("make", "model", "lens", "iso", "width", "height", "orientation", "duration_ms"):
        assert getattr(after, name) == getattr(before, name), name
    return out


def scan_of(jpeg: bytes) -> bytes:
    """Everything that decides the pixels: the quantisation and Huffman tables, the frame, and
    the compressed data up to the end marker."""
    pos, kept = 2, b""
    while True:
        marker, size = jpeg[pos + 1], int.from_bytes(jpeg[pos + 2 : pos + 4], "big")
        if not 0xE0 <= marker <= 0xEF and marker != 0xFE:
            kept += jpeg[pos : pos + 2 + size]
        pos += 2 + size
        if marker == 0xDA:
            return kept + jpeg[pos:]


def real_jpeg(width: int = 320, height: int = 200) -> bytes:
    return ik.noise_picture(3, width, height).jpegsave_buffer(Q=88, keep=0)


def with_segments(jpeg: bytes, *segments: tuple[int, bytes]) -> bytes:
    out = jpeg[:2]
    for marker, body in segments:
        out += bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body
    return out + jpeg[2:]


def exif_segment(blob: bytes) -> tuple[int, bytes]:
    return 0xE1, b"Exif\x00\x00" + blob


def iptc() -> bytes:
    def ds(number: int, value: bytes) -> bytes:
        return b"\x1c\x02" + bytes([number]) + struct.pack(">H", len(value)) + value

    iim = ds(80, b"Ann") + ds(90, b"San Francisco") + ds(101, b"USA") + ds(105, b"Bridge")
    iim += b"\x00" * (len(iim) % 2)
    return b"Photoshop 3.0\x008BIM\x04\x04\x00\x00" + struct.pack(">I", len(iim)) + iim


def pixels(data: bytes) -> bytes:
    return bytes(pyvips.Image.new_from_buffer(data, "").write_to_memory())


# --- JPEG ---------------------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("order", ["<", ">"])
async def test_jpeg_keeps_its_compressed_picture_byte_for_byte(order: str) -> None:
    base = real_jpeg()
    ifd0: dict[int, mk.Value] = {0x010F: mk.ascii_("NIKON"), 0x0112: ("short", [6])}
    exif = mk.tiff(ifd0, {0x8827: ("short", [100])}, GPS, order)
    data = with_segments(
        base,
        exif_segment(exif),
        (0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + XMP.encode()),
        (0xED, iptc()),
        (0xEB, b"JP\x00\x01 c2pa 37.8199"),
        (0xFE, b"taken at +37.8199-122.4783/"),
    )
    out = await check(data)
    assert scan_of(out) == scan_of(data) == scan_of(base)
    assert pixels(out) == pixels(data)
    assert b"Bridge" in out and b"Ann" in out and b"Camera 1.0" in out
    # No GPS tag at all is left for a reader to find, and the EXIF is still a valid structure.
    at = out.index(b"Exif\x00\x00") + 6
    assert not tiff.parse_tiff(out[at : at + len(exif)]).get("GPS")
    assert struct.pack(order + "H", 0x8825) not in out[at : at + len(exif)]
    # And libvips (libexif), a reader that is not ours, agrees.
    assert [f for f in pyvips.Image.new_from_buffer(data, "").get_fields() if "GPS" in f]
    assert not [f for f in pyvips.Image.new_from_buffer(out, "").get_fields() if "GPS" in f]


def test_jpeg_without_a_location_needs_no_patch() -> None:
    plain = with_segments(real_jpeg(), exif_segment(mk.full_exif()))
    assert scrub.plan(BytesSource(plain)) == []


def test_xmp_of_drones_and_nested_places() -> None:
    data = with_segments(real_jpeg(), (0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + DJI.encode()))
    out = clean(data)
    assert b"DJI" in out and b"GimbalYawDegree='12'" in out
    assert b"LocationCreated" not in out and b"AbsoluteAltitude" not in out


def test_extended_xmp_split_between_segments() -> None:
    text = b"<rdf:Description exif:GPSLatitude='37,49.194N' x:a='1'/>"
    cut = text.index(b"Latitude")
    head = b"http://ns.adobe.com/xmp/extension/\x00" + b"A" * 32
    parts = [
        (0xE1, head + struct.pack(">II", len(text), at) + piece)
        for at, piece in ((0, text[:cut]), (cut, text[cut:]))
    ]
    out = clean(with_segments(real_jpeg(), *parts))
    assert b"exif:GPS" not in out and b"x:a='1'" in out


@pytest.mark.anyio
async def test_pictures_and_a_video_after_the_jpeg() -> None:
    """MPF second pictures and motion photos: found, cleaned, and still where they were."""
    second = with_segments(real_jpeg(64, 48), exif_segment(EXIF))
    clip = mk.mp4(mk.moov(None, xyz="+37.8199-122.4783/"), moov_at_end=True, mdat_size=5000)
    first = with_segments(real_jpeg(), exif_segment(EXIF))
    data = first + b"\x00" * 7 + second + b"SEFH unknown 37.8199" + clip + b"tail +37.8199-122.4783"
    out = await check(data)
    at = len(first) + 7
    assert scan_of(out[at : at + len(second)]) == scan_of(second)
    at = data.index(clip)
    assert out[at : at + 5000] == data[at : at + 5000]
    assert (await read_back(out[at : at + len(clip)])).gps is None


def test_a_jpeg_with_a_broken_structure_is_unsafe() -> None:
    good = with_segments(real_jpeg(), exif_segment(EXIF))
    with pytest.raises(scrub.Unsafe):
        scrub.plan(BytesSource(good[:200]))
    broken = bytearray(good)
    at = good.index(b"Exif\x00\x00") + 6
    struct.pack_into("<H", broken, at + 8, 60_000)  # an entry count no IFD has
    with pytest.raises(scrub.Unsafe):
        scrub.plan(BytesSource(bytes(broken)))


@pytest.mark.anyio
async def test_maker_notes_with_place_names() -> None:
    note = b"Panasonic\x00\x00\x00" + struct.pack("<H", 1)
    exif: dict[int, mk.Value] = {0x927C: ("undef", note + bytes(16) + b"San Francisco\x00")}
    blob = bytearray(mk.tiff({0x010F: mk.ascii_("Panasonic")}, exif, GPS))
    at = blob.index(b"Panasonic\x00\x00\x00")
    struct.pack_into("<HHII", blob, at + 14, 0x6D, 7, 14, blob.index(b"San Francisco"))
    out = await check(with_segments(real_jpeg(), exif_segment(bytes(blob))))
    assert b"Panasonic\x00\x00\x00" in out


# --- Other pictures -------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_png_stays_valid() -> None:
    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + crc

    data = mk.png(exif=EXIF, xmp=XMP)
    raw_profile = chunk(b"zTXt", b"Raw profile type exif\x00\x00" + zlib.compress(b"37.8199"))
    vendor = chunk(b"vnDr", b"37.8199")
    kept = chunk(b"tEXt", b"Title\x00Bridge")
    iend = data.index(b"IEND") - 4
    data = data[:iend] + raw_profile + vendor + kept + data[iend:] + b"trailing 37.8199"
    out = await check(data)
    assert pixels(out) == pixels(data) and b"Bridge" in out
    pos, kinds = 8, []
    while not kinds or kinds[-1] != b"IEND":  # every checksum is right again
        n = int.from_bytes(out[pos : pos + 4], "big")
        kinds.append(out[pos + 4 : pos + 8])
        crc = zlib.crc32(out[pos + 4 : pos + 8 + n]).to_bytes(4, "big")
        assert crc == out[pos + 8 + n : pos + 12 + n]
        pos += 12 + n
    assert kinds == [b"IHDR", b"eXIf", b"iTXt", b"IDAT", b"paDd", b"paDd", b"tEXt", b"IEND"]


@pytest.mark.anyio
async def test_webp() -> None:
    await check(mk.webp(exif=EXIF))
    clean(mk.webp(exif=b"Exif\x00\x00" + EXIF))


def test_gif_xmp_and_comments() -> None:
    base = ik.gradient(16, 12).gifsave_buffer()
    trailer = b"\x01" + bytes(range(255, -1, -1)) + b"\x00"
    xmp = b"\x21\xff\x0bXMP DataXMP" + XMP.encode() + trailer
    comment = b"\x21\xfe\x0cGPS: 37.8199\x00"
    head = 13 + (3 << ((base[10] & 7) + 1) if base[10] & 0x80 else 0)
    data = base[:head] + xmp + comment + base[head:]
    out = clean(data)
    assert pixels(out) == pixels(data) and b"Camera 1.0" in out


@pytest.mark.anyio
async def test_tiff_with_geotiff_tags() -> None:
    ifd0: dict[int, mk.Value] = {
        0x0100: ("short", [8]),
        0x0101: ("short", [6]),
        0x010F: mk.ascii_("Canon Inc"),
        0x02BC: ("byte", list(XMP.encode())),
        33922: ("rational", [(37, 1), (49, 1)]),
    }
    out = await check(mk.tiff(ifd0, {0x8827: ("short", [100])}, GPS))
    assert struct.pack("<H", 33922) not in out


@pytest.mark.anyio
async def test_heic_items() -> None:
    data = mk.heic(EXIF)
    out = await check(data)
    assert out[: data.index(b"mdat")] == data[: data.index(b"mdat")]
    picture = ik.photo_like(1, 64, 48)
    made = ik.heic_fixture(picture) or ik.avif_fixture(picture)
    if made is not None:  # a file from a real encoder is understood too
        assert pixels(clean(made)) == pixels(made)


# --- RAW ------------------------------------------------------------------------------------------


def test_nef_with_a_geotagged_preview() -> None:
    preview = ik.jpeg_with_app1(rk.jpeg_of(400, 300), EXIF)
    data = bytearray(rk.make_nef(preview, pad=300_000))
    ifd0 = struct.unpack_from("<I", data, 4)[0]
    gps_at = len(data)
    data += mk._ifd("<", GPS, gps_at, {})
    chained = len(data)  # one more IFD after IFD0, with a GPS pointer
    entries = {0x010F: mk.ascii_("NIKON CORPORATION"), 0x0110: mk.ascii_("NIKON D850")}
    data += mk._ifd("<", entries, chained, {0x8825: gps_at})
    count = struct.unpack_from("<H", data, ifd0)[0]
    struct.pack_into("<I", data, ifd0 + 2 + 12 * count, chained)
    out = clean(bytes(data))
    at = data.index(preview)
    sensor = at + len(preview)
    assert out[sensor : sensor + 300_000] == data[sensor : sensor + 300_000]
    assert scan_of(out[at : at + len(preview)]) == scan_of(preview)


@pytest.mark.anyio
async def test_raf_and_cr3() -> None:
    preview = ik.jpeg_with_app1(rk.jpeg_of(400, 300), EXIF)
    await check(rk.make_raf(preview, pad=5000))
    cr3 = rk.make_cr3(preview, preview, gps=True, pad=9000)
    out = await check(cr3)
    assert out[-9000:] == cr3[-9000:]


# --- Video ----------------------------------------------------------------------------------------


def data_track(handler: bytes, chunks: list[tuple[int, list[int]]]) -> bytes:
    """A track whose samples lie in ``chunks``: [(offset, sizes)]."""
    sizes = [n for _, chunk in chunks for n in chunk]
    stsc = [struct.pack(">III", i, len(chunk), 1) for i, (_, chunk) in enumerate(chunks, 1)]
    stbl = mk.full(b"stsd", struct.pack(">I", 1) + mk.box(b"gpmd", bytes(8)))
    stbl += mk.full(b"stsz", struct.pack(f">II{len(sizes)}I", 0, len(sizes), *sizes))
    stbl += mk.full(b"stsc", struct.pack(">I", len(stsc)) + b"".join(stsc))
    offsets = [o for o, _ in chunks]
    stbl += mk.full(b"co64", struct.pack(f">I{len(offsets)}Q", len(offsets), *offsets))
    hdlr = mk.full(b"hdlr", b"\x00" * 4 + handler + b"\x00" * 12 + b"\x00")
    mdia = mk.box(b"mdia", hdlr + mk.box(b"minf", mk.box(b"stbl", stbl)))
    return mk.box(b"trak", mk.tkhd(0, 0) + mdia)


@pytest.mark.anyio
@pytest.mark.parametrize("at_end", [True, False])
async def test_mp4_atoms_and_keys(at_end: bool) -> None:
    apple = {
        "com.apple.quicktime.make": "Apple",
        "com.apple.quicktime.location.ISO6709": "+37.8199-122.4783+067.000/",
        "com.apple.quicktime.location.name": "San Francisco",
    }
    moov = mk.moov(None, xyz="+37.8199-122.4783/", apple=apple)
    xmp = mk.box(b"uuid", bytes.fromhex("be7acfcb97a942e89c71999491e3afac") + XMP.encode())
    vendor = mk.box(b"uuid", b"0123456789abcdef" + b"37.8199")
    data = mk.mp4(moov, moov_at_end=at_end, mdat_size=20_000)
    data += xmp + vendor + mk.box(b"free", b"GPS 37.8199") + b"insta360 37.8199 trailer"
    out = await check(data)
    mdat = data.index(b"mdat")
    assert out[mdat : mdat + 20_000] == data[mdat : mdat + 20_000]


@pytest.mark.anyio
async def test_a_gps_track_is_blanked_and_the_picture_is_not() -> None:
    head = mk.box(b"ftyp", b"isom" + bytes(4) + b"isom")
    body = random.Random(1).randbytes(3000)
    log = b"GPS5 37.8199 -122.4783 "
    mdat = mk.box(b"mdat", body + log * 2 + body + log)
    at = len(head) + 8
    chunks = [(at + 3000, [len(log)] * 2), (at + 6000 + 2 * len(log), [len(log)])]
    moov = mk.box(b"moov", mk.moov(None)[8:] + data_track(b"meta", chunks))
    data = head + mdat + moov
    out = await check(data, had=False)
    assert out[at : at + 3000] == body and out[at + 3000 + 2 * len(log) :][:3000] == body
    assert b"gpmd" not in out and b"GPS5" not in out
    with pytest.raises(scrub.Unsafe):  # its samples may be anywhere in a fragmented file
        scrub.plan(BytesSource(data + mk.box(b"moof", bytes(16))))


@pytest.mark.parametrize(
    "data",
    [
        b"\x1a\x45\xdf\xa3" + bytes(64),  # a damaged Matroska file
        b"RIFF\x40\x00\x00\x00AVI LIST" + bytes(64),
        b"G" + bytes(187) + b"G",  # MPEG-TS
        b"\x00MRM" + bytes(64),
        b"FOVb" + bytes(64),
        b"II\x1a\x00\x00\x00HEAPCCDR" + bytes(64),
        b"not a picture at all, just text",
        b"",
        mk.box(b"ftyp", b"isom" + bytes(4)) + mk.box(b"mdat", bytes(64)),  # no moov
    ],
)
def test_what_cannot_be_cleaned_is_unsafe(data: bytes) -> None:
    with pytest.raises(scrub.Unsafe):
        scrub.plan(BytesSource(data))


def ebml(ident: str, body: bytes, *, unknown: bool = False) -> bytes:
    size = b"\x01" + b"\xff" * 7 if unknown else (len(body) | 1 << 56).to_bytes(8, "big")
    return bytes.fromhex(ident) + size + body


def webm(*, track: int = 1, live: bool = False) -> bytes:
    tracks = ebml("1654ae6b", ebml("ae", ebml("83", bytes([track]))))
    cluster = ebml("1f43b675", ebml("e7", b"\x00") + ebml("a3", bytes(range(200))), unknown=live)
    tags = ebml("1254c367", b"LOCATION +37.8199-122.4783/")
    segment = ebml("18538067", ebml("1549a966", b"info") + tracks + cluster + tags, unknown=live)
    return ebml("1a45dfa3", b"webm") + segment


@pytest.mark.parametrize("live", [False, True])
def test_webm_tags(live: bool) -> None:
    data = webm(live=live)
    out = clean(data)
    assert b"LOCATION" not in out and bytes(range(200)) in out
    at = data.index(bytes.fromhex("1254c367"))
    assert out[:at] == data[:at]
    void = len(data) - at - 9  # one Void element where the tags were
    assert out[at:] == b"\xec" + (void | 1 << 56).to_bytes(8, "big") + bytes(void)
    with pytest.raises(scrub.Unsafe):
        scrub.plan(BytesSource(webm(track=0x11, live=live)))


# --- Patches and hostile input ------------------------------------------------------------------


@pytest.mark.anyio
async def test_patches_apply_to_any_part_of_a_stream() -> None:
    data = random.Random(7).randbytes(5000)
    patches = scrub.Patches()
    patches.add(scrub.Patch(10, 100, b"\x00"))
    patches.add(scrub.Patch(50, 20, bytes(range(20))))  # over the first
    patches.add(scrub.Patch(4000, 500, b" "))
    patches.add(scrub.Patch(3990, 20, b"\x01"))  # over the start of the last
    want = bytearray(data)
    want[10:110] = bytes(100)
    want[50:70] = bytes(range(20))
    want[4000:4500] = b" " * 500
    want[3990:4010] = b"\x01" * 20
    stored = scrub.decode(scrub.encode(patches.items))
    assert scrub.patch_bytes(data, 0, stored) == bytes(want)

    async def pieces(start: int, end: int, step: int) -> AsyncIterator[bytes]:
        for at in range(start, end, step):
            yield data[at : min(at + step, end)]

    for start, end, step in ((0, 5000, 64), (55, 60, 2), (105, 4005, 1000), (4499, 5000, 7)):
        got = [c async for c in scrub.apply(pieces(start, end, step), stored, start)]
        assert b"".join(got) == bytes(want[start:end])


def test_damaged_files_never_raise_anything_else() -> None:
    preview = ik.jpeg_with_app1(rk.jpeg_of(80, 60), EXIF)
    samples = [
        with_segments(real_jpeg(64, 48), exif_segment(EXIF), (0xED, iptc())),
        mk.png(exif=EXIF, xmp=XMP),
        mk.webp(exif=EXIF),
        mk.heic(EXIF),
        rk.make_cr3(preview, preview, gps=True),
        mk.mp4(mk.moov(None, xyz="+37.8199-122.4783/"), moov_at_end=True, mdat_size=500),
        webm(),
    ]
    rng = random.Random(5)
    for sample in samples:
        for _ in range(150):
            data = bytearray(sample)
            for _ in range(rng.randint(1, 8)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            data = data[: rng.choice([len(data), rng.randrange(1, len(data))])]
            try:
                patches = scrub.plan(BytesSource(bytes(data)))
            except scrub.Unsafe:
                continue
            assert all(p.offset >= 0 and p.end <= len(data) for p in patches)
            assert len(scrub.patch_bytes(bytes(data), 0, patches)) == len(data)


def test_a_large_jpeg_is_read_in_blocks() -> None:
    big = bytearray(with_segments(real_jpeg(), exif_segment(EXIF)))
    big[-2:-2] = bytes(20 * 1024 * 1024)  # more compressed data

    class Counting(BytesSource):
        largest = 0

        def read(self, offset: int, length: int) -> bytes:
            data = super().read(offset, length)
            self.largest = max(self.largest, len(data))
            return data

    src = Counting(bytes(big))
    assert scrub.plan(src)
    assert src.largest <= scrub.SCAN_BLOCK + 1
