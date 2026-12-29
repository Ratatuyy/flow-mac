"""Low-priority local preview extraction. No media paths in child arguments or logs."""
from __future__ import annotations

import json
import math
import os
import selectors
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

from .config import tool

_INPUT = ["-v", "quiet", "-threads", "1", "-protocol_whitelist", "file",
          "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts"]
_MAX_JPEG = 128 * 1024
Stop = Callable[[], bool]


def targets(seconds: float) -> list[float]:
    """Times relative to movie start. Cap work even for very long recordings."""
    if not math.isfinite(seconds) or seconds <= 0:
        return []
    step = max(0.25 if seconds <= 60 else 0.5, seconds / 600)
    return [i * step for i in range(min(600, math.ceil(seconds / step)))]


def _output(path: Path, program: str, options: list[str], stop: Stop) -> Iterator[bytes]:
    if stop():
        return
    try:
        executable = tool(program)
    except RuntimeError:
        return
    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    with open(path, "rb", opener=lambda name, mode: os.open(name, mode | flags)) as media:
        if not stat.S_ISREG(os.fstat(media.fileno()).st_mode):
            return
        args = ["/usr/bin/nice", "-n", "15", executable, *_INPUT, *options]
        proc = subprocess.Popen(args, stdin=media, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={k: v for k, v in os.environ.items() if k != "FFREPORT"})
    with proc, selectors.DefaultSelector() as ready:
        try:
            ready.register(proc.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 20
            while not stop() and time.monotonic() < deadline:
                if not ready.select(0.08):
                    continue
                block = os.read(proc.stdout.fileno(), 65536)
                if not block:
                    break
                yield block
                deadline = time.monotonic() + 20
        finally:
            # No output file needs finalizing. Yield the CPU even if the
            # decoder is stuck probing the input or blocked writing to us.
            if proc.poll() is None:
                proc.kill()


def duration(path: Path, stop: Stop) -> float:
    args = ["-select_streams", "V:0", "-show_entries", "stream=codec_type:format=duration",
            "-of", "json", "-i", "/dev/fd/0"]
    try:
        data = bytearray()
        with closing(_output(path, "ffprobe", args, stop)) as output:
            for block in output:
                data.extend(block)
                if len(data) > 8192:
                    return 0.0
        info = json.loads(data)
        if info["streams"][0]["codec_type"] == "video":
            seconds = float(info["format"]["duration"])
            if math.isfinite(seconds) and seconds > 0:
                return seconds
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        pass
    return 0.0


def _packets(blocks: Iterator[bytes]) -> Iterator[tuple[float, bytes]]:
    """The tee muxer flushes a framecrc packet header then its JPEG on the same pipe."""
    data = bytearray()
    size = 0
    for block in blocks:
        data.extend(block)
        while data:
            if not size:
                nl = data.find(b"\n")
                if nl < 0:
                    if len(data) > 1024:
                        return
                    break
                line = data[:nl]
                del data[:nl+1]
                if line.startswith(b"#"):
                    continue
                fields = line.split(b",", 5)
                if len(fields) < 5:
                    return
                pts, size = int(fields[2]), int(fields[4])
                if not 0 < size <= _MAX_JPEG:
                    return
            if len(data) < size:
                break
            jpeg = bytes(data[:size])
            del data[:size]
            if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
                return
            yield pts / 1000, jpeg
            size = 0


def iter_frames(path: Path, seconds: float, stop: Stop, start: float = 0) -> Iterator[tuple[float, bytes]]:
    """Stream real presentation times. Resume at the first target at or after start."""
    times = targets(seconds)
    if not times or not math.isfinite(start) or start >= seconds:
        return
    step = times[1] if len(times) > 1 else seconds
    first = max(0, math.ceil(start / step - 1e-7))
    # Sample before scaling. Keep the first frame in each interval rather
    # than duplicating a previous image through a gap in keyframes.
    vf = (f"select='isnan(prev_selected_t)+gt(floor(t/{step:.9f}),floor(prev_selected_t/{step:.9f}))',"
          "scale=240:136:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear")
    for keys in ([True, False] if seconds > 300 else [False]):
        if first >= len(times) or stop():
            return
        args = ["-nostdin", "-filter_threads", "1", "-copyts", "-start_at_zero",
                *(["-skip_frame", "nokey"] if keys else []), "-ss", f"{times[first]:.6f}", "-i", "/dev/fd/0",
                "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", vf, "-fps_mode", "passthrough",
                "-enc_time_base", "1:1000", "-threads", "1", "-c:v", "mjpeg", "-q:v", "5",
                "-f", "tee", "[f=framecrc:flush_packets=1]pipe:1|[f=image2pipe:flush_packets=1]pipe:1"]
        try:
            with closing(_output(path, "ffmpeg", args, stop)) as output:
                for at, jpeg in _packets(output):
                    if at >= seconds or stop():
                        return
                    if at + 0.0005 < times[first]:
                        continue
                    # Long GOPs would leave large holes. Switch to one
                    # sequential pass starting just after the last good bin.
                    if keys and at - times[first] > 1.5 * step:
                        break
                    yield at, jpeg
                    first = max(first + 1, math.floor((at + 0.0005) / step) + 1)
                    if first >= len(times):
                        return
        except (OSError, ValueError):
            return
        if seconds - times[first] <= 1.5 * step:
            return
