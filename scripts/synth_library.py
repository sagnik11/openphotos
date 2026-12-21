#!/usr/bin/env python3
"""Synthetic photo library generator for performance testing (OP-033). Deterministic for a seed.

Two modes, one file:

``files``  writes photos and videos to a directory, to be uploaded through the real API: phone JPEGs
           and HEIC, DSLR JPEGs, 60 MP JPEGs, RAW-like files (TIFF-structured, with an embedded JPEG
           preview and a sensor-data block, named .nef/.arw/.dng/.3fr so the server treats them as
           RAW), 16-bit uncompressed TIFF exports (300 MB to 2 GB), pixel-shift-sized 250 MP JPEGs,
           PNG screenshots and short videos (ffmpeg). Every file carries EXIF (dates spread over
           years in clustered "events", camera and lens, orientation, GPS for most phone shots and
           some others). Pixels are a cheap gradient plus tiled noise made with libvips (pyvips), so
           generation streams in constant memory; file sizes and pixel counts follow real cameras
           (the noise is calibrated so a 60 MP JPEG is about 20 MB, and files are padded after the
           image data to the class's size). A ``manifest.json`` lists every file with its SHA-256.

``seed``   inserts asset rows straight into Postgres (COPY: 100 000 rows in seconds) for listing and
           scroll tests, plus a few thousand tiny real encrypted thumbnails for the newest assets,
           so the first screens of a grid can load thumbnails from the real server without
           uploading anything. It needs the ``openphotos`` package (run it with ``uv run`` in
           server/, or inside the api container: see docs/performance.md).

    python scripts/synth_library.py plan  --profile ci
    python scripts/synth_library.py files OUT_DIR --profile ci --seed 1
    python scripts/synth_library.py files OUT_DIR --mix jpeg_60mp=3,tiff16_56mp=1 --no-pad
    python scripts/synth_library.py seed --count 100000 --seed 1 --derivatives 3000

``files`` needs pyvips with libvips (the server's venv has it); ffmpeg is optional (no videos
without it). The module otherwise uses only the standard library, so ``plan`` and ``seed`` start
fast.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

MIB = 1024 * 1024
MB = 1_000_000

# --- file classes and profiles ----------------------------------------------------------------


@dataclass(frozen=True)
class FileClass:
    name: str
    ext: str  # a canonical extension of the server's upload list
    kind: str  # jpeg, png, heic, raw, tiff16, video
    megapixels: float
    target_bytes: int  # the file is padded to this size when its image data is smaller
    aspects: tuple[float, ...] = (3 / 2,)
    bits: int = 8
    note: str = ""


# Sizes follow real cameras: a 61 MP Sony JPEG is 20-30 MB, a 45-60 MP RAW 60-120 MB, a Hasselblad
# or Fujifilm medium-format RAW 100-400 MB, a 16-bit TIFF export 6 bytes per pixel.
CLASSES: dict[str, FileClass] = {
    c.name: c
    for c in (
        FileClass("phone_jpeg", "jpg", "jpeg", 12.2, 3_600_000, (4 / 3,), note="phone, 12 MP"),
        FileClass("phone_heic", "heic", "heic", 12.2, 2_000_000, (4 / 3,), note="phone HEIC"),
        FileClass("screenshot_png", "png", "png", 3.7, 0, (16 / 9,), note="2560x1440 screenshot"),
        FileClass("dslr_jpeg_24", "jpg", "jpeg", 24.0, 9_000_000, (3 / 2, 4 / 3), note="24 MP"),
        FileClass("jpeg_60mp", "jpg", "jpeg", 60.2, 28_000_000, (3 / 2,), note="60 MP JPEG"),
        FileClass("raw_24mp", "nef", "raw", 24.0, 28 * MB, note="24 MP RAW-like"),
        FileClass("raw_60mp", "arw", "raw", 60.2, 120 * MB, note="60 MP RAW-like, 120 MB"),
        FileClass("raw_mf_100mp", "3fr", "raw", 101.7, 200 * MB, (4 / 3,), note="medium format"),
        FileClass("raw_mf_150mp", "3fr", "raw", 151.3, 400 * MB, (4 / 3,), note="medium format"),
        FileClass("tiff16_56mp", "tif", "tiff16", 55.9, 0, (6 / 5,), 16, "16-bit TIFF, 335 MB"),
        FileClass("tiff16_100mp", "tif", "tiff16", 100.0, 0, (4 / 3,), 16, "16-bit TIFF, 600 MB"),
        FileClass("tiff16_333mp", "tif", "tiff16", 333.4, 0, (6 / 5,), 16, "16-bit TIFF, 2 GB"),
        FileClass("pixelshift_250mp", "jpg", "jpeg", 251.7, 90 * MB, (5 / 3,), note="pixel shift"),
        FileClass("video", "mp4", "video", 2.1, 0, (16 / 9,), note="short H.264 clips"),
    )
}

PROFILES: dict[str, dict[str, int]] = {
    # The PR subset: a few files of every kind that matters, small enough for a quick run.
    "smoke": {
        "phone_jpeg": 8,
        "dslr_jpeg_24": 2,
        "jpeg_60mp": 2,
        "raw_60mp": 1,
        "screenshot_png": 1,
        "video": 1,
    },
    # Nightly: the mixed batch of OP-033 (20x 60 MP JPEG, 5x 120 MB RAW, 2x 335 MB TIFF, one
    # 250 MP image) on top of a phone-heavy base.
    "ci": {
        "phone_jpeg": 40,
        "phone_heic": 5,
        "screenshot_png": 4,
        "dslr_jpeg_24": 10,
        "raw_24mp": 6,
        "jpeg_60mp": 20,
        "raw_60mp": 5,
        "raw_mf_100mp": 1,
        "tiff16_56mp": 2,
        "pixelshift_250mp": 1,
        "video": 3,
    },
    # ci plus the heaviest owner files: a 600 MB TIFF, a 400 MB medium-format RAW and a 2 GB TIFF.
    "stress": {
        "phone_jpeg": 10,
        "jpeg_60mp": 6,
        "raw_60mp": 2,
        "raw_mf_150mp": 1,
        "tiff16_56mp": 1,
        "tiff16_100mp": 1,
        "tiff16_333mp": 1,
        "pixelshift_250mp": 1,
    },
}

MIME = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "heic": "image/heic",
    "tif": "image/tiff",
    "nef": "image/x-nikon-nef",
    "arw": "image/x-sony-arw",
    "3fr": "image/x-hasselblad-3fr",
    "dng": "image/x-adobe-dng",
    "mp4": "video/mp4",
}


@dataclass(frozen=True)
class Camera:
    make: str
    model: str
    lens: str
    kind: str  # phone, dslr24, hi60, mf
    raw_ext: str = ""


CAMERAS = (
    Camera("Apple", "iPhone 15 Pro", "iPhone 15 Pro back triple camera 6.86mm f/1.78", "phone"),
    Camera("Apple", "iPhone 13", "iPhone 13 back dual wide camera 5.1mm f/1.6", "phone"),
    Camera("Google", "Pixel 8", "Pixel 8 back camera 6.9mm f/1.68", "phone"),
    Camera("samsung", "SM-S918B", "Galaxy S23 Ultra main camera 6.3mm f/1.7", "phone"),
    Camera("Canon", "Canon EOS R6 Mark II", "RF24-70mm F2.8 L IS USM", "dslr24", "dng"),
    Camera("NIKON CORPORATION", "NIKON Z 6_2", "NIKKOR Z 24-70mm f/4 S", "dslr24", "nef"),
    Camera("SONY", "ILCE-7M4", "FE 24-70mm F2.8 GM", "dslr24", "arw"),
    Camera("SONY", "ILCE-7RM5", "FE 24-70mm F2.8 GM II", "hi60", "arw"),
    Camera(
        "NIKON CORPORATION", "NIKON D850", "AF-S NIKKOR 70-200mm f/2.8E FL ED VR", "hi60", "nef"
    ),
    Camera("Hasselblad", "X2D 100C", "XCD 4/45P", "mf", "3fr"),
    Camera("FUJIFILM", "GFX100S", "GF45-100mmF4 R LM OIS WR", "mf", "3fr"),
)

# (name, lat, lon, UTC offset in minutes): places events are held at.
PLACES = (
    ("Home", 52.5200, 13.4050, 60),
    ("Lisbon", 38.7223, -9.1393, 0),
    ("Kyoto", 35.0116, 135.7681, 540),
    ("New York", 40.7128, -74.0060, -300),
    ("Reykjavik", 64.1466, -21.9426, 0),
    ("Cape Town", -33.9249, 18.4241, 120),
    ("Patagonia", -50.3402, -72.2648, -180),
    ("Sydney", -33.8688, 151.2093, 600),
    ("Mumbai", 19.0760, 72.8777, 330),
    ("Banff", 51.1784, -115.5708, -420),
)

ORIENTATIONS = (1, 1, 1, 1, 1, 1, 6, 6, 8, 3)  # mostly upright, some portrait, some upside down


# --- plan: what to generate (pure, deterministic) ---------------------------------------------


@dataclass
class FileSpec:
    index: int
    cls: str
    name: str
    ext: str
    width: int
    height: int
    orientation: int
    taken: str  # local wall-clock "YYYY:MM:DD HH:MM:SS"
    offset: str  # "+05:30"
    make: str
    model: str
    lens: str
    gps: list[float] | None
    seed: int
    target_bytes: int
    event: int
    paired_with: str | None = None
    # filled in by render
    path: str = ""
    bytes: int = 0
    sha256: str = ""
    mime: str = ""
    megapixels: float = 0.0


def _fmt_offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


@dataclass
class Event:
    start: datetime
    span_s: int
    place: tuple[str, float, float, int]
    camera: Camera


def make_events(rng: random.Random, count: int, first_year: int, last_year: int) -> list[Event]:
    """Events (trips, weekends, evenings) spread over the years, home-heavy."""
    events = []
    end = datetime(last_year, 12, 20)
    start = datetime(first_year, 1, 1)
    total = int((end - start).total_seconds())
    for _ in range(max(1, count)):
        when = start + timedelta(seconds=rng.randrange(total))
        place = PLACES[0] if rng.random() < 0.55 else rng.choice(PLACES[1:])
        span = rng.choice((2 * 3600, 6 * 3600, 24 * 3600, 3 * 24 * 3600, 7 * 24 * 3600))
        events.append(Event(when, span, place, rng.choice(CAMERAS)))
    events.sort(key=lambda e: e.start)
    return events


def _dims(megapixels: float, aspect: float) -> tuple[int, int]:
    w = round(math.sqrt(megapixels * 1e6 * aspect) / 8) * 8
    return w, round(megapixels * 1e6 / w / 8) * 8


def _camera_for(cls: FileClass, rng: random.Random, event: Event) -> Camera:
    kinds = {
        "phone_jpeg": ("phone",),
        "phone_heic": ("phone",),
        "screenshot_png": ("phone",),
        "dslr_jpeg_24": ("dslr24", "hi60"),
        "raw_24mp": ("dslr24",),
        "jpeg_60mp": ("hi60",),
        "raw_60mp": ("hi60",),
        "pixelshift_250mp": ("hi60",),
        "raw_mf_100mp": ("mf",),
        "raw_mf_150mp": ("mf",),
        "tiff16_56mp": ("hi60", "mf"),
        "tiff16_100mp": ("mf",),
        "tiff16_333mp": ("mf",),
        "video": ("phone",),
    }[cls.name]
    if event.camera.kind in kinds:
        return event.camera
    return rng.choice([c for c in CAMERAS if c.kind in kinds])


def plan(
    counts: dict[str, int], seed: int, *, years: tuple[int, int] = (2012, 2026)
) -> list[FileSpec]:
    """The list of files for ``counts`` (class name -> number); identical for identical input."""
    for name in counts:
        if name not in CLASSES:
            raise SystemExit(f"unknown class {name!r}; known: {', '.join(CLASSES)}")
    total = sum(counts.values())
    rng = random.Random(f"plan:{seed}")
    events = make_events(rng, max(3, total // 12), *years)
    specs: list[FileSpec] = []
    order = [name for name, n in counts.items() for _ in range(n)]
    rng.shuffle(order)
    for index, name in enumerate(order):
        cls = CLASSES[name]
        event = events[min(int(len(events) * rng.random() ** 1.6), len(events) - 1)]
        camera = _camera_for(cls, rng, event)
        taken = event.start + timedelta(seconds=rng.randrange(event.span_s))
        orientation = rng.choice(ORIENTATIONS) if cls.kind != "video" else 1
        aspect = rng.choice(cls.aspects)
        w, h = _dims(cls.megapixels, aspect)
        gps = None
        gps_rate = 0.85 if camera.kind == "phone" else 0.25
        if rng.random() < gps_rate:
            _, lat, lon, _ = event.place
            gps = [
                round(lat + rng.uniform(-0.05, 0.05), 6),
                round(lon + rng.uniform(-0.05, 0.05), 6),
            ]
        ext = camera.raw_ext if cls.kind == "raw" and camera.raw_ext else cls.ext
        if cls.kind == "raw" and ext not in MIME:
            ext = cls.ext
        prefix = {"phone": "IMG", "dslr24": "DSC", "hi60": "DSC", "mf": "B"}[camera.kind]
        if cls.kind == "video":
            prefix = "MOV"
        if cls.name == "screenshot_png":
            stem = f"Screenshot {taken:%Y-%m-%d} at {taken:%H.%M.%S}"
        else:
            stem = f"{prefix}_{index + 1:05d}"
        specs.append(
            FileSpec(
                index=index,
                cls=name,
                name=f"{stem}.{ext}",
                ext=ext,
                width=w,
                height=h,
                orientation=orientation,
                taken=taken.strftime("%Y:%m:%d %H:%M:%S"),
                offset=_fmt_offset(event.place[3]),
                make=camera.make,
                model=camera.model,
                lens=camera.lens,
                gps=gps,
                seed=rng.randrange(1 << 30),
                target_bytes=cls.target_bytes,
                event=events.index(event),
                megapixels=round(w * h / 1e6, 1),
            )
        )
    return specs


def add_pairs(specs: list[FileSpec], seed: int, rate: float = 0.5) -> list[FileSpec]:
    """A JPEG with the same stem and capture time next to some RAW files (OP-027 pairs them)."""
    rng = random.Random(f"pairs:{seed}")
    extra = []
    for spec in specs:
        if CLASSES[spec.cls].kind == "raw" and rng.random() < rate:
            w, h = _dims(24.0, spec.width / spec.height)
            extra.append(
                FileSpec(
                    **{
                        **asdict(spec),
                        "index": len(specs) + len(extra),
                        "cls": "dslr_jpeg_24",
                        "name": f"{Path(spec.name).stem}.jpg",
                        "ext": "jpg",
                        "width": w,
                        "height": h,
                        "target_bytes": CLASSES["dslr_jpeg_24"].target_bytes,
                        "seed": rng.randrange(1 << 30),
                        "paired_with": spec.name,
                        "megapixels": round(w * h / 1e6, 1),
                    }
                )
            )
    return specs + extra


# --- EXIF / TIFF structure writer --------------------------------------------------------------

_TYPE = {"byte": 1, "ascii": 2, "short": 3, "long": 4, "rational": 5, "undef": 7}


def _encode(kind: str, value: Any) -> tuple[int, int, bytes]:
    code = _TYPE[kind]
    if kind == "ascii":
        raw = value.encode() + b"\x00"
        return code, len(raw), raw
    if kind == "undef":
        return code, len(value), value
    items = value if isinstance(value, list) else [value]
    if kind == "byte":
        return code, len(items), bytes(items)
    if kind == "short":
        return code, len(items), b"".join(struct.pack("<H", v) for v in items)
    if kind == "long":
        return code, len(items), b"".join(struct.pack("<I", v) for v in items)
    return code, len(items), b"".join(struct.pack("<II", n, d) for n, d in items)


def ifd(
    entries: dict[int, tuple[str, Any]], base: int, pointers: dict[int, int] | None = None
) -> bytes:
    """One little-endian IFD placed at absolute offset ``base``; long values follow the table."""
    items = [(tag, *_encode(kind, value)) for tag, (kind, value) in entries.items()]
    items += [(tag, 4, 1, struct.pack("<I", target)) for tag, target in (pointers or {}).items()]
    items.sort(key=lambda it: it[0])
    table = struct.pack("<H", len(items))
    data_at = base + 2 + 12 * len(items) + 4
    extra = b""
    for tag, typ, count, raw in items:
        if len(raw) <= 4:
            slot = raw.ljust(4, b"\x00")
        else:
            slot = struct.pack("<I", data_at + len(extra))
            extra += raw + (b"\x00" if len(raw) % 2 else b"")
        table += struct.pack("<HHI", tag, typ, count) + slot
    return table + struct.pack("<I", 0) + extra


def _rat(value: float, den: int = 1000) -> tuple[int, int]:
    return round(value * den), den


def _dms(value: float) -> tuple[str, Any]:
    value = abs(value)
    deg = int(value)
    minutes = int((value - deg) * 60)
    seconds = (value - deg - minutes / 60) * 3600
    return "rational", [(deg, 1), (minutes, 1), (round(seconds * 1000), 1000)]


def exif_entries(spec: FileSpec) -> tuple[dict, dict, dict | None]:
    """(IFD0 entries, Exif IFD entries, GPS IFD entries or None) for a spec."""
    rng = random.Random(spec.seed)
    ifd0: dict[int, tuple[str, Any]] = {
        0x010F: ("ascii", spec.make),
        0x0110: ("ascii", spec.model),
        0x0112: ("short", [spec.orientation]),
        0x0131: ("ascii", "OpenPhotos synth 1"),
        0x0132: ("ascii", spec.taken),
    }
    focal = rng.choice((24, 28, 35, 50, 70, 85, 105, 135))
    exif: dict[int, tuple[str, Any]] = {
        0x829A: ("rational", [(1, rng.choice((60, 125, 250, 500, 1000, 2000)))]),
        0x829D: ("rational", [(rng.choice((14, 18, 28, 40, 56, 80)), 10)]),
        0x8827: ("short", [rng.choice((64, 100, 200, 400, 800, 1600, 3200))]),
        0x9003: ("ascii", spec.taken),
        0x9004: ("ascii", spec.taken),
        0x9011: ("ascii", spec.offset),
        0x9291: ("ascii", f"{rng.randrange(1000):03d}"),
        0x920A: ("rational", [(focal, 1)]),
        0xA405: ("short", [focal]),
        0xA434: ("ascii", spec.lens),
        0xA431: ("ascii", f"SN{spec.seed:010d}"),
        0xA002: ("long", [spec.width]),
        0xA003: ("long", [spec.height]),
    }
    gps = None
    if spec.gps:
        lat, lon = spec.gps
        gps = {
            0x01: ("ascii", "N" if lat >= 0 else "S"),
            0x02: _dms(lat),
            0x03: ("ascii", "E" if lon >= 0 else "W"),
            0x04: _dms(lon),
            0x05: ("byte", [0]),
            0x06: ("rational", [_rat(rng.uniform(0, 400), 100)]),
        }
    return ifd0, exif, gps


def exif_tiff(spec: FileSpec) -> bytes:
    """A TIFF structure (IFD0 + Exif + GPS) to embed after ``Exif\\0\\0`` in a JPEG."""
    ifd0, exif, gps = exif_entries(spec)
    pointers = {0x8769: 0} | ({0x8825: 0} if gps else {})
    size0 = len(ifd(ifd0, 8, pointers))
    exif_at = 8 + size0
    exif_blob = ifd(exif, exif_at)
    gps_at = exif_at + len(exif_blob)
    gps_blob = ifd(gps, gps_at) if gps else b""
    real = {0x8769: exif_at} | ({0x8825: gps_at} if gps else {})
    return b"II" + struct.pack("<HI", 42, 8) + ifd(ifd0, 8, real) + exif_blob + gps_blob


def jpeg_with_exif(body: bytes, exif: bytes) -> bytes:
    """Insert an EXIF APP1 right after the JFIF APP0 (or the SOI) of an encoded JPEG."""
    at = 2
    if body[2:4] == b"\xff\xe0":
        at = 4 + struct.unpack(">H", body[4:6])[0] - 2 + 2
    payload = b"Exif\x00\x00" + exif
    return body[:at] + b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload + body[at:]


# --- pixels (libvips) ------------------------------------------------------------------------


def _vips() -> Any:
    try:
        import pyvips
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "pyvips is needed to write image files: run this from server/ with `uv run python "
            "../scripts/synth_library.py ...` (libvips: see server/README.md)."
        ) from exc
    return pyvips


def scene(width: int, height: int, seed: int, *, sigma: float, bits: int) -> Any:
    """A smooth coloured gradient with sine bands and tiled noise, as a lazy libvips image."""
    pyvips = _vips()
    xy = pyvips.Image.xyz(width, height)
    x, y = xy[0], xy[1]
    rng = random.Random(seed)
    fx, fy = rng.uniform(2, 9), rng.uniform(2, 9)
    ph = rng.uniform(0, 6.28)
    r = (x * (1.0 / width)) * 200 + 20
    g = (y * (1.0 / height)) * 190 + 30
    b = ((x + y) * (1.0 / (width + height))) * 180 + 40
    bands = ((x * (fx * 6.2832 / width) + y * (fy * 6.2832 / height) + ph).sin()) * 18
    rgb = (r + bands).bandjoin([g + bands, b - bands])
    if sigma > 0:
        tile = 512
        noise = pyvips.Image.gaussnoise(tile, tile, sigma=sigma, mean=0, seed=seed & 0x7FFFFFFF)
        noise = noise.replicate(width // tile + 1, height // tile + 1).crop(0, 0, width, height)
        rgb = rgb + noise.bandjoin([noise, noise])
    rgb = rgb.cast("float")
    rgb = rgb.relational_const("less", 0).ifthenelse(0, rgb)
    if bits == 16:
        return (rgb * 257).cast("ushort").copy(interpretation="rgb16")
    rgb = rgb.relational_const("more", 255).ifthenelse(255, rgb)
    return rgb.cast("uchar").copy(interpretation="srgb")


def _sigma_for(mp: float) -> float:
    return 10.0 if mp > 20 else 8.0


def encode_jpeg(width: int, height: int, seed: int, path: Path, *, quality: int = 90) -> None:
    scene(width, height, seed, sigma=_sigma_for(width * height / 1e6), bits=8).jpegsave(
        str(path), Q=quality, strip=True
    )


class Hashing:
    """A file writer that hashes what it writes."""

    def __init__(self, path: Path) -> None:
        self.f = open(path, "wb")  # noqa: SIM115
        self.sha = hashlib.sha256()
        self.size = 0

    def write(self, data: bytes) -> None:
        self.f.write(data)
        self.size += len(data)

    def close(self) -> None:
        self.f.close()


def pad_block(seed: int) -> bytes:
    return random.Random(seed).randbytes(MIB)


def write_pad(out: Any, size: int, seed: int) -> None:
    """``size`` bytes of repeated seeded noise (incompressible, cheap, deterministic)."""
    block = pad_block(seed)
    while size > 0:
        out.write(block[: min(size, len(block))])
        size -= len(block)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 * MIB):
            h.update(chunk)
    return h.hexdigest()


def stored_dims(spec: FileSpec) -> tuple[int, int]:
    return spec.width, spec.height


def render_jpeg(spec: FileSpec, out_path: Path, cache: Path, pad: bool) -> None:
    key = f"j-{spec.width}x{spec.height}-{spec.seed % 3}"
    base = cache / f"{key}.jpg"
    if not base.exists():
        tmp = cache / f"{key}.{os.getpid()}.tmp"
        encode_jpeg(spec.width, spec.height, spec.seed % 3, tmp)
        tmp.replace(base)
    body = jpeg_with_exif(base.read_bytes(), exif_tiff(spec))
    with open(out_path, "wb") as f:
        f.write(body)
        if pad and spec.target_bytes > len(body):
            write_pad(f, spec.target_bytes - len(body), spec.seed)


def render_png(spec: FileSpec, out_path: Path, cache: Path) -> None:
    img = scene(spec.width, spec.height, spec.seed % 3, sigma=2.0, bits=8)
    img.pngsave(str(out_path), compression=6, strip=True)


def render_heic(spec: FileSpec, out_path: Path, cache: Path) -> bool:
    img = scene(spec.width, spec.height, spec.seed % 3, sigma=6.0, bits=8)
    try:
        img.heifsave(str(out_path), Q=60)
    except Exception:  # noqa: BLE001  no HEVC encoder in this libvips
        out_path.unlink(missing_ok=True)
        return False
    return True


def _tiff_ifd0_extra(spec: FileSpec) -> tuple[dict, dict, dict | None]:
    ifd0, exif, gps = exif_entries(spec)
    return ifd0, exif, gps


def write_tiff16(spec: FileSpec, out_path: Path, rows_per_strip: int = 64) -> None:
    """An uncompressed 16-bit RGB striped TIFF, written strip by strip (constant memory)."""
    if sys.byteorder != "little":  # pragma: no cover
        raise SystemExit("the TIFF writer assumes a little-endian host")
    w, h = spec.width, spec.height
    image = scene(w, h, spec.seed % 3, sigma=600.0, bits=16)
    strips = math.ceil(h / rows_per_strip)
    counts = [min(rows_per_strip, h - s * rows_per_strip) * w * 6 for s in range(strips)]
    ifd0, exif, gps = exif_entries(spec)
    ifd0 = {k: v for k, v in ifd0.items() if k != 0x0132} | {0x0132: ("ascii", spec.taken)}

    def build(data_start: int) -> bytes:
        offsets, pos = [], data_start
        for c in counts:
            offsets.append(pos)
            pos += c
        tags = ifd0 | {
            0x0100: ("long", [w]),
            0x0101: ("long", [h]),
            0x0102: ("short", [16, 16, 16]),
            0x0103: ("short", [1]),
            0x0106: ("short", [2]),
            0x0111: ("long", offsets),
            0x0115: ("short", [3]),
            0x0116: ("long", [rows_per_strip]),
            0x0117: ("long", counts),
            0x011C: ("short", [1]),
        }
        pointers = {0x8769: 0} | ({0x8825: 0} if gps else {})
        size0 = len(ifd(tags, 8, pointers))
        exif_at = 8 + size0
        exif_blob = ifd(exif, exif_at)
        gps_at = exif_at + len(exif_blob)
        gps_blob = ifd(gps, gps_at) if gps else b""
        real = {0x8769: exif_at} | ({0x8825: gps_at} if gps else {})
        return b"II" + struct.pack("<HI", 42, 8) + ifd(tags, 8, real) + exif_blob + gps_blob

    head = build(0)
    start = (len(head) + 4095) // 4096 * 4096
    head = build(start)
    with open(out_path, "wb") as f:
        f.write(head)
        f.write(b"\x00" * (start - len(head)))
        for s in range(strips):
            rows = min(rows_per_strip, h - s * rows_per_strip)
            f.write(image.crop(0, s * rows_per_strip, w, rows).write_to_memory())


def write_raw_like(spec: FileSpec, out_path: Path, cache: Path, pad: bool) -> None:
    """A TIFF-structured RAW look-alike: thumbnail JPEG, full-size preview JPEG, a zero-structure
    "sensor" block and IFD0 (thumbnail) with SubIFD 0 (sensor) and SubIFD 1 (preview), the layout
    of a Nikon NEF. The sensor data is noise, so LibRaw cannot develop it; the server's embedded
    preview path (``openphotos.media.rawscan``) reads the preview with a few ranged reads."""
    # The sensor is `width x height`; the preview is half that, same shape (long edge >= 1600).
    pw, ph = spec.width // 2, spec.height // 2
    key = f"p-{pw}x{ph}-{spec.seed % 3}"
    preview_path = cache / f"{key}.jpg"
    if not preview_path.exists():
        tmp = cache / f"{key}.{os.getpid()}.tmp"
        encode_jpeg(pw, ph, spec.seed % 3, tmp, quality=88)
        tmp.replace(preview_path)
    preview = preview_path.read_bytes()
    thumb_path = cache / f"t-{spec.seed % 3}.jpg"
    if not thumb_path.exists():
        encode_jpeg(160, 120, spec.seed % 3, thumb_path)
    thumb = thumb_path.read_bytes()
    ifd0_extra, exif, gps = exif_entries(spec)
    # Like a camera's file, the IFDs come first (the server reads the first 2 MiB for metadata),
    # then the thumbnail, the preview and the sensor data.

    def metadata(thumb_at: int, preview_at: int, sensor_at: int, sensor_bytes: int) -> bytes:
        sizes: dict[str, int] = {}
        blocks: dict[str, bytes] = {}
        for _round in range(2):  # the sizes do not depend on the offsets, the offsets on the sizes
            pos = 8
            offsets = {}
            for name in ("ifd0", "exif", "gps", "sub0", "sub1"):
                offsets[name] = pos
                pos += sizes.get(name, 0)
            pointers = {0x8769: offsets["exif"]} | ({0x8825: offsets["gps"]} if gps else {})
            tags = ifd0_extra | {
                0x0100: ("long", [160]),
                0x0101: ("long", [120]),
                0x014A: ("long", [offsets["sub0"], offsets["sub1"]]),
                0x0201: ("long", [thumb_at]),
                0x0202: ("long", [len(thumb)]),
            }
            sensor = {
                0x00FE: ("long", [0]),
                0x0100: ("long", [spec.width]),
                0x0101: ("long", [spec.height]),
                0x0103: ("short", [1]),
                0x0106: ("short", [32803]),
                0x0111: ("long", [sensor_at]),
                0x0117: ("long", [sensor_bytes]),
            }
            full = {
                0x00FE: ("long", [1]),
                0x0100: ("long", [pw]),
                0x0101: ("long", [ph]),
                0x0103: ("short", [7]),
                0x0106: ("short", [6]),
                0x0111: ("long", [preview_at]),
                0x0117: ("long", [len(preview)]),
            }
            blocks = {
                "ifd0": ifd(tags, offsets["ifd0"], pointers),
                "exif": ifd(exif, offsets["exif"]),
                "gps": ifd(gps, offsets["gps"]) if gps else b"",
                "sub0": ifd(sensor, offsets["sub0"]),
                "sub1": ifd(full, offsets["sub1"]),
            }
            sizes = {k: len(v) for k, v in blocks.items()}
        return b"II*\x00" + struct.pack("<I", 8) + b"".join(blocks.values())

    meta_len = len(metadata(0, 0, 0, 0))
    thumb_at = meta_len + meta_len % 2
    preview_at = thumb_at + len(thumb)
    sensor_at = preview_at + len(preview)
    sensor_bytes = max(1 * MIB, (spec.target_bytes if pad else 4 * MIB) - sensor_at)
    head = metadata(thumb_at, preview_at, sensor_at, sensor_bytes)
    with open(out_path, "wb") as f:
        f.write(head)
        f.write(b"\x00" * (thumb_at - len(head)))
        f.write(thumb)
        f.write(preview)
        write_pad(f, sensor_bytes, spec.seed)


VIDEO_VARIANTS = (
    # (size, seconds, faststart): the first is not served as is (index at the end), the second is.
    ("1920x1080", 6, False),
    ("1280x720", 4, True),
    ("3840x2160", 3, False),
)


def render_video(spec: FileSpec, out_path: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    size, seconds, faststart = VIDEO_VARIANTS[spec.seed % len(VIDEO_VARIANTS)]
    created = datetime.strptime(spec.taken, "%Y:%m:%d %H:%M:%S").strftime("%Y-%m-%dT%H:%M:%S")
    cmd = [
        ffmpeg, "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency={220 + spec.seed % 440}:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-shortest",
        "-metadata", f"creation_time={created}{spec.offset.replace(':', '')}",
    ]  # fmt: skip
    if faststart:
        cmd += ["-movflags", "+faststart"]
    subprocess.run([*cmd, str(out_path)], check=True, timeout=300)  # noqa: S603
    w, h = (int(v) for v in size.split("x"))
    spec.width, spec.height = w, h
    return True


def render(spec: FileSpec, out_dir: Path, cache: Path, pad: bool) -> bool:
    """Write one file. Returns False when this kind cannot be made here (no encoder)."""
    path = out_dir / spec.name
    kind = CLASSES[spec.cls].kind
    if kind == "jpeg":
        render_jpeg(spec, path, cache, pad)
    elif kind == "png":
        render_png(spec, path, cache)
    elif kind == "heic":
        if not render_heic(spec, path, cache):
            return False
    elif kind == "raw":
        write_raw_like(spec, path, cache, pad)
    elif kind == "tiff16":
        write_tiff16(spec, path)
    elif kind == "video" and not render_video(spec, path):
        return False
    spec.path = str(path)
    spec.bytes = path.stat().st_size
    spec.sha256 = sha256_of(path)
    spec.mime = MIME.get(spec.ext, "application/octet-stream")
    return True


def parse_mix(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in text.split(","):
        if item.strip():
            name, _, n = item.partition("=")
            out[name.strip()] = int(n or 1)
    return out


def counts_from_args(args: argparse.Namespace) -> dict[str, int]:
    counts = dict(PROFILES[args.profile]) if args.profile else {}
    if args.mix:
        counts = parse_mix(args.mix) if not args.profile else counts | parse_mix(args.mix)
    if not counts:
        counts = dict(PROFILES["smoke"])
    if args.scale != 1.0:
        counts = {k: max(1, round(v * args.scale)) for k, v in counts.items()}
    return counts


def print_plan(specs: list[FileSpec]) -> None:
    by_class: dict[str, list[FileSpec]] = {}
    for s in specs:
        by_class.setdefault(s.cls, []).append(s)
    print(f"{'class':<18}{'files':>6}{'pixels':>10}{'bytes each':>14}{'total':>12}")
    total = 0
    for name, items in by_class.items():
        cls = CLASSES[name]
        approx = cls.target_bytes or int(
            cls.megapixels * 1e6 * (6 if cls.kind == "tiff16" else 0.5)
        )
        total += approx * len(items)
        print(
            f"{name:<18}{len(items):>6}{cls.megapixels:>8.1f}MP{approx / MB:>11.1f} MB{approx * len(items) / MB:>9.0f} MB"
        )
    print(f"{len(specs)} files, about {total / 1e9:.2f} GB")


def cmd_plan(args: argparse.Namespace) -> int:
    print_plan(add_pairs(plan(counts_from_args(args), args.seed), args.seed, args.pair_rate))
    return 0


def cmd_files(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = out_dir / ".cache"
    cache.mkdir(exist_ok=True)
    specs = add_pairs(plan(counts_from_args(args), args.seed), args.seed, args.pair_rate)
    print_plan(specs)
    done: list[FileSpec] = []
    started = time.monotonic()
    for spec in specs:
        t0 = time.monotonic()
        if not render(spec, out_dir, cache, pad=not args.no_pad):
            print(f"skipped {spec.name} ({spec.cls}): no encoder here")
            continue
        done.append(spec)
        print(
            f"{spec.name:<34}{spec.cls:<18}{spec.bytes / MB:>9.1f} MB {time.monotonic() - t0:>6.1f}s",
            flush=True,
        )
    shutil.rmtree(cache, ignore_errors=True)
    manifest = {
        "seed": args.seed,
        "profile": args.profile,
        "generated_seconds": round(time.monotonic() - started, 1),
        "files": [asdict(s) for s in done],
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    total = sum(s.bytes for s in done)
    print(f"wrote {len(done)} files, {total / 1e9:.2f} GB, manifest.json in {out_dir}")
    return 0


# --- seed: asset rows straight into Postgres --------------------------------------------------

# (class, share, mime, kind, is_raw, typical megapixels, typical bytes)
SEED_MIX = (
    ("phone_jpeg", 0.52, "image/jpeg", "photo", False, 12.2, 3_600_000),
    ("phone_heic", 0.10, "image/heic", "photo", False, 12.2, 2_000_000),
    ("dslr_jpeg_24", 0.14, "image/jpeg", "photo", False, 24.0, 9_000_000),
    ("raw_24mp", 0.06, "image/x-nikon-nef", "photo", True, 24.0, 28_000_000),
    ("jpeg_60mp", 0.04, "image/jpeg", "photo", False, 60.2, 28_000_000),
    ("raw_60mp", 0.02, "image/x-sony-arw", "photo", True, 60.2, 120_000_000),
    ("tiff16_56mp", 0.005, "image/tiff", "photo", False, 55.9, 335_000_000),
    ("screenshot_png", 0.045, "image/png", "photo", False, 3.7, 1_500_000),
    ("video", 0.06, "video/mp4", "video", False, 2.1, 60_000_000),
)

ASSET_COLUMNS = (
    "id, library_id, sha256, file_name, mime, kind, is_raw, bytes, width, height, duration_ms,"
    " video_codec, has_audio, orientation, taken_at_local, tz_offset_min, taken_at_utc,"
    " taken_at_source, taken_at_confidence, uploaded_at, uploaded_by, favorite, gps_lat, gps_lon,"
    " camera_id, phash, dominant_color, thumbhash, preview_status, preview_source, rev"
)


def _uuid7(ms: int, rng: random.Random) -> uuid.UUID:
    rand = rng.getrandbits(74)
    value = (ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | ((rand >> 62) & 0xFFF) << 64
    value |= 0b10 << 62 | (rand & ((1 << 62) - 1))
    return uuid.UUID(int=value)


def seed_rows(
    count: int,
    seed: int,
    library_id: uuid.UUID,
    user_id: uuid.UUID | None,
    camera_ids: list[uuid.UUID],
):  # noqa: ANN201
    """Yields one tuple of column values per asset (same order as ``ASSET_COLUMNS``)."""
    rng = random.Random(f"seed:{seed}")
    events = make_events(rng, max(10, count // 40), 2012, 2026)
    shares = [m[1] for m in SEED_MIX]
    now = datetime(2026, 12, 21, 12, 0, 0)
    for i in range(count):
        event = events[min(int(len(events) * rng.random() ** 1.5), len(events) - 1)]
        cls, _, mime, kind, is_raw, mp, size = rng.choices(SEED_MIX, weights=shares)[0]
        local = event.start + timedelta(seconds=rng.randrange(event.span_s))
        tz = event.place[3]
        utc = local - timedelta(minutes=tz)
        orientation = rng.choice(ORIENTATIONS) if kind == "photo" else 1
        aspect = rng.choice((3 / 2, 4 / 3, 16 / 9, 1.0, 3 / 4, 2 / 3))
        w, h = _dims(mp, aspect if cls != "video" else 16 / 9)
        if orientation in (5, 6, 7, 8):
            w, h = h, w
        camera = event.camera if cls not in ("screenshot_png",) else None
        gps = rng.random() < (0.8 if camera and camera.kind == "phone" else 0.3)
        sha = hashlib.sha256(f"{seed}:{i}".encode()).hexdigest()
        ext = {"image/x-nikon-nef": "nef", "image/x-sony-arw": "arw"}.get(mime, mime.split("/")[1])
        ext = {"jpeg": "jpg", "quicktime": "mov"}.get(ext, ext)
        uploaded = min(
            now, utc + timedelta(days=rng.randrange(0, 30), seconds=rng.randrange(86400))
        )
        color = bytes(rng.randrange(40, 220) for _ in range(3))
        thumbhash = rng.randbytes(25)
        yield (
            _uuid7(int(uploaded.timestamp() * 1000) + i % 1000, rng),
            library_id,
            sha,
            f"SYN_{i + 1:06d}.{ext}",
            mime,
            kind,
            is_raw,
            max(10_000, int(size * rng.uniform(0.6, 1.5))),
            w,
            h,
            rng.randrange(2_000, 90_000) if kind == "video" else None,
            "h264" if kind == "video" else None,
            True if kind == "video" else None,
            orientation if kind == "photo" else None,
            local,
            tz,
            utc,
            "exif" if rng.random() < 0.93 else "file-mtime",
            "high" if rng.random() < 0.93 else "low",
            uploaded,
            user_id,
            rng.random() < 0.04,
            round(event.place[1] + rng.uniform(-0.05, 0.05), 6) if gps else None,
            round(event.place[2] + rng.uniform(-0.05, 0.05), 6) if gps else None,
            rng.choice(camera_ids) if camera and camera_ids else None,
            rng.randrange(-(1 << 63), 1 << 63),
            color,
            thumbhash,
            "ready",
            "image" if not is_raw else "embedded",
            1,
        )


def _dsn(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def cmd_seed(args: argparse.Namespace) -> int:
    import psycopg

    url = args.database_url or os.environ.get("OPENPHOTOS_DATABASE_URL")
    if not url:
        raise SystemExit("set OPENPHOTOS_DATABASE_URL (or pass --database-url)")
    started = time.monotonic()
    with psycopg.connect(_dsn(url)) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, owner_id FROM libraries ORDER BY created_at LIMIT 1")
            found = cur.fetchone()
            if found is None:
                raise SystemExit("no library yet: finish first-run setup before seeding")
            library_id, user_id = found
            if args.library:
                library_id = uuid.UUID(args.library)
            if args.replace:
                cur.execute(
                    "DELETE FROM assets WHERE library_id = %s AND file_name LIKE 'SYN_%%'",
                    (library_id,),
                )
            camera_ids: list[uuid.UUID] = []
            for cam in CAMERAS:
                cur.execute(
                    "INSERT INTO cameras (id, library_id, make, model, lens) VALUES (%s, %s, %s, %s, %s)"
                    " ON CONFLICT (library_id, make, model, lens) DO UPDATE SET make = excluded.make"
                    " RETURNING id",
                    (uuid.uuid4(), library_id, cam.make, cam.model, cam.lens),
                )
                camera_ids.append(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM assets WHERE library_id = %s", (library_id,))
            before = cur.fetchone()[0]
            with cur.copy(f"COPY assets ({ASSET_COLUMNS}) FROM STDIN") as copy:
                for row in seed_rows(args.count, args.seed, library_id, user_id, camera_ids):
                    copy.write_row(row)
            cur.execute("ANALYZE assets")
            cur.execute("SELECT count(*) FROM assets WHERE library_id = %s", (library_id,))
            after = cur.fetchone()[0]
        conn.commit()
    print(
        f"seeded {after - before} assets ({after} in the library) in {time.monotonic() - started:.1f}s"
    )
    if args.derivatives:
        if sys.platform == "win32":  # psycopg async cannot use the Proactor loop
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(seed_derivatives(args.derivatives, library_id))
    return 0


async def seed_derivatives(count: int, library_id: uuid.UUID) -> None:
    """Real encrypted 256 px thumbnails for the ``count`` newest seeded assets, made through the
    server's own encrypted store so the media endpoint serves them. Every object is a different
    key (keys are unique), but the image bytes are the same few tiny pictures."""
    from sqlalchemy import insert, select

    from openphotos.config import get_settings
    from openphotos.crypto.ophe import Role
    from openphotos.crypto.store import EncryptedStore
    from openphotos.db.models import Asset, StoredObject
    from openphotos.db.session import create_engine, create_sessionmaker
    from openphotos.ids import uuid7
    from openphotos.jobs.thumbs import derived_key
    from openphotos.keys.keyring import Keyring
    from openphotos.keys.sql import SqlKeyRepository
    from openphotos.storage.runtime import StoreProvider

    settings = get_settings()
    engine = create_engine(settings.database_url)
    keyring = Keyring(cache_ttl=settings.key_cache_ttl_seconds)
    sessionmaker = create_sessionmaker(engine)
    started = time.monotonic()
    try:
        async with sessionmaker() as db:
            status = await keyring.check(SqlKeyRepository(db))
            if not status.usable:
                raise SystemExit(f"keys are not usable ({status.code}): set up the keys first")
            storage = StoreProvider(
                settings, sessionmaker, lambda: keyring.require_master(allow_unconfirmed=True)
            )
            store = EncryptedStore(await storage.get())
            kek = await keyring.library_kek(SqlKeyRepository(db), library_id)
            ids = (
                (
                    await db.execute(
                        select(Asset.id)
                        .where(
                            Asset.library_id == library_id,
                            Asset.file_name.like("SYN\\_%", escape="\\"),
                        )
                        .order_by(Asset.taken_at_local.desc())
                        .limit(count)
                    )
                )
                .scalars()
                .all()
            )
            bodies = []
            for variant in range(4):
                tile = scene(256, 171, variant, sigma=6.0, bits=8)
                bodies.append(tile.webpsave_buffer(Q=70, strip=True))
            sem = asyncio.Semaphore(16)
            rows: list[dict[str, Any]] = []

            async def put(asset_id: uuid.UUID, n: int) -> None:
                body = bodies[n % len(bodies)]
                object_id = uuid7()
                key = derived_key(object_id)
                async with sem:
                    stored = await store.put(
                        key, body, kek=kek, role=Role.THUMB256, object_id=object_id, size=len(body)
                    )
                rows.append(
                    {
                        "id": object_id,
                        "library_id": library_id,
                        "asset_id": asset_id,
                        "role": Role.THUMB256.label,
                        "key": key,
                        "bytes": stored.ciphertext_bytes,
                        "crypto_header": stored.header,
                        "plaintext_bytes": stored.plaintext_bytes,
                        "library_key_version": kek.version,
                    }
                )

            await asyncio.gather(*(put(a, n) for n, a in enumerate(ids)))
            for start in range(0, len(rows), 1000):
                await db.execute(insert(StoredObject), rows[start : start + 1000])
            await db.commit()
            await storage.aclose()
    finally:
        await engine.dispose()
    print(
        f"wrote {len(rows)} real thumbnails for the newest assets in {time.monotonic() - started:.1f}s"
    )


def cmd_thumb(args: argparse.Namespace) -> int:
    """One 256 px WebP of realistic size (about 10 kB), for the browser tests' mocked thumbnails."""
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    body = scene(256, 171, args.seed, sigma=14.0, bits=8).webpsave_buffer(Q=75, strip=True)
    out.write_bytes(body)
    print(f"wrote {out} ({len(body)} bytes)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--profile", choices=sorted(PROFILES), help="a preset mix of classes")
        p.add_argument("--mix", help="class=count,... (added to or replacing the profile)")
        p.add_argument("--scale", type=float, default=1.0, help="multiply every count")
        p.add_argument("--seed", type=int, default=1)
        p.add_argument(
            "--pair-rate", type=float, default=0.5, help="share of RAWs with a JPEG twin"
        )

    p_plan = sub.add_parser("plan", help="print what would be generated")
    common(p_plan)
    p_plan.set_defaults(func=cmd_plan)
    p_files = sub.add_parser("files", help="write files and manifest.json")
    p_files.add_argument("out")
    p_files.add_argument(
        "--no-pad", action="store_true", help="do not pad files to realistic sizes"
    )
    common(p_files)
    p_files.set_defaults(func=cmd_files)
    p_thumb = sub.add_parser("thumb", help="write one sample 256 px WebP thumbnail")
    p_thumb.add_argument("out")
    p_thumb.add_argument("--seed", type=int, default=1)
    p_thumb.set_defaults(func=cmd_thumb)
    p_seed = sub.add_parser("seed", help="insert asset rows into Postgres")
    p_seed.add_argument("--count", type=int, default=100_000)
    p_seed.add_argument("--seed", type=int, default=1)
    p_seed.add_argument("--database-url")
    p_seed.add_argument("--library", help="library id (default: the oldest library)")
    p_seed.add_argument(
        "--derivatives", type=int, default=0, help="real thumbnails for the newest N"
    )
    p_seed.add_argument("--replace", action="store_true", help="delete earlier SYN_ assets first")
    p_seed.set_defaults(func=cmd_seed)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
