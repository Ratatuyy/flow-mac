"""Synthetic sources only. No access to the user's library."""
import shutil
import subprocess
import time

import pytest

from flow import strip_decode as strip


def test_adaptive_grid_is_bounded():
    assert strip.targets(1) == [0, 0.25, 0.5, 0.75]
    assert len(strip.targets(60)) == 240
    assert strip.targets(61)[:3] == [0, 0.5, 1]
    assert len(strip.targets(300)) == 600
    for seconds in (301, 7200, 86400):
        grid = strip.targets(seconds)
        assert len(grid) == 600
        assert grid[-1] == pytest.approx(seconds * 599 / 600)
    for invalid in (float("nan"), float("inf"), 0, -1):
        assert not strip.targets(invalid)


def movie(tmp_path, source, gop):
    if not (ffmpeg := shutil.which("ffmpeg")) or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg is optional")
    path = tmp_path / "test movie.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", source, "-threads", "1",
                    "-c:v", "mpeg4", "-g", str(gop), str(path)], check=True, timeout=15)
    return path


def test_real_pts_jpegs_resume_and_early_cancellation(tmp_path):
    path = movie(tmp_path, "testsrc2=s=320x180:r=15:d=2", 15)
    assert strip.duration(path, lambda: False) == pytest.approx(2)
    frames = list(strip.iter_frames(path, 2, lambda: False))
    assert [at for at, _ in frames] == pytest.approx([0, .267, .533, .8, 1, 1.267, 1.533, 1.8], abs=.001)
    assert all(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9") for _, data in frames)
    assert frames[0][1] != frames[-1][1]
    dims = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                                    "-of", "csv=p=0", "-i", "pipe:0"], input=frames[0][1], timeout=5)
    width, height = map(int, dims.split(b","))
    assert 0 < width <= 240 and 0 < height <= 136
    assert list(strip.iter_frames(path, 2, lambda: False, start=.801)) == frames[4:]
    cancelled = False
    process = strip.iter_frames(path, 2, lambda: cancelled)
    assert next(process) == frames[0]
    cancelled = True
    assert not list(process)
    link = tmp_path / "link.mp4"
    link.symlink_to(path)
    assert not strip.duration(link, lambda: False)
    assert not list(strip.iter_frames(link, 2, lambda: False))


@pytest.mark.parametrize("gop", [8, 60])
def test_long_movies_use_keyframes_but_repair_sparse_regions(tmp_path, gop):
    path = movie(tmp_path, "color=blue:s=80x48:r=2:d=1200", gop)
    frames = [at for at, _ in strip.iter_frames(path, 1200, lambda: False)]
    assert frames[0] == 0 and frames[-1] >= 1196
    assert 300 <= len(frames) <= 600
    assert all(0 < b - a <= 4 for a, b in zip(frames, frames[1:], strict=False))
    if gop == 8:
        assert frames == list(range(0, 1200, 4))


def test_unavailable_tools_or_invalid_data_are_optional(tmp_path, monkeypatch):
    path = tmp_path / "invalid.mp4"
    path.write_bytes(b"not media")
    assert strip.duration(path, lambda: False) == 0
    assert not list(strip.iter_frames(path, 1, lambda: False))

    def missing(name):
        raise RuntimeError("missing")

    monkeypatch.setattr(strip, "tool", missing)
    assert strip.duration(path, lambda: False) == 0
    assert not list(strip.iter_frames(path, 1, lambda: False))


def test_silent_decoder_is_reaped_when_foreground_work_starts(tmp_path, monkeypatch):
    decoder = tmp_path / "decoder"
    decoder.write_text("#!/bin/sh\nexec /bin/sleep 10\n")
    decoder.chmod(0o700)
    monkeypatch.setattr(strip, "tool", lambda name: str(decoder))
    children = []
    spawn = subprocess.Popen

    def observe(args, **kwargs):
        assert args[:3] == ["/usr/bin/nice", "-n", "15"]
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        assert args[args.index("-i") + 1] == "/dev/fd/0"
        child = spawn(args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", observe)
    started = time.monotonic()
    assert not list(strip.iter_frames(decoder, 30, lambda: time.monotonic() > started + .12))
    assert time.monotonic() - started < 2
    assert len(children) == 1 and children[0].poll() is not None
