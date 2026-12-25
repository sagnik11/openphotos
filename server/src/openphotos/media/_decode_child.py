"""The decoder child process: ``python -I -m openphotos.media._decode_child``.

Started by ``openphotos.media.sandbox``, never imported by the server. It reads one request from
stdin, decodes with libvips (``openphotos.media.derive``) and writes one response to the
original stdout, then exits. Hardening, in order, before any image byte is parsed:

* file descriptor 1 is moved to stderr so a library that prints cannot corrupt the response;
* resource limits (Linux, macOS): address space, CPU seconds, no core dumps, few open files;
* Linux: ``no_new_privs``, and a new network namespace (``unshare(CLONE_NEWUSER | CLONE_NEWNET)``)
  when the kernel allows unprivileged user namespaces;
* ``pyvips`` is imported (this loads libvips and every codec), then an audit hook refuses
  sockets, new processes, ``exec`` and ``fork`` for the rest of the run (all platforms);
* libvips is told to refuse untrusted loaders (``VIPS_BLOCK_UNTRUSTED``, set by the parent).

Request on stdin: one JSON line ``{"mode": "image" | "raw" | "embedded", "max_pixels": int,
"want_preview": bool, "path": str | null, "hint": object | null}``, then, unless ``path`` names a
file to open (large originals: read from scratch space, never held in memory), the image bytes up
to end of input. ``image`` is any ordinary image; ``raw`` is a whole RAW file (embedded JPEG
first, LibRaw second, see ``openphotos.media.raw``); ``embedded`` is a JPEG the server cut out of
a RAW with ranged reads, decoded with the RAW's orientation and size in ``hint``.

With ``"task": "tiles"`` (OP-039) the child makes a deep-zoom pyramid instead
(``openphotos.media.tiles``, parameters in ``"tiles"``) and the parts are the tiles. With
``"task": "pixels"`` it only decodes, to ``width`` x ``height`` (``openphotos.media.pixels``), and
with ``"task": "webps"`` it encodes ``count`` pictures of that size, whose pixels it is sent;
``"task": "fitted"`` does it for one that may take ``max_bytes``. With ``"task": "shrunk"`` it makes
each of the encoded pictures, whose ``lengths`` it is told, smaller.

Response on the saved stdout: one JSON line, then the binary parts
whose lengths the line lists (``parts``), in order.

On Windows the resource limits and the namespace step do nothing (the wall-clock timeout in the
parent still applies); see docs/design/codecs.md.
"""

import json
import os
import sys
from typing import Any

MAX_REQUEST_LINE = 4096


def apply_limits(memory_bytes: int, cpu_seconds: int) -> None:
    """Set the hard limits on this process. A no-op where ``resource`` does not exist (Windows)."""
    try:
        import resource
    except ImportError:
        return
    limits = [(resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, cpu_seconds)]
    if hasattr(resource, "RLIMIT_AS") and sys.platform != "darwin":  # macOS ignores RLIMIT_AS
        limits.append((resource.RLIMIT_AS, memory_bytes))
    if hasattr(resource, "RLIMIT_NOFILE"):
        limits.append((resource.RLIMIT_NOFILE, 64))
    for which, value in limits:
        _soft, hard = resource.getrlimit(which)
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(which, (value, value))


def drop_network() -> str:
    """Leave the network namespace of the server (Linux). Returns what was achieved:
    ``"namespace"`` or ``"none"`` (not Linux, or the kernel or container profile refused)."""
    if not sys.platform.startswith("linux"):
        return "none"
    import contextlib
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    with contextlib.suppress(Exception):
        libc.prctl(38, 1, 0, 0, 0)  # PR_SET_NO_NEW_PRIVS
    clone_newuser, clone_newnet = 0x10000000, 0x40000000
    uid, gid = os.getuid(), os.getgid()
    if libc.unshare(clone_newnet) == 0:  # root, or CAP_SYS_ADMIN
        return "namespace"
    if libc.unshare(clone_newuser | clone_newnet) != 0:
        return "none"
    # Map our own ids into the new user namespace so file permissions keep working.
    with contextlib.suppress(OSError):
        with open("/proc/self/setgroups", "w") as f:
            f.write("deny")
        with open("/proc/self/uid_map", "w") as f:
            f.write(f"{uid} {uid} 1")
        with open("/proc/self/gid_map", "w") as f:
            f.write(f"{gid} {gid} 1")
    return "namespace"


_BLOCKED = (
    "socket.",
    "subprocess.Popen",
    "os.exec",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.spawn",
    "os.system",
    "ctypes.dlopen",
    "ctypes.cdll",
)


def install_audit_hook() -> None:
    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event.startswith(_BLOCKED):
            raise PermissionError(f"{event} is not allowed in the decoder")

    sys.addaudithook(hook)


def _read_request() -> tuple[dict[str, Any], bytes]:
    stdin = sys.stdin.buffer
    line = stdin.readline(MAX_REQUEST_LINE)
    request = json.loads(line)
    return request, stdin.read()


def _respond(out: Any, header: dict[str, Any], parts: list[bytes]) -> None:
    header = {**header, "parts": [len(p) for p in parts]}
    out.write(json.dumps(header, separators=(",", ":")).encode() + b"\n")
    for part in parts:
        out.write(part)
    out.flush()


def main(argv: list[str]) -> int:
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # stray prints from native code go to stderr, not into the response
    memory, cpu = int(argv[1]), int(argv[2])
    apply_limits(memory, cpu)
    network = drop_network()
    try:
        request, data = _read_request()
    except (ValueError, OSError):
        _respond(out, {"ok": False, "code": "internal", "message": "bad request"}, [])
        return 0
    mode = request.get("mode", "image")
    try:
        import pyvips  # noqa: F401

        from openphotos.media import derive, pixels, raw, tiles  # noqa: F401  (tiles: zipfile)

        if mode == "raw":
            import rawpy  # noqa: F401  (loads LibRaw before the audit hook closes dlopen)
    except Exception as exc:
        _respond(out, {"ok": False, "code": "unavailable", "message": f"decoder: {exc}"[:300]}, [])
        return 0
    install_audit_hook()
    source: bytes | str = request["path"] if request.get("path") else data
    max_pixels = int(request["max_pixels"])
    if request.get("task") == "tiles":
        return _tiles(out, network, mode, source, data, request)
    if request.get("task") == "pixels":
        return _pixels(out, network, source, request)
    if request.get("task") == "webps":
        return _webps(out, network, data, request)
    if request.get("task") == "fitted":
        return _fitted(out, network, data, request)
    if request.get("task") == "shrunk":
        return _shrunk(out, network, data, request)
    want_preview = bool(request.get("want_preview", True))
    try:
        if mode == "raw":
            result = raw.make_raw_derivatives(
                source, max_pixels=max_pixels, want_preview=want_preview
            )
        elif mode == "embedded":
            result = raw.embedded_derivatives(
                data, request.get("hint") or {}, max_pixels=max_pixels, want_preview=want_preview
            )
        else:
            result = derive.make_derivatives(
                source, max_pixels=max_pixels, want_preview=want_preview
            )
    except derive.DeriveError as exc:
        _respond(out, {"ok": False, "code": exc.code, "message": exc.message}, [])
        return 0
    except MemoryError:
        _respond(out, {"ok": False, "code": "memory", "message": "out of memory"}, [])
        return 0
    header = {
        "ok": True,
        "network": network,
        "format": result.format,
        "width": result.width,
        "height": result.height,
        "thumb_size": result.thumb_size,
        "preview_size": result.preview_size,
        "phash": result.phash,
        "thumbhash": result.thumbhash.hex(),
        "color": result.color.hex(),
        "source": result.source,
        "sized": [{"name": t.name, "size": t.size} for t in result.sized],
    }
    _respond(out, header, [result.thumb, result.preview or b"", *(t.data for t in result.sized)])
    return 0


def _pixels(out: Any, network: str, source: "bytes | str", request: dict[str, Any]) -> int:
    """The ``pixels`` task: one part, the RGB rows (``openphotos.media.pixels``)."""
    from openphotos.media import derive, pixels

    try:
        width, height, rows = pixels.pixels(
            source,
            width=int(request["width"]),
            height=int(request["height"]),
            squash=bool(request["squash"]),
            max_pixels=int(request["max_pixels"]),
        )
    except derive.DeriveError as exc:
        _respond(out, {"ok": False, "code": exc.code, "message": exc.message}, [])
        return 0
    except MemoryError:
        _respond(out, {"ok": False, "code": "memory", "message": "out of memory"}, [])
        return 0
    _respond(out, {"ok": True, "network": network, "width": width, "height": height}, [rows])
    return 0


def _webps(out: Any, network: str, data: bytes, request: dict[str, Any]) -> int:
    """The ``webps`` task: a part for each picture (``openphotos.media.pixels``)."""
    from openphotos.media import derive, pixels

    try:
        parts = pixels.webps(
            data,
            width=int(request["width"]),
            height=int(request["height"]),
            count=int(request["count"]),
        )
    except derive.DeriveError as exc:
        _respond(out, {"ok": False, "code": exc.code, "message": exc.message}, [])
        return 0
    except MemoryError:
        _respond(out, {"ok": False, "code": "memory", "message": "out of memory"}, [])
        return 0
    _respond(out, {"ok": True, "network": network}, parts)
    return 0


def _shrunk(out: Any, network: str, data: bytes, request: dict[str, Any]) -> int:
    """The ``shrunk`` task: a part for each picture, empty for one that cannot be opened."""
    from openphotos.media import derive, pixels

    parts: list[bytes] = []
    sizes: list[tuple[int, int]] = []
    start = 0
    for length in request["lengths"]:
        one = data[start : start + int(length)]
        start += int(length)
        try:
            width, height, encoded = pixels.shrunk(
                one,
                side=int(request["side"]),
                max_bytes=int(request["max_bytes"]),
                max_pixels=int(request["max_pixels"]),
            )
        except (derive.DeriveError, MemoryError):
            width, height, encoded = 0, 0, b""
        parts.append(encoded)
        sizes.append((width, height))
    _respond(out, {"ok": True, "network": network, "sizes": sizes}, parts)
    return 0


def _fitted(out: Any, network: str, data: bytes, request: dict[str, Any]) -> int:
    """The ``fitted`` task: one part, the picture (``openphotos.media.pixels``)."""
    from openphotos.media import derive, pixels

    try:
        width, picture = pixels.fitted(
            data,
            width=int(request["width"]),
            height=int(request["height"]),
            max_bytes=int(request["max_bytes"]),
            jpeg=bool(request["jpeg"]),
        )
    except derive.DeriveError as exc:
        _respond(out, {"ok": False, "code": exc.code, "message": exc.message}, [])
        return 0
    except MemoryError:
        _respond(out, {"ok": False, "code": "memory", "message": "out of memory"}, [])
        return 0
    _respond(out, {"ok": True, "network": network, "width": width}, [picture])
    return 0


def _tiles(
    out: Any, network: str, mode: str, source: "bytes | str", data: bytes, request: dict[str, Any]
) -> int:
    """The ``tiles`` task (OP-039): a deep-zoom pyramid. Response: the geometry and source, then
    the encoded tiles as parts, in canonical order (``openphotos.media.pyramid``)."""
    from openphotos.media import derive, tiles

    max_pixels = int(request["max_pixels"])
    params = tiles.TileParams.from_request(request.get("tiles") or {})
    try:
        if mode == "raw":
            result = tiles.raw_tiles(source, max_pixels=max_pixels, params=params)
        elif mode == "embedded":
            result = tiles.embedded_tiles(
                data, request.get("hint") or {}, max_pixels=max_pixels, params=params
            )
        else:
            result = tiles.image_tiles(source, max_pixels=max_pixels, params=params)
    except derive.DeriveError as exc:
        _respond(out, {"ok": False, "code": exc.code, "message": exc.message}, [])
        return 0
    except MemoryError:
        _respond(out, {"ok": False, "code": "memory", "message": "out of memory"}, [])
        return 0
    header = {
        "ok": True,
        "network": network,
        "width": result.width,
        "height": result.height,
        "source": result.source,
        "tile_size": params.tile_size,
        "overlap": params.overlap,
        "format": params.format,
    }
    _respond(out, header, result.tiles)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
