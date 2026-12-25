"""A trial, not to be merged: a sparse file with only the index and what is needed."""

import asyncio
import subprocess
import time
from pathlib import Path

import clipkit as ck
import numpy as np
import pytest
import videokit as vk
from test_clips import large

from openphotos.media import frames, mp4cut
from openphotos.media.mp4index import read_index

__all__ = ["large"]


def run(*args: object) -> tuple[bytes, float, str]:
    began = time.monotonic()
    done = subprocess.run(
        [str(vk.FFMPEG), "-v", "error", "-nostdin", *map(str, args)],
        capture_output=True,
        timeout=200,
    )  # noqa: E501
    return done.stdout, time.monotonic() - began, done.stderr.decode()[-300:]


def test_sparse(large: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    size = large.stat().st_size

    async def read(offset: int, length: int) -> bytes:
        with large.open("rb") as f:
            f.seek(offset)
            return f.read(length)

    movie = asyncio.run(read_index(read, size))
    df = subprocess.run(["/usr/bin/df", "-T", str(tmp_path)], capture_output=True, text=True)
    lines = ["", df.stdout]
    moov = size - 3_000_000
    for what in ("sheet", "clip"):
        out = tmp_path / f"{what}.mov"
        shots = frames.pick(movie, frames.middles(movie.length, 12), movie.length / 48)
        with out.open("wb") as f:
            f.truncate(size)
            for at, length in ((0, 4096), (moov, 3_000_000)):
                f.seek(at)
                f.write(asyncio.run(read(at, length)))
            if what == "sheet":
                cut, _ = mp4cut.pictures(movie, frames.stretches(movie.video, shots))
            else:
                cut = mp4cut.clip(movie, ck.Fraction(7, 2), ck.Fraction(17, 2), clean=False)
            for at, length in zip(cut.offsets.tolist(), cut.sizes.tolist(), strict=True):
                f.seek(at)
                f.write(asyncio.run(read(at, length)))
        need = int(cut.sizes.sum()) + 3_004_096
        used = out.stat().st_blocks * 512
        lines.append(f"{what}: needs {need / 1e6:.1f} MB, takes {used / 1e6:.1f} MB on disk")
        if what == "sheet":
            total, bad = 0.0, 0
            for shot in shots:
                at = max(0, float(shot.time) - 0.005)  # the first picture not before this
                small = [
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=370:208",
                    "-pix_fmt",
                    "rgb24",
                    "-f",
                    "rawvideo",
                    "-",
                ]  # noqa: E501
                got, took, err = run("-ss", at, "-i", out, *small)
                want, _, _ = run("-ss", at, "-i", large, *small)
                total += took
                same = len(got) == len(want) and np.array_equal(
                    np.frombuffer(got, np.uint8), np.frombuffer(want, np.uint8)
                )
                bad += not same
                if not same or err:
                    lines.append(f"  {at:.2f}: same={same} {len(got)} {err[-150:]!r}")
            lines.append(f"  12 seeks took {total:.1f} s, {bad} pictures differ")
        else:
            cut_out = tmp_path / "out.mov"
            _, took, err = run("-ss", 3.5, "-i", out, "-t", 5, "-c", "copy", cut_out)
            lines.append(f"  copy took {took:.1f} s, {err!r}")
            _, _, err = run("-i", cut_out, "-f", "null", "-")
            lines.append(f"  decoding it: {err!r}")
    with capsys.disabled():
        print("\n".join(lines))
