"""Capture-date resolution: a pure function from what a file says about itself to one date.

Priority chain (first plausible candidate wins; 04-browse-sort-filter.md section 8):

1. EXIF ``DateTimeOriginal`` (+ ``SubSecTimeOriginal``, ``OffsetTimeOriginal``)  -> ``exif``,
   or ``exif-no-tz`` when no offset is known
2. other EXIF dates (``DateTimeDigitized``/``CreateDate``, ``DateTime``)          -> ``exif-other``
3. XMP (``xmp:CreateDate``, ``photoshop:DateCreated``, ``exif:DateTimeOriginal``) -> ``xmp``
4. IPTC ``DateCreated`` + ``TimeCreated``                                          -> ``iptc``
5. QuickTime/MP4: Apple ``creationdate`` (local, with offset), then the UTC
   ``mvhd``/``tkhd`` creation time                                                 -> ``video-meta``
6. GPS date and time (always UTC)                                                  -> ``gps``
7. a date in the file name (``IMG_20231224_181500``, ``PXL_...``, ``Screenshot_...``)
                                                                                   -> ``filename``
8. the file's modified time the client reported at upload                       -> ``file-mtime``
9. the upload time                                                              -> ``upload-time``

A candidate is skipped (and the reason recorded in ``rejected``) when it is obviously bogus: an
epoch default (1601, 1904, 1970, 1980 or 2000-01-01), before 1900, or more than one day after the
upload time. Dates before 1990 are kept (film scans) with low confidence.

Time zones. ``taken_at_local`` is the wall-clock time as written, never converted. The offset
comes from ``OffsetTime*`` when present; otherwise it is inferred from GPS time (the camera's
wall clock minus the GPS UTC clock, snapped to 15 minutes); otherwise from an optional
``tz_lookup(lat, lon, local)`` hook (a boundary lookup such as ``timezonefinder``, not bundled);
otherwise unknown: ``tz_offset_min`` and ``taken_at_utc`` stay null and confidence is
``medium``. Instants that are known but whose zone is not (container UTC, GPS time, file mtime,
UTC file names) store ``taken_at_utc`` and set ``taken_at_local`` to the UTC wall clock, with
``tz_offset_min`` null.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

MIN_OFFSET_MIN = -12 * 60
MAX_OFFSET_MIN = 14 * 60
FUTURE_TOLERANCE = timedelta(days=1)
INFER_TOLERANCE_MIN = 4  # camera clock drift against the GPS clock, and fix age (< 7.5)
FILM_ERA_YEAR = 1990

# Dates cameras, filesystems and containers use for "unset". Whole days are rejected.
EPOCH_DAYS = frozenset(
    {
        date(1601, 1, 1),  # Windows FILETIME zero
        date(1904, 1, 1),  # QuickTime/MP4 zero
        date(1970, 1, 1),  # Unix zero
        date(1980, 1, 1),  # FAT zero, many cameras
        date(2000, 1, 1),  # common firmware default
    }
)


class DateSource(StrEnum):
    EXIF = "exif"
    EXIF_NO_TZ = "exif-no-tz"
    EXIF_OTHER = "exif-other"
    XMP = "xmp"
    IPTC = "iptc"
    VIDEO_META = "video-meta"
    GPS = "gps"
    FILENAME = "filename"
    FILE_MTIME = "file-mtime"
    UPLOAD_TIME = "upload-time"
    USER = "user"  # set by the date editor, never by this module


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


DATE_SOURCES = tuple(s.value for s in DateSource)
CONFIDENCES = tuple(c.value for c in Confidence)

TzLookup = Callable[[float, float, datetime], int | None]


@dataclass(frozen=True, slots=True)
class Stamp:
    """A wall-clock reading from metadata: naive local time and the offset, if it said one."""

    local: datetime  # naive
    offset_min: int | None = None


@dataclass(frozen=True, slots=True)
class DateCandidates:
    """Every date a file's metadata offered. Built by the extractor; all fields optional."""

    exif_original: Stamp | None = None
    exif_digitized: Stamp | None = None
    exif_modified: Stamp | None = None
    xmp: Stamp | None = None
    iptc: Stamp | None = None
    container_local: Stamp | None = None  # Apple com.apple.quicktime.creationdate
    container_utc: datetime | None = None  # aware, mvhd/tkhd creation time
    gps_utc: datetime | None = None  # aware
    gps_position: tuple[float, float] | None = None  # (lat, lon), for the tz hook


@dataclass(frozen=True, slots=True)
class ResolvedDate:
    taken_at_local: datetime  # naive wall clock
    tz_offset_min: int | None
    taken_at_utc: datetime | None  # aware
    source: DateSource
    confidence: Confidence
    rejected: tuple[tuple[str, str], ...] = field(default=(), compare=False)


# --- Parsing helpers ---------------------------------------------------------------------------

_EXIF_DT = re.compile(r"(\d{4})\D(\d{2})\D(\d{2})[ T]+(\d{1,2})\D(\d{2})\D(\d{2})")
_OFFSET = re.compile(r"^\s*(?:(Z)|([+-])(\d{1,2}):?(\d{2})?)\s*$", re.IGNORECASE)
_ISO = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?"
    r"\s*(Z|[+-]\d{2}:?\d{2})?\s*$",
    re.IGNORECASE,
)


def parse_offset(text: str | None) -> int | None:
    """``+05:30``, ``-0800``, ``Z`` -> minutes; anything else (blank, out of range) -> None."""
    if not text:
        return None
    m = _OFFSET.match(text.strip("\x00 "))
    if not m:
        return None
    if m.group(1):
        return 0
    mins = int(m.group(4) or 0)
    if mins > 59:
        return None
    total = int(m.group(3)) * 60 + mins
    value = -total if m.group(2) == "-" else total
    return value if MIN_OFFSET_MIN <= value <= MAX_OFFSET_MIN else None


def parse_exif_datetime(
    text: str | None, subsec: str | None = None, offset: str | None = None
) -> Stamp | None:
    """``2023:12:24 18:15:00`` (separators are forgiven) -> ``Stamp``; blanks, zeros and
    impossible dates -> None."""
    if not text:
        return None
    m = _EXIF_DT.search(text.strip("\x00 "))
    if not m:
        return None
    year, month, day, hour, minute, second = (int(g) for g in m.groups())
    micro = 0
    if subsec:
        digits = "".join(ch for ch in subsec.strip("\x00 ")[:6] if ch.isdigit())
        micro = int(digits.ljust(6, "0")) if digits else 0
    try:
        local = datetime(year, month, day, hour, minute, second, micro)
    except ValueError:
        return None
    return Stamp(local, parse_offset(offset))


def parse_iso_datetime(text: str | None) -> Stamp | None:
    """XMP/ISO 8601 with a time (``2023-12-24T18:15:00.5+05:30``). Date-only values are refused:
    they say nothing about the time of day."""
    if not text:
        return None
    m = _ISO.match(text[:64])
    if not m:
        return None
    year, month, day, hour, minute = (int(m.group(i)) for i in range(1, 6))
    second = int(m.group(6) or 0)
    frac = (m.group(7) or "")[:6].ljust(6, "0")
    try:
        local = datetime(year, month, day, hour, minute, second, int(frac))
    except ValueError:
        return None
    return Stamp(local, parse_offset(m.group(8)) if m.group(8) else None)


def from_qt_seconds(seconds: int) -> datetime | None:
    """Seconds since 1904-01-01 UTC (QuickTime epoch) -> aware UTC datetime. 0 means unset."""
    if seconds <= 0:
        return None
    try:
        return datetime(1904, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    except OverflowError:
        return None


# --- File names --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NameDate:
    local: datetime  # naive; the UTC wall clock when ``is_utc``
    is_utc: bool = False
    has_time: bool = True


@dataclass(frozen=True, slots=True)
class _NameRule:
    pattern: re.Pattern[str]
    utc: bool = False
    anywhere: bool = False  # search instead of match at the start


_NAME_RULES: tuple[_NameRule, ...] = (
    # Google Pixel: PXL_20231224_181500123.jpg is UTC.
    _NameRule(re.compile(r"PXL_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(\d{3})?", re.I), True),
    # Android, Samsung and camera apps: IMG_20231224_181500, VID_..., PANO_..., BURST...
    _NameRule(
        re.compile(
            r"(?:IMG|VID|PANO|BURST|MVIMG|MOV|PHOTO|VIDEO)[_-]?"
            r"(\d{4})(\d{2})(\d{2})[_-]?(\d{2})(\d{2})(\d{2})(?!\d)",
            re.I,
        )
    ),
    # Android and macOS screenshots.
    _NameRule(
        re.compile(
            r"Screenshot[_ -]?(\d{4})-(\d{2})-(\d{2})[-_ ]+(?:at )?"
            r"(\d{2})[-_.:](\d{2})[-_.:](\d{2})",
            re.I,
        )
    ),
    _NameRule(
        re.compile(r"Screen ?Shot (\d{4})-(\d{2})-(\d{2}) at (\d{1,2})\.(\d{2})\.(\d{2})", re.I)
    ),
    _NameRule(re.compile(r"signal-(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})(\d{2})", re.I)),
    # Generic stamped names: 20231224_181500, "2023-12-24 18.15.00", 2023-12-24T18:15:00.
    _NameRule(
        re.compile(
            r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})[ T_-]+"
            r"(\d{2})[-_.:]?(\d{2})[-_.:]?(\d{2})(?!\d)"
        ),
        anywhere=True,
    ),
)
# WhatsApp: IMG-20231224-WA0001.jpg carries only the date it was received.
_WHATSAPP = re.compile(r"(?:IMG|VID|AUD|PTT|DOC|STK)-(\d{4})(\d{2})(\d{2})-WA\d+", re.I)
_EPOCH_NAME = re.compile(r"(\d{13}|\d{10})")


def date_from_filename(name: str | None) -> NameDate | None:
    """A date embedded in a file name, or None. ``DSC_0001.jpg``/``IMG_1234.HEIC`` have none."""
    if not name:
        return None
    base = re.split(r"[\\/]", name)[-1][:255]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    m = _WHATSAPP.match(stem)
    if m:
        try:
            return NameDate(datetime(int(m[1]), int(m[2]), int(m[3]), 12), has_time=False)
        except ValueError:
            return None
    for rule in _NAME_RULES:
        m = rule.pattern.search(stem) if rule.anywhere else rule.pattern.match(stem)
        if not m:
            continue
        try:
            y, mo, d, h, mi, s = (int(m[i]) for i in range(1, 7))
            micro = int(m[7]) * 1000 if rule.utc and m.lastindex == 7 else 0
            return NameDate(datetime(y, mo, d, h, mi, s, micro), is_utc=rule.utc)
        except ValueError:
            continue
    m = _EPOCH_NAME.fullmatch(stem)
    if m:
        seconds = int(m[1]) / 1000 if len(m[1]) == 13 else int(m[1])
        try:
            local = datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
        return NameDate(local, is_utc=True)
    return None


# --- Resolution --------------------------------------------------------------------------------


def _reject_reason(local: datetime, reference_utc: datetime) -> str | None:
    """Why a naive wall-clock reading cannot be a capture date, or None if it can."""
    if local.date() in EPOCH_DAYS:
        return f"epoch default {local.date().isoformat()}"
    if local.year < 1900:
        return f"before 1900 ({local.year})"
    if local > reference_utc.replace(tzinfo=None) + FUTURE_TOLERANCE:
        return "in the future"
    return None


def _utc_of(local: datetime, offset_min: int) -> datetime:
    return (local - timedelta(minutes=offset_min)).replace(tzinfo=UTC)


def infer_offset(
    local: datetime,
    gps_utc: datetime | None,
    gps_position: tuple[float, float] | None,
    tz_lookup: TzLookup | None,
) -> int | None:
    """Offset of a camera wall-clock reading that has no ``OffsetTime``: from GPS time, else
    from the optional lookup."""
    if gps_utc is not None:
        diff = (local - gps_utc.replace(tzinfo=None)).total_seconds() / 60
        snapped = round(diff / 15) * 15
        if (
            abs(diff - snapped) <= INFER_TOLERANCE_MIN
            and MIN_OFFSET_MIN <= snapped <= MAX_OFFSET_MIN
        ):
            return int(snapped)
    if tz_lookup is not None and gps_position is not None:
        try:
            value = tz_lookup(gps_position[0], gps_position[1], local)
        except Exception:  # an optional lookup that fails must not lose the date
            return None
        if value is not None and MIN_OFFSET_MIN <= value <= MAX_OFFSET_MIN:
            return value
    return None


def resolve_capture_date(
    candidates: DateCandidates,
    *,
    file_name: str | None,
    client_modified_at: datetime | None,
    uploaded_at: datetime,
    tz_lookup: TzLookup | None = None,
) -> ResolvedDate:
    """Pick the capture date. Always returns one: the upload time is the last resort."""
    if uploaded_at.tzinfo is None:
        uploaded_at = uploaded_at.replace(tzinfo=UTC)
    ref = uploaded_at.astimezone(UTC)
    rejected: list[tuple[str, str]] = []
    c = candidates

    def make(
        local: datetime,
        offset: int | None,
        utc: datetime | None,
        source: DateSource,
        confidence: Confidence,
    ) -> ResolvedDate:
        if local.year < FILM_ERA_YEAR:
            confidence = Confidence.LOW
        return ResolvedDate(local, offset, utc, source, confidence, tuple(rejected))

    def stamped(
        label: str,
        stamp: Stamp | None,
        with_tz: DateSource,
        without_tz: DateSource,
        *,
        camera_clock: bool,
    ) -> ResolvedDate | None:
        """A wall-clock reading. ``camera_clock`` readings can have their offset inferred."""
        if stamp is None:
            return None
        why = _reject_reason(stamp.local, ref)
        if why:
            rejected.append((label, why))
            return None
        offset = stamp.offset_min
        if offset is None and camera_clock:
            offset = infer_offset(stamp.local, c.gps_utc, c.gps_position, tz_lookup)
        if offset is None:
            return make(stamp.local, None, None, without_tz, Confidence.MEDIUM)
        confidence = Confidence.HIGH if camera_clock else Confidence.MEDIUM
        return make(stamp.local, offset, _utc_of(stamp.local, offset), with_tz, confidence)

    def instant(
        label: str, when: datetime | None, source: DateSource, confidence: Confidence
    ) -> ResolvedDate | None:
        """A UTC instant whose local zone is unknown."""
        if when is None:
            return None
        utc = when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)
        why = _reject_reason(utc.replace(tzinfo=None), ref)
        if why:
            rejected.append((label, why))
            return None
        return make(utc.replace(tzinfo=None), None, utc, source, confidence)

    exif, other = DateSource.EXIF, DateSource.EXIF_OTHER
    chain: tuple[Callable[[], ResolvedDate | None], ...] = (
        lambda: stamped(
            "exif DateTimeOriginal", c.exif_original, exif, DateSource.EXIF_NO_TZ, camera_clock=True
        ),
        lambda: stamped(
            "exif DateTimeDigitized", c.exif_digitized, other, other, camera_clock=True
        ),
        lambda: stamped("exif DateTime", c.exif_modified, other, other, camera_clock=True),
        lambda: stamped("xmp", c.xmp, DateSource.XMP, DateSource.XMP, camera_clock=False),
        lambda: stamped("iptc", c.iptc, DateSource.IPTC, DateSource.IPTC, camera_clock=False),
        lambda: stamped(
            "quicktime creationdate",
            c.container_local,
            DateSource.VIDEO_META,
            DateSource.VIDEO_META,
            camera_clock=True,
        ),
        lambda: instant(
            "container creation_time", c.container_utc, DateSource.VIDEO_META, Confidence.MEDIUM
        ),
        lambda: instant("gps time", c.gps_utc, DateSource.GPS, Confidence.MEDIUM),
    )
    for step in chain:
        result = step()
        if result is not None:
            return result

    named = date_from_filename(file_name)
    if named is not None:
        why = _reject_reason(named.local, ref)
        if why is None and named.local.year < FILM_ERA_YEAR:
            why = "implausible year in file name"
        if why:
            rejected.append(("file name", why))
        elif named.is_utc:
            return make(
                named.local,
                None,
                named.local.replace(tzinfo=UTC),
                DateSource.FILENAME,
                Confidence.LOW,
            )
        else:
            confidence = Confidence.MEDIUM if named.has_time else Confidence.LOW
            return make(named.local, None, None, DateSource.FILENAME, confidence)

    mtime = instant("file mtime", client_modified_at, DateSource.FILE_MTIME, Confidence.LOW)
    if mtime is not None:
        return mtime
    return ResolvedDate(
        ref.replace(tzinfo=None),
        None,
        ref,
        DateSource.UPLOAD_TIME,
        Confidence.LOW,
        tuple(rejected),
    )
