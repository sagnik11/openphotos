"""Exports without a database (OP-064): file names for three systems, the sidecars, how a library is
cut into parts, the order of an album, and flat memory for 20 GB."""

import json
import os
import re
import tracemalloc
import uuid
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset
from openphotos.export import service, sidecars
from openphotos.export.names import MAX_BYTES, MAX_CHARS, Names, safe_name
from openphotos.export.progress import MAX_ENTRIES, Transfers
from openphotos.export.service import SIDECAR_BYTES, Labels, Member, Reader, in_order, split
from openphotos.ids import uuid7
from openphotos.media.delivery import VARIANTS, Target
from openphotos.sharing.downloads import Planned
from openphotos.sharing.zipstream import ZipEntry, archive_size, stream_zip
from openphotos.storage import MemoryStore

T0 = datetime(2024, 5, 1, 9, 3, 7)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- Names ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("IMG_0001.jpg", "IMG_0001.jpg"),
        ("CON", "_CON"),
        ("nul.jpg", "_nul.jpg"),
        ("nul.tar.gz", "_nul.tar.gz"),
        ("com1.CR3", "_com1.CR3"),
        ("COM\u00b9.jpg", "_COM\u00b9.jpg"),
        ("console.jpg", "console.jpg"),
        ("holiday. . .", "holiday"),
        ("..", "file"),
        (".", "file"),
        ("", "file"),
    ],
)
def test_names_that_one_system_refuses(name: str, safe: str) -> None:
    assert safe_name(name) == safe


@pytest.mark.parametrize(
    "name",
    [
        "../../etc/passwd",
        "..\\..\\Windows\\win.ini",
        "C:\\Users\\a.jpg",
        "/abs/olute.jpg",
        'a<b>c:d"e|f?g*h.jpg',
        "line\nbreak\r\0.jpg",
        "\u202egpj.exe",
        "x" * 500 + ".jpg",
        "\U0001f600" * 200 + ".heic",
        "\u00e9" * 300,
        "a." + "b" * 300,
        " .hidden .jpg ",
    ],
)
def test_a_name_is_always_one_plain_segment(name: str) -> None:
    safe = safe_name(name)
    assert safe and safe not in {".", ".."}
    assert not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f\u202a-\u202e]', safe)
    assert safe == safe.strip(" ") and not safe.endswith(".")
    assert len(safe) <= MAX_CHARS and len(safe.encode()) <= MAX_BYTES
    if name.endswith((".jpg", ".heic")):
        assert safe.endswith(name[name.rindex(".") :])


def test_a_path_is_given_once_on_any_file_system() -> None:
    names = Names()
    assert names.take("p", "IMG.jpg") == "p/IMG.jpg"
    assert names.take("p", "img.JPG") == "p/img (2).JPG"
    assert names.take("p", "IMG.jpg") == "p/IMG (3).jpg"
    assert names.take("q", "IMG.jpg") == "q/IMG.jpg"
    # macOS may store e + combining accent for what others store as one letter.
    assert names.take("p", "caf\u00e9.jpg") == "p/caf\u00e9.jpg"
    assert names.take("p", "cafe\u0301.jpg") == "p/caf\u00e9 (2).jpg"
    assert names.take("a", "St. Ives 1.5", ".json") == "a/St. Ives 1.5.json"
    assert names.take("a", "st. ives 1.5", ".json") == "a/st. ives 1.5 (2).json"


# --- Sidecars ---------------------------------------------------------------------------------


def an_asset(**columns: object) -> Asset:
    fields: dict[str, object] = {
        "id": uuid7(),
        "sha256": "ab" * 32,
        "file_name": 'Tom & "Jerry" <1>.jpg',
        "bytes": 1234,
        "mime": "image/jpeg",
        "kind": "photo",
        "is_raw": False,
        "favorite": True,
        "taken_at_local": T0,
        "tz_offset_min": -210,
        "taken_at_utc": datetime(2024, 5, 1, 12, 33, 7, tzinfo=UTC),
        "taken_at_source": "user",
        "taken_at_confidence": "high",
        "taken_at_original": {"local": "2023-01-01T00:00:00", "source": "exif"},
        "uploaded_at": datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        "gps_lat": -33.8567844,
        "gps_lon": 151.2152967,
        "gps_alt": -4.5,
        "gps_source": "user",
    }
    return Asset(**(fields | columns))


NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
NS = {
    "exif": "http://ns.adobe.com/exif/1.0/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "openphotos": sidecars.NAMESPACE,
}


def xmp_fields(asset: Asset) -> dict[str, str]:
    root = ET.fromstring(sidecars.xmp(asset).decode())  # noqa: S314 - written by us
    rdf = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
    description = root.find(f"{rdf}RDF/{rdf}Description")
    assert description is not None
    prefixes = {uri: prefix for prefix, uri in NS.items()}
    out = {}
    for key, value in description.attrib.items():
        uri, _, name = key[1:].partition("}")
        if uri in prefixes:
            out[f"{prefixes[uri]}:{name}"] = value
    return out


def test_xmp_says_date_place_and_favorite() -> None:
    fields = xmp_fields(an_asset())
    assert fields["exif:DateTimeOriginal"] == "2024-05-01T09:03:07-03:30"
    assert fields["photoshop:DateCreated"] == "2024-05-01T09:03:07-03:30"
    assert fields["exif:GPSLatitude"] == "33,51.4070640S"
    assert fields["exif:GPSLongitude"] == "151,12.9178020E"
    assert (fields["exif:GPSAltitude"], fields["exif:GPSAltitudeRef"]) == ("4500/1000", "1")
    assert fields["xmp:Rating"] == "5" and fields["openphotos:Favorite"] == "True"
    assert "openphotos:LocationRemoved" not in fields


def test_xmp_of_a_photo_with_nothing_known() -> None:
    bare = an_asset(
        favorite=False, taken_at_local=None, tz_offset_min=None, gps_lat=None, gps_lon=None,
        gps_alt=None, gps_source=None,
    )  # fmt: skip
    assert xmp_fields(bare) == {}
    removed = an_asset(gps_lat=None, gps_lon=None, gps_alt=None, tz_offset_min=None)
    fields = xmp_fields(removed)
    assert fields["openphotos:LocationRemoved"] == "True"
    assert fields["exif:DateTimeOriginal"] == "2024-05-01T09:03:07"
    assert not any("GPS" in name for name in fields)


def test_xmp_has_the_tags_as_keywords() -> None:
    words = ["Beach", "Tom & <Jerry>", 'a "b"', "süd, 海"]
    text = sidecars.xmp(an_asset(), tags=words).decode()
    root = ET.fromstring(text)  # noqa: S314 - written by us
    rdf = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
    subject = root.find(f"{rdf}RDF/{rdf}Description/{{http://purl.org/dc/elements/1.1/}}subject")
    assert subject is not None
    assert [li.text for li in subject.findall(f"{rdf}Bag/{rdf}li")] == words
    assert "exif:DateTimeOriginal" in text  # the rest is as without tags
    assert "dc:" not in sidecars.xmp(an_asset()).decode()


def test_names_of_people_are_there_only_when_asked_for() -> None:
    names = ["Zoë <3", "Tom & Jerry\x0b"]
    both = sidecars.xmp(an_asset(), tags=["Beach"], people=names).decode()
    root = ET.fromstring(both)  # noqa: S314 - written by us
    iptc, rdf = "http://iptc.org/std/Iptc4xmpExt/2008-02-29/", NS_RDF
    found = root.findall(f".//{{{iptc}}}PersonInImage/{{{rdf}}}Bag/{{{rdf}}}li")
    dc = "http://purl.org/dc/elements/1.1/"
    keywords = root.findall(f".//{{{dc}}}subject/{{{rdf}}}Bag/{{{rdf}}}li")
    assert [li.text for li in keywords] == ["Beach"]
    assert [li.text for li in found] == ["Zoë <3", "Tom & Jerry"]  # XML cannot hold the last sign
    assert b"PersonInImage" not in sidecars.xmp(an_asset())
    given: dict[str, Any] = {"camera": None, "location_original": None, "paired_with": None}
    assert sidecars.photo(an_asset(), **given, albums=[], people=names)["people"] == names
    assert sidecars.photo(an_asset(), **given, albums=[], people=[])["people"] == []
    assert "people" not in sidecars.photo(an_asset(), **given, albums=[])
    about = {"started": date(2026, 12, 22), "part": 1, "parts": 1}
    assert b"says who is in your photos" in sidecars.readme(**about, people=True)
    assert b"who is in" not in sidecars.readme(**about)


def test_a_coordinate_never_rounds_to_sixty_minutes() -> None:
    fields = xmp_fields(an_asset(gps_lat=10.999999999999, gps_lon=-0.0000001))
    assert fields["exif:GPSLatitude"] == "11,00.0000000N"
    assert fields["exif:GPSLongitude"] == "0,00.0000060W"


def test_json_sidecar_keeps_name_dates_and_the_files_own_values() -> None:
    about = sidecars.photo(
        an_asset(),
        camera=None,
        location_original={"lat": 1.0, "lon": 2.0},
        paired_with=None,
        albums=[{"id": "x", "name": "Goa"}],
    )
    data = json.loads(sidecars.to_json(about))
    assert data["format"] == "openphotos-photo" and data["version"] == 1
    assert data["fileName"] == 'Tom & "Jerry" <1>.jpg'
    assert data["takenAt"]["local"] == "2024-05-01T09:03:07"
    assert data["takenAt"]["source"] == "user"
    assert data["takenAtOriginal"]["source"] == "exif"
    assert data["location"]["lat"] == -33.8567844
    assert data["locationOriginal"] == {"lat": 1.0, "lon": 2.0}
    assert data["favorite"] is True and data["locationRemoved"] is False


# --- Parts ------------------------------------------------------------------------------------


def ids(n: int) -> list[uuid.UUID]:
    return [uuid.UUID(int=i + 1) for i in range(n)]


def test_split_by_size_and_a_file_larger_than_a_part() -> None:
    a, b, c, d, e = ids(5)
    size = 1000 + SIDECAR_BYTES
    parts = split([(a, 1000), (b, 1000), (c, 90_000), (d, 1000), (e, 1000)], 2 * size)
    assert [(p.first, p.last, p.files, p.bytes) for p in parts] == [
        (a, b, 2, 2000),
        (c, c, 1, 90_000),
        (d, e, 2, 2000),
    ]
    assert split([], 1000) == []


def test_split_by_number_of_files() -> None:
    parts = split([(i, 1) for i in ids(service.MAX_PART_FILES + 1)], 10**12)
    assert [p.files for p in parts] == [service.MAX_PART_FILES, 1]


def test_labels() -> None:
    labels = Labels(uuid7(), date(2026, 12, 22), part=2, parts=14)
    assert labels.folder == "openphotos-2026-12-22-part-02"
    assert labels.file_name(None) == "OpenPhotos export 2026-12-22 part 02 of 14.zip"
    one = Labels(uuid7(), date(2026, 12, 22), part=1, parts=1)
    assert one.file_name("Goa: 2024/25") == "Goa_ 2024_25 export 2026-12-22.zip"


def test_album_order_survives_new_ids() -> None:
    """Photos added in one go share a moment; the export gives each its own."""
    a, b, c, d = ids(4)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    later = T0 + timedelta(days=1)
    members = [
        Member(c, None, now, T0),
        Member(a, None, now, later),
        Member(b, None, now, T0),
        Member(d, Decimal("1.50"), now, later),
    ]
    ordered = in_order(members)
    assert [m.asset_id for m in ordered] == [d, b, c, a]
    assert [m.tie for m in ordered] == [0, 0, 1, 2]
    assert {m.added_at for m in ordered} == {now}  # the true time is not touched
    # One that really was added a microsecond later still comes after them.
    e = Member(ids(5)[4], None, now + timedelta(microseconds=1), T0)
    assert [(m.asset_id, m.tie) for m in in_order([*members, e])][-1] == (e.asset_id, 2)


def test_progress_is_per_user_and_bounded() -> None:
    transfers = Transfers()
    alice, bob = uuid7(), uuid7()
    first = transfers.open(alice, "t", 10)
    assert transfers.get(alice, "t") is first and transfers.get(bob, "t") is None
    assert transfers.open(alice, "t", 10) is not first
    for i in range(MAX_ENTRIES):
        transfers.open(bob, str(i), 1)
    assert transfers.get(alice, "t") is None


# --- Memory -----------------------------------------------------------------------------------

GB = 1000**3


@pytest.mark.anyio
async def test_memory_is_flat_for_20_gb() -> None:
    """20 GB through what a real export goes through: read from the bucket, decrypt, check, ZIP64.

    1,250 photos of 16 MB with sidecars, all read from one encrypted object, so that the bucket
    does not take the memory. The archive's own peak must stay far below a single photo.
    """
    size = 16 * 10**6
    count = 20 * GB // size
    library_id, object_id = uuid7(), uuid7()
    kek = Kek(KekKind.LIBRARY, library_id, 1, os.urandom(32))
    estore = EncryptedStore(MemoryStore())
    key = f"o/{object_id.hex[-2:]}/{object_id}"
    written = await estore.put(key, bytes(size), kek=kek, role=Role.ORIGINAL, object_id=object_id)
    target = Target(
        asset_id=uuid7(),
        library_id=library_id,
        object_id=object_id,
        key=key,
        role="original",
        header=written.header,
        plaintext_bytes=size,
        key_version=1,
        variant=VARIANTS["original"],
        mime="image/jpeg",
        file_name="a.jpg",
    )
    about = sidecars.xmp(an_asset())
    entries: list[ZipEntry] = []
    for i in range(count):
        entries.append(ZipEntry(f"photos/{i}.jpg", size, T0, ref=target))
        entries.append(ZipEntry(f"photos/{i}.jpg.xmp", len(about), T0, ref=about))
    reader = Reader(estore, Planned(entries=entries, keks={(library_id, 1): kek}))

    seen = 0
    early = 0
    tracemalloc.start()
    try:
        stream: AsyncIterator[bytes] = stream_zip(entries, reader)
        async for chunk in stream:
            seen += len(chunk)
            if not early and seen > GB:
                early = tracemalloc.get_traced_memory()[1]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert seen == archive_size(entries) > 20 * GB
    # What grows is the archive's directory, some hundred bytes per file.
    assert peak < 8 * 10**6, f"peak {peak}"
    assert peak - early < 2 * 10**6, f"{early} after 1 GB, {peak} after 20 GB"
    print(f"export of {seen / GB:.1f} GB: peak {peak / 10**6:.2f} MB")
