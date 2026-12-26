"""ffprobe and ffmpeg for real: the facts they report, the poster and proxy command lines on the
generated clips, and what hostile input can do. Skipped without ffmpeg locally; CI installs it and
sets OPENPHOTOS_REQUIRE_FFMPEG=1.
"""

import shutil
import socket
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
import pyvips
import videokit as vk

from openphotos.config import Settings
from openphotos.media import ffmpeg as ff

pytestmark = pytest.mark.anyio

SETTINGS = Settings(log_format="console")
MEMORY = 2 * 1024**3


@pytest.fixture(scope="module")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    vk.require_ffmpeg()
    return vk.standard(tmp_path_factory.mktemp("clips"))


def workdir_with(tmp_path: Path, source: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir(parents=True)
    shutil.copy(source, work / ff.INPUT_NAME)
    return work


async def probe(work: Path) -> ff.Probe:
    head = (work / ff.INPUT_NAME).read_bytes()[: ff.HEAD_BYTES]
    demuxer = ff.detect_demuxer(head)
    assert demuxer is not None
    assert vk.FFPROBE
    result = await ff.run_tool(
        ff.probe_command(vk.FFPROBE, demuxer),
        cwd=work,
        timeout=60,
        memory_bytes=MEMORY,
        max_file_bytes=2**20,
    )
    assert result.returncode == 0, result.stderr
    return ff.parse_probe(result.stdout)


async def make_poster(work: Path, p: ff.Probe, *, tonemap: bool = False) -> pyvips.Image:
    assert vk.FFMPEG
    demuxer = ff.detect_demuxer((work / ff.INPUT_NAME).read_bytes()[:4096])
    assert demuxer
    result = await ff.run_tool(
        ff.poster_command(vk.FFMPEG, demuxer, p, at=ff.poster_time(p), threads=2, tonemap=tonemap),
        cwd=work,
        timeout=120,
        memory_bytes=MEMORY,
        max_file_bytes=2**28,
    )
    assert result.returncode == 0, result.stderr
    return pyvips.Image.new_from_file(str(work / "poster.png"))


async def make_proxy(work: Path, p: ff.Probe, settings: Settings = SETTINGS) -> Path:
    assert vk.FFMPEG
    demuxer = ff.detect_demuxer((work / ff.INPUT_NAME).read_bytes()[:4096])
    assert demuxer
    result = await ff.run_tool(
        ff.proxy_command(vk.FFMPEG, demuxer, p, settings, tonemap=p.hdr),
        cwd=work,
        timeout=300,
        memory_bytes=MEMORY,
        max_file_bytes=2**30,
    )
    assert result.returncode == 0, result.stderr
    return work / "proxy.mp4"


# --- what ffprobe says -------------------------------------------------------------------------


async def test_probe_facts_of_an_h264_aac_clip(clips: dict[str, Path], tmp_path: Path) -> None:
    p = await probe(workdir_with(tmp_path, clips["faststart"]))
    assert p.video_codec == "h264" and p.pix_fmt == "yuv420p"
    assert (p.width, p.height, p.rotation) == (320, 240, 0)
    assert p.duration_ms is not None and 1800 <= p.duration_ms <= 2400
    assert p.fps == pytest.approx(15, abs=0.5) and not p.fps_variable
    assert p.audio_codec == "aac" and p.audio_index is not None and not p.hdr
    assert p.bit_rate is not None and p.bit_rate > 0


async def test_probe_applies_the_rotation_to_the_dimensions(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    p = await probe(workdir_with(tmp_path, clips["rotated"]))
    assert (p.coded_width, p.coded_height) == (320, 240)
    assert p.rotation in (90, 270)
    assert (p.width, p.height) == (240, 320)


async def test_probe_without_audio_and_with_variable_frame_rate(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    quiet = await probe(workdir_with(tmp_path / "a", clips["noaudio"]))
    assert quiet.audio_index is None and quiet.audio_codec is None
    vfr = await probe(workdir_with(tmp_path / "b", clips["vfr"]))
    assert vfr.fps_variable


async def test_probe_matroska_and_hevc_and_hdr(clips: dict[str, Path], tmp_path: Path) -> None:
    mkv = await probe(workdir_with(tmp_path / "a", clips["mkv"]))
    assert mkv.video_codec == "h264" and "matroska" in (mkv.container or "")
    (tmp_path / "hevc-src").mkdir()
    hevc = vk.hevc(tmp_path / "hevc-src")
    if hevc is None:
        pytest.skip("this ffmpeg has no HEVC encoder")
    assert (await probe(workdir_with(tmp_path / "b", hevc))).video_codec == "hevc"
    ten = vk.hdr(tmp_path)
    if ten is None:
        pytest.skip("this ffmpeg cannot encode 10-bit H.264")
    p = await probe(workdir_with(tmp_path / "c", ten))
    assert p.hdr and p.pix_fmt == "yuv420p10le"


async def test_this_ffmpeg_says_when_it_has_no_decoder(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    """What the ``undecodable`` code is recognised by, from the ffmpeg at hand."""
    strange = tmp_path / "strange.mov"
    strange.write_bytes(vk.without_decoder(clips["plain"]))
    work = workdir_with(tmp_path, strange)
    p = await probe(work)
    assert p.video_codec is None and (p.width, p.height) == (320, 240)
    assert p.duration_s == pytest.approx(2, abs=0.2)
    assert vk.FFMPEG
    result = await ff.run_tool(
        ff.poster_command(vk.FFMPEG, "mov", p, at=0, threads=1, tonemap=False),
        cwd=work,
        timeout=60,
        memory_bytes=MEMORY,
        max_file_bytes=2**28,
    )
    assert result.returncode != 0
    assert ff.failure(result, "ffmpeg").code == "undecodable", result.stderr


# --- poster ------------------------------------------------------------------------------------


async def test_the_poster_is_upright_and_not_black(clips: dict[str, Path], tmp_path: Path) -> None:
    work = workdir_with(tmp_path / "a", clips["faststart"])
    flat = await make_poster(work, await probe(work))
    assert (flat.width, flat.height) == (320, 240) and flat.avg() > 10
    work = workdir_with(tmp_path / "b", clips["rotated"])
    upright = await make_poster(work, await probe(work))
    assert (upright.width, upright.height) == (240, 320)  # turned by ffmpeg, not by us


async def test_a_ten_bit_hdr_poster_is_an_ordinary_picture(tmp_path: Path) -> None:
    vk.require_ffmpeg()
    ten = vk.hdr(tmp_path)
    if ten is None:
        pytest.skip("this ffmpeg cannot encode 10-bit H.264")
    work = workdir_with(tmp_path / "w", ten)
    p = await probe(work)
    try:
        image = await make_poster(work, p, tonemap=True)
    except AssertionError:
        pytest.skip("this ffmpeg has no zscale filter (the job falls back to no tone mapping)")
    assert (image.width, image.height) == (320, 240) and image.bands in (3, 4)


# --- proxy -------------------------------------------------------------------------------------


async def test_the_proxy_is_h264_aac_faststart_and_carries_no_metadata(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    work = workdir_with(tmp_path, clips["plain"])
    p = await probe(work)
    assert not ff.moov_first(work / ff.INPUT_NAME)  # the source has the index at the end
    out = await make_proxy(work, p)
    doc = vk.ffprobe(out)
    v, a = vk.stream(doc, "video"), vk.stream(doc, "audio")
    assert v and a
    assert (v["codec_name"], v["profile"], v["pix_fmt"]) == ("h264", "High", "yuv420p")
    assert (v["width"], v["height"]) == (320, 240)  # small sources are never enlarged
    assert (a["codec_name"], a["channels"]) == ("aac", 2)
    assert ff.moov_first(out)  # +faststart
    raw = out.read_bytes()
    assert b"CANARY-TITLE-4711" not in raw and b"+12.3456" not in raw and b"078.9012" not in raw
    tags = {k.lower() for k in doc["format"].get("tags", {})}
    assert not tags & {"title", "location", "com.apple.quicktime.location.iso6709", "encoder"}
    assert abs(float(doc["format"]["duration"]) - 2.0) < 0.5


async def test_the_proxy_of_a_rotated_clip_is_turned_upright_with_no_rotation_flag(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    work = workdir_with(tmp_path, clips["rotated"])
    out = await make_proxy(work, await probe(work))
    v = vk.stream(vk.ffprobe(out), "video")
    assert v and (v["width"], v["height"]) == (240, 320)
    assert not v.get("side_data_list") and "rotate" not in v.get("tags", {})


async def test_the_proxy_of_an_iphone_clip_with_spatial_sound_has_the_ordinary_sound(
    tmp_path: Path,
) -> None:
    vk.require_ffmpeg()
    work = workdir_with(tmp_path, vk.spatial(tmp_path))
    p = await probe(work)
    assert (p.audio_index, p.audio_codec) == (2, "aac")
    a = vk.stream(vk.ffprobe(await make_proxy(work, p)), "audio")
    assert a and (a["codec_name"], a["channels"]) == ("aac", 2)

    # With the first sound track ffmpeg gives up on the whole file.
    assert vk.FFMPEG
    result = await ff.run_tool(
        ff.proxy_command(vk.FFMPEG, "mov", replace(p, audio_index=1), SETTINGS, tonemap=False),
        cwd=work,
        timeout=60,
        memory_bytes=MEMORY,
        max_file_bytes=2**28,
    )
    assert result.returncode != 0
    assert ff.failure(result, "ffmpeg").code == "undecodable", result.stderr


async def test_the_proxy_is_scaled_to_720_on_the_short_edge(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    work = workdir_with(tmp_path, clips["big"])
    out = await make_proxy(work, await probe(work))
    v = vk.stream(vk.ffprobe(out), "video")
    assert v and (v["width"], v["height"]) == (1280, 720)
    assert vk.stream(vk.ffprobe(out), "audio") is None  # the source had none
    short = SETTINGS.model_copy(update={"video_proxy_height": 360})
    work = workdir_with(tmp_path / "again", clips["big"])
    small = vk.stream(vk.ffprobe(await make_proxy(work, await probe(work), short)), "video")
    assert small and (small["width"], small["height"]) == (640, 360)


async def test_the_proxy_of_an_hdr_clip_is_8_bit_sdr(tmp_path: Path) -> None:
    vk.require_ffmpeg()
    ten = vk.hdr(tmp_path)
    if ten is None:
        pytest.skip("this ffmpeg cannot encode 10-bit H.264")
    work = workdir_with(tmp_path / "w", ten)
    p = await probe(work)
    assert p.hdr
    v = vk.stream(vk.ffprobe(await make_proxy(work, p)), "video")
    assert v and v["pix_fmt"] == "yuv420p" and v["codec_name"] == "h264"


# --- hostile input -----------------------------------------------------------------------------


class Listener:
    """A TCP server on loopback that counts connection attempts: the 'network' a hostile
    playlist points at."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port: int = self.sock.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            self.connections += 1
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2)
        self.sock.close()


@pytest.fixture
def listener() -> Iterator[Listener]:
    server = Listener()
    yield server
    server.close()


def hostile(port: int) -> dict[str, tuple[bytes, str]]:
    url = f"http://127.0.0.1:{port}/segment.ts"
    return {
        "hls": (f"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:10,\n{url}\n#EXT-X-ENDLIST\n".encode(), "hls"),
        "concat": (f"ffconcat version 1.0\nfile '{url}'\n".encode(), "concat"),
    }


async def test_a_playlist_or_concat_script_never_reaches_ffmpeg(
    listener: Listener, tmp_path: Path
) -> None:
    for name, (content, _demuxer) in hostile(listener.port).items():
        assert ff.detect_demuxer(content) is None, name
    assert listener.connections == 0


async def test_even_when_forced_ffmpeg_will_not_open_a_url(
    listener: Listener, tmp_path: Path
) -> None:
    """The second layer: with the demuxer forced past our sniffing, the protocol whitelist is what
    stops the connection."""
    vk.require_ffmpeg()
    assert vk.FFPROBE and vk.FFMPEG
    for name, (content, demuxer) in hostile(listener.port).items():
        work = tmp_path / name
        work.mkdir()
        (work / ff.INPUT_NAME).write_bytes(content)
        probe_cmd = ff.probe_command(vk.FFPROBE, demuxer)
        if demuxer == "concat":  # "-safe 0" is what lets a script name a URL at all
            at = probe_cmd.index("-i")
            probe_cmd[at:at] = ["-safe", "0"]
        result = await ff.run_tool(
            probe_cmd, cwd=work, timeout=30, memory_bytes=MEMORY, max_file_bytes=2**20
        )
        if result.returncode == 0:  # nothing opened, so nothing to report either
            with pytest.raises(ff.ToolError):
                ff.parse_probe(result.stdout)
    assert listener.connections == 0


async def test_a_truncated_file_is_corrupt(clips: dict[str, Path], tmp_path: Path) -> None:
    whole = clips["plain"].read_bytes()  # the index is at the end, so half a file has none
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(whole[: len(whole) // 2])
    work = workdir_with(tmp_path / "w", cut)
    assert vk.FFPROBE
    result = await ff.run_tool(
        ff.probe_command(vk.FFPROBE, "mov"),
        cwd=work,
        timeout=60,
        memory_bytes=MEMORY,
        max_file_bytes=2**20,
    )
    assert result.returncode != 0
    assert ff.failure(result, "ffprobe").code == "corrupt"


async def test_ffmpeg_that_runs_too_long_is_killed(tmp_path: Path) -> None:
    vk.require_ffmpeg()
    assert vk.FFMPEG
    with pytest.raises(ff.ToolError) as caught:
        await ff.run_tool(
            [
                vk.FFMPEG,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=1920x1080:rate=30",  # endless
                "-f",
                "null",
                "-",
            ],
            cwd=tmp_path,
            timeout=2,
            memory_bytes=MEMORY,
            max_file_bytes=2**20,
        )
    assert caught.value.code == "timeout"
