"""Helpers for the clip tests: a bucket that encrypts a file on disk while it is read (so a sparse
file of many gigabytes costs nothing), box surgery on MP4 files, and what ffmpeg itself makes of a
whole file, to compare with."""

import asyncio
import struct
import subprocess
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import videokit as vk
from deliverykit import KEK, LIBRARY_ID

from openphotos.crypto.ophe import (
    HEADER_LEN,
    ChunkCipher,
    Header,
    Role,
    chunk_count,
    ciphertext_length,
    new_header,
)
from openphotos.media.bmff import iter_boxes
from openphotos.media.clips import Source, Video
from openphotos.media.delivery import VARIANTS, Target
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import ByteRange

TAG = 16


class LazyBucket(MemoryStore):
    """Objects are files on disk, encrypted chunk by chunk when they are asked for. Counts what it
    sends. ``delay``: seconds before the first byte of each answer."""

    def __init__(self, delay: float = 0.0) -> None:
        super().__init__()
        self.delay = delay
        self.sent = 0
        self.requests = 0
        self.open = 0
        self.gate: asyncio.Event | None = None  # when set, answers wait for it
        self._files: dict[str, tuple[Path, Header, ChunkCipher, int]] = {}

    def add(self, path: Path, variant: str = "original", mime: str = "video/quicktime") -> Source:
        object_id = uuid.uuid4()
        role = {"original": Role.ORIGINAL, "video": Role.VIDEO720}[variant]
        header, cipher = new_header(KEK, role=role, object_id=object_id)
        key = f"o/{object_id.hex[-2:]}/{object_id}"
        size = path.stat().st_size
        self._files[key] = (path, header, cipher, size)
        target = Target(
            asset_id=uuid.uuid4(),
            library_id=LIBRARY_ID,
            object_id=object_id,
            key=key,
            role=role.label,
            header=header.encode(),
            plaintext_bytes=size,
            key_version=1,
            variant=VARIANTS[variant],
            mime=mime,
            file_name="clip.mov",
        )
        return Source(target, KEK)

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        path, header, cipher, size = self._files[key]
        chunk = header.chunk_size
        total = ciphertext_length(size, chunk)
        start, stop = byte_range.resolve(total) if byte_range else (0, total)
        self.requests += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._send(path, header, cipher, size, start, stop)

    async def _send(
        self, path: Path, header: Header, cipher: ChunkCipher, size: int, start: int, stop: int
    ) -> AsyncIterator[bytes]:
        chunk = header.chunk_size
        last = chunk_count(size, chunk) - 1
        self.open += 1
        try:
            with path.open("rb") as f:
                if start < HEADER_LEN:
                    piece = header.encode()[start:stop]
                    self.sent += len(piece)
                    yield piece
                    start = HEADER_LEN
                while start < stop:
                    index, skip = divmod(start - HEADER_LEN, chunk + TAG)
                    f.seek(index * chunk)
                    data = cipher.seal(index, index == last, f.read(chunk))
                    piece = data[skip : skip + stop - start]
                    self.sent += len(piece)
                    start += len(piece)
                    yield piece
                    await asyncio.sleep(0)
        finally:
            self.open -= 1


def video(
    original: Source | None, preview: Source | None = None, *, final: bool = True, mime: str = ""
) -> Video:
    some = original or preview
    assert some is not None
    return Video(
        asset_id=some.target.asset_id,
        library_id=LIBRARY_ID,
        file_name="clip.mov",
        mime=mime or some.target.mime,
        original=original,
        preview=preview,
        final=final,
    )


# --- Box surgery ----------------------------------------------------------------------------------

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"udta"}


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def rebuild(data: bytes, change: Callable[[bytes, bytes], bytes | None]) -> bytes:
    """The boxes in ``data`` again, each leaf as ``change(kind, body)`` wants it: a new box, ``b""``
    to drop it, or ``None`` to keep it."""
    out: list[bytes] = []
    for b in iter_boxes(data):
        body = data[b.body : b.end]
        new = change(b.type, body)
        if new is not None:
            out.append(new)
        elif b.type in CONTAINERS:
            out.append(box(b.type, rebuild(body, change)))
        else:
            out.append(data[b.start : b.end])
    return b"".join(out)


def with_hole(source: Path, out: Path, hole: int) -> Path:
    """The same video with ``hole`` empty bytes in the middle of its pictures, on a sparse file: 64
    bits for the size of ``mdat`` and for every offset, and the index at the end."""
    data = source.read_bytes()
    boxes = {b.type: b for b in iter_boxes(data)}
    mdat, moov = boxes[b"mdat"], boxes[b"moov"]
    offsets: list[int] = []

    def collect(kind: bytes, body: bytes) -> bytes | None:
        if kind == b"stco":
            offsets.extend(struct.unpack(f">{(len(body) - 8) // 4}I", body[8:]))
        return None

    index = data[moov.start : moov.end]
    rebuild(index, collect)
    middle = sorted(offsets)[len(offsets) // 2]
    ftyp = data[boxes[b"ftyp"].start : boxes[b"ftyp"].end]
    shift = len(ftyp) + 16 - mdat.body

    def widen(kind: bytes, body: bytes) -> bytes | None:
        if kind != b"stco":
            return None
        old = struct.unpack(f">{(len(body) - 8) // 4}I", body[8:])
        new = [o + shift + (hole if o >= middle else 0) for o in old]
        return box(b"co64", body[:8] + struct.pack(f">{len(new)}Q", *new))

    size = 16 + mdat.end - mdat.body + hole
    with out.open("wb") as f:
        f.write(ftyp + struct.pack(">I4sQ", 1, b"mdat", size))
        f.write(data[mdat.body : middle])
        f.seek(hole, 1)
        f.write(data[middle : mdat.end])
        f.write(rebuild(index, widen))
    return out


# --- What ffmpeg makes of the whole file --------------------------------------------------------


@dataclass
class Whole:
    times: list[float]  # when each picture is shown
    pixels: np.ndarray  # pictures x height x width x 3
    length: float  # of the film


def whole(path: Path, width: int, height: int, *, chain: str | None = None) -> Whole:
    """Every picture of a file, decoded by ffmpeg from front to back. Times count from the beginning
    of the film, wherever the clock of the file begins."""
    vk.require_ffmpeg()
    assert vk.FFMPEG and vk.FFPROBE
    listed = subprocess.run(
        [vk.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True, timeout=300,
    )  # fmt: skip
    times = [float(line.strip(",")) for line in listed.stdout.split() if line.strip(",")]
    about = vk.ffprobe(path)["format"]
    if path.suffix not in (".mp4", ".mov"):
        first = min(times[0], float(about.get("start_time", 0)))
        times = [t - first for t in times]
    filters = f"scale={width}:{height}" + (f",{chain}" if chain else "")
    raw = subprocess.run(
        [vk.FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0", "-vf", filters,
         "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=True, timeout=300,
    )  # fmt: skip
    pixels = np.frombuffer(raw.stdout, dtype=np.uint8).reshape(-1, height, width, 3)
    count = min(len(times), len(pixels))
    assert abs(len(times) - len(pixels)) <= 1
    return Whole(times[:count], pixels[:count], float(about["duration"]))


def sound(path: Path, rate: int = 48000) -> np.ndarray:
    """The sound of a file as a player gives it out: mono, from the beginning of the film."""
    assert vk.FFMPEG
    raw = subprocess.run(
        [vk.FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-af",
         "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"],
        capture_output=True, check=True, timeout=300,
    )  # fmt: skip
    return np.frombuffer(raw.stdout, dtype="<i2").astype(np.int32)


def cells(canvas: np.ndarray, columns: int, count: int) -> list[np.ndarray]:
    """The pictures on a sheet again."""
    cell_w = (canvas.shape[1] + 4) // columns - 4
    lines = -(-count // columns)
    cell_h = (canvas.shape[0] + 4) // lines - 4
    out: list[np.ndarray] = []
    for i in range(count):
        y, x = i // columns * (cell_h + 4), i % columns * (cell_w + 4)
        out.append(canvas[y : y + cell_h, x : x + cell_w])
    return out


# --- Videos made by hand, for tests without ffmpeg ------------------------------------------------


@dataclass
class Handmade:
    """An MP4 whose pictures are made-up bytes, so that every one of them can be told apart.

    300 pictures at 30 a second, a key picture every 30, each group in the order I P B B, and
    uncompressed stereo sound at 8000 samples a second, interleaved every half second."""

    count: int = 300
    delta: int = 1000
    timescale: int = 30_000
    key_every: int = 30
    codec: bytes = b"avc1"
    sound: bool = True
    spatial: bool = False  # like an iPhone: spatial sound first and switched on, the other one off
    brand: bytes = b"qt  "
    # The body of an elst after its version. This one: all of it, from the first picture on.
    edits: bytes = struct.pack(">IIiI", 1, 10_000, 1000, 0x10000)
    extra: bytes = b""  # more boxes for the moov
    unit: Callable[[int], bytes] = lambda i: b"\x65" + i.to_bytes(4, "big") * (50 + i % 7)

    def picture(self, i: int) -> bytes:
        unit = self.unit(i)
        return len(unit).to_bytes(4, "big") + unit

    def shift(self, i: int) -> int:
        """In pictures: how much later than decoded. Display order of a group: I B B P B B P..."""
        at = i % self.key_every
        if at == 0 or at >= self.key_every - self.key_every % 3 - (self.key_every % 3 == 0) * 2:
            return 1
        return 3 if at % 3 == 1 and at + 2 < self.key_every else 0 if at % 3 != 1 else 1

    def tone(self, half: int) -> bytes:
        return b"".join(struct.pack(">hh", half, i) for i in range(4000))

    def build(self) -> bytes:
        ftyp = box(b"ftyp", self.brand + bytes(4) + self.brand)
        body = bytearray()
        offsets: list[int] = []
        tones: list[int] = []
        base = len(ftyp) + 8
        for i in range(self.count):
            if self.sound and i % 15 == 0:
                tones.append(base + len(body))
                body += self.tone(i // 15)
            offsets.append(base + len(body))
            body += self.picture(i)
        sizes = [len(self.picture(i)) for i in range(self.count)]
        length = self.count * self.delta
        config = b"\x01\x64\x00\x1f\xff\xe1\x00\x02\x67\x64\x01\x00\x02\x68\xee"
        entry = box(
            self.codec,
            bytes(6) + b"\x00\x01" + bytes(16) + struct.pack(">HH", 320, 240)
            + struct.pack(">IIIH", 0x480000, 0x480000, 0, 1) + b"\x07CANARY-" + bytes(24)
            + struct.pack(">Hh", 24, -1) + box(b"avcC", config) + box(b"GPS ", b"CANARY-BOX"),
        )  # fmt: skip
        keys = [i + 1 for i in range(0, self.count, self.key_every)]
        shifts = [self.shift(i) * self.delta for i in range(self.count)]
        stbl = [
            full(b"stsd", table(1), entry),
            full(b"stts", table(1, self.count, self.delta)),
            full(b"ctts", table(self.count, *[n for s in shifts for n in (1, s)])),
            full(b"stss", table(len(keys), *keys)),
            full(b"stsc", table(1, 1, 1, 1)),
            full(b"stsz", table(0, self.count, *sizes)),
            full(b"stco", table(self.count, *offsets)),
        ]
        traks = [self._trak(1, b"vide", self.timescale, length, stbl, self.edits)]
        shape = struct.pack(">HHHHI", 2, 16, 0, 0, 8000 << 16)
        if self.spatial:
            apac = box(b"apac", bytes(6) + b"\x00\x01" + bytes(8) + shape)
            traks.append(
                self._trak(3, b"soun", 8000, len(tones) * 4000, [
                    full(b"stsd", table(1), apac),
                    full(b"stts", table(1, len(tones) * 1000, 4)),
                    full(b"stsc", table(1, 1, 1000, 1)),
                    full(b"stsz", table(16, len(tones) * 1000)),
                    full(b"stco", table(len(tones), *tones)),
                ])
            )  # fmt: skip
        if self.sound:
            pcm = box(b"twos", bytes(6) + b"\x00\x01" + bytes(8) + shape)
            traks.append(
                self._trak(2, b"soun", 8000, len(tones) * 4000, [
                    full(b"stsd", table(1), pcm),
                    full(b"stts", table(1, len(tones) * 4000, 1)),
                    full(b"stsc", table(1, 1, 4000, 1)),
                    full(b"stsz", table(1, len(tones) * 4000)),
                    full(b"stco", table(len(tones), *tones)),
                ], on=not self.spatial)
            )  # fmt: skip
        mvhd = full(b"mvhd", table(0, 0, 1000, length * 1000 // self.timescale), bytes(80))
        moov = box(b"moov", mvhd + b"".join(traks) + self.extra)
        return ftyp + box(b"mdat", bytes(body)) + moov

    def _trak(
        self,
        number: int,
        kind: bytes,
        scale: int,
        length: int,
        stbl: list[bytes],
        edits: bytes = b"",
        *,
        on: bool = True,
    ) -> bytes:
        dinf = box(b"dinf", full(b"dref", table(1), full(b"url ", flags=1)))
        size = struct.pack(">II", 320 << 16, 240 << 16)
        unity = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
        return box(
            b"trak",
            full(b"tkhd", table(0, 0, number, 0, 0), bytes(16), unity, size, flags=2 + on)
            + (box(b"edts", full(b"elst", edits)) if edits else b"")
            + box(b"udta", box(b"\xa9xyz", b"\x00\x12\x15\xc7+12.3456+078.9012/"))
            + box(
                b"mdia",
                full(b"mdhd", table(0, 0, scale, length), b"\x15\xc7\x00\x00")
                + full(b"hdlr", bytes(4), kind, bytes(13))
                + box(b"minf", dinf + box(b"stbl", b"".join(stbl))),
            ),
        )


def full(kind: bytes, *parts: bytes, flags: int = 0) -> bytes:
    return box(kind, struct.pack(">I", flags) + b"".join(parts))


def table(*numbers: int) -> bytes:
    return struct.pack(f">{len(numbers)}I", *numbers)
