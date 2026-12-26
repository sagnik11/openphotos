"""The sample tables of an MP4 or MOV: which bytes of a huge file hold which moment.

``read_index`` finds the ``moov`` box with a few ranged reads, wherever it is, and ``Movie`` answers
questions such as "which samples are needed to show second 812" without touching the pictures.
``openphotos.media.clips`` uses it to read tens of megabytes of a video of tens of gigabytes.

The file is untrusted. The rules here:

* the index is read whole or not at all, up to ``MAX_MOOV``, after at most ``MAX_WALK`` reads;
* a table can never be longer than the box it is in, and is used as it lies there (numpy views).
  Counts that no table backs (samples of one fixed size) stay counts: nothing is ever expanded per
  sample except for a window of at most ``MAX_WINDOW`` samples;
* sums that could overflow are checked in floating point first;
* a sample outside the file, or in another file (``dref``), is refused when it is asked for.

``Unindexed`` says that this file cannot be used this way: another container, fragments, a
compressed index, edits that change the speed, or damage. Whether there is another way to read it is
the caller's business.
"""

import asyncio
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

import numpy as np
from numpy.typing import NDArray

from openphotos.media.bmff import Box, iter_boxes

Read = Callable[[int, int], Awaitable[bytes]]
Ints = NDArray[np.int64]

HEAD_READ = 1024 * 1024  # holds the whole index of most files that begin with it
TAIL_READ = 2 * 1024 * 1024  # the same for an index after the pictures
MAX_WALK = 16
MAX_BOXES = 256
MAX_MOOV = 32 * 1024 * 1024  # three hours of 60 pictures a second with sound take about 15 MB
MAX_STSD = 256 * 1024
MAX_EDITS = 1000
MAX_WINDOW = 200_000
MAX_CHUNK_LEAD = 4_000_000  # samples of a chunk before the first one that is wanted
REORDER = 256  # how far from its place in the file a picture is looked for
# Uncompressed sound: bits of a sample, 0 for "as the description says".
PCM_BITS = {
    b"in24": 24, b"in32": 32, b"fl32": 32, b"fl64": 64, b"alaw": 8, b"ulaw": 8,
    b"sowt": 0, b"twos": 0, b"raw ": 0, b"NONE": 0, b"lpcm": 0, b"ipcm": 0, b"fpcm": 0,
}  # fmt: skip


# Spatial sound, which hardly anything but Apple's own players can play. Newer iPhones write it
# first, often as the track that is switched on, and the same sound as ordinary stereo behind it.
SPATIAL_SOUND = b"apac"


class Unindexed(Exception):  # noqa: N818
    """This file has no index that can be used. ``str()`` is a short reason for logs."""


def ints(values: Any) -> Ints:
    return np.asarray(values, dtype=np.int64)


def _u32(data: bytes, pos: int) -> int:
    if pos < 0 or pos + 4 > len(data):
        raise Unindexed("a box is cut short")
    return int.from_bytes(data[pos : pos + 4], "big")


def _rows(data: bytes, box: Box, columns: int, *, wide: bool = False, skip: int = 4) -> Any:
    """The entries of a table box, as they lie in the file (big endian)."""
    count = _u32(data, box.body + skip)
    start, width = box.body + skip + 4, 8 if wide else 4
    if count * columns * width > box.end - start:
        raise Unindexed("a table is longer than its box")
    rows = np.frombuffer(data, dtype=f">u{width}", count=count * columns, offset=start)
    return rows.reshape(count, columns) if columns > 1 else rows


def _totals(counts: Ints, each: Ints | None = None) -> Ints:
    """Running totals of ``counts`` (times ``each``), beginning with 0."""
    exact = counts.astype(float) * (1.0 if each is None else each.astype(float))
    if float(exact.sum()) > 2.0**52:
        raise Unindexed("times or counts out of range")
    return np.concatenate((ints([0]), np.cumsum(counts if each is None else counts * each)))


class Samples:
    """The samples of one track, numbered from 0 in decoding order."""

    def __init__(self, data: bytes, stbl: Box, frame_bytes: int | None = None) -> None:
        """``frame_bytes``: the real size of a sample of uncompressed sound."""
        boxes = {b.type: b for b in iter_boxes(data, stbl.body, stbl.end)}
        chunks = boxes.get(b"co64") or boxes.get(b"stco")
        if chunks is None or not {b"stts", b"stsc", b"stsz"} <= boxes.keys():
            raise Unindexed("a sample table is missing")
        self._offsets = _rows(data, chunks, 1, wide=chunks.type == b"co64")
        stsz = boxes[b"stsz"]
        fixed, count = _u32(data, stsz.body + 4), _u32(data, stsz.body + 8)
        self._sizes = None if fixed else _rows(data, stsz, 1, skip=8)
        self.fixed = fixed  # as the file says it
        self.unit = frame_bytes or fixed

        runs = _rows(data, boxes[b"stsc"], 3).astype(np.int64)
        runs = runs[runs[:, 0] <= len(self._offsets)]
        if not len(runs) or runs[0, 0] != 1 or (np.diff(runs[:, 0]) <= 0).any():
            raise Unindexed("malformed chunk table")
        if (runs[:, 1] <= 0).any():
            raise Unindexed("empty chunks")
        self._run_chunk = runs[:, 0] - 1
        self._run_per, self._run_entry = runs[:, 1], runs[:, 2]
        in_chunks = _totals(np.diff(np.append(self._run_chunk, len(self._offsets))), self._run_per)
        self._run_sample = in_chunks[:-1]

        times = _rows(data, boxes[b"stts"], 2).astype(np.int64)
        times = times[times[:, 0] > 0]
        if not len(times) or (times[:, 1] >= 2**31).any():
            raise Unindexed("malformed time table")
        self._time_delta = times[:, 1]
        in_times, ticks = _totals(times[:, 0]), _totals(times[:, 0], self._time_delta)
        self._time_sample, self._time_start = in_times[:-1], ticks[:-1]
        self.end = int(ticks[-1])
        self.count = min(count, int(in_chunks[-1]), int(in_times[-1]))
        if self.count <= 0:
            raise Unindexed("a track without samples")

        self._shift_sample = self._shift = ints([0])
        if b"ctts" in boxes:
            shifts = _rows(data, boxes[b"ctts"], 2)
            shifts = shifts[shifts[:, 0] > 0]
            if len(shifts):
                # Signed, whatever the version says: writers get that wrong, and players know.
                self._shift = shifts[:, 1].astype(np.uint32).view(np.int32).astype(np.int64)
                self._shift_sample = _totals(shifts[:, 0].astype(np.int64))[:-1]
        self.sync: Ints | None = None  # None: every sample can be decoded on its own
        if b"stss" in boxes:
            marks = [_rows(data, boxes[k], 1) for k in (b"stss", b"stps") if k in boxes]
            sync = np.unique(np.concatenate(marks).astype(np.int64)) - 1
            sync = sync[(sync >= 0) & (sync < self.count)]
            self.sync = sync if len(sync) else ints([0])

    # --- Time ---------------------------------------------------------------------------------

    def decoded(self, samples: Ints) -> Ints:
        run = np.searchsorted(self._time_sample, samples, "right") - 1
        return self._time_start[run] + (samples - self._time_sample[run]) * self._time_delta[run]

    def deltas(self, samples: Ints) -> Ints:
        return self._time_delta[np.searchsorted(self._time_sample, samples, "right") - 1]

    def shown(self, samples: Ints) -> Ints:
        """When each is shown, on the track's own clock."""
        run = np.searchsorted(self._shift_sample, samples, "right") - 1
        return self.decoded(samples) + self._shift[run]

    @property
    def latest_shift(self) -> int:
        return max(0, int(self._shift.max()))

    def decoding_at(self, time: int) -> int:
        """The last sample whose decoding time is not after ``time``."""
        run = max(0, int(np.searchsorted(self._time_start, time, "right")) - 1)
        first, delta = int(self._time_sample[run]), int(self._time_delta[run])
        more = run + 1 < len(self._time_sample)
        stop = int(self._time_sample[run + 1]) if more else self.count
        step = max(0, time - int(self._time_start[run])) // delta if delta else 0
        return max(0, min(first + step, stop - 1, self.count - 1))

    def _near(self, time: int) -> tuple[Ints, Ints]:
        middle = self.decoding_at(time)
        samples = np.arange(max(0, middle - REORDER), min(self.count, middle + REORDER))
        return samples, self.shown(samples)

    def shown_at(self, time: int) -> int:
        """The picture on the screen at ``time``: the last one shown by then, or the first."""
        samples, times = self._near(time)
        past = times <= time
        if not past.any():
            return int(samples[np.argmin(times)])
        return int(samples[past][np.argmax(times[past])])

    def last_before(self, time: int) -> int:
        """The last sample, in decoding order, that is shown before ``time``."""
        samples, times = self._near(time)
        past = np.flatnonzero(times < time)
        return int(samples[past[-1]]) if len(past) else int(samples[0])

    def key_for(self, sample: int) -> int:
        """Where decoding has to begin so that ``sample`` comes out right. A picture that follows a
        key picture in the file and is shown before it needs the key picture before that one."""
        if self.sync is None:
            return sample
        at = int(np.searchsorted(self.sync, sample, "right")) - 1
        if at < 0:
            return 0
        key, shown = int(self.sync[at]), self.shown(ints([self.sync[at], sample]))
        return int(self.sync[at - 1]) if at > 0 and shown[0] > shown[1] else key

    def nearest_key(self, sample: int) -> int:
        """The key picture that is shown closest to ``sample``."""
        if self.sync is None:
            return sample
        at = int(np.searchsorted(self.sync, sample))
        near = self.sync[max(0, at - 1) : at + 1]
        away = np.abs(self.shown(near) - self.shown(ints([sample])))
        return int(near[np.argmin(away)])

    # --- Bytes --------------------------------------------------------------------------------

    def _size_of(self, first: int, stop: int) -> Ints:
        if self._sizes is None:
            return np.full(stop - first, self.unit, dtype=np.int64)
        return self._sizes[first:stop].astype(np.int64)

    def _chunk_of(self, samples: Ints) -> tuple[Ints, Ints, Ints]:
        """For each sample its chunk, the first sample of that chunk, and the ``stsc`` run."""
        run = np.searchsorted(self._run_sample, samples, "right") - 1
        into = (samples - self._run_sample[run]) // self._run_per[run]
        return self._run_chunk[run] + into, self._run_sample[run] + into * self._run_per[run], run

    def locate(self, first: int, stop: int) -> tuple[Ints, Ints, Ints]:
        """Offset, size and sample description of each sample from ``first`` to ``stop``."""
        if not 0 <= first < stop <= self.count or stop - first > MAX_WINDOW:
            raise Unindexed("too many samples")
        samples = np.arange(first, stop, dtype=np.int64)
        chunk, head, run = self._chunk_of(samples)
        base = int(head[0])
        if first - base > MAX_CHUNK_LEAD:
            raise Unindexed("a chunk with too many samples")
        ends = np.concatenate((ints([0]), np.cumsum(self._size_of(base, stop))))
        begin = self._offsets[chunk].astype(np.int64)
        offsets = begin + ends[samples - base] - ends[head - base]
        return offsets, self._size_of(first, stop), self._run_entry[run]

    def pieces(self, first: int, stop: int) -> tuple[Ints, Ints, Ints, Ints]:
        """The same for samples of a fixed size (uncompressed sound has 48000 of them a second),
        chunk by chunk: offset, length in bytes, sample description, number of samples."""
        if not 0 <= first < stop <= self.count or self._sizes is not None or self.unit <= 0:
            raise Unindexed("no samples of a fixed size")
        ends, _, _ = self._chunk_of(ints([first, stop - 1]))
        if ends[1] - ends[0] >= MAX_WINDOW:
            raise Unindexed("too many chunks")
        chunks = np.arange(ends[0], ends[1] + 1, dtype=np.int64)
        run = np.searchsorted(self._run_chunk, chunks, "right") - 1
        head = self._run_sample[run] + (chunks - self._run_chunk[run]) * self._run_per[run]
        begin = np.maximum(head, first)
        counts = np.minimum(head + self._run_per[run], stop) - begin
        if float(stop) * self.unit > 2.0**52:
            raise Unindexed("samples out of range")
        offsets = self._offsets[chunks].astype(np.int64) + (begin - head) * self.unit
        return offsets, counts * self.unit, self._run_entry[run], counts


@dataclass(frozen=True, slots=True)
class Edit:
    """A stretch of the film: from second ``start`` on, ``length`` seconds of the track, from
    ``media`` (the track's clock) on."""

    start: Fraction
    length: Fraction
    media: int


@dataclass(frozen=True)
class Track:
    handler: bytes  # vide or soun
    timescale: int
    language: bytes
    matrix: bytes  # how a player turns the picture (tkhd)
    size: bytes  # its width and height there
    stsd: bytes  # the box, as in the file
    codec: bytes
    width: int  # as coded
    height: int
    enabled: bool
    samples: Samples
    edits: tuple[Edit, ...]

    @property
    def length(self) -> Fraction:
        """Seconds until the track ends."""
        return self.edits[-1].start + self.edits[-1].length

    def edit_at(self, time: Fraction) -> Edit:
        """The edit that is on at ``time``; in a gap the next one, past the end the last one."""
        for edit in self.edits:
            if time < edit.start + edit.length:
                return edit
        return self.edits[-1]

    def media_time(self, edit: Edit, time: Fraction) -> int:
        return edit.media + int((max(time, edit.start) - edit.start) * self.timescale)

    def film_time(self, edit: Edit, media: int) -> Fraction:
        return edit.start + Fraction(media - edit.media, self.timescale)


@dataclass(frozen=True)
class Movie:
    quicktime: bool  # a MOV, not an MP4: some sound formats are written differently
    size: int  # of the file
    video: Track
    audio: Track | None
    audio_problem: str | None = None  # there is sound, and its index cannot be used

    @property
    def length(self) -> Fraction:
        return self.video.length

    def check(self, offsets: Ints, sizes: Ints) -> None:
        """Every one of these samples must be inside the file."""
        if (offsets < 0).any() or (sizes < 0).any() or (offsets > self.size - sizes).any():
            raise Unindexed("a sample outside the file")


# --- Reading the boxes ----------------------------------------------------------------------------


def _child(data: bytes, parent: Box, *path: bytes) -> Box:
    for kind in path:
        found = next((b for b in iter_boxes(data, parent.body, parent.end) if b.type == kind), None)
        if found is None:
            raise Unindexed(f"no {kind.decode('latin-1')} box")
        parent = found
    return parent


def _edits(
    data: bytes, trak: Box, film_scale: int, timescale: int, media_end: int
) -> tuple[Edit, ...]:
    whole = (Edit(Fraction(0), Fraction(media_end, timescale), 0),)
    try:
        elst = _child(data, trak, b"edts", b"elst")
    except Unindexed:
        return whole
    entry = struct.Struct(">Qqhh" if data[elst.body] == 1 else ">Iihh")
    count, pos = _u32(data, elst.body + 4), elst.body + 8
    if count > MAX_EDITS or pos + count * entry.size > elst.end:
        raise Unindexed("malformed edit list")
    out: list[Edit] = []
    at = Fraction(0)
    for i in range(count):
        ticks, media, rate, part = entry.unpack_from(data, pos + i * entry.size)
        length = Fraction(ticks, film_scale)
        if media != -1:  # else nothing is shown for that long
            if (rate, part) != (1, 0) or not 0 <= media < media_end:
                raise Unindexed("an edit that is not plain playback")
            left = Fraction(media_end - media, timescale)
            length = min(length, left) if ticks else left
            out.append(Edit(at, length, media))
        at += length
    return tuple(out) or whole


def _entries(data: bytes, stsd: Box) -> list[Box]:
    if stsd.end - stsd.start > MAX_STSD:
        raise Unindexed("sample descriptions too large")
    entries = list(iter_boxes(data, stsd.body + 8, stsd.end))
    if not entries or len(entries) != _u32(data, stsd.body + 4):
        raise Unindexed("malformed sample descriptions")
    if any(e.end - e.start < 36 for e in entries):
        raise Unindexed("a sample description is cut short")
    return entries


def _frame_bytes(data: bytes, entry: Box) -> int | None:
    """Uncompressed sound: the bytes of one sample of all channels. ``stsz`` of a MOV often says 1,
    whatever the real size."""
    if entry.type not in PCM_BITS:
        return None
    version, channels, bits = (
        struct.unpack_from(">H", data, entry.start + at)[0] for at in (16, 24, 26)
    )
    if version == 2 and entry.end - entry.start >= 72:
        return _u32(data, entry.start + 64) or None  # constBytesPerAudioPacket
    return channels * (PCM_BITS[entry.type] or bits) // 8 or None


def _in_this_file(data: bytes, minf: Box, entries: list[Box]) -> None:
    dref = _child(data, minf, b"dinf", b"dref")
    places = list(iter_boxes(data, dref.body + 8, dref.end))
    for entry in entries:
        index = struct.unpack_from(">H", data, entry.start + 14)[0]
        if not 1 <= index <= len(places) or not _u32(data, places[index - 1].body) & 1:
            raise Unindexed("the pictures are in another file")


def _track(data: bytes, trak: Box, handler: bytes, film_scale: int) -> Track:
    mdia, tkhd = _child(data, trak, b"mdia"), _child(data, trak, b"tkhd")
    mdhd, minf = _child(data, mdia, b"mdhd"), _child(data, mdia, b"minf")
    at = tkhd.body + (52 if data[tkhd.body] == 1 else 40)
    wide = data[mdhd.body] == 1
    timescale = _u32(data, mdhd.body + (20 if wide else 12))
    language = mdhd.body + (32 if wide else 20)
    if at + 44 > tkhd.end or language + 2 > mdhd.end or not 0 < timescale < 2**31:
        raise Unindexed("malformed track header")
    stbl = _child(data, minf, b"stbl")
    stsd = _child(data, stbl, b"stsd")
    entries = _entries(data, stsd)
    _in_this_file(data, minf, entries)
    first = entries[0]
    sound = handler == b"soun"
    samples = Samples(data, stbl, _frame_bytes(data, first) if sound else None)
    if sound and samples.unit == 1 and first.type not in PCM_BITS:
        raise Unindexed("compressed sound with samples of one byte")
    width, height = struct.unpack_from(">HH", data, first.start + 32)
    return Track(
        handler=handler,
        timescale=timescale,
        language=data[language : language + 2],
        matrix=data[at : at + 36],
        size=data[at + 36 : at + 44],
        stsd=data[stsd.start : stsd.end],
        codec=first.type,
        width=width,
        height=height,
        enabled=bool(data[tkhd.body + 3] & 1),
        samples=samples,
        edits=_edits(data, trak, film_scale, timescale, samples.end + samples.latest_shift),
    )


def _rank(track: Track) -> tuple[bool, bool]:
    return track.codec != SPATIAL_SOUND, track.enabled


def parse_movie(data: bytes, moov: Box, *, quicktime: bool, size: int) -> Movie:
    """The first picture track and the first sound track, those that are switched on first.
    Spatial sound is taken only when there is no other."""
    boxes = list(iter_boxes(data, moov.body, moov.end))
    kinds = {b.type for b in boxes}
    if b"cmov" in kinds or b"mvex" in kinds:
        raise Unindexed("a compressed index" if b"cmov" in kinds else "a fragmented file")
    mvhd = _child(data, moov, b"mvhd")
    film_scale = _u32(data, mvhd.body + (20 if data[mvhd.body] == 1 else 12))
    if not film_scale:
        raise Unindexed("a film without a clock")
    found: dict[bytes, Track] = {}
    problems: dict[bytes, str] = {}
    for box in [b for b in boxes if b.type == b"trak"][:64]:
        handler = b""
        try:
            hdlr = _child(data, box, b"mdia", b"hdlr")
            handler = data[hdlr.body + 8 : hdlr.body + 12]
            if handler not in (b"vide", b"soun"):
                continue
            track = _track(data, box, handler, film_scale)
        except Unindexed as exc:
            problems.setdefault(handler, str(exc))
            continue
        except (struct.error, IndexError):
            problems.setdefault(handler, "a track is cut short")
            continue
        known = found.get(handler)
        if known is None or _rank(track) > _rank(known):
            found[handler] = track
    if b"vide" not in found:
        raise Unindexed(problems.get(b"vide", "no picture track"))
    audio = found.get(b"soun")
    return Movie(quicktime, size, found[b"vide"], audio, None if audio else problems.get(b"soun"))


async def read_index(read: Read, size: int) -> Movie:
    """Finds and reads the index of a file of ``size`` bytes. ``read(offset, length)`` gives exactly
    those bytes. Usually one read for a file that begins with its index, and two for one that ends
    with it."""
    start, window, reads = 0, await read(0, min(HEAD_READ, size)), 1
    pos, quicktime = 0, True  # an old MOV has no ftyp
    for _ in range(MAX_BOXES):
        if pos + 8 > size:
            break
        if pos + min(16, size - pos) > start + len(window):
            if reads >= MAX_WALK:
                raise Unindexed("too many boxes")
            start, window, reads = pos, await read(pos, min(TAIL_READ, size - pos)), reads + 1
        length, kind = struct.unpack_from(">I4s", window, pos - start)
        header = 8
        if length == 1 and pos + 16 <= size:
            length, header = struct.unpack_from(">Q", window, pos - start + 8)[0], 16
        elif length == 0:
            length = size - pos
        if length < header or pos + length > size:
            raise Unindexed("cut short, or no MP4")
        if kind == b"ftyp":
            quicktime = window[pos - start + 8 : pos - start + 12] == b"qt  "
        elif kind == b"moof":
            raise Unindexed("a fragmented file")
        elif kind == b"moov":
            if length > MAX_MOOV:
                raise Unindexed("the index is too large")
            data = window[pos - start : pos - start + length]
            if len(data) < length:
                data += await read(pos + len(data), length - len(data))
            moov = Box(kind, 0, header, length)
            try:
                return await asyncio.to_thread(
                    parse_movie, data, moov, quicktime=quicktime, size=size
                )
            except (struct.error, IndexError):
                raise Unindexed("the index is damaged") from None
        pos += length
    raise Unindexed("no index")
