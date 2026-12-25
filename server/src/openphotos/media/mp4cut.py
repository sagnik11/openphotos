"""Writes a small MP4 or MOV made of samples of a large one, without encoding anything.

The new file has an index of its own at the front, written here box by box, and then the samples
exactly as they are in the source. From the source's index it takes the sample descriptions (what a
decoder needs to know), the rotation, the size and the language of a track, and nothing else: no
``udta``, ``meta``, keys, chapters, dates or names, and no track that is not picture or sound. So a
position that a camera wrote into the file has no way into a cut, wherever it was.

Two places are left where one could hide: a vendor box inside a sample description, and user data
inside the coded picture. ``clean_description`` and ``SeiCleaner`` close them for H.264 and HEVC;
``cleanable`` says for which codecs this is known to be enough.

``Cut`` is the result: the head of the new file and, in order, the byte ranges of the source that
follow it. Its size is known before a single picture is read.
"""

import struct
from dataclasses import dataclass, field, replace
from fractions import Fraction

import numpy as np

from openphotos.media.bmff import Box, iter_boxes
from openphotos.media.mp4index import Edit, Ints, Movie, Samples, Track, Unindexed, ints

FILM_SCALE = 90_000
MAX_SAMPLE = 64 * 1024 * 1024
MAX_CHUNKS = 200_000

H264 = frozenset({b"avc1", b"avc3"})
HEVC = frozenset({b"hvc1", b"hev1", b"dvh1", b"dvhe"})
# These have no place for free text or vendor data in a picture.
PLAIN = frozenset({b"apch", b"apcn", b"apcs", b"apco", b"ap4h", b"ap4x", b"vp08", b"vp09"})
# What may stay in a sample description. Decoders ask for these; others are dropped.
KNOWN_BOXES = frozenset(
    {
        b"avcC", b"hvcC", b"dvcC", b"dvvC", b"dvwC", b"vpcC", b"colr", b"pasp", b"clap",
        b"fiel", b"gama", b"btrt", b"mdcv", b"clli", b"SmDm", b"CoLL", b"amve", b"ACLR",
        b"esds", b"wave", b"chan", b"chnl", b"srat", b"pcmC", b"dac3", b"dec3", b"alac", b"dOps",
        b"dfLa", b"damr",
    }
)  # fmt: skip
# The same for what is inside ``wave``, the box in which QuickTime wraps those of a sound format.
IN_WAVE = KNOWN_BOXES | {b"frma", b"enda", b"mp4a", bytes(4)}

# The units of a coded picture that stay: slices, parameter sets, marks, filler. Dolby Vision keeps
# its data in 62 and 63 of HEVC. Everything else could be anything.
H264_UNITS = frozenset({1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 19, 20, 21})
HEVC_UNITS = frozenset({*range(10), *range(16, 22), *range(32, 39), 62, 63})


def cleanable(codec: bytes) -> bool:
    return codec in H264 or codec in HEVC or codec in PLAIN


@dataclass(frozen=True)
class Cut:
    head: bytes  # everything before the first sample
    offsets: Ints  # what follows, in this order, from the source
    sizes: Ints
    pictures: np.ndarray  # which of these are pictures (bool)
    start: Fraction  # where in the film the cut really begins
    length: Fraction

    @property
    def body_size(self) -> int:
        return int(self.sizes.sum())

    @property
    def size(self) -> int:
        return len(self.head) + self.body_size


# --- Boxes ------------------------------------------------------------------------------------


def _box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _full(kind: bytes, *parts: bytes, version: int = 0, flags: int = 0) -> bytes:
    return _box(kind, struct.pack(">I", version << 24 | flags), *parts)


def _table(kind: bytes, *columns: Ints) -> bytes:
    rows = np.stack(columns, axis=1)
    return _full(kind, struct.pack(">I", len(rows)), rows.astype(">u4").tobytes())


def _runs(values: Ints) -> tuple[Ints, Ints]:
    """(how often, value) of equal neighbours."""
    starts = np.flatnonzero(np.append(True, values[1:] != values[:-1]))
    return np.diff(np.append(starts, len(values))), values[starts]


_UNITY = struct.pack(">9i", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
_DINF = _box(b"dinf", _full(b"dref", struct.pack(">I", 1), _full(b"url ", flags=1)))


@dataclass(frozen=True)
class _Plan:
    """One track of the new file. The samples keep their order."""

    source: Track
    stsd: bytes
    deltas: Ints  # how long each is on, or one value for all
    shifts: Ints | None  # how much later than decoded each is shown, never negative
    sync: Ints | None  # key pictures, numbered from 0; None: all
    sizes: Ints | int  # of each, or of all (as the source's table says it)
    count: int
    edits: tuple[tuple[int, int], ...]  # length in FILM_SCALE, media time (-1: nothing yet)
    chunk_count: Ints = field(default_factory=lambda: ints([]))  # samples in each chunk
    chunk_entry: Ints = field(default_factory=lambda: ints([]))  # its sample description
    chunk_offset: Ints = field(default_factory=lambda: ints([]))  # from the first sample of all

    @property
    def media_length(self) -> int:
        return int(self.deltas.sum()) * (self.count if len(self.deltas) == 1 else 1)

    @property
    def film_length(self) -> int:
        if self.edits:
            return sum(length for length, _ in self.edits)
        return self.media_length * FILM_SCALE // self.source.timescale


def _trak(plan: _Plan, number: int, base: int) -> bytes:
    track, sound = plan.source, plan.source.handler == b"soun"
    if max(plan.media_length, plan.film_length) >= 2**32:
        raise Unindexed("times out of range")
    tkhd = _full(
        b"tkhd",
        struct.pack(">5I", 0, 0, number, 0, plan.film_length),
        bytes(8),
        struct.pack(">4H", 0, 0, 0x0100 if sound else 0, 0),
        _UNITY if sound else track.matrix,
        bytes(8) if sound else track.size,
        flags=3,
    )
    if any(media >= 2**31 for _, media in plan.edits):
        raise Unindexed("times out of range")
    edits = b"".join(struct.pack(">IiHH", length, media, 1, 0) for length, media in plan.edits)
    elst = _full(b"elst", struct.pack(">I", len(plan.edits)), edits)
    edts = _box(b"edts", elst) if plan.edits else b""
    if len(plan.deltas) > 1:
        stts = _table(b"stts", *_runs(plan.deltas))
    else:
        stts = _table(b"stts", ints([plan.count]), plan.deltas)
    tables = [plan.stsd, stts]
    if plan.shifts is not None:
        tables.append(_table(b"ctts", *_runs(plan.shifts)))
    if plan.sync is not None:
        tables.append(_table(b"stss", plan.sync + 1))
    new = np.append(True, (np.diff(plan.chunk_count) != 0) | (np.diff(plan.chunk_entry) != 0))
    first = np.flatnonzero(new)
    tables.append(_table(b"stsc", first + 1, plan.chunk_count[first], plan.chunk_entry[first]))
    if isinstance(plan.sizes, int):
        tables.append(_full(b"stsz", struct.pack(">II", plan.sizes, plan.count)))
    else:
        tables.append(
            _full(b"stsz", struct.pack(">II", 0, plan.count), plan.sizes.astype(">u4").tobytes())
        )
    tables.append(_table(b"stco", plan.chunk_offset + base))
    media = _full(b"smhd", bytes(4)) if sound else _full(b"vmhd", bytes(8), flags=1)
    return _box(
        b"trak",
        tkhd,
        edts,
        _box(
            b"mdia",
            _full(
                b"mdhd",
                struct.pack(">4I", 0, 0, track.timescale, plan.media_length),
                track.language,
                bytes(2),
            ),
            _full(b"hdlr", bytes(4), track.handler, bytes(13)),
            _box(b"minf", media, _DINF, _box(b"stbl", *tables)),
        ),
    )


def _head(plans: list[_Plan], *, quicktime: bool, body: int) -> bytes:
    if quicktime:
        ftyp = _box(b"ftyp", b"qt  ", bytes(4), b"qt  ")
    else:
        ftyp = _box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso2mp41")
    film_length = max(p.film_length for p in plans)

    def build(base: int) -> bytes:
        mvhd = _full(
            b"mvhd",
            struct.pack(">4I", 0, 0, FILM_SCALE, film_length),
            struct.pack(">IH", 0x10000, 0x0100),
            bytes(10),
            _UNITY,
            bytes(24),
            struct.pack(">I", len(plans) + 1),
        )
        traks = [_trak(p, i, base) for i, p in enumerate(plans, start=1)]
        return b"".join((ftyp, _box(b"moov", mvhd, *traks), struct.pack(">I4s", 8 + body, b"mdat")))

    return build(len(build(0)))  # the offsets are of a fixed width, so the length stays


# --- Pictures only, for a decoder -----------------------------------------------------------------


@dataclass(frozen=True)
class Stretch:
    """Samples ``first`` to ``stop`` of the picture track, to be decoded from ``first`` on."""

    first: int
    stop: int


def _kept(samples: Samples, first: int, stop: int) -> Ints:
    """The samples to take when decoding begins at ``first``: without the pictures that are shown
    before it. They depend on what came earlier, and nobody asks for them here."""
    numbers = np.arange(first, stop, dtype=np.int64)
    shown = samples.shown(numbers)
    return numbers[shown >= shown[0]]


def pictures(movie: Movie, stretches: list[Stretch]) -> tuple[Cut, dict[int, int]]:
    """A file with these stretches one after the other, for ffmpeg to read from a pipe, and for each
    of its samples (by its number in the source) the time at which it is shown there. The clock of
    the new file only has to go forward: gaps between stretches are closed."""
    track, samples = movie.video, movie.video.samples
    numbers: list[Ints] = []
    deltas: list[Ints] = []
    keys: list[int] = []
    count = 0
    for stretch in stretches:
        if not 0 <= stretch.first < stretch.stop <= samples.count:
            raise Unindexed("samples out of range")
        kept = _kept(samples, stretch.first, stretch.stop)
        numbers.append(kept)
        deltas.append(np.append(np.diff(samples.decoded(kept)), 1))
        keys.append(count)
        count += len(kept)
    every = np.concatenate(numbers)
    shift = samples.shown(every) - samples.decoded(every)
    shift = shift - shift.min()
    length = np.concatenate(deltas)
    # The next stretch begins after everything of this one has been shown.
    length[ints([*keys[1:], count]) - 1] += shift.max()
    if float(length.astype(float).sum()) >= 2.0**31 or (length < 0).any():
        raise Unindexed("times out of range")
    shown = np.cumsum(length) - length + shift

    parts = [samples.locate(s.first, s.stop) for s in stretches]
    keep = [n - s.first for n, s in zip(numbers, stretches, strict=True)]
    offsets, sizes, entries = (
        np.concatenate([p[i][k] for p, k in zip(parts, keep, strict=True)]) for i in range(3)
    )
    _check(movie, offsets, sizes)
    first = np.flatnonzero(np.append(True, np.diff(entries) != 0))
    ends = np.cumsum(sizes)
    plan = _Plan(
        source=track,
        stsd=track.stsd,
        deltas=length,
        shifts=shift,
        sync=None if samples.sync is None else ints(keys),
        sizes=sizes,
        count=count,
        edits=(),
        chunk_count=np.diff(np.append(first, count)),
        chunk_entry=entries[first],
        chunk_offset=(ends - sizes)[first],
    )
    body = int(ends[-1])
    if body >= 2**31:
        raise Unindexed("too much for one cut")
    head = _head([plan], quicktime=movie.quicktime, body=body)
    cut = Cut(head, offsets, sizes, np.ones(count, dtype=bool), Fraction(0), Fraction(0))
    return cut, dict(zip(every.tolist(), shown.tolist(), strict=True))


def _check(movie: Movie, offsets: Ints, sizes: Ints) -> None:
    movie.check(offsets, sizes)
    if (sizes > MAX_SAMPLE).any():
        raise Unindexed("a sample too large to be a picture")


# --- A clip ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Part:
    """The samples of one track that go into a clip."""

    offsets: Ints
    sizes: Ints
    entries: Ints
    counts: Ints  # samples in each of these ranges


def _ticks(seconds: Fraction) -> int:
    return round(seconds * FILM_SCALE)


def _only_edit(track: Track, start: Fraction, end: Fraction) -> Edit | None:
    """The one edit that is on between these times; ``None`` when nothing is."""
    on = [e for e in track.edits if e.start < end and e.start + e.length > start]
    if len(on) > 1:
        raise Unindexed("the clip goes across an edit")
    return on[0] if on else None


def clip(movie: Movie, start: Fraction, end: Fraction, *, clean: bool) -> Cut:
    """The film from the last key picture not after ``start`` until ``end``, with its sound.
    ``clean``: without anything from the source that could hold a position."""
    track, samples = movie.video, movie.video.samples
    edit = _only_edit(track, start, end)
    if edit is None:
        raise Unindexed("nothing is shown there")
    start = max(start, edit.start)
    key = samples.key_for(samples.shown_at(track.media_time(edit, start)))
    stop = max(key, samples.last_before(track.media_time(edit, end))) + 1
    offsets, sizes, entries = samples.locate(key, stop)
    numbers = _kept(samples, key, stop)
    when = samples.decoded(numbers)
    shown = samples.shown(numbers)
    # A key picture from before the edit (a video trimmed in the camera): the clip begins with it.
    real_start = max(edit.start, track.film_time(edit, int(shown[0])))
    end = min(end, edit.start + edit.length)
    begin_media = max(int(shown[0]), track.media_time(edit, real_start))
    shift = shown - when
    low = int(shift.min())
    keep = numbers - key
    video = _Part(offsets[keep], sizes[keep], entries[keep], np.ones_like(numbers))
    length = max(end - real_start, Fraction(1, track.timescale))
    plans = [
        (
            video,
            _Plan(
                source=track,
                stsd=clean_description(track.stsd) if clean else track.stsd,
                deltas=np.append(np.diff(when), samples.deltas(numbers[-1:])),
                shifts=shift - low if (shift != low).any() else None,
                sync=_sync_in(samples, numbers),
                sizes=video.sizes,
                count=len(numbers),
                edits=((_ticks(length), begin_media - int(when[0]) - low),),
            ),
        )
    ]
    if movie.audio is not None:
        sound = _sound(movie.audio, real_start, end, clean=clean)
        if sound is not None:
            plans.append(sound)
    return _together(movie, plans, real_start, length)


def _sync_in(samples: Samples, numbers: Ints) -> Ints | None:
    if samples.sync is None:
        return None
    marks = np.flatnonzero(np.isin(numbers, samples.sync))
    return marks if len(marks) and marks[0] == 0 else np.append(ints([0]), marks)


def _sound(
    track: Track, start: Fraction, end: Fraction, *, clean: bool
) -> tuple[_Part, _Plan] | None:
    samples = track.samples
    edit = _only_edit(track, start, end)
    if edit is None:
        return None
    begin, until = max(start, edit.start), min(end, edit.start + edit.length)
    media = track.media_time(edit, begin)
    first = samples.decoding_at(media)
    last = samples.decoding_at(max(media, track.media_time(edit, until) - 1))
    if samples.fixed:
        offsets, sizes, entries, counts = samples.pieces(first, last + 1)
        each: Ints | int = samples.fixed
    else:
        first = max(0, first - 1)  # a decoder of compressed sound needs one to get going
        offsets, sizes, entries = samples.locate(first, last + 1)
        counts, each = np.ones_like(sizes), sizes
    count = last + 1 - first
    ends = samples.deltas(ints([first, last]))
    if ends[0] == ends[1] and samples.fixed:
        deltas = ends[:1]  # uncompressed: one number for a million samples
    elif count > MAX_CHUNKS:
        raise Unindexed("too many samples of sound")
    else:
        deltas = samples.deltas(np.arange(first, last + 1, dtype=np.int64))
    late = _ticks(begin - start)
    edits = ((late, -1),) if late else ()
    plan = _Plan(
        source=track,
        stsd=clean_description(track.stsd, sound=True) if clean else track.stsd,
        deltas=deltas,
        shifts=None,
        sync=None,
        sizes=each,
        count=count,
        edits=(
            *edits,
            (_ticks(until - begin), media - int(samples.decoded(ints([first]))[0])),
        ),
    )
    return _Part(offsets, sizes, entries, counts), plan


def _together(
    movie: Movie, tracks: list[tuple[_Part, _Plan]], start: Fraction, length: Fraction
) -> Cut:
    """All tracks in the order in which the source has them, so it is read once from front to back
    and a player finds sound next to its pictures."""
    offsets = np.concatenate([part.offsets for part, _ in tracks])
    sizes = np.concatenate([part.sizes for part, _ in tracks])
    entries = np.concatenate([part.entries for part, _ in tracks])
    counts = np.concatenate([part.counts for part, _ in tracks])
    owner = np.concatenate([np.full(len(p.offsets), i) for i, (p, _) in enumerate(tracks)])
    _check(movie, offsets, sizes)
    order = np.argsort(offsets, kind="stable")
    offsets, sizes, entries, counts, owner = (
        a[order] for a in (offsets, sizes, entries, counts, owner)
    )
    if (offsets[1:] < offsets[:-1] + sizes[:-1]).any():
        raise Unindexed("samples that overlap")
    body = int(sizes.sum())
    if body >= 2**31:
        raise Unindexed("too much for one cut")
    at = np.cumsum(sizes) - sizes
    first = np.flatnonzero(np.append(True, (np.diff(owner) != 0) | (np.diff(entries) != 0)))
    if len(first) > MAX_CHUNKS:
        raise Unindexed("too many chunks")
    in_chunk = np.add.reduceat(counts, first)
    plans: list[_Plan] = []
    for i, (part, plan) in enumerate(tracks):
        if (np.diff(part.offsets) < 0).any():
            raise Unindexed("samples out of order")
        own = owner[first] == i
        plans.append(
            replace(
                plan,
                chunk_count=in_chunk[own],
                chunk_entry=entries[first][own],
                chunk_offset=at[first][own],
            )
        )
    head = _head(plans, quicktime=movie.quicktime, body=body)
    return Cut(head, offsets, sizes, owner == 0, start, length)


# --- Without a position ---------------------------------------------------------------------------


def clean_description(stsd: bytes, *, sound: bool = False) -> bytes:
    """The sample descriptions with the boxes a decoder knows and without any other, and without
    the free text that says which encoder made the pictures."""
    entries: list[bytes] = []
    for entry in iter_boxes(stsd, 16, len(stsd)):
        raw = stsd[entry.start : entry.end]
        if sound:
            version = int.from_bytes(raw[16:18], "big")
            fixed = {1: 52, 2: 72}.get(version, 36)
            if version == 1 and raw[52:56] and not _is_boxes(raw, 52):
                fixed = 36  # an MP4 of the second kind counts versions differently
            front = raw[:fixed]
        else:
            fixed, front = 86, raw[:50] + bytes(32) + raw[82:86]
        if len(raw) < fixed:
            raise Unindexed("a sample description is cut short")
        boxes = _known(raw, fixed, KNOWN_BOXES)
        entries.append(_box(entry.type, front[8:], *boxes))
    return _full(b"stsd", struct.pack(">I", len(entries)), *entries)


def _known(raw: bytes, start: int, kinds: frozenset[bytes]) -> list[bytes]:
    out: list[bytes] = []
    for b in iter_boxes(raw, start, len(raw)):
        if b.type not in kinds:
            continue
        if b.type == b"wave":
            out.append(_box(b"wave", *_known(raw[: b.end], b.body, IN_WAVE - {b"wave"})))
        elif b.type == b"avcC":
            out.append(_box(b"avcC", _avc_config(raw[b.body : b.end])))
        elif b.type == b"hvcC":
            out.append(_box(b"hvcC", _hevc_config(raw[b.body : b.end])))
        else:
            out.append(raw[b.start : b.end])
    return out


class _Bytes:
    """Reads a decoder configuration from front to back."""

    def __init__(self, data: bytes) -> None:
        self.data, self.pos = data, 0

    def take(self, count: int) -> bytes:
        self.pos += count
        if self.pos > len(self.data):
            raise Unindexed("a decoder configuration is cut short")
        return self.data[self.pos - count : self.pos]

    def units(self, count: int, kind: int) -> bytes:
        """``count`` parameter sets, each with its length, all of this kind."""
        out = b""
        for _ in range(count):
            size = self.take(2)
            unit = self.take(int.from_bytes(size, "big"))
            if not unit or unit[0] & 31 != kind:
                raise Unindexed("a strange decoder configuration")
            out += size + unit
        return out


def _avc_config(data: bytes) -> bytes:
    """``avcC`` with its parameter sets and nothing after them."""
    read = _Bytes(data)
    out = read.take(6)
    out += read.units(out[5] & 31, 7)
    count = read.take(1)
    out += count + read.units(count[0], 8)
    if out[1] in (100, 110, 122, 144) and len(data) - read.pos >= 4:
        more = read.take(4)
        out += more + read.units(more[3], 13)
    return out


def _hevc_config(data: bytes) -> bytes:
    """``hvcC`` with its parameter sets only: encoders put free text there too."""
    read = _Bytes(data)
    front, arrays = read.take(22), []
    for _ in range(read.take(1)[0]):
        begin = read.pos
        kind = read.take(3)
        for _ in range(int.from_bytes(kind[1:], "big")):
            read.take(int.from_bytes(read.take(2), "big"))
        if kind[0] & 63 in (32, 33, 34):
            arrays.append(data[begin : read.pos])
    return front + bytes([len(arrays)]) + b"".join(arrays)


def _is_boxes(raw: bytes, start: int) -> bool:
    return next(iter_boxes(raw, start, len(raw)), None) is not None


# SEI messages with registered data that are about the picture: captions, Dolby Vision, HDR10+.
_KNOWN_T35 = (b"\xb5\x00\x31", b"\xb5\x00\x3b", b"\xb5\x00\x3c")


class SeiCleaner:
    """Takes user data out of H.264 and HEVC pictures, where some cameras write their position
    (AVCHD does). The unit that holds it becomes an SEI message made of filler, of the same length,
    so nothing moves. A unit that cannot be read, or of an unknown kind, is replaced too."""

    def __init__(self, stsd: bytes) -> None:
        entries: list[Box] = list(iter_boxes(stsd, 16, len(stsd)))
        self.hevc = entries[0].type in HEVC
        lengths: set[int] = set()
        for entry in entries:
            if (entry.type in HEVC) != self.hevc or entry.type not in H264 | HEVC:
                raise Unindexed("pictures of several kinds")
            name, at = (b"hvcC", 21) if self.hevc else (b"avcC", 4)
            config = [b for b in iter_boxes(stsd, entry.start + 86, entry.end) if b.type == name]
            if not config or config[0].body + at >= config[0].end:
                raise Unindexed("no decoder configuration")
            lengths.add((stsd[config[0].body + at] & 3) + 1)
        if len(lengths) != 1:
            raise Unindexed("pictures of several kinds")
        self.width = lengths.pop()

    def clean(self, sample: bytes) -> bytes:
        out: bytearray | None = None
        pos, header = 0, 2 if self.hevc else 1
        while pos < len(sample):
            start = pos + self.width
            pos = start + int.from_bytes(sample[pos:start], "big")
            if start > len(sample) or pos > len(sample):
                raise Unindexed("malformed picture data")
            if pos == start:
                continue
            kind = sample[start] >> 1 & 63 if self.hevc else sample[start] & 31
            if kind in (HEVC_UNITS if self.hevc else H264_UNITS):
                continue
            sei = kind in ((39, 40) if self.hevc else (6,))
            if sei and _sei_is_known(sample[start + header : pos]):
                continue
            out = out or bytearray(sample)
            if not sei:
                out[start : start + header] = (b"\x4e\x01" if self.hevc else b"\x06")[: pos - start]
            if pos - start > header:
                out[start + header : pos] = _filler(pos - start - header)
        return sample if out is None else bytes(out)


def _sei_is_known(payload: bytes) -> bool:
    """Nothing in this SEI unit but messages that say what they are."""
    data = payload.replace(b"\x00\x00\x03", b"\x00\x00").rstrip(b"\x00")
    pos = 0
    while pos < len(data) and data[pos:] != b"\x80":
        numbers: list[int] = []
        for _ in range(2):  # the type and the length, both in bytes of 255 and a rest
            value = 0
            while pos < len(data) and data[pos] == 0xFF:
                value, pos = value + 255, pos + 1
            if pos >= len(data):
                return False
            numbers.append(value + data[pos])
            pos += 1
        kind, length = numbers
        if kind == 5 or pos + length > len(data):
            return False
        if kind == 4 and not data[pos : pos + length].startswith(_KNOWN_T35):
            return False
        pos += length
    return True


def _filler(length: int) -> bytes:
    """An SEI payload of ``length`` bytes that says nothing: messages of type 3."""
    if length < 3:
        return b"\x80".rjust(length, b"\xff")[:length]
    front, left = b"", length - 2  # the type and the end mark
    if left % 256 == 0:  # no length fits exactly: an empty message first
        front, left = b"\x03\x00", left - 2
    rest = left - 1
    many, size = rest // 256, rest % 256
    return (
        front + b"\x03" + b"\xff" * many + bytes([size]) + b"\xff" * (255 * many + size) + b"\x80"
    )
