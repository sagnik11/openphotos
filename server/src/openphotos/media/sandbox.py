"""Run the image decoder in a child process with a deadline and resource limits.

Decoders (libvips, libheif, libde265, libaom, libjpeg, libtiff ...) parse hostile input and are
native code: a bug in one is memory corruption. So the server process never decodes. This module
starts ``python -I -m openphotos.media._decode_child`` per image and talks to it over pipes:

* the original goes to the child's stdin from memory (no temp file, so nothing unencrypted
  touches disk); the response comes back on stdout, capped in size;
* a wall-clock timeout kills the child (``SIGKILL`` on POSIX, ``TerminateProcess`` on Windows);
* the child limits its own address space and CPU time (``setrlimit``, Linux; see
  ``_decode_child``) and leaves the network namespace where the kernel allows;
* the environment is rebuilt from scratch: no credentials, no database URL, no proxy variables,
  no ``PYTHON*`` variables; the working directory is an empty temporary directory.

Every way the child can fail becomes a ``SandboxError`` with a stable ``code``: ``timeout``,
``memory``, ``crashed`` (killed by a signal or exited abnormally, often an out-of-memory kill),
``output`` (response too large or malformed), ``unavailable`` (libvips missing) or one of the
``DeriveError`` codes (``corrupt``, ``unsupported``, ``pixel_limit``).
"""

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

from openphotos.media.derive import Derived, SizedThumb
from openphotos.media.pyramid import MAX_PACK_BYTES, Pyramid
from openphotos.media.tiles import TileParams

T = TypeVar("T")
TILE_SOURCES = ("image", "embedded", "demosaic")

MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_STDERR_BYTES = 16 * 1024
STREAM_PIECE = 256 * 1024
CHILD_COMMAND = (sys.executable, "-I", "-m", "openphotos.media._decode_child")

_KEEP_ENV = (
    "PATH",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "LD_LIBRARY_PATH",
)


class SandboxError(Exception):
    def __init__(self, code: str, message: str, *, stderr: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stderr = stderr


@dataclass(frozen=True)
class SandboxLimits:
    timeout: float = 60.0  # wall clock, seconds
    memory_bytes: int = 4096 * 1024 * 1024  # address space; Linux only
    max_pixels: int = 500_000_000  # declared pixels, checked before any pixel is decoded

    @property
    def cpu_seconds(self) -> int:
        return int(self.timeout * 2) + 5


@dataclass(frozen=True)
class SandboxResult:
    derived: Derived
    network: str  # "namespace" or "none": whether the child lost network access


def _child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    env["VIPS_BLOCK_UNTRUSTED"] = "1"  # libvips refuses loaders marked untrusted
    env["VIPS_CONCURRENCY"] = "1"
    env["MALLOC_ARENA_MAX"] = "2"
    return env


async def _read_capped(stream: asyncio.StreamReader, cap: int) -> tuple[bytes, bool]:
    """Everything up to ``cap`` bytes, and whether more was sent (the rest is discarded)."""
    chunks: list[bytes] = []
    total = 0
    overflow = False
    while chunk := await stream.read(65536):
        if total < cap:
            chunks.append(chunk[: cap - total])
        total += len(chunk)
        overflow = overflow or total > cap
    return b"".join(chunks), overflow


async def _feed(stdin: asyncio.StreamWriter, request: bytes | Sequence[bytes | bytearray]) -> None:
    """Send the request in pieces: written in one go, the pipe would hold a second copy of it."""
    try:
        for part in (request,) if isinstance(request, bytes) else request:
            view = memoryview(part)
            for start in range(0, len(view), STREAM_PIECE):
                stdin.write(view[start : start + STREAM_PIECE])
                await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # the child exited early; its exit status says why
    finally:
        with contextlib.suppress(Exception):
            stdin.close()


async def run_child(
    command: Sequence[str],
    request: bytes | Sequence[bytes | bytearray],
    *,
    timeout: float,  # noqa: ASYNC109
) -> tuple[int, bytes, bytes, bool]:
    """Run ``command`` with ``request`` on stdin. Returns ``(returncode, stdout, stderr,
    overflow)``. Raises ``SandboxError("timeout")`` after killing the child."""
    with tempfile.TemporaryDirectory(prefix="openphotos-decode-") as cwd:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_child_env(),
            cwd=cwd,
            start_new_session=os.name == "posix",
        )
        stdin, stdout, stderr = proc.stdin, proc.stdout, proc.stderr
        if stdin is None or stdout is None or stderr is None:
            raise RuntimeError("pipes were not created")

        tasks = [
            asyncio.ensure_future(_feed(stdin, request)),
            asyncio.ensure_future(_read_capped(stdout, MAX_RESPONSE_BYTES)),
            asyncio.ensure_future(_read_capped(stderr, MAX_STDERR_BYTES)),
            asyncio.ensure_future(proc.wait()),
        ]
        try:
            await asyncio.wait_for(asyncio.shield(asyncio.gather(*tasks)), timeout)
        except BaseException as exc:
            _kill(proc)  # timeout, cancellation or error: the child must not outlive the job
            with contextlib.suppress(Exception):  # EOF now: let the pipe readers finish
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)
            for task in tasks:
                task.cancel()
            if isinstance(exc, TimeoutError):
                raise SandboxError(
                    "timeout", f"the decoder did not finish in {timeout:g} s"
                ) from None
            raise
        out, overflow = tasks[1].result()
        err, _ = tasks[2].result()
        return proc.returncode if proc.returncode is not None else -1, out, err, overflow


def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)  # the child leads its own session
        else:
            proc.kill()


def _crash(returncode: int, stderr: bytes) -> SandboxError:
    tail = stderr.decode("utf-8", "replace").strip()[-300:]
    if returncode < 0:
        name = (
            signal.Signals(-returncode).name if -returncode in set(signal.valid_signals()) else ""
        )
        reason = f"the decoder was killed by signal {-returncode} {name}".strip()
        if -returncode == signal.SIGKILL:
            reason += " (most likely out of memory)"
    else:
        reason = f"the decoder exited with status {returncode}"
    if "MemoryError" in tail or "Cannot allocate memory" in tail:
        return SandboxError("memory", "the decoder ran out of memory", stderr=tail)
    return SandboxError("crashed", reason, stderr=tail)


def parse_response(stdout: bytes) -> tuple[dict[str, object], list[bytes]]:
    head, sep, body = stdout.partition(b"\n")
    if not sep:
        raise SandboxError("output", "the decoder wrote no response")
    try:
        header = json.loads(head)
        lengths = [int(n) for n in header.get("parts", [])]
    except (ValueError, AttributeError, TypeError):
        raise SandboxError("output", "the decoder's response is not valid") from None
    if not isinstance(header, dict) or sum(lengths) != len(body) or min(lengths, default=0) < 0:
        raise SandboxError("output", "the decoder's response is truncated")
    parts, pos = [], 0
    for n in lengths:
        parts.append(body[pos : pos + n])
        pos += n
    return header, parts


async def decode(
    data: bytes | bytearray | None,
    limits: SandboxLimits,
    *,
    want_preview: bool = True,
    command: Sequence[str] | None = None,
    mode: str = "image",
    path: str | None = None,
    hint: Mapping[str, object] | None = None,
) -> SandboxResult:
    """Make the derivatives of ``data`` in a child process. Raises ``SandboxError``.

    ``mode`` is ``image`` (any ordinary image), ``raw`` (a whole RAW file) or ``embedded`` (a
    JPEG cut out of a RAW, with the RAW's ``hint``). With ``path`` the child opens that file
    (a decrypted original in scratch space, for files too big to hold in memory) and ``data``
    is not sent.

    ``command`` replaces the child program (tests only): it receives the same stdin and is
    held to the same deadline and output cap.
    """
    if command is None:
        argv = [*CHILD_COMMAND, str(limits.memory_bytes), str(limits.cpu_seconds)]
    else:
        argv = list(command)
    request = (
        json.dumps(
            {
                "mode": mode,
                "max_pixels": limits.max_pixels,
                "want_preview": want_preview,
                "path": path,
                "hint": hint,
            }
        ).encode()
        + b"\n",
        b"" if path else data or b"",
    )
    returncode, stdout, stderr, overflow = await run_child(argv, request, timeout=limits.timeout)
    if overflow:
        raise SandboxError("output", "the decoder's response was too large")
    if returncode != 0:
        raise _crash(returncode, stderr)
    header, parts = parse_response(stdout)
    if not header.get("ok"):
        raise SandboxError(
            str(header.get("code", "internal")),
            str(header.get("message", "decoder failed")),
            stderr=stderr.decode("utf-8", "replace")[-300:],
        )
    try:
        thumb, preview, *sized_parts = parts
        sized_meta = header.get("sized", [])
        if len(sized_meta) != len(sized_parts):  # type: ignore[arg-type]
            raise ValueError("sized thumbnails and their sizes disagree")
        sized = tuple(
            SizedThumb(str(m["name"]), data, (int(m["size"][0]), int(m["size"][1])))
            for m, data in zip(sized_meta, sized_parts, strict=True)  # type: ignore[attr-defined, arg-type, index]
        )
        thumb_size = header["thumb_size"]
        preview_size = header["preview_size"]
        derived = Derived(
            format=str(header["format"]),
            width=int(header["width"]),  # type: ignore[call-overload]
            height=int(header["height"]),  # type: ignore[call-overload]
            thumb=thumb,
            thumb_size=(int(thumb_size[0]), int(thumb_size[1])),  # type: ignore[index]
            preview=preview or None,
            preview_size=(
                (int(preview_size[0]), int(preview_size[1])) if preview_size else None  # type: ignore[index]
            ),
            phash=int(header["phash"]),  # type: ignore[call-overload]
            thumbhash=bytes.fromhex(str(header["thumbhash"])),
            color=bytes.fromhex(str(header["color"])),
            source=str(header.get("source", "image")),
            sized=sized,
        )
    except (KeyError, ValueError, TypeError, IndexError):
        raise SandboxError("output", "the decoder's response is incomplete") from None
    return SandboxResult(derived, str(header.get("network", "none")))


@dataclass(frozen=True)
class Picture:
    """Decoded pixels: ``height`` rows of ``width`` times red, green, blue."""

    width: int
    height: int
    rgb: bytes


async def pixels(
    data: bytes | bytearray,
    limits: SandboxLimits,
    *,
    width: int,
    height: int,
    squash: bool = False,
    command: Sequence[str] | None = None,
) -> Picture:
    """The pixels of an encoded picture, upright, for a model to look at. It is made to fit inside
    ``width`` x ``height`` (at most 2048), or with ``squash`` to have exactly that size. Raises
    ``SandboxError`` like ``decode``."""
    header, parts = await _ask(
        {
            "task": "pixels",
            "max_pixels": limits.max_pixels,
            "width": width,
            "height": height,
            "squash": squash,
        },
        data,
        limits,
        command,
    )
    try:
        got = int(header["width"]), int(header["height"])  # type: ignore[call-overload]
        (rgb,) = parts
    except (KeyError, TypeError, ValueError):
        raise SandboxError("output", "the decoder's response is incomplete") from None
    fits = got == (width, height) if squash else 0 < got[0] <= width and 0 < got[1] <= height
    if not fits or len(rgb) != got[0] * got[1] * 3:
        raise SandboxError("output", "the decoder's picture has another size")
    return Picture(*got, rgb)


MAX_WEBP_BYTES = 1024 * 1024


async def webps(
    pictures: Sequence[bytes],
    limits: SandboxLimits,
    *,
    width: int,
    height: int,
    command: Sequence[str] | None = None,
) -> list[bytes]:
    """Small pictures, all ``width`` x ``height`` and given as RGB rows, each as a WebP. One child
    makes them all. Raises ``SandboxError`` like ``decode``."""
    if not pictures:
        return []
    _, parts = await _ask(
        {
            "task": "webps",
            "max_pixels": limits.max_pixels,
            "width": width,
            "height": height,
            "count": len(pictures),
        },
        b"".join(pictures),
        limits,
        command,
    )
    if len(parts) != len(pictures) or not all(
        len(p) <= MAX_WEBP_BYTES and p[:4] == b"RIFF" and p[8:12] == b"WEBP" for p in parts
    ):
        raise SandboxError("output", "the decoder made other pictures")
    return parts


async def fitted(
    rgb: bytes,
    limits: SandboxLimits,
    *,
    width: int,
    height: int,
    max_bytes: int,
    jpeg: bool = False,
    command: Sequence[str] | None = None,
) -> tuple[int, bytes]:
    """RGB rows as a WebP (or JPEG) of at most ``max_bytes``, with less quality and then smaller
    if it has to be, and the width it got. Raises ``SandboxError`` like ``decode``."""
    header, parts = await _ask(
        {
            "task": "fitted",
            "max_pixels": limits.max_pixels,
            "width": width,
            "height": height,
            "max_bytes": max_bytes,
            "jpeg": jpeg,
        },
        rgb,
        limits,
        command,
    )
    got = header.get("width")
    if len(parts) != 1 or len(parts[0]) > max_bytes or not isinstance(got, int):
        raise SandboxError("output", "the decoder made another picture")
    return got, parts[0]


@dataclass(frozen=True)
class Shrunk:
    """A picture made smaller (``shrunk``)."""

    width: int
    height: int
    webp: bytes


async def shrunk(
    encoded: Sequence[bytes],
    limits: SandboxLimits,
    *,
    side: int,
    max_bytes: int,
    command: Sequence[str] | None = None,
) -> list[Shrunk | None]:
    """Each picture as a WebP of at most ``max_bytes``, its longer side at most ``side`` (2048 at
    most), without any metadata. None for one that cannot be opened. One child makes them all.
    Raises ``SandboxError`` like ``decode``."""
    if not encoded:
        return []
    header, parts = await _ask(
        {
            "task": "shrunk",
            "max_pixels": limits.max_pixels,
            "lengths": [len(one) for one in encoded],
            "side": side,
            "max_bytes": max_bytes,
        },
        b"".join(encoded),
        limits,
        command,
    )
    try:
        sizes = [(int(w), int(h)) for w, h in header["sizes"]]  # type: ignore[attr-defined]
    except (KeyError, TypeError, ValueError):
        raise SandboxError("output", "the decoder's response is incomplete") from None
    if len(parts) != len(encoded) or len(sizes) != len(encoded):
        raise SandboxError("output", "the decoder made other pictures")
    out: list[Shrunk | None] = []
    for part, (width, height) in zip(parts, sizes, strict=True):
        if not part:
            out.append(None)
            continue
        webp = part[:4] == b"RIFF" and part[8:12] == b"WEBP"
        if not webp or len(part) > max_bytes or not (0 < width <= side and 0 < height <= side):
            raise SandboxError("output", "the decoder made other pictures")
        out.append(Shrunk(width, height, part))
    return out


async def _ask(
    request: Mapping[str, object],
    data: bytes | bytearray,
    limits: SandboxLimits,
    command: Sequence[str] | None,
) -> tuple[dict[str, object], list[bytes]]:
    """One of the small tasks: its response, or ``SandboxError``."""
    argv = (
        [*CHILD_COMMAND, str(limits.memory_bytes), str(limits.cpu_seconds)]
        if command is None
        else list(command)
    )
    returncode, stdout, stderr, overflow = await run_child(
        argv, (json.dumps(request).encode() + b"\n", data), timeout=limits.timeout
    )
    if overflow:
        raise SandboxError("output", "the decoder's response was too large")
    if returncode != 0:
        raise _crash(returncode, stderr)
    header, parts = parse_response(stdout)
    if not header.get("ok"):
        raise SandboxError(
            str(header.get("code", "internal")), str(header.get("message", "decoder failed"))
        )
    return header, parts


# --- Deep-zoom tiles (OP-039) ---------------------------------------------------------------

MAX_TILE_HEADER_BYTES = 1024 * 1024  # the JSON line: geometry and one length per tile
MAX_TILE_BYTES = 4 * 1024 * 1024  # one encoded 512 px tile is ~50-100 KB


@dataclass(frozen=True)
class TileHeader:
    """What the child says about the pyramid it is sending (already checked)."""

    width: int
    height: int
    source: str
    tile_size: int
    overlap: int
    format: str
    lengths: list[int]  # bytes of each tile, canonical order
    network: str

    @property
    def total(self) -> int:
        return sum(self.lengths)


class _NoResponse(Exception):
    """The child closed stdout before it wrote a response line."""


def check_tile_header(header: Mapping[str, object], parts: list[int], params: TileParams) -> None:
    """Refuse a response whose pyramid is not the one asked for or whose sizes are out of range.
    The child processed hostile input: the parent trusts nothing it says without a check."""
    try:
        width, height = int(header["width"]), int(header["height"])  # type: ignore[call-overload]
        same = (
            int(header["tile_size"]) == params.tile_size  # type: ignore[call-overload]
            and int(header["overlap"]) == params.overlap  # type: ignore[call-overload]
            and header["format"] == params.format
        )
    except (KeyError, TypeError, ValueError):
        raise SandboxError("output", "the decoder's tile response is incomplete") from None
    if not same or width < 1 or height < 1 or header.get("source") not in TILE_SOURCES:
        raise SandboxError("output", "the decoder made a different pyramid")
    expected = Pyramid(width, height, params.tile_size, params.overlap).count
    if len(parts) != expected or expected > params.max_tiles:
        raise SandboxError("output", f"the decoder sent {len(parts)} tiles, expected {expected}")
    if any(not 0 < n <= MAX_TILE_BYTES for n in parts) or sum(parts) > MAX_PACK_BYTES:
        raise SandboxError("output", "a tile is empty or too large")


async def make_tiles(
    data: bytes | bytearray | None,
    limits: SandboxLimits,
    params: TileParams,
    sink: Callable[[TileHeader, AsyncIterator[bytes]], Awaitable[T]],
    *,
    mode: str = "image",
    path: str | None = None,
    hint: Mapping[str, object] | None = None,
    command: Sequence[str] | None = None,
) -> tuple[TileHeader, T]:
    """Make the deep-zoom pyramid of ``data`` (or of the file at ``path``) in a child process
    and stream its tiles, never holding them all, into ``sink(header, body)``: ``body`` yields
    the pack (every tile, canonical order) and must be read to the end. Returns the checked
    header and what ``sink`` returned. Raises ``SandboxError`` like ``decode``. If the child
    fails after ``sink`` returned, what ``sink`` stored is the caller's to remove.
    """
    argv = (
        [*CHILD_COMMAND, str(limits.memory_bytes), str(limits.cpu_seconds)]
        if command is None
        else list(command)
    )
    request = (
        json.dumps(
            {
                "task": "tiles",
                "mode": mode,
                "max_pixels": limits.max_pixels,
                "path": path,
                "hint": hint,
                "tiles": params.to_request(),
            }
        ).encode()
        + b"\n",
        b"" if path else data or b"",
    )

    async def consume(stdout: asyncio.StreamReader) -> tuple[TileHeader, T]:
        try:
            line = await stdout.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            if not exc.partial:
                raise _NoResponse from None
            raise SandboxError("output", "the decoder's response is truncated") from None
        except asyncio.LimitOverrunError:
            raise SandboxError("output", "the decoder's response line is too long") from None
        try:
            header = json.loads(line)
            parts = [int(n) for n in header.get("parts", [])]
        except (ValueError, AttributeError, TypeError):
            raise SandboxError("output", "the decoder's response is not valid") from None
        if not header.get("ok"):
            raise SandboxError(
                str(header.get("code", "internal")), str(header.get("message", "decoder failed"))
            )
        check_tile_header(header, parts, params)
        info = TileHeader(
            width=int(header["width"]),
            height=int(header["height"]),
            source=str(header["source"]),
            tile_size=params.tile_size,
            overlap=params.overlap,
            format=params.format,
            lengths=parts,
            network=str(header.get("network", "none")),
        )
        remaining = info.total

        async def body() -> AsyncIterator[bytes]:
            nonlocal remaining
            while remaining:
                chunk = await stdout.read(min(STREAM_PIECE, remaining))
                if not chunk:
                    raise SandboxError("output", "the decoder's tiles are truncated")
                remaining -= len(chunk)
                yield chunk

        result = await sink(info, body())
        if remaining:
            raise RuntimeError("the tile sink did not read the whole pack")
        if await stdout.read(1):
            raise SandboxError("output", "the decoder sent more than it announced")
        return info, result

    return await run_child_streaming(argv, request, timeout=limits.timeout, consume=consume)


async def run_child_streaming(
    command: Sequence[str],
    request: bytes | Sequence[bytes | bytearray],
    *,
    timeout: float,  # noqa: ASYNC109
    consume: Callable[[asyncio.StreamReader], Awaitable[T]],
) -> T:
    """Like ``run_child``, but stdout goes to ``consume`` while the child runs instead of into
    memory. The deadline covers ``consume`` too. The child is killed on any error, and a child
    that exits abnormally (or before writing a response) raises ``SandboxError`` even when
    ``consume`` succeeded."""
    with tempfile.TemporaryDirectory(prefix="openphotos-decode-") as cwd:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_child_env(),
            cwd=cwd,
            start_new_session=os.name == "posix",
            limit=MAX_TILE_HEADER_BYTES,
        )
        stdin, stdout, stderr = proc.stdin, proc.stdout, proc.stderr
        if stdin is None or stdout is None or stderr is None:
            raise RuntimeError("pipes were not created")

        async def main() -> T | _NoResponse:
            try:
                return await consume(stdout)
            except _NoResponse as exc:
                return exc

        feeder = asyncio.ensure_future(_feed(stdin, request))
        errors = asyncio.ensure_future(_read_capped(stderr, MAX_STDERR_BYTES))
        work = asyncio.ensure_future(main())
        try:
            async with asyncio.timeout(timeout):
                outcome = await work
                await feeder
                returncode = await proc.wait()
                err, _ = await errors
        except BaseException as exc:
            broken = isinstance(exc, SandboxError) and exc.code == "output"
            if broken:  # a truncated stream: the child may be dying on its own (memory limit)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(proc.wait()), 2)
            exited = proc.returncode
            _kill(proc)  # timeout, cancellation, a sink or output error: never outlive the job
            for task in (work, feeder):
                task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 10)
            err = b""
            with contextlib.suppress(Exception):
                err, _ = await asyncio.wait_for(errors, 2)
            errors.cancel()
            if isinstance(exc, TimeoutError):
                raise SandboxError(
                    "timeout", f"the decoder did not finish in {timeout:g} s"
                ) from None
            if broken and exited not in (0, None):
                raise _crash(exited, err) from None  # it died mid-stream: say why
            raise
        if returncode != 0:
            raise _crash(returncode, err)
        if isinstance(outcome, _NoResponse):
            raise SandboxError("output", "the decoder wrote no response")
        return outcome
