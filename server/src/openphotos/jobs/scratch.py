"""Scratch space for tools that need files (ffmpeg and ffprobe on video).

Encryption design 7.3 keeps decrypted media in memory where it can. A video cannot: ffmpeg must
seek in its input (an iPhone file has its index at the end) and must write a seekable output
(``+faststart`` rewrites the file), and a one-hour clip is gigabytes. So the ``video`` stage writes
the decrypted original and the proxy under ``OPENPHOTOS_SCRATCH_DIR``, and this module keeps that
as safe as a directory can be:

* one directory per job, mode 0700, files 0600, named by ``mkdtemp`` (no user-supplied name ever
  reaches the file system: the original is always called ``input``);
* removed in a ``finally``, so a failure, a timeout and a cancellation all clean up; a crash of
  the whole worker leaves it behind, and the next job removes directories older than two days;
* free space is checked before anything is written. Jobs that run at the same time count against
  each other with all the space they asked for, not with what they have written so far, and
  ``RESERVE_BYTES`` always stay free for the rest of the machine, so no job can fill the disk.
  ``capacity`` says what a job could get with the directory to itself: a file that needs more will
  never fit, and its job should do without rather than try again. A job that only has to wait for
  the others gets ``ScratchBusy``. Nothing waits here with a claim: whoever needs a decoder slot for
  long takes the slot first;
* the directory is logged as ``tmpfs`` or ``disk``. A tmpfs (RAM, never on a disk) is what the
  design wants; on a disk it must be the encrypted volume (the operator's duty, README "Video").
"""

import contextlib
import os
import shutil
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import anyio

from openphotos.config import Settings

PREFIX = "job-"
STALE_SECONDS = 2 * 24 * 3600
WRITE_BUFFER = 4 * 1024 * 1024
RESERVE_BYTES = 1024**3  # at most; a sixteenth of a smaller disk or tmpfs

# Job directories of this process -> the bytes each asked for.
_open: dict[Path, int] = {}


class ScratchFull(RuntimeError):  # noqa: N818 - a RuntimeError: the job retries, nothing is marked
    """Not enough free space in the scratch directory."""


class ScratchBusy(ScratchFull):
    """The space is there, but jobs that run now have claimed it. The worker puts the job back
    without counting the attempt: a transcode can hold its claim for hours."""


def scratch_root(settings: Settings) -> Path:
    return settings.scratch_dir or Path(tempfile.gettempdir()) / "openphotos-scratch"


def filesystem_kind(path: Path) -> str:
    """``tmpfs`` (or ``ramfs``) when ``path`` lives in memory, else ``disk``. Linux only; other
    systems report ``disk``."""
    try:
        mounts = Path("/proc/self/mounts").read_text().splitlines()
    except OSError:
        return "disk"
    real = str(path.resolve())
    best, kind = "", "disk"
    for line in mounts:
        parts = line.split()
        if len(parts) < 3:
            continue
        point = parts[1].replace("\\040", " ")
        if (real == point or real.startswith(point.rstrip("/") + "/")) and len(point) > len(best):
            best, kind = point, "tmpfs" if parts[2] in ("tmpfs", "ramfs") else "disk"
    return kind


def sweep(root: Path, *, now: float | None = None) -> int:
    """Remove job directories left by a worker that died. Returns how many."""
    cutoff = (now if now is not None else time.time()) - STALE_SECONDS
    removed = 0
    for entry in root.glob(PREFIX + "*"):
        with contextlib.suppress(OSError):
            if entry.is_dir() and not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
    return removed


def _written(path: Path) -> int:
    total = 0
    with contextlib.suppress(OSError):
        for entry in path.iterdir():
            with contextlib.suppress(OSError):
                total += entry.stat().st_size
    return total


def _make_root(settings: Settings) -> Path:
    # Absolute, as ``mkdtemp`` answers from Python 3.12 on: the paths in ``_open`` are compared.
    root = Path(os.path.abspath(scratch_root(settings)))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        root.chmod(0o700)
    return root


def _usable(root: Path) -> int:
    usage = shutil.disk_usage(root)
    return usage.free - min(RESERVE_BYTES, usage.total // 16)


def capacity(settings: Settings) -> int:
    """The most bytes one job could have here, once the jobs running now are done."""
    root = _make_root(settings)
    return _usable(root) + sum(_written(path) for path in _open if path.parent == root)


@contextlib.contextmanager
def job_directory(settings: Settings, *, need_bytes: int) -> Iterator[Path]:
    """A fresh private directory with at least ``need_bytes`` free, removed on exit."""
    root = _make_root(settings)
    sweep(root)
    promised = sum(
        max(0, need - _written(path)) for path, need in _open.items() if path.parent == root
    )
    free = max(0, _usable(root) - promised)
    if free < need_bytes:
        kind = ScratchBusy if need_bytes <= capacity(settings) else ScratchFull
        raise kind(
            f"{root} has {free // 2**20} MiB free; this file needs {need_bytes // 2**20} MiB"
        )
    path = Path(tempfile.mkdtemp(prefix=PREFIX, dir=root))
    _open[path] = need_bytes
    try:
        path.chmod(0o700)
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
        _open.pop(path, None)


async def write_stream(path: Path, chunks: AsyncIterator[bytes], *, limit: int) -> int:
    """Write ``chunks`` to a new 0600 file in large blocks. Returns the length; raises
    ``OverflowError`` when the stream is longer than ``limit``."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    total = 0
    buffer = bytearray()
    with os.fdopen(fd, "wb") as f:
        async for chunk in chunks:
            total += len(chunk)
            if total > limit:
                raise OverflowError(f"the stream is over {limit} bytes")
            buffer += chunk
            if len(buffer) >= WRITE_BUFFER:
                await anyio.to_thread.run_sync(f.write, bytes(buffer))
                buffer.clear()
        if buffer:
            await anyio.to_thread.run_sync(f.write, bytes(buffer))
    return total


async def read_file(path: Path, chunk: int = 1024 * 1024) -> AsyncIterator[bytes]:
    """The file's bytes in chunks, read off the event loop."""
    f = await anyio.to_thread.run_sync(path.open, "rb")
    try:
        while data := await anyio.to_thread.run_sync(f.read, chunk):
            yield data
    finally:
        f.close()
