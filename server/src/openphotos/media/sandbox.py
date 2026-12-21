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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from openphotos.media.derive import Derived, SizedThumb

MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_STDERR_BYTES = 16 * 1024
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


async def run_child(
    command: Sequence[str],
    request: bytes,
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

        async def feed() -> None:
            try:
                stdin.write(request)
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass  # the child exited early; its exit status says why
            finally:
                with contextlib.suppress(Exception):
                    stdin.close()

        tasks = [
            asyncio.ensure_future(feed()),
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
    data: bytes | None,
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
        + b"\n"
        + (b"" if path else data or b"")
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
