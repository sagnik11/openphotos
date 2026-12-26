"""The parts of the video pipeline that need no ffmpeg: probe parsing, input sniffing, the proxy
decision, the command lines, the tool runner (with Python as the "tool") and the scratch space."""

import json
import os
import struct
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from openphotos.config import Settings
from openphotos.jobs import scratch
from openphotos.media import ffmpeg as ff

pytestmark = pytest.mark.anyio

SETTINGS = Settings(log_format="console")


def box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


FTYP = box(b"ftyp", b"isom" + b"\x00" * 4 + b"isomiso2avc1mp41")


def video_stream(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "index": 0,
        "codec_type": "video",
        "codec_name": "h264",
        "profile": "High",
        "width": 1920,
        "height": 1080,
        "pix_fmt": "yuv420p",
        "avg_frame_rate": "30000/1001",
        "r_frame_rate": "30000/1001",
    }
    return {**base, **over}


def doc(*streams: dict[str, Any], **fmt: Any) -> bytes:
    fmt = {
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": "12.5",
        "bit_rate": "4000000",
        **fmt,
    }
    return json.dumps({"streams": list(streams), "format": fmt}).encode()


AUDIO = {"index": 1, "codec_type": "audio", "codec_name": "aac"}


# --- parse_probe -------------------------------------------------------------------------------


def test_probe_reads_the_facts() -> None:
    p = ff.parse_probe(doc(video_stream(), AUDIO))
    assert (p.video_codec, p.video_profile, p.pix_fmt) == ("h264", "High", "yuv420p")
    assert (p.width, p.height, p.rotation) == (1920, 1080, 0)
    assert p.duration_ms == 12500 and p.bit_rate == 4_000_000
    assert p.fps == pytest.approx(29.97, abs=0.01) and not p.fps_variable
    assert (p.audio_index, p.audio_codec) == (1, "aac") and not p.hdr


@pytest.mark.parametrize(
    ("side", "tag", "clockwise"),
    [
        ([{"side_data_type": "Display Matrix", "rotation": -90}], None, 90),  # ffprobe: ccw
        ([{"side_data_type": "Display Matrix", "rotation": 90}], None, 270),
        ([{"side_data_type": "Display Matrix", "rotation": 180}], None, 180),
        ([{"side_data_type": "Display Matrix", "rotation": -270.0}], None, 270),
        (None, "90", 90),  # the old rotate tag is clockwise
        (None, "270", 270),
        (None, None, 0),
    ],
)
def test_rotation_swaps_the_dimensions(side: Any, tag: Any, clockwise: int) -> None:
    extra: dict[str, Any] = {}
    if side:
        extra["side_data_list"] = side
    if tag:
        extra["tags"] = {"rotate": tag}
    p = ff.parse_probe(doc(video_stream(width=1920, height=1080, **extra)))
    assert p.rotation == clockwise
    assert (p.width, p.height) == ((1080, 1920) if clockwise in (90, 270) else (1920, 1080))


def test_hdr_is_the_transfer_curve_or_hdr_side_data() -> None:
    assert ff.parse_probe(doc(video_stream(color_transfer="smpte2084"))).hdr
    assert ff.parse_probe(doc(video_stream(color_transfer="arib-std-b67"))).hdr
    assert ff.parse_probe(
        doc(video_stream(side_data_list=[{"side_data_type": "Mastering display metadata"}]))
    ).hdr
    assert not ff.parse_probe(doc(video_stream(color_transfer="bt709"))).hdr


def test_variable_frame_rate_is_avg_against_real() -> None:
    vfr = video_stream(avg_frame_rate="13000/1000", r_frame_rate="30/1")
    assert ff.parse_probe(doc(vfr)).fps_variable
    assert not ff.parse_probe(
        doc(video_stream(avg_frame_rate="2997/100", r_frame_rate="30/1"))
    ).fps_variable


def test_probe_skips_cover_art_and_takes_the_first_real_video_stream() -> None:
    cover = video_stream(index=0, disposition={"attached_pic": 1}, codec_name="mjpeg")
    p = ff.parse_probe(doc(cover, video_stream(index=1), {**AUDIO, "index": 2}))
    assert (p.video_index, p.video_codec, p.audio_index) == (1, "h264", 2)


@pytest.mark.parametrize(
    "spatial",
    [
        {"codec_tag_string": "apac"},  # an ffprobe that does not know it gives no name
        {"codec_name": "apac"},
        {"codec_name": "unknown"},
        {"codec_name": "none"},
    ],
)
def test_sound_that_nothing_here_can_decode_is_passed_over(spatial: dict[str, Any]) -> None:
    first = {"index": 1, "codec_type": "audio", **spatial}
    p = ff.parse_probe(doc(video_stream(), first, {**AUDIO, "index": 2}))
    assert (p.audio_index, p.audio_codec) == (2, "aac")
    alone = ff.parse_probe(doc(video_stream(), first))
    assert alone.audio_index is None and alone.audio_codec is None


def test_no_audio_and_missing_fields() -> None:
    p = ff.parse_probe(doc(video_stream(), duration=None, bit_rate=None))
    assert p.audio_index is None and p.duration_s is None and p.bit_rate is None
    sparse = ff.parse_probe(
        json.dumps({"streams": [{"codec_type": "video", "width": 8, "height": 8}]}).encode()
    )
    assert sparse.video_codec is None and sparse.fps is None and sparse.container is None


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"[]",
        b"null",
        json.dumps({"streams": []}).encode(),
        json.dumps({"streams": "x", "format": 3}).encode(),
        doc(AUDIO),  # audio only
        doc(video_stream(width=0, height=0)),
        doc(video_stream(width=10**9, height=10**9)),
        doc(video_stream(width="wide", height=[1])),
    ],
)
def test_hostile_or_broken_probe_output_is_corrupt(raw: bytes) -> None:
    with pytest.raises(ff.ToolError) as caught:
        ff.parse_probe(raw)
    assert caught.value.code == "corrupt"


def test_nonsense_numbers_do_not_crash_the_parser() -> None:
    p = ff.parse_probe(
        doc(
            video_stream(avg_frame_rate="1e999/0", r_frame_rate="0/0", index="x"),
            duration="NaN",
            bit_rate="-5",
        )
    )
    assert p.fps is None and p.duration_s is None and p.bit_rate is None and p.video_index == 0
    assert ff.parse_probe(doc(video_stream(), duration="1e30")).duration_s is None


# --- sniffing ----------------------------------------------------------------------------------


TS = b"".join(b"\x47" + bytes(187) for _ in range(4))
M2TS = b"".join(bytes(4) + b"\x47" + bytes(187) for _ in range(4))


@pytest.mark.parametrize(
    ("head", "demuxer"),
    [
        (FTYP + box(b"moov"), "mov"),
        (box(b"free") + b"\x00" * 16, "mov"),
        (b"\x1a\x45\xdf\xa3" + bytes(64), "matroska"),
        (b"RIFF\x10\x00\x00\x00AVI LIST" + bytes(32), "avi"),
        (TS, "mpegts"),
        (M2TS, "mpegts"),
    ],
)
def test_the_allowed_containers_are_recognised(head: bytes, demuxer: str) -> None:
    assert ff.detect_demuxer(head) == demuxer
    assert demuxer in ff.DEMUXERS


MPEG_PS = b"\x00\x00\x01\xba\x44" + bytes(64)
MXF = bytes.fromhex("060e2b34020501010d01020101020400") + bytes(64)


def test_mpeg_and_mxf_are_opened_only_under_their_own_name() -> None:
    assert ff.detect_demuxer(MPEG_PS, "video/mpeg") == "mpeg"
    assert ff.detect_demuxer(MXF, "video/mxf") == "mxf"
    assert ff.detect_demuxer(TS, "video/mpeg") == "mpegts"  # an .mpg may be a transport stream
    for mime in (None, "video/mp4", "video/quicktime", "video/mp2t", "video/x-matroska"):
        assert ff.detect_demuxer(MPEG_PS, mime) is None
        assert ff.detect_demuxer(MXF, mime) is None
    assert ff.detect_demuxer(MXF, "video/mpeg") is None
    assert ff.detect_demuxer(b"#EXTM3U\n", "video/mxf") is None
    assert ff.detect_demuxer(bytes(4) + b"RED2" + bytes(64), "video/x-r3d") is None


def test_a_codec_ffmpeg_does_not_know_is_none() -> None:
    unnamed = video_stream()
    del unnamed["codec_name"]
    for stream in (unnamed, video_stream(codec_name="unknown"), video_stream(codec_name="none")):
        p = ff.parse_probe(doc(stream))
        assert p.video_codec is None and (p.width, p.height) == (1920, 1080)


@pytest.mark.parametrize(
    "head",
    [
        b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:10,\nhttp://127.0.0.1:9/seg.ts\n",  # HLS
        b"ffconcat version 1.0\nfile 'http://127.0.0.1:9/a.mp4'\n",  # concat script
        b"<MPD xmlns='urn:mpeg:dash:schema:mpd:2011'></MPD>",  # DASH
        b"v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\nm=video 5004 RTP/AVP 96\r\n",  # SDP
        b"<html><body>hi</body></html>",
        b"RIFF\x10\x00\x00\x00WAVEfmt ",
        b"\x47" + bytes(300),  # one stray 0x47 is not a transport stream
        b"",
        b"\x00" * 4096,
    ],
)
def test_anything_else_never_reaches_ffmpeg(head: bytes) -> None:
    assert ff.detect_demuxer(head) is None


def test_major_brand() -> None:
    assert ff.major_brand(FTYP) == "isom"
    assert ff.major_brand(box(b"free") + bytes(16)) is None


def test_moov_first(tmp_path: Path) -> None:
    mdat = box(b"mdat", bytes(100))
    front, back = tmp_path / "front.mp4", tmp_path / "back.mp4"
    front.write_bytes(FTYP + box(b"moov", bytes(50)) + mdat)
    back.write_bytes(FTYP + box(b"free") + mdat + box(b"moov", bytes(50)))
    assert ff.moov_first(front) and not ff.moov_first(back)
    big = tmp_path / "big.mp4"  # a 64-bit size field
    big.write_bytes(FTYP + struct.pack(">I4sQ", 1, b"free", 16 + 8) + bytes(8) + box(b"moov"))
    assert ff.moov_first(big)
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"\x00" * 100)
    assert not ff.moov_first(junk) and not ff.moov_first(tmp_path / "missing")
    loop = tmp_path / "loop.mp4"  # a box that claims to be 0 bytes long cannot make us spin
    loop.write_bytes(FTYP + struct.pack(">I4s", 3, b"free") + bytes(40))
    assert not ff.moov_first(loop)


# --- the proxy decision ------------------------------------------------------------------------


def parsed(**over: Any) -> ff.Probe:
    audio = over.pop("audio", AUDIO)
    streams = [video_stream(**over)] + ([audio] if audio else [])
    return ff.parse_probe(doc(*streams, bit_rate=over.pop("bit_rate_total", "3000000")))


def plan(p: ff.Probe, **kw: Any) -> ff.ProxyPlan:
    args: dict[str, Any] = {"brand": "isom", "size": 50_000_000, "faststart": True}
    args["settings"] = kw.pop("settings", SETTINGS)
    return ff.plan_proxy(p, **{**args, **kw})


def test_a_browser_friendly_mp4_is_served_as_it_is() -> None:
    assert plan(parsed()) == ff.ProxyPlan("direct", "browser_playable")
    assert plan(parsed(audio=None)).status == "direct"
    assert plan(parsed(profile="Constrained Baseline")).status == "direct"
    assert plan(parsed(), brand="mp42").status == "direct"


@pytest.mark.parametrize(
    "case",
    [
        {"p": {"codec_name": "hevc"}},
        {"p": {"profile": "High 10", "pix_fmt": "yuv420p10le"}},
        {"p": {"pix_fmt": "yuv444p"}},
        {"p": {"color_transfer": "smpte2084"}},  # HDR
        {"p": {"width": 3840, "height": 2160}},  # over 1920 px
        {"p": {"audio": {**AUDIO, "codec_name": "ac3"}}},
        {"p": {"bit_rate_total": "20000000"}},  # over the bitrate threshold
        {"kw": {"brand": "qt  "}},  # QuickTime
        {"kw": {"faststart": False}},  # index at the end
        {"kw": {"size": 5 * 1024**3}},
    ],
)
def test_anything_else_gets_a_proxy(case: dict[str, Any]) -> None:
    assert plan(parsed(**case.get("p", {})), **case.get("kw", {})) == ff.ProxyPlan("transcode")


def test_switch_off_and_duration_limit_leave_the_original() -> None:
    hevc = parsed(codec_name="hevc")
    assert plan(hevc, settings=SETTINGS.model_copy(update={"video_proxy": "off"})) == ff.ProxyPlan(
        "off", "disabled"
    )
    limit = SETTINGS.model_copy(update={"video_max_duration_seconds": 10})
    assert plan(hevc, settings=limit) == ff.ProxyPlan("skipped", "duration")
    # a video that already plays is never "skipped", whatever its length
    assert plan(parsed(), settings=limit).status == "direct"


def test_bitrate_is_worked_out_from_size_when_the_container_has_none() -> None:
    p = ff.parse_probe(doc(video_stream(), AUDIO, bit_rate=None, duration="100"))
    assert plan(p, size=10_000_000).status == "direct"  # 0.8 Mbit/s
    assert plan(p, size=500_000_000).status == "transcode"  # 40 Mbit/s


# --- command lines -----------------------------------------------------------------------------


def test_the_commands_confine_ffmpeg() -> None:
    p = parsed()
    cmds = [
        ff.probe_command("ffprobe", "mov"),
        ff.poster_command("ffmpeg", "mov", p, at=1.0, threads=2, tonemap=False),
        ff.proxy_command("ffmpeg", "mov", p, SETTINGS, tonemap=False),
    ]
    for cmd in cmds:
        assert all(isinstance(a, str) for a in cmd)  # an argument list, never a shell string
        i = cmd.index("-protocol_whitelist")
        assert cmd[i + 1] == "file,pipe"
        assert cmd[cmd.index("-f") + 1] == "mov"  # the demuxer is forced, not guessed
        assert cmd[cmd.index("-i") + 1] == "file:input"
        assert not any("://" in a for a in cmd)
    for cmd in cmds[1:]:
        assert "-nostdin" in cmd and cmd[cmd.index("-v") + 1] == "error"


def test_the_proxy_command() -> None:
    p = parsed(width=3840, height=2160)
    cmd = ff.proxy_command("ffmpeg", "mov", p, SETTINGS, tonemap=False)
    joined = " ".join(cmd)
    assert "-c:v libx264" in joined and "-profile:v high" in joined and "-pix_fmt yuv420p" in joined
    assert "-crf 23" in joined and "-maxrate 4000k" in joined and "-movflags +faststart" in joined
    assert "-c:a aac" in joined and "-map_metadata -1" in joined and "-map_chapters -1" in joined
    assert "trunc(min(720,iw)/2)*2" in joined and "trunc(min(720,ih)/2)*2" in joined
    assert "zscale" not in joined and cmd[-1] == "proxy.mp4"
    assert "zscale" in " ".join(ff.proxy_command("ffmpeg", "mov", p, SETTINGS, tonemap=True))
    big = SETTINGS.model_copy(update={"video_proxy_height": 1080})
    assert "-maxrate 8000k" in " ".join(ff.proxy_command("ffmpeg", "mov", p, big, tonemap=False))
    silent = " ".join(
        ff.proxy_command("ffmpeg", "mov", parsed(audio=None), SETTINGS, tonemap=False)
    )
    assert "-c:a" not in silent and silent.count("-map ") == 1


def test_poster_time_and_limits() -> None:
    assert ff.poster_time(parsed()) == pytest.approx(1.25)
    short = ff.parse_probe(doc(video_stream(), duration="0.5"))
    assert ff.poster_time(short) == 0.0
    assert ff.poster_time(ff.parse_probe(doc(video_stream(), duration=None))) == 0.0
    assert ff.transcode_timeout(parsed(), SETTINGS) == pytest.approx(120 + 12.5 * 3)
    assert ff.proxy_size_cap(parsed(), SETTINGS) > 12.5 * 4000 * 1000 / 8


def test_failures_have_stable_codes() -> None:
    def code(rc: int, err: str) -> str:
        return ff.failure(ff.ToolResult(rc, b"", err), "ffmpeg").code

    assert code(1, "moov atom not found") == "corrupt"
    assert code(1, "Invalid data found when processing input") == "corrupt"
    assert code(-9, "") == "crashed"
    assert code(-11, "") == "crashed"
    assert code(-6, "std::bad_alloc: Cannot allocate memory") == "memory"
    assert code(1, "Unknown encoder 'libx264'") == "unavailable"
    assert code(1, "something odd") == "failed"
    for text in (
        "Decoding requested, but no decoder found for: none\nError: Invalid argument",
        "Decoder (codec none) not found for input stream #0:0",
        "Error while decoding: Not yet implemented in FFmpeg, patches welcome",
    ):
        assert code(1, text) == "undecodable"


# --- the tool runner ---------------------------------------------------------------------------


def same_dir(a: str | Path, b: str | Path) -> bool:
    return os.path.samefile(a, b)


def py(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


async def test_run_tool_captures_output_and_hides_the_server_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENPHOTOS_DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    result = await ff.run_tool(
        py(
            "import os,sys,json; print(json.dumps(sorted(os.environ)));"
            " print(os.getcwd(), file=sys.stderr)"
        ),
        cwd=tmp_path,
        timeout=30,
        memory_bytes=2**31,
        max_file_bytes=2**20,
    )
    assert result.returncode == 0
    names = json.loads(result.stdout)
    assert "OPENPHOTOS_DATABASE_URL" not in names and "HTTPS_PROXY" not in names
    assert same_dir(result.stderr, tmp_path)


async def test_run_tool_gives_the_tool_no_stdin(tmp_path: Path) -> None:
    result = await ff.run_tool(
        py("import sys; print(repr(sys.stdin.read()))"),
        cwd=tmp_path,
        timeout=30,
        memory_bytes=2**31,
        max_file_bytes=2**20,
    )
    assert result.stdout.strip() == b"''"


async def test_a_tool_that_overruns_its_deadline_is_killed(tmp_path: Path) -> None:
    marker = tmp_path / "alive"
    child = f"import time,pathlib;time.sleep(4);pathlib.Path({str(marker)!r}).write_text('x')"
    code = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c',{child!r}]);time.sleep(60)"
    )
    started = time.monotonic()
    with pytest.raises(ff.ToolError) as caught:
        await ff.run_tool(
            py(code), cwd=tmp_path, timeout=1.5, memory_bytes=2**31, max_file_bytes=2**20
        )
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 15
    if os.name == "posix":  # the whole process group went, so the grandchild never wrote
        await anyio.sleep(5)
        assert not await anyio.Path(marker).exists()


async def test_output_over_the_cap_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ff.ToolError, match="too much output"):
        await ff.run_tool(
            py("print('x' * 100000)"),
            cwd=tmp_path,
            timeout=30,
            memory_bytes=2**31,
            max_file_bytes=2**20,
            stdout_cap=1000,
        )


async def test_progress_lines_reach_the_callback(tmp_path: Path) -> None:
    seen: list[str] = []
    await ff.run_tool(
        py("print('out_time_us=1000000'); print('progress=end')"),
        cwd=tmp_path,
        timeout=30,
        memory_bytes=2**31,
        max_file_bytes=2**20,
        on_stdout_line=seen.append,
    )
    assert seen == ["out_time_us=1000000", "progress=end"]


@pytest.mark.skipif(os.name != "posix", reason="resource limits are applied on POSIX systems")
async def test_the_launcher_limits_file_size_and_memory(tmp_path: Path) -> None:
    big = await ff.run_tool(
        py(f"open({str(tmp_path / 'out.bin')!r}, 'wb').write(bytes(5_000_000))"),
        cwd=tmp_path,
        timeout=30,
        memory_bytes=2**31,
        max_file_bytes=1_000_000,
    )
    assert big.returncode != 0  # SIGXFSZ
    hog = await ff.run_tool(
        py("x = bytearray(3 * 1024**3)"),
        cwd=tmp_path,
        timeout=30,
        memory_bytes=1024**3,
        max_file_bytes=2**20,
    )
    assert hog.returncode != 0 and "MemoryError" in hog.stderr


async def test_a_missing_tool_is_reported_as_unavailable() -> None:
    with pytest.raises(ff.ToolError) as caught:
        ff.find_tool("definitely-not-a-real-ffmpeg")
    assert caught.value.code == "unavailable"


# --- scratch space -----------------------------------------------------------------------------


def settings_for(root: Path) -> Settings:
    return Settings(log_format="console", scratch_dir=root)


def test_a_job_directory_is_private_and_removed(tmp_path: Path) -> None:
    root = tmp_path / "scratch"
    with scratch.job_directory(settings_for(root), need_bytes=1024) as d:
        (d / "input").write_bytes(b"plaintext")
        assert d.parent == root and d.name.startswith("job-")
        if os.name == "posix":
            assert d.stat().st_mode & 0o777 == 0o700
    assert list(root.iterdir()) == []


def test_a_job_directory_is_removed_when_the_job_fails(tmp_path: Path) -> None:
    root = tmp_path / "scratch"
    with pytest.raises(RuntimeError), scratch.job_directory(settings_for(root), need_bytes=1) as d:
        (d / "input").write_bytes(b"plaintext")
        raise RuntimeError("boom")
    assert list(root.iterdir()) == []


def test_not_enough_free_space_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    with (
        pytest.raises(scratch.ScratchFull, match="MiB free"),
        scratch.job_directory(settings_for(tmp_path), need_bytes=1 << 60),
    ):
        pytest.fail("must not get here")
    assert list(tmp_path.iterdir()) == []


def _disk(monkeypatch: pytest.MonkeyPatch, free: list[int], total: int = 16 * 1024**3) -> None:
    monkeypatch.setattr(
        scratch.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=total, used=total - free[0], free=free[0]),
    )


def test_jobs_that_run_together_cannot_promise_the_same_space_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gib = 1024**3
    settings, free = settings_for(tmp_path), [12 * gib]
    _disk(monkeypatch, free)
    with scratch.job_directory(settings, need_bytes=8 * gib):
        # Nothing is written yet, so the disk still says 12 GiB free; 8 of them are taken.
        with (
            pytest.raises(scratch.ScratchBusy),  # wait for the other one
            scratch.job_directory(settings, need_bytes=4 * gib),
        ):
            pytest.fail("the two would fill the disk")
        with (
            pytest.raises(scratch.ScratchFull) as never,
            scratch.job_directory(settings, need_bytes=20 * gib),
        ):
            pytest.fail("it does not fit even alone")
        assert not isinstance(never.value, scratch.ScratchBusy)
        with scratch.job_directory(settings, need_bytes=2 * gib):
            pass
    with scratch.job_directory(settings, need_bytes=4 * gib):
        pass


def test_a_relative_scratch_directory_counts_its_jobs_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gib = 1024**3
    monkeypatch.chdir(tmp_path)
    settings = settings_for(Path("scratch"))
    _disk(monkeypatch, [12 * gib])
    with scratch.job_directory(settings, need_bytes=8 * gib) as d:
        assert d.is_absolute()
        with (
            pytest.raises(scratch.ScratchBusy),
            scratch.job_directory(settings, need_bytes=4 * gib),
        ):
            pytest.fail("the two would fill the disk")


def test_capacity_leaves_a_reserve_and_counts_what_running_jobs_give_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mib = 1024**2
    settings, free = settings_for(tmp_path), [100 * mib]
    _disk(monkeypatch, free, total=160 * mib)
    assert scratch.capacity(settings) == 90 * mib  # a sixteenth of a small disk stays free
    with scratch.job_directory(settings, need_bytes=50 * mib) as d:
        (d / "input").write_bytes(b"x" * mib)
        free[0] -= mib
        assert scratch.capacity(settings) == 90 * mib


def test_old_job_directories_left_by_a_crash_are_swept(tmp_path: Path) -> None:
    old, fresh, other = tmp_path / "job-old", tmp_path / "job-new", tmp_path / "keep"
    for d in (old, fresh, other):
        d.mkdir()
        (d / "input").write_bytes(b"x")
    stale = time.time() - scratch.STALE_SECONDS - 60
    os.utime(old, (stale, stale))
    os.utime(other, (stale, stale))
    assert scratch.sweep(tmp_path) == 1
    assert not old.exists() and fresh.exists() and other.exists()  # only job-* directories


async def test_write_stream_makes_a_private_file_and_enforces_the_limit(tmp_path: Path) -> None:
    async def chunks(n: int) -> AsyncIterator[bytes]:
        for _ in range(n):
            yield b"a" * 1000

    target = tmp_path / "input"
    assert await scratch.write_stream(target, chunks(5), limit=10_000) == 5000
    assert target.read_bytes() == b"a" * 5000
    if os.name == "posix":
        assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(OverflowError):
        await scratch.write_stream(tmp_path / "two", chunks(20), limit=10_000)
    assert b"".join([c async for c in scratch.read_file(target, chunk=999)]) == b"a" * 5000


def test_filesystem_kind_is_a_string_everywhere(tmp_path: Path) -> None:
    assert scratch.filesystem_kind(tmp_path) in ("tmpfs", "disk")
    assert scratch.scratch_root(Settings(log_format="console")).name == "openphotos-scratch"
    assert scratch.scratch_root(settings_for(tmp_path)) == tmp_path


def test_the_settings_defaults_and_the_environment_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Settings(log_format="console")
    assert (s.video_proxy, s.video_proxy_height, s.video_proxy_crf) == ("on", 720, 23)
    monkeypatch.setenv("OPENPHOTOS_VIDEO_PROXY", "off")
    assert Settings(log_format="console").video_proxy == "off"
