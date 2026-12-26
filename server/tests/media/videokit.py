"""Test videos, made with ffmpeg itself (no binary fixtures in the repository), and the helpers
that need the real tools. Without ffmpeg the tests that use these skip locally; CI installs it and
sets ``OPENPHOTOS_REQUIRE_FFMPEG=1``, which turns a missing tool into a failure."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

# 2 s of colour bars at 320x240, 15 fps, with a 440 Hz tone.
VIDEO_SRC = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=2"]
AUDIO_SRC = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2"]
H264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
AAC = ["-c:a", "aac", "-b:a", "64k"]


def require_ffmpeg() -> None:
    if FFMPEG and FFPROBE:
        return
    if os.environ.get("OPENPHOTOS_REQUIRE_FFMPEG"):
        pytest.fail("OPENPHOTOS_REQUIRE_FFMPEG is set but ffmpeg or ffprobe is not installed")
    pytest.skip("ffmpeg and ffprobe are not installed")


def encoders() -> str:
    require_ffmpeg()
    assert FFMPEG
    return subprocess.run(
        [FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True, check=True
    ).stdout


def ffmpeg(*args: str | Path, cwd: Path | None = None) -> None:
    require_ffmpeg()
    assert FFMPEG
    done = subprocess.run(
        [FFMPEG, "-hide_banner", "-v", "error", "-nostdin", "-y", *map(str, args)],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=cwd,
    )
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg {args} failed: {done.stderr[-600:]}")


def ffprobe(path: Path) -> dict[str, Any]:
    """ffprobe's view of a file, for assertions (the tool, not the code under test)."""
    require_ffmpeg()
    assert FFPROBE
    done = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    doc: dict[str, Any] = json.loads(done.stdout)
    return doc


def stream(doc: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((s for s in doc["streams"] if s["codec_type"] == kind), None)


def make(directory: Path, name: str, *args: str | Path) -> Path:
    out = directory / name
    ffmpeg(*args, out)
    return out


def standard(directory: Path) -> dict[str, Path]:
    """The fixture set. Each entry says in its name what it is for."""
    plain_args = [*VIDEO_SRC, *AUDIO_SRC, *H264, *AAC, "-shortest"]
    files: dict[str, Path] = {}
    # H.264/AAC MP4 with the index first: plays in a browser as it is.
    files["faststart"] = make(directory, "faststart.mp4", *plain_args, "-movflags", "+faststart")
    # The same with the index at the end, a title and a GPS position: must be transcoded, and
    # neither tag may reach the proxy.
    files["plain"] = make(
        directory,
        "plain.mp4",
        *plain_args,
        "-metadata",
        "title=CANARY-TITLE-4711",
        "-metadata",
        "location=+12.3456+078.9012/",
    )
    files["noaudio"] = make(directory, "noaudio.mp4", *VIDEO_SRC, *H264, "-an")
    files["mkv"] = make(directory, "clip.mkv", *plain_args)
    files["vfr"] = make(
        directory,
        "vfr.mp4",
        *VIDEO_SRC,
        "-vf",
        "select='lt(mod(n,7),3)'",
        *H264,
        "-fps_mode",
        "vfr",
    )
    # Stored 320x240 with a display matrix: shows as 240x320.
    files["rotated"] = make(
        directory, "rotated.mp4", "-display_rotation", "90", "-i", files["plain"], "-c", "copy"
    )
    # 1920x1080 for one second, five frames: scaled down to 1280x720 by the proxy.
    files["big"] = make(
        directory,
        "big.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=1920x1080:rate=5:duration=1",
        *H264,
    )
    # 70 s at 1 fps and a tiny size: longer than the (lowered) duration limit.
    files["long"] = make(
        directory,
        "long.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x64:rate=1:duration=70",
        *H264,
    )
    return files


def camcorder(directory: Path) -> dict[str, Path]:
    """What video cameras write besides MP4 and MOV: MPEG-2 in MXF, in a program stream and in a
    transport stream."""
    src = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2"]
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2"]
    mpeg2 = [*src, *tone, "-c:v", "mpeg2video", "-b:v", "2M"]
    return {
        "mxf": make(directory, "clip.mxf", *mpeg2, "-c:a", "pcm_s16le"),
        "mpg": make(directory, "clip.mpg", *mpeg2, "-c:a", "mp2"),
        "mts": make(directory, "clip.mts", *mpeg2, "-c:a", "ac3"),
    }


def without_decoder(clip: Path) -> bytes:
    """A sound MP4 whose codec has a name (Blackmagic's) that ffmpeg has no decoder for."""
    data = clip.read_bytes()
    assert b"avc1" in data
    return data.replace(b"avc1", b"brxq")


def spatial(directory: Path) -> Path:
    """What newer iPhones write: first a sound track in a format that ffmpeg has no decoder for
    (here uncompressed sound with its name changed), then the same sound as AAC."""
    maps = ["-map", "0:v", "-map", "1:a", "-map", "1:a"]
    sound = ["-c:a:0", "pcm_s16le", "-c:a:1", "aac"]
    out = make(directory, "spatial.mov", *VIDEO_SRC, *AUDIO_SRC, *maps, *H264, *sound, "-shortest")
    data = out.read_bytes()
    assert b"sowt" in data
    out.write_bytes(data.replace(b"sowt", b"apac"))
    return out


def hevc(directory: Path) -> Path | None:
    if "libx265" not in encoders():
        return None
    return make(
        directory,
        "hevc.mp4",
        *VIDEO_SRC,
        *AUDIO_SRC,
        "-c:v",
        "libx265",
        "-preset",
        "ultrafast",
        "-tag:v",
        "hvc1",
        "-x265-params",
        "log-level=error",
        *AAC,
        "-shortest",
    )


def hdr(directory: Path) -> Path | None:
    """10-bit BT.2020 with the PQ transfer curve (HDR10 signalling, no mastering metadata)."""
    try:
        return make(
            directory,
            "hdr.mp4",
            *VIDEO_SRC,
            *AUDIO_SRC,
            "-vf",
            "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc,"
            "format=yuv420p10le",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-profile:v",
            "high10",
            "-pix_fmt",
            "yuv420p10le",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "smpte2084",
            "-colorspace",
            "bt2020nc",
            *AAC,
            "-shortest",
        )
    except RuntimeError:
        return None
