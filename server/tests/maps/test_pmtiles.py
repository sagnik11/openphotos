"""PMTiles header and directory handling, and the archive that ships in the image."""

import hashlib
import json
from pathlib import Path

import pytest
from mapskit import make_archive

from openphotos.config import DEFAULT_MAPS_DIR
from openphotos.maps import pmtiles as pm
from openphotos.maps.bundled import BUNDLED_FILE, BUNDLED_INFO, load_bundled


def validate(data: bytes) -> pm.ArchiveInfo:
    return pm.validate_archive(lambda o, n: data[o : o + n], len(data))


def test_valid_archive_is_accepted() -> None:
    info = validate(make_archive(tiles=7, max_zoom=2))
    assert info.header.max_zoom == 2
    assert info.header.addressed_tiles == 7
    assert info.header.bounds == (-180.0, -85.0, 180.0, 85.0)
    assert "attribution" in info.metadata


def test_header_round_trips() -> None:
    data = make_archive()
    assert pm.parse_header(data).pack() == data[: pm.HEADER_BYTES]


def test_not_pmtiles_is_refused() -> None:
    with pytest.raises(pm.InvalidPMTiles, match="not a PMTiles"):
        validate(b"<!doctype html>" + b"x" * 400)
    with pytest.raises(pm.InvalidPMTiles, match="too short"):
        validate(b"PMTiles\x03")


def test_other_versions_are_refused() -> None:
    data = bytearray(make_archive())
    data[7] = 2
    with pytest.raises(pm.InvalidPMTiles, match="version 3"):
        validate(bytes(data))


def test_truncated_file_is_refused() -> None:
    data = make_archive()
    with pytest.raises(pm.InvalidPMTiles, match="incomplete"):
        validate(data[:-20])


def test_raster_archives_are_refused() -> None:
    with pytest.raises(pm.InvalidPMTiles, match="vector"):
        validate(make_archive(tile_type=2))


def test_bad_metadata_is_refused() -> None:
    with pytest.raises(pm.InvalidPMTiles, match="JSON"):
        validate(make_archive(metadata_bytes=pm.compress(b"not json")))
    with pytest.raises(pm.InvalidPMTiles, match="gzip"):
        validate(make_archive(metadata_bytes=b"plain, not gzip"))


def test_bad_bounds_are_refused() -> None:
    with pytest.raises(pm.InvalidPMTiles, match="bounds"):
        validate(make_archive(bounds=(0, 0, 2_000_000_000, 100)))


def test_directory_round_trip() -> None:
    entries = [
        pm.Entry(0, 0, 10, 1),
        pm.Entry(1, 10, 5, 3),  # contiguous with the previous one: offset 0 on the wire
        pm.Entry(9, 100, 7, 1),  # a gap
        pm.Entry(20, 100, 7, 1),  # the same tile body as the previous entry (deduplicated)
    ]
    assert pm.decode_directory(pm.encode_directory(entries)) == entries


def test_directory_bombs_are_refused() -> None:
    bomb = pm.compress(b"\x00" * (pm.MAX_DIRECTORY_BYTES + 10))
    with pytest.raises(pm.InvalidPMTiles, match="too large"):
        pm.decompress(bomb, pm.COMPRESSION_GZIP, limit=pm.MAX_DIRECTORY_BYTES)


# --- The archive that ships -------------------------------------------------------------------


def test_bundled_world_archive_matches_its_record() -> None:
    info = json.loads((DEFAULT_MAPS_DIR / BUNDLED_INFO).read_text(encoding="utf-8"))
    path = DEFAULT_MAPS_DIR / BUNDLED_FILE
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    assert digest.hexdigest() == info["sha256"]
    assert path.stat().st_size == info["size"]

    with path.open("rb") as f:

        def read(offset: int, length: int) -> bytes:
            f.seek(offset)
            return f.read(length)

        archive = pm.validate_archive(read, path.stat().st_size)
    assert (archive.header.min_zoom, archive.header.max_zoom) == (info["minZoom"], info["maxZoom"])
    assert archive.header.tile_compression == pm.COMPRESSION_GZIP
    # The first request of a reader is the first 16 KiB: the root directory must be inside it.
    assert archive.header.root_offset + archive.header.root_length <= pm.ROOT_FETCH_BYTES
    # What the licence requires: the credit is in the record and in the file.
    assert "OpenStreetMap" in info["attribution"]
    assert info["license"] == "ODbL-1.0"
    assert "OpenStreetMap" in str(archive.metadata["attribution"])


def test_bundled_loader(tmp_path: Path) -> None:
    bundled = load_bundled(DEFAULT_MAPS_DIR)
    assert bundled is not None
    assert bundled.name.startswith("world-") and len(bundled.name) == len("world-") + 8
    assert load_bundled(tmp_path) is None  # nothing there: unusable, not a crash
