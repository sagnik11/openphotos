"""A minimal streaming ZIP writer: stored entries (no compression), ZIP64 where needed.

Written here instead of taken from a library because the input is an async stream of decrypted
chunks and memory must stay flat for archives of tens of GB: each file's bytes pass straight
through (CRC-32 computed on the way) and nothing is buffered. The maintained libraries
considered either buffer, need the CRC up front, or are synchronous (stream-zip's store mode
needs the size and CRC in advance; zipstream-ng is synchronous).

Format (PKWARE APPNOTE 6.3.10):

* Every entry is method 0 (stored) with general-purpose flag bit 3: the local header carries no
  CRC and sizes, a data descriptor after the data does. Bit 11 marks UTF-8 names.
* An entry of 4 GiB or more gets the ZIP64 extra field in its local header (sizes 0, filled in by
  the 24-byte ZIP64 data descriptor) and in its central directory record. An entry that only
  starts beyond 4 GiB gets the extra field in the central directory (for the offset) alone.
* The ZIP64 end-of-central-directory record and locator are written when the entry count, the
  directory size or its offset do not fit the classic fields. Small archives stay classic ZIP, for
  the widest compatibility.

Sizes are known in advance (``stored_objects.plaintext_bytes``), so the archive's total length is
known before the first byte (``archive_size``), and the response carries a Content-Length. If a
file then yields a different number of bytes, ``ZipSizeError`` stops the stream (the client sees a
reset connection, never a silently wrong archive).
"""

import struct
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

MAX16 = 0xFFFF
MAX32 = 0xFFFFFFFF
_LOCAL = 0x04034B50
_DESCRIPTOR = 0x08074B50
_CENTRAL = 0x02014B50
_END = 0x06054B50
_END64 = 0x06064B50
_LOCATOR64 = 0x07064B50
_FLAGS = 0x0008 | 0x0800  # data descriptor, UTF-8 names
_V20 = 20
_V45 = 45  # ZIP64
_MADE_BY = (3 << 8) | _V45  # UNIX, spec 4.5
_EXTERNAL_ATTR = 0o100644 << 16  # a regular file, rw-r--r--


class ZipSizeError(Exception):
    """A file yielded more or fewer bytes than announced."""


@dataclass(frozen=True)
class ZipEntry:
    name: str
    size: int
    modified: datetime  # wall clock, written as DOS date and time
    ref: object = None  # the caller's handle (what to open)


def _dos_time(when: datetime) -> tuple[int, int]:
    """(time, date) in MS-DOS format; before 1980 is 1980-01-01, after 2107 is 2107-12-31."""
    if when.year < 1980:
        return 0, (1 << 5) | 1
    if when.year > 2107:
        return (23 << 11) | (59 << 5) | 29, (127 << 9) | (12 << 5) | 31
    date = ((when.year - 1980) << 9) | (when.month << 5) | when.day
    time = (when.hour << 11) | (when.minute << 5) | (when.second // 2)
    return time, date


@dataclass(frozen=True)
class _Planned:
    entry: ZipEntry
    name: bytes
    offset: int
    big: bool  # size needs ZIP64 (local extra field, 64-bit descriptor)


class _Plan:
    """Offsets and header lengths, computed once from the sizes."""

    def __init__(self, entries: Sequence[ZipEntry], force_zip64: bool = False) -> None:
        self.force = force_zip64
        self.items: list[_Planned] = []
        offset = 0
        for entry in entries:
            if entry.size < 0:
                raise ValueError("negative size")
            name = entry.name.encode("utf-8")
            if len(name) > MAX16:
                raise ValueError("file name too long")
            big = force_zip64 or entry.size >= MAX32
            self.items.append(_Planned(entry, name, offset, big))
            offset += 30 + len(name) + (20 if big else 0) + entry.size + (24 if big else 16)
        self.directory_offset = offset
        self.directory_size = sum(
            46 + len(p.name) + len(self._central_extra(p)) for p in self.items
        )

    def _central_extra(self, p: _Planned) -> bytes:
        fields = []
        if p.big or p.entry.size >= MAX32:
            fields += [p.entry.size, p.entry.size]  # uncompressed, compressed
        if self.force or p.offset >= MAX32:
            fields.append(p.offset)
        if not fields:
            return b""
        return struct.pack(f"<HH{len(fields)}Q", 0x0001, 8 * len(fields), *fields)

    def local_header(self, p: _Planned) -> bytes:
        time, date = _dos_time(p.entry.modified)
        if p.big:
            extra = struct.pack("<HHQQ", 0x0001, 16, 0, 0)
            sizes = (MAX32, MAX32)
            version = _V45
        else:
            extra, sizes, version = b"", (0, 0), _V20
        head = struct.pack(
            "<IHHHHHIIIHH", _LOCAL, version, _FLAGS, 0, time, date, 0, *sizes,
            len(p.name), len(extra),
        )  # fmt: skip
        return head + p.name + extra

    @staticmethod
    def descriptor(p: _Planned, crc: int) -> bytes:
        if p.big:
            return struct.pack("<IIQQ", _DESCRIPTOR, crc, p.entry.size, p.entry.size)
        return struct.pack("<IIII", _DESCRIPTOR, crc, p.entry.size, p.entry.size)

    def central(self, p: _Planned, crc: int) -> bytes:
        time, date = _dos_time(p.entry.modified)
        extra = self._central_extra(p)
        size32 = MAX32 if (p.big or p.entry.size >= MAX32) else p.entry.size
        offset32 = MAX32 if (self.force or p.offset >= MAX32) else p.offset
        head = struct.pack(
            "<IHHHHHHIIIHHHHHII", _CENTRAL, _MADE_BY, _V45 if extra else _V20, _FLAGS, 0,
            time, date, crc, size32, size32, len(p.name), len(extra), 0, 0, 0,
            _EXTERNAL_ATTR, offset32,
        )  # fmt: skip
        return head + p.name + extra

    def needs_end64(self) -> bool:
        return (
            self.force
            or len(self.items) >= MAX16
            or self.directory_size >= MAX32
            or self.directory_offset >= MAX32
        )

    def end(self) -> bytes:
        count, size, offset = len(self.items), self.directory_size, self.directory_offset
        out = b""
        if self.needs_end64():
            end64_offset = offset + size
            out += struct.pack(
                "<IQHHIIQQQQ", _END64, 44, _MADE_BY, _V45, 0, 0, count, count, size, offset
            )
            out += struct.pack("<IIQI", _LOCATOR64, 0, end64_offset, 1)
        out += struct.pack(
            "<IHHHHIIH", _END, 0, 0, min(count, MAX16), min(count, MAX16),
            min(size, MAX32), min(offset, MAX32), 0,
        )  # fmt: skip
        return out

    def total(self) -> int:
        return (
            self.directory_offset
            + self.directory_size
            + (56 + 20 if self.needs_end64() else 0)
            + 22
        )


def archive_size(entries: Sequence[ZipEntry], *, force_zip64: bool = False) -> int:
    """The exact length of the archive ``stream_zip`` writes for these entries."""
    return _Plan(entries, force_zip64).total()


Opener = Callable[[ZipEntry], Awaitable[AsyncIterator[bytes]]]


async def stream_zip(
    entries: Sequence[ZipEntry], open_entry: Opener, *, force_zip64: bool = False
) -> AsyncIterator[bytes]:
    """The archive, piece by piece. ``open_entry`` returns the file's bytes as an async
    iterator; it is closed (``aclose``) when the file is done or the stream stops."""
    plan = _Plan(entries, force_zip64)
    crcs: list[int] = []
    for p in plan.items:
        yield plan.local_header(p)
        crc = 0
        written = 0
        data = await open_entry(p.entry)
        try:
            async for chunk in data:
                written += len(chunk)
                if written > p.entry.size:
                    raise ZipSizeError(p.entry.name)
                crc = zlib.crc32(chunk, crc)
                yield chunk
        finally:
            close = getattr(data, "aclose", None)
            if close is not None:
                await close()
        if written != p.entry.size:
            raise ZipSizeError(p.entry.name)
        crcs.append(crc)
        yield plan.descriptor(p, crc)
    yield b"".join(plan.central(p, crc) for p, crc in zip(plan.items, crcs, strict=True))
    yield plan.end()
