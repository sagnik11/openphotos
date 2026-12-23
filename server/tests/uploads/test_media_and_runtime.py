"""Upload type rules, the running hash and the rate limiter (no database needed)."""

import hashlib
import uuid

import pytest

from openphotos.config import Settings
from openphotos.uploads.media import BadFileName, UnsupportedMedia, classify, clean_file_name
from openphotos.uploads.runtime import HashTracker, RateLimiter


@pytest.mark.parametrize(
    ("name", "mime", "expected"),
    [
        ("IMG_0001.JPG", "image/jpeg", ("image/jpeg", "photo", False)),
        ("a.jpeg", "", ("image/jpeg", "photo", False)),
        ("a.heic", "application/octet-stream", ("image/heic", "photo", False)),
        ("a.HEIF", "image/heic", ("image/heif", "photo", False)),
        ("a.avif", None, ("image/avif", "photo", False)),
        ("DSC_1.NEF", "image/x-nikon-nef", ("image/x-nikon-nef", "photo", True)),
        ("x.cr3", "", ("image/x-canon-cr3", "photo", True)),
        ("x.dng", "image/dng", ("image/x-adobe-dng", "photo", True)),
        ("x.ARW", "image/x-sony-arw; foo=bar", ("image/x-sony-arw", "photo", True)),
        ("clip.mov", "video/quicktime", ("video/quicktime", "video", False)),
        ("clip.MP4", "video/mp4", ("video/mp4", "video", False)),
        ("clip.mts", "model/vnd.mts", None),
        ("clip.mkv", "", ("video/x-matroska", "video", False)),
        ("clip.mxf", "application/mxf", ("video/mxf", "video", False)),
        ("clip.MPG", "video/mpeg", ("video/mpeg", "video", False)),
        ("A001_C001.R3D", "", ("video/x-r3d", "video", False)),
        ("A001.braw", "application/octet-stream", ("video/x-braw", "video", False)),
        ("photo.jfif", "image/jpeg", ("image/jpeg", "photo", False)),
        ("B0001.fff", "", ("image/x-hasselblad-fff", "photo", True)),
    ],
)
def test_classify(name: str, mime: str | None, expected: tuple[str, str, bool] | None) -> None:
    if expected is None:
        with pytest.raises(UnsupportedMedia):
            classify(name, mime)
        return
    media = classify(name, mime)
    assert (media.mime, media.kind, media.is_raw) == expected


@pytest.mark.parametrize(
    ("name", "mime"),
    [
        ("notes.txt", "text/plain"),
        ("page.html", "text/html"),
        ("archive.zip", ""),
        ("noext", "image/jpeg"),
        ("photo.jpg", "video/mp4"),  # contradiction
        ("clip.mp4", "image/jpeg"),
        ("clip.mp4", "application/mxf"),  # that name is for .mxf only
        ("clip.r3d", "application/mxf"),
        ("photo.jpg", "text/html"),
        ("photo.svg", "image/svg+xml"),  # not a photo format the pipeline decodes
    ],
)
def test_unsupported(name: str, mime: str) -> None:
    with pytest.raises(UnsupportedMedia):
        classify(name, mime)


@pytest.mark.parametrize(
    "name", ["", " ", "a/b.jpg", "a\\b.jpg", "x\x00.jpg", "x\n.jpg", "..", "a" * 256 + ".jpg"]
)
def test_bad_file_names(name: str) -> None:
    with pytest.raises(BadFileName):
        clean_file_name(name)


def test_file_names_are_kept_but_normalised() -> None:
    assert clean_file_name("  Ferien Café.jpg ") == "Ferien Café.jpg"
    decomposed = "Café.jpg"
    assert clean_file_name(decomposed) == "Café.jpg"


def test_hash_tracker_needs_every_part_in_order() -> None:
    tracker = HashTracker()
    upload = uuid.uuid4()
    parts = [b"a" * 10, b"b" * 10, b"c" * 3]
    tracker.offer(upload, 2, memoryview(parts[1]))  # before part 1: ignored
    assert tracker.digest(upload, 3) is None
    for n, data in enumerate(parts, start=1):
        tracker.offer(upload, n, memoryview(data))
        tracker.offer(upload, n, memoryview(data))  # a re-send is not counted twice
    assert tracker.digest(upload, 3) == hashlib.sha256(b"".join(parts)).hexdigest()
    assert tracker.digest(upload, 4) is None
    tracker.forget(upload)
    assert tracker.digest(upload, 3) is None


def test_hash_tracker_is_bounded() -> None:
    tracker = HashTracker(max_entries=2)
    ids = [uuid.uuid4() for _ in range(3)]
    for upload in ids:
        tracker.offer(upload, 1, memoryview(b"x"))
    assert tracker.digest(ids[0], 1) is None
    assert tracker.digest(ids[2], 1) is not None


def test_rate_limiter() -> None:
    now = [0.0]
    limiter = RateLimiter(clock=lambda: now[0])
    user = uuid.uuid4()
    assert all(limiter.take("create", user, 3) == 0 for _ in range(3))
    wait = limiter.take("create", user, 3)
    assert 0 < wait <= 20
    assert limiter.take("create", uuid.uuid4(), 3) == 0  # per user
    assert limiter.take("parts", user, 3) == 0  # per action
    now[0] += 20.0
    assert limiter.take("create", user, 3) == 0


def test_part_size_setting_must_be_whole_chunks() -> None:
    with pytest.raises(ValueError):
        Settings(upload_part_size_bytes=100_000)
    assert Settings(upload_part_size_bytes=128 * 1024).upload_part_size_bytes == 128 * 1024
