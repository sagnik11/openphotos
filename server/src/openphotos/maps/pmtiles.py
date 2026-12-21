"""PMTiles v3: the parts of the format the server needs (header, directories).

Spec: https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md (public domain / BSD-3).
The server never decodes tiles. It serves byte ranges of the archive and the browser's PMTiles
reader does the rest, so this module only validates a file before it is registered and lets
``scripts/build_world_basemap.py`` write the bundled archive.

``validate_archive`` is deliberately strict about the structure it relies on (magic, version,
sections inside the file, a readable root directory) and lenient about what it does not.
"""

import gzip
import json
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass

MAGIC = b"PMTiles"
HEADER_BYTES = 127
VERSION = 3
ROOT_FETCH_BYTES = 16_384  # what a reader fetches first: the header and, ideally, the root

COMPRESSION_NONE = 1
COMPRESSION_GZIP = 2
TILE_TYPE_MVT = 1

_LAYOUT = struct.Struct("<7sB11QBBBBBBiiiiBii")
if _LAYOUT.size != HEADER_BYTES:  # pragma: no cover - a typo in the layout string
    raise RuntimeError("PMTiles header layout is not 127 bytes")

# Refuse absurd sizes before allocating for them.
MAX_DIRECTORY_BYTES = 8 * 1024 * 1024
MAX_METADATA_BYTES = 4 * 1024 * 1024
MAX_DIRECTORY_ENTRIES = 5_000_000


class InvalidPMTiles(ValueError):
    """The bytes are not a usable PMTiles v3 archive. The message is safe to show the user."""


@dataclass(frozen=True, slots=True)
class Header:
    root_offset: int
    root_length: int
    metadata_offset: int
    metadata_length: int
    leaf_offset: int
    leaf_length: int
    data_offset: int
    data_length: int
    addressed_tiles: int
    tile_entries: int
    tile_contents: int
    clustered: bool
    internal_compression: int
    tile_compression: int
    tile_type: int
    min_zoom: int
    max_zoom: int
    min_lon_e7: int
    min_lat_e7: int
    max_lon_e7: int
    max_lat_e7: int
    center_zoom: int
    center_lon_e7: int
    center_lat_e7: int

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """``(west, south, east, north)`` in degrees."""
        return (
            self.min_lon_e7 / 1e7,
            self.min_lat_e7 / 1e7,
            self.max_lon_e7 / 1e7,
            self.max_lat_e7 / 1e7,
        )

    def pack(self) -> bytes:
        return _LAYOUT.pack(
            MAGIC, VERSION,
            self.root_offset, self.root_length, self.metadata_offset, self.metadata_length,
            self.leaf_offset, self.leaf_length, self.data_offset, self.data_length,
            self.addressed_tiles, self.tile_entries, self.tile_contents,
            int(self.clustered), self.internal_compression, self.tile_compression, self.tile_type,
            self.min_zoom, self.max_zoom,
            self.min_lon_e7, self.min_lat_e7, self.max_lon_e7, self.max_lat_e7,
            self.center_zoom, self.center_lon_e7, self.center_lat_e7,
        )  # fmt: skip

    def end(self) -> int:
        """The size the file must have at least: the end of the last section."""
        return max(
            self.root_offset + self.root_length,
            self.metadata_offset + self.metadata_length,
            self.leaf_offset + self.leaf_length,
            self.data_offset + self.data_length,
        )


def parse_header(data: bytes) -> Header:
    """Parse the first 127 bytes. Raises ``InvalidPMTiles`` for anything else."""
    if len(data) < HEADER_BYTES:
        raise InvalidPMTiles("The file is too short to be a PMTiles archive.")
    if data[:7] != MAGIC:
        raise InvalidPMTiles("This is not a PMTiles file (the first bytes are not 'PMTiles').")
    if data[7] != VERSION:
        raise InvalidPMTiles(f"Only PMTiles version 3 is supported (this file is v{data[7]}).")
    (
        _magic, _version,
        root_offset, root_length, metadata_offset, metadata_length,
        leaf_offset, leaf_length, data_offset, data_length,
        addressed, entries, contents,
        clustered, internal_compression, tile_compression, tile_type,
        min_zoom, max_zoom,
        min_lon, min_lat, max_lon, max_lat,
        center_zoom, center_lon, center_lat,
    ) = _LAYOUT.unpack(data[:HEADER_BYTES])  # fmt: skip
    return Header(
        root_offset, root_length, metadata_offset, metadata_length,
        leaf_offset, leaf_length, data_offset, data_length,
        addressed, entries, contents,
        bool(clustered), internal_compression, tile_compression, tile_type,
        min_zoom, max_zoom, min_lon, min_lat, max_lon, max_lat,
        center_zoom, center_lon, center_lat,
    )  # fmt: skip


# --- Directories ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Entry:
    tile_id: int
    offset: int
    length: int
    run_length: int  # 0: this entry points at a leaf directory


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise InvalidPMTiles("A directory ends in the middle of a number.")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise InvalidPMTiles("A directory holds a number that is too large.")


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def decode_directory(raw: bytes) -> list[Entry]:
    """Decode a directory that is already decompressed."""
    count, pos = _read_varint(raw, 0)
    if count > MAX_DIRECTORY_ENTRIES:
        raise InvalidPMTiles("A directory claims too many entries.")
    ids: list[int] = []
    last = 0
    for _ in range(count):
        delta, pos = _read_varint(raw, pos)
        last += delta
        ids.append(last)
    runs: list[int] = []
    for _ in range(count):
        v, pos = _read_varint(raw, pos)
        runs.append(v)
    lengths: list[int] = []
    for _ in range(count):
        v, pos = _read_varint(raw, pos)
        lengths.append(v)
    entries: list[Entry] = []
    previous_end = 0
    for i in range(count):
        v, pos = _read_varint(raw, pos)
        offset = previous_end if (v == 0 and i > 0) else v - 1
        if offset < 0:
            raise InvalidPMTiles("A directory entry has an invalid offset.")
        entries.append(Entry(ids[i], offset, lengths[i], runs[i]))
        previous_end = offset + lengths[i]
    return entries


def encode_directory(entries: list[Entry]) -> bytes:
    """Encode (without compression); the writer compresses it."""
    out = bytearray(_varint(len(entries)))
    last = 0
    for e in entries:
        out += _varint(e.tile_id - last)
        last = e.tile_id
    for e in entries:
        out += _varint(e.run_length)
    for e in entries:
        out += _varint(e.length)
    previous_end = 0
    for i, e in enumerate(entries):
        if i > 0 and e.offset == previous_end:
            out += _varint(0)
        else:
            out += _varint(e.offset + 1)
        previous_end = e.offset + e.length
    return bytes(out)


def decompress(data: bytes, compression: int, *, limit: int) -> bytes:
    """Decompress an internal section (directory or metadata), refusing bombs."""
    if compression == COMPRESSION_NONE:
        out = data
    elif compression == COMPRESSION_GZIP:
        try:
            out = zlib.decompressobj(wbits=31).decompress(data, limit + 1)
        except zlib.error:
            raise InvalidPMTiles("A directory or the metadata is not valid gzip data.") from None
    else:
        raise InvalidPMTiles("Only uncompressed and gzip-compressed directories are supported.")
    if len(out) > limit:
        raise InvalidPMTiles("A directory or the metadata is too large.")
    return out


def compress(data: bytes) -> bytes:
    return gzip.compress(data, compresslevel=9, mtime=0)


# --- Validation -------------------------------------------------------------------------------

#: ``read(offset, length)`` returns exactly that many bytes (fewer only at the end of the file).
Reader = Callable[[int, int], bytes]


@dataclass(frozen=True, slots=True)
class ArchiveInfo:
    header: Header
    size: int
    metadata: dict[str, object]


def validate_archive(read: Reader, size: int) -> ArchiveInfo:
    """Check that ``size`` bytes behind ``read`` are a PMTiles v3 vector-tile archive we can serve.

    Reads the header, the root directory and the metadata only (a few KiB), never the tiles.
    """
    if size < HEADER_BYTES:
        raise InvalidPMTiles("The file is too short to be a PMTiles archive.")
    h = parse_header(read(0, HEADER_BYTES))
    if h.end() > size:
        raise InvalidPMTiles("The file is shorter than its header says (an incomplete download?).")
    if h.root_offset < HEADER_BYTES or h.root_length == 0 or h.root_length > MAX_DIRECTORY_BYTES:
        raise InvalidPMTiles("The root directory is missing or has an invalid size.")
    if h.tile_type != TILE_TYPE_MVT:
        raise InvalidPMTiles("Only vector (MVT) tile archives can be used for the map.")
    if h.min_zoom > h.max_zoom or h.max_zoom > 30:
        raise InvalidPMTiles("The zoom range in the header is invalid.")
    if not (
        -180e7 <= h.min_lon_e7 <= h.max_lon_e7 <= 180e7
        and -90e7 <= h.min_lat_e7 <= h.max_lat_e7 <= 90e7
    ):
        raise InvalidPMTiles("The bounds in the header are invalid.")
    if h.internal_compression not in (COMPRESSION_NONE, COMPRESSION_GZIP):
        raise InvalidPMTiles("Only uncompressed and gzip-compressed directories are supported.")
    root = decode_directory(
        decompress(
            read(h.root_offset, h.root_length), h.internal_compression, limit=MAX_DIRECTORY_BYTES
        )
    )
    if not root:
        raise InvalidPMTiles("The archive has no tiles.")
    for e in root:
        if e.run_length == 0:
            if e.offset + e.length > h.leaf_length:
                raise InvalidPMTiles("A directory points outside the leaf directories.")
        elif e.offset + e.length > h.data_length:
            raise InvalidPMTiles("A directory points outside the tile data.")
    metadata: dict[str, object] = {}
    if h.metadata_length:
        if h.metadata_length > MAX_METADATA_BYTES:
            raise InvalidPMTiles("The metadata is too large.")
        raw = decompress(
            read(h.metadata_offset, h.metadata_length),
            h.internal_compression,
            limit=MAX_METADATA_BYTES,
        )
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise InvalidPMTiles("The metadata is not valid JSON.") from None
        if isinstance(parsed, dict):
            metadata = {str(k): v for k, v in parsed.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return ArchiveInfo(h, size, metadata)
