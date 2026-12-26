"""ffprobe and ffmpeg as sandboxed child processes (OP-028).

The server never parses a video itself and never links ffmpeg: it starts the ``ffprobe`` and
``ffmpeg`` executables, one process per call, and reads their output. This module holds

* ``run_tool``: how a tool is started. No shell (an argument list), a clean environment, ``stdin``
  closed (or a pipe that brings the video, for ``openphotos.media.clips``), a wall-clock deadline
  that kills the whole process group, capped output, and, through ``openphotos.media._tool_child``
  on Linux and macOS, ``RLIMIT_AS``, ``RLIMIT_CPU`` and ``RLIMIT_FSIZE``, ``no_new_privs`` and a
  new network namespace where the kernel allows it;
* input hardening, in two layers. ``detect_demuxer`` looks at the first bytes and names the one
  demuxer allowed (MP4/MOV/3GP, Matroska/WebM, AVI, MPEG-TS, and for a file that is named as one
  MPEG-PS or MXF); the command line forces it with
  ``-f``, so a playlist, a ``concat`` script, a ``.sdp`` or any other text ffmpeg would happily
  interpret (HLS, DASH, concat and ``subfile`` can make ffmpeg open other URLs and files) is
  refused before ffmpeg starts. Independently, ``-protocol_whitelist file,pipe`` lets ffmpeg open
  nothing but local files, so even a demuxer that follows references (MOV data references) cannot
  reach the network;
* ``parse_probe``: ffprobe's JSON read defensively into ``Probe``. Every field may be missing or
  the wrong type in a hostile or broken file; the result has sane values or ``None``;
* the command lines for the poster frame and the proxy, and the rule that decides when the
  original already plays in a browser (``plan_proxy``).
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from openphotos.config import Settings
from openphotos.media.containers import container_of
from openphotos.media.sandbox import _kill, _read_capped

MAX_PROBE_BYTES = 4 * 1024 * 1024  # ffprobe JSON
MAX_STDERR_BYTES = 16 * 1024
MAX_DIMENSION = 32768
INPUT_NAME = "input"  # the decrypted original in the scratch directory; no extension on purpose
PROTOCOLS = "file,pipe"
HEAD_BYTES = 4096

_KEEP_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "LANG", "LC_ALL", "LD_LIBRARY_PATH")

# Demuxer names as ffmpeg knows them (``ffmpeg -formats``); each matches one name of the demuxer.
DEMUXERS = ("mov", "matroska", "avi", "mpegts")
# Those only a file with this type may use, so a file with any other name is not opened with them.
DEMUXERS_BY_TYPE = {"video/mpeg": "mpeg", "video/mxf": "mxf"}
# ftyp major brands of ISO MP4 files that browsers play ("qt  " is QuickTime and is not here).
MP4_BRANDS = frozenset(
    {"isom", "iso2", "iso4", "iso5", "iso6", "mp41", "mp42", "avc1", "M4V ", "MSNV"}
)
BROWSER_H264_PROFILES = frozenset({"baseline", "constrained baseline", "main", "high"})
HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
HDR_SIDE_DATA = ("mastering display", "content light level", "dovi", "dolby vision")

# Sound for which ffmpeg has a name at most, but no decoder. None: not even a name.
NO_SOUND_DECODER = frozenset({None, "none", "unknown", "apac", "ac4", "mpegh_3d_audio"})
TONEMAP = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)


class ToolError(Exception):
    """A tool failed. ``code``: ``timeout``, ``memory``, ``crashed``, ``corrupt``,
    ``unsupported``, ``undecodable`` (this ffmpeg has no decoder for the codec), ``failed`` or
    ``unavailable`` (the executable is missing)."""

    def __init__(self, code: str, message: str, *, stderr: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stderr = stderr


@dataclass(frozen=True)
class ToolResult:
    returncode: int
    stdout: bytes
    stderr: str


def find_tool(name: str) -> str:
    """Absolute path of ``name`` (a setting: ``ffmpeg`` or a path), or ``ToolError``."""
    found = shutil.which(name)
    if found is None:
        raise ToolError("unavailable", f"{name} is not installed")
    return found


def _env(cwd: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(cwd)
    return env


def wrap_command(
    argv: Sequence[str], *, memory_bytes: int, cpu_seconds: int, max_file_bytes: int
) -> list[str]:
    """``argv`` behind the limit-setting launcher (POSIX); unchanged on Windows."""
    if os.name != "posix":
        return list(argv)
    return [
        sys.executable,
        "-I",
        "-m",
        "openphotos.media._tool_child",
        str(memory_bytes),
        str(cpu_seconds),
        str(max_file_bytes),
        "--",
        *argv,
    ]


async def _read_lines(
    stream: asyncio.StreamReader, cap: int, on_line: Callable[[str], None] | None
) -> tuple[bytes, bool]:
    """Like ``_read_capped`` but also hands every line to ``on_line`` (progress output)."""
    if on_line is None:
        return await _read_capped(stream, cap)
    kept: list[bytes] = []
    total = 0
    while True:
        try:
            line = await stream.readline()
        except ValueError:  # a line over the stream limit: not progress output, discard the rest
            return b"".join(kept), True
        if not line:
            break
        if total < cap:
            kept.append(line[: cap - total])
        total += len(line)
        with contextlib.suppress(Exception):
            on_line(line.decode("utf-8", "replace").strip())
    return b"".join(kept), total > cap


async def _feed(stdin: asyncio.StreamWriter, source: AsyncIterator[bytes]) -> None:
    """Sends ``source`` as fast as the tool reads. A tool may have enough before the end."""
    try:
        async for piece in source:
            stdin.write(piece)
            await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        with contextlib.suppress(Exception):
            stdin.close()


async def run_tool(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,  # noqa: ASYNC109
    memory_bytes: int,
    max_file_bytes: int,
    threads: int = 1,
    stdout_cap: int = MAX_PROBE_BYTES,
    on_stdout_line: Callable[[str], None] | None = None,
    stdin: AsyncIterator[bytes] | None = None,
) -> ToolResult:
    """Run one tool to completion in ``cwd``. What ``stdin`` raises is raised here, once the tool is
    gone; closing it stays with the caller. Raises ``ToolError("timeout")`` after killing it
    and its children. A non-zero exit is returned, not raised: the caller knows what it means."""
    command = wrap_command(
        argv,
        memory_bytes=memory_bytes,
        cpu_seconds=int(timeout * max(1, threads)) + 30,
        max_file_bytes=max_file_bytes,
    )
    proc = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_env(cwd),
        cwd=cwd,
        start_new_session=os.name == "posix",
    )
    if proc.stdout is None or proc.stderr is None:
        raise RuntimeError("pipes were not created")
    tasks = [
        asyncio.ensure_future(_read_lines(proc.stdout, stdout_cap, on_stdout_line)),
        asyncio.ensure_future(_read_capped(proc.stderr, MAX_STDERR_BYTES)),
        asyncio.ensure_future(proc.wait()),
    ]
    if stdin is not None and proc.stdin is not None:
        tasks.append(asyncio.ensure_future(_feed(proc.stdin, stdin)))
    try:
        await asyncio.wait_for(asyncio.shield(asyncio.gather(*tasks)), timeout)
    except BaseException as exc:
        _kill(proc)  # timeout, cancellation or error: no child may outlive the job
        for task in tasks[3:]:
            task.cancel()  # nobody reads what the pipe would still bring
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)
        for task in tasks:
            task.cancel()
        if isinstance(exc, TimeoutError):
            raise ToolError(
                "timeout", f"{Path(argv[0]).name} did not finish in {timeout:g} s"
            ) from None
        raise
    out, overflow = tasks[0].result()
    err, _ = tasks[1].result()
    if overflow:
        raise ToolError("failed", f"{Path(argv[0]).name} wrote too much output")
    code = proc.returncode if proc.returncode is not None else -1
    return ToolResult(code, out, err.decode("utf-8", "replace").strip()[-600:])


# --- Input sniffing ---------------------------------------------------------------------------


def detect_demuxer(head: bytes, mime: str | None = None) -> str | None:
    """The one demuxer to force for a file of type ``mime`` that starts with ``head``, or ``None``
    when it is not a container this server accepts (then ffmpeg never sees it)."""
    found = container_of(head)
    return found if found in DEMUXERS or found == DEMUXERS_BY_TYPE.get(mime or "") else None


def major_brand(head: bytes) -> str | None:
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return head[8:12].decode("latin-1")
    return None


def moov_first(path: Path) -> bool:
    """True when the ``moov`` box comes before ``mdat``: the file can start playing at once."""
    try:
        with path.open("rb") as f:
            size = path.stat().st_size
            pos = 0
            for _ in range(64):
                f.seek(pos)
                head = f.read(16)
                if len(head) < 8:
                    return False
                length = int.from_bytes(head[:4], "big")
                kind = head[4:8]
                if kind == b"moov":
                    return True
                if kind == b"mdat":
                    return False
                if length == 1 and len(head) >= 16:
                    length = int.from_bytes(head[8:16], "big")
                if length < 8 or (length == 0 and kind != b"mdat"):
                    return False
                pos += length
                if pos >= size:
                    return False
    except OSError:
        return False
    return False


# --- ffprobe ----------------------------------------------------------------------------------


def _str(d: Any, key: str) -> str | None:
    value = d.get(key) if isinstance(d, dict) else None
    return value if isinstance(value, str) and value else None


def _num(d: Any, key: str) -> float | None:
    value = d.get(key) if isinstance(d, dict) else None
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _codec(stream: dict[str, Any]) -> str | None:
    """``None``: ffmpeg does not know the codec, so it cannot decode it either."""
    name = _str(stream, "codec_name")
    return None if name in ("unknown", "none") else name


def _int(d: Any, key: str) -> int | None:
    number = _num(d, key)
    return int(number) if number is not None else None


def _rate(d: Any, key: str) -> float | None:
    raw = _str(d, key)
    if raw is None:
        return None
    try:
        value = float(Fraction(raw))
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return value if 0 < value < 1000 else None


@dataclass(frozen=True)
class Probe:
    container: str | None
    duration_s: float | None
    bit_rate: int | None  # whole file, bits per second
    size: int | None
    video_index: int
    video_codec: str | None
    video_profile: str | None
    pix_fmt: str | None
    coded_width: int
    coded_height: int
    rotation: int  # degrees clockwise a player turns the picture: 0, 90, 180 or 270
    fps: float | None
    fps_variable: bool
    hdr: bool
    audio_index: int | None  # the first sound track that ffmpeg can decode
    audio_codec: str | None

    @property
    def width(self) -> int:
        """Display width: the stored size with the rotation applied."""
        return self.coded_height if self.rotation in (90, 270) else self.coded_width

    @property
    def height(self) -> int:
        return self.coded_width if self.rotation in (90, 270) else self.coded_height

    @property
    def duration_ms(self) -> int | None:
        return None if self.duration_s is None else round(self.duration_s * 1000)


def _rotation(stream: dict[str, Any]) -> int:
    degrees: float | None = None
    for item in stream.get("side_data_list") or []:
        value = _num(item, "rotation")  # counter-clockwise in ffprobe, so negate
        if value is not None:
            degrees = -value
    tag = _num(stream.get("tags"), "rotate")  # older files and ffprobe: clockwise
    if degrees is None and tag is not None:
        degrees = tag
    if degrees is None:
        return 0
    quarter = round(degrees / 90) % 4
    return quarter * 90


def _is_sound(stream: dict[str, Any]) -> bool:
    """A sound track that ffmpeg can decode. Newer iPhones write two: spatial sound (``apac``)
    first, for which ffmpeg has no decoder, then the same as ordinary stereo. ffprobe leaves out
    the name of a codec it does not know."""
    return (
        _str(stream, "codec_type") == "audio"
        and _int(stream, "index") is not None
        and _str(stream, "codec_name") not in NO_SOUND_DECODER
        and _str(stream, "codec_tag_string") != "apac"
    )


def _is_hdr(stream: dict[str, Any]) -> bool:
    if _str(stream, "color_transfer") in HDR_TRANSFERS:
        return True
    for item in stream.get("side_data_list") or []:
        kind = (_str(item, "side_data_type") or "").lower()
        if any(word in kind for word in HDR_SIDE_DATA):
            return True
    return False


def parse_probe(stdout: bytes) -> Probe:
    """Read ``ffprobe -print_format json -show_format -show_streams``. ``ToolError("corrupt")``
    when there is no usable video stream."""
    try:
        doc = json.loads(stdout)
    except ValueError:
        raise ToolError("corrupt", "ffprobe did not return JSON") from None
    if not isinstance(doc, dict):
        raise ToolError("corrupt", "ffprobe did not return an object")
    fmt = doc.get("format") if isinstance(doc.get("format"), dict) else {}
    streams = [s for s in doc.get("streams") or [] if isinstance(s, dict)]
    video: dict[str, Any] | None = None
    for s in streams:
        attached = isinstance(s.get("disposition"), dict) and s["disposition"].get("attached_pic")
        w, h = _int(s, "width"), _int(s, "height")
        if _str(s, "codec_type") == "video" and not attached and w and h and w > 0 and h > 0:
            video = s
            break
    if video is None:
        raise ToolError("corrupt", "the file has no video stream")
    coded_w, coded_h = _int(video, "width") or 0, _int(video, "height") or 0
    if not (0 < coded_w <= MAX_DIMENSION and 0 < coded_h <= MAX_DIMENSION):
        raise ToolError("corrupt", f"implausible video size {coded_w}x{coded_h}")
    audio = next((s for s in streams if _is_sound(s)), None)
    avg, real = _rate(video, "avg_frame_rate"), _rate(video, "r_frame_rate")
    fps = avg or real
    duration = _num(fmt, "duration")
    if duration is None or duration < 0:
        duration = _num(video, "duration")
    if duration is not None and not (0 <= duration < 10 * 365 * 86400):
        duration = None
    bit_rate = _int(fmt, "bit_rate")
    return Probe(
        container=_str(fmt, "format_name"),
        duration_s=duration,
        bit_rate=bit_rate if bit_rate and bit_rate > 0 else None,
        size=_int(fmt, "size"),
        video_index=_int(video, "index") or 0,
        video_codec=_codec(video),
        video_profile=_str(video, "profile"),
        pix_fmt=_str(video, "pix_fmt"),
        coded_width=coded_w,
        coded_height=coded_h,
        rotation=_rotation(video),
        fps=fps,
        fps_variable=bool(avg and real and abs(avg - real) / real > 0.05),
        hdr=_is_hdr(video),
        audio_index=_int(audio, "index") if audio else None,
        audio_codec=_str(audio, "codec_name") if audio else None,
    )


def probe_command(ffprobe: str, demuxer: str, name: str = INPUT_NAME) -> list[str]:
    return [
        ffprobe,
        "-hide_banner",
        "-v",
        "error",
        "-protocol_whitelist",
        PROTOCOLS,
        "-f",
        demuxer,
        "-probesize",
        "32M",
        "-analyzeduration",
        "10M",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-i",
        f"file:{name}",
    ]


# --- Proxy decision ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProxyPlan:
    """``status``: ``transcode`` (make a proxy) or what ``asset_videos.proxy_status`` gets with
    no proxy: ``direct``, ``off`` or ``skipped``; ``reason`` as documented on ``PROXY_STATUSES``."""

    status: str
    reason: str | None = None


def browser_playable(probe: Probe, *, brand: str | None, size: int, faststart: bool,
                     settings: Settings) -> bool:  # fmt: skip
    """May the original be served for ``video`` as it is? An MP4 (not QuickTime) of 8-bit
    H.264 (baseline, main or high) with AAC or no audio, not HDR, 1920 px or less on the long
    edge, within the size and bitrate thresholds, and with the index first so that playback
    starts before the file has downloaded."""
    if brand not in MP4_BRANDS or not faststart or probe.hdr:
        return False
    if probe.video_codec != "h264" or probe.pix_fmt != "yuv420p":
        return False
    if (probe.video_profile or "").lower() not in BROWSER_H264_PROFILES:
        return False
    if probe.audio_index is not None and probe.audio_codec != "aac":
        return False
    if max(probe.width, probe.height) > 1920 or size > settings.video_direct_max_bytes:
        return False
    rate = probe.bit_rate
    if rate is None and probe.duration_s:
        rate = int(size * 8 / probe.duration_s)
    return rate is not None and rate <= settings.video_direct_max_kbps * 1000


def plan_proxy(
    probe: Probe, *, brand: str | None, size: int, faststart: bool, settings: Settings
) -> ProxyPlan:
    if browser_playable(probe, brand=brand, size=size, faststart=faststart, settings=settings):
        return ProxyPlan("direct", "browser_playable")
    if settings.video_proxy == "off":
        return ProxyPlan("off", "disabled")
    if probe.duration_s is not None and probe.duration_s > settings.video_max_duration_seconds:
        return ProxyPlan("skipped", "duration")
    return ProxyPlan("transcode")


# --- Command lines ----------------------------------------------------------------------------


def max_kbps(settings: Settings) -> int:
    if settings.video_proxy_max_kbps is not None:
        return settings.video_proxy_max_kbps
    return 4000 if settings.video_proxy_height <= 720 else 8000


def _fit(edge: int) -> str:
    """Fit inside an ``edge`` x ``edge`` box, never enlarge (the poster)."""
    return f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease"


def _short_edge(height: int) -> str:
    """Make the short edge ``height`` pixels (at most the original's, rounded down to even), the
    other edge follows the aspect ratio and is even too (``-2``)."""
    even = f"trunc(min({height},%s)/2)*2"
    return f"scale=w='if(gt(iw,ih),-2,{even % 'iw'})':h='if(gt(iw,ih),{even % 'ih'},-2)'"


def poster_command(
    ffmpeg: str, demuxer: str, probe: Probe, *, at: float, threads: int, tonemap: bool
) -> list[str]:
    """One frame at ``at`` seconds, the most representative of the next 24 (``thumbnail``
    filter, which skips black and fade frames), at most 2048 px, as PNG. ffmpeg turns the picture
    upright by itself (autorotate), and the HDR curve into SDR when ``tonemap``."""
    chain = [f"thumbnail=24,{_fit(2048)}"]
    if tonemap:
        chain.append(TONEMAP)
    return [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "error",
        "-protocol_whitelist",
        PROTOCOLS,
        "-threads",
        str(threads),
        "-ss",
        f"{at:.3f}",
        "-f",
        demuxer,
        "-i",
        f"file:{INPUT_NAME}",
        "-map",
        f"0:{probe.video_index}",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        ",".join(chain),
        "-frames:v",
        "1",
        "-c:v",
        "png",
        "-f",
        "image2",
        "-update",
        "1",
        "-y",
        "poster.png",
    ]


def proxy_command(
    ffmpeg: str, demuxer: str, probe: Probe, settings: Settings, *, tonemap: bool
) -> list[str]:
    """H.264 High, yuv420p, AAC stereo, short edge at most ``video_proxy_height``, CRF with a
    bitrate cap, ``+faststart``. Metadata of every kind (GPS, make, model, titles, chapters) is
    left out, the rotation is applied to the picture (no rotation flag in the output)."""
    kbps = max_kbps(settings)
    chain = [_short_edge(settings.video_proxy_height)]
    if tonemap:
        chain.append(TONEMAP)
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "error",
        "-progress",
        "pipe:1",
        "-protocol_whitelist",
        PROTOCOLS,
        "-threads",
        str(settings.video_threads),
        "-f",
        demuxer,
        "-i",
        f"file:{INPUT_NAME}",
        "-map",
        f"0:{probe.video_index}",
    ]
    if probe.audio_index is not None:
        cmd += ["-map", f"0:{probe.audio_index}"]
    cmd += [
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-map_metadata:s:v",
        "-1",
        "-map_metadata:s:a",
        "-1",
        "-map_chapters",
        "-1",
        "-vf",
        ",".join(chain),
        "-c:v",
        "libx264",
        "-preset",
        settings.video_proxy_preset,
        "-crf",
        str(settings.video_proxy_crf),
        "-maxrate",
        f"{kbps}k",
        "-bufsize",
        f"{2 * kbps}k",
        "-profile:v",
        "high",
        "-pix_fmt",
        "yuv420p",
        "-threads",
        str(settings.video_threads),
    ]
    if tonemap:
        cmd += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    if probe.audio_index is not None:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    cmd += [
        "-fflags",
        "+bitexact",
        "-flags:v",
        "+bitexact",
        "-flags:a",
        "+bitexact",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        "-y",
        "proxy.mp4",
    ]
    return cmd


def poster_time(probe: Probe) -> float:
    """10 % into the video (the first seconds are often a black frame or a fade in)."""
    if probe.duration_s is None or probe.duration_s < 1:
        return 0.0
    return min(probe.duration_s * 0.1, probe.duration_s - 0.5)


def proxy_size_cap(probe: Probe, settings: Settings) -> int:
    """No proxy file may be larger than this: twice what the bitrate cap allows, plus audio."""
    seconds = probe.duration_s or 3600.0
    return int(seconds * (max_kbps(settings) * 2 + 256) * 1000 / 8) + 64 * 1024 * 1024


def transcode_timeout(probe: Probe, settings: Settings) -> float:
    seconds = probe.duration_s if probe.duration_s is not None else 3600.0
    return 120.0 + seconds * settings.video_transcode_timeout_factor


NO_DECODER_FOUND = re.compile(
    r"no decoder found|decoder \([^)]*\) not found|not yet implemented in ffmpeg"
)


def failure(result: ToolResult, what: str) -> ToolError:
    """The ``ToolError`` for a tool that exited non-zero."""
    text = result.stderr.lower()
    if result.returncode < 0:
        name = {9: "SIGKILL", 11: "SIGSEGV", 24: "SIGXCPU", 25: "SIGXFSZ"}.get(
            -result.returncode, f"signal {-result.returncode}"
        )
        code = "memory" if "memory" in text or "cannot allocate" in text else "crashed"
        return ToolError(code, f"{what} was killed ({name})", stderr=result.stderr)
    if NO_DECODER_FOUND.search(text):  # before the others: it comes with "invalid argument"
        return ToolError("undecodable", f"{what} has no decoder for it", stderr=result.stderr)
    if any(
        marker in text
        for marker in ("invalid data", "moov atom not found", "end of file", "invalid argument")
    ):
        return ToolError("corrupt", f"{what} cannot read the file", stderr=result.stderr)
    if "unknown encoder" in text or "encoder not found" in text:
        return ToolError(
            "unavailable", f"{what}: the H.264 encoder is missing", stderr=result.stderr
        )
    return ToolError(
        "failed", f"{what} exited with status {result.returncode}", stderr=result.stderr
    )
