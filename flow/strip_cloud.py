"""Idle thumbnails for a single approved Drive object. No movie files on disk."""
from __future__ import annotations

import json
import math
import os
import re
import select
import selectors
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer

from .config import tool, valid_strip_folder
from .drive_stream import drive_ranges
from .safety import remote
from .strip_decode import _packets, targets
from .watch_frames import FrameIndex, FrameLease, HEADER_SIZE, mp4_header

_MIB = 1024**2
_SEQUENTIAL_LIMIT = 100 * _MIB
_RATE = 4 * _MIB
_MAX_SEEKS = 300
Stop = Callable[[], bool]


class _Request(BaseHTTPRequestHandler):
    """One opaque path. No Watch session, filesystem route, or caller-supplied Drive ID."""

    def log_message(self, *args):
        pass

    def is_set(self):
        # FFmpeg can keep the previous socket open until a seek responds.
        # Yield to that pending connection without two concurrent Drive reads.
        return (self.server.closed.is_set() or self.server.lease is not self.lease
                or time.monotonic() >= self.lease.deadline
                or bool(select.select([self.connection, self.server.socket], [], [], 0)[0]))

    def wait(self, seconds):
        until = time.monotonic() + seconds
        while not self.is_set():
            left = until - time.monotonic()
            if left <= 0:
                return False
            self.server.closed.wait(min(left, .05))
        return True

    def do_GET(self):
        relay = self.server
        lease = self.lease = relay.lease
        if (not lease or self.headers.get("Host") != relay.host or not self.path.startswith("/")
                or not lease.accept(self.path[1:])):
            self.send_error(404)
            return
        span = self.headers.get("Range")
        start, end = 0, lease.size - 1
        if span is not None:
            match = re.fullmatch(r"bytes=([0-9]{1,19})-([0-9]{0,19})", span)
            if not match:
                self.send_error(416)
                return
            start, end = int(match[1]), min(end, int(match[2] or end))
            if start > end:
                self.send_error(416)
                return
        self.send_response(206 if span else 200)
        if span:
            self.send_header("Content-Range", f"bytes {start}-{end}/{lease.size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD" or self.is_set():
            return
        try:
            self._serve(start, end)
        except Exception:
            # Superseded reads and closed sockets are normal after each seek.
            if not self.is_set():
                relay.interrupted = True

    do_HEAD = do_GET

    def _serve(self, start, end):
        relay, lease = self.server, self.lease
        index = relay.index
        cached = index.read(lease.file_id, start, end - start + 1)
        header = mp4_header(cached) if not start else 0
        for offset in range(0, len(cached), 65536):
            if self.is_set():
                return
            count = lease.take(min(65536, len(cached) - offset))
            if not count:
                return
            self.wfile.write(cached[offset:offset + count])
            start += count
        if start > end or (cached and self.wait(.04)):
            return
        if relay.source is None:
            relay.source = drive_ranges(relay.path, relay.info)
            if relay.source is None:
                relay.interrupted = True
                return
            relay.source.preview_client = relay.source.drive.client
        # First try one small range for a keyframe. Only larger frames
        # or the sustained sequential pass need a bigger read-ahead.
        chunk = HEADER_SIZE
        while start <= end and not self.is_set():
            wanted = max(chunk, header - start)
            count = lease.take(min(wanted, end - start + 1, relay.remaining), network=True)
            if not count:
                return
            next_start = start + count
            # Charge the whole HTTP range, including any bytes in flight
            # when the decoder closes its end after seeing a keyframe.
            relay.remaining -= count
            for block in relay.source.iter_range(start, count, self):
                if self.is_set():
                    return
                if not start:
                    header = mp4_header(block)
                index.extend(lease.file_id, start, block, lease.size)
                start += len(block)
                self.wfile.write(block)
                if self.wait(len(block) / _RATE):
                    return
            if start != next_start:
                relay.interrupted = True
                return
            # Only the continuous pass amortizes Drive latency over larger
            # ranges. Reads still yield to cancellation every 64 KiB.
            chunk = 4 * _MIB if relay.continuous else _MIB


class _Relay(HTTPServer):
    """A single reader owns the connection and a bounded header/cue cache."""
    timeout = .05
    source = lease = None
    continuous = False
    interrupted = False

    def __init__(self, path, info):
        super().__init__(("127.0.0.1", 0), _Request)
        self.host = f"127.0.0.1:{self.server_port}"
        self.path, self.info = path, info.copy()
        self.index = FrameIndex()
        self.closed = threading.Event()
        self.remaining = min(info["Size"] + 24 * _MIB, 192 * _MIB)
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(2)
        return sock, addr

    def handle_error(self, request, client_address):
        pass  # Never log local capability URLs or private metadata.

    def _serve(self):
        try:
            while not self.closed.is_set():
                self.handle_request()
        finally:
            self.server_close()
            if self.source is not None:
                self.source.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.closed.set()
        self.thread.join(.1)  # An outstanding Drive read must not hold the queue.

    def output(self, program, args, stop, *, continuous=False):
        if stop():
            return
        lease = FrameLease(self.path, "", self.info["Size"], self.info["ID"])
        lease.deadline = time.monotonic() + (600 if continuous else 30)
        lease.network_budget = self.remaining if continuous else 16 * _MIB
        lease.remaining = lease.network_budget + 16 * _MIB  # Cached probes need no cloud quota.
        self.continuous = continuous
        self.lease = lease
        args = [f"http://{self.host}/{lease.key}" if arg == "@input" else arg for arg in args]
        cmd = ["/usr/bin/nice", "-n", "15", tool(program), "-v", "quiet", "-threads", "1",
               "-protocol_whitelist", "http,tcp", "-format_whitelist",
               "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts",
               "-probesize", "65536", "-analyzeduration", "50000", *args]
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy") and k != "FFREPORT"}
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env) as process, selectors.DefaultSelector() as ready:
            try:
                ready.register(process.stdout, selectors.EVENT_READ)
                idle_timeout = time.monotonic() + 30
                while not stop():
                    if self.interrupted or time.monotonic() >= min(lease.deadline, idle_timeout):
                        raise ConnectionError("Drive preview interrupted")
                    if not ready.select(.08):
                        continue
                    data = os.read(process.stdout.fileno(), 65536)
                    if not data:
                        if self.interrupted:
                            raise ConnectionError("Drive preview interrupted")
                        return
                    yield data
                    idle_timeout = time.monotonic() + 30
            finally:
                self.lease = None
                if process.poll() is None:
                    process.kill()


def _duration(relay, stop):
    duration = (relay.info.get("Info") or {}).get("duration") or relay.info.get("duration")
    if type(duration) in (float, int) and 0 < duration <= 7 * 86400:
        return duration
    args = ["-select_streams", "V:0", "-show_entries", "stream=codec_type:format=duration",
            "-of", "json", "-i", "@input"]
    result = bytearray()
    with closing(relay.output("ffprobe", args, stop)) as blocks:
        for block in blocks:
            result.extend(block)
            if len(result) > 8192:
                return 0
    info = json.loads(result)
    return float(info["format"]["duration"]) if info.get("streams") else 0


def _frames(relay, stop, at, step, sequential):
    scale = "scale=240:136:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear"
    if sequential:
        scale = (f"select='isnan(prev_selected_t)+gt(floor(t/{step:.9f}),floor(prev_selected_t/{step:.9f}))',"
                 + scale)
    args = ["-nostdin", "-filter_threads", "1", "-copyts", "-start_at_zero",
            *([] if sequential else ["-noaccurate_seek"]), "-ss", f"{at:.6f}", "-i", "@input",
            "-map", "0:V:0", "-an", "-sn", "-dn", *([] if sequential else ["-frames:v", "1"]),
            "-vf", scale, "-fps_mode", "passthrough", "-enc_time_base", "1:1000",
            "-threads", "1", "-c:v", "mjpeg", "-q:v", "5", "-f", "tee",
            "[f=framecrc:flush_packets=1]pipe:1|[f=image2pipe:flush_packets=1]pipe:1"]
    with closing(relay.output("ffmpeg", args, stop, continuous=sequential)) as output:
        yield from _packets(output)


def iter_frames(path: str, info: dict, stop: Stop, start: float = 0) -> Iterator[tuple[float, float, bytes]]:
    """Return duration, real PTS, and JPEG. Raise ConnectionError for retryable Drive failures."""
    if (not valid_strip_folder(path) or not remote(path) or not isinstance(info, dict)
            or not info.get("ID") or not info.get("ModTime") or info.get("IsDir")
            or info.get("Unavailable") or info.get("CanDownload") is False
            or type(info.get("Size")) is not int or info["Size"] <= 0
            or not math.isfinite(start) or stop()):
        return
    try:
        with _Relay(path, info) as relay:
            seconds = _duration(relay, stop)
            if not max(0, start) < seconds <= 7 * 86400:
                return
            sequential = info["Size"] <= _SEQUENTIAL_LIMIT
            times = targets(seconds)
            step = ((times[1] if len(times) > 1 else seconds) if sequential
                    else max(2.0, seconds / _MAX_SEEKS))
            i = max(0, math.ceil(start / step - 1e-7))
            last = -1
            stride = 1
            typical = HEADER_SIZE
            empty = 0
            while i * step < seconds and not stop() and relay.remaining > 0:
                previous = last
                budget = relay.remaining
                empty += 1
                with closing(_frames(relay, stop, i * step, step, sequential)) as frames:
                    for at, jpeg in frames:
                        if stop():
                            return
                        empty = 0
                        if 0 <= at < seconds and at >= start and at > last:
                            last = at
                            yield seconds, at, jpeg
                # A known duration isn't proof that the codec can be
                # decoded. Don't launch hundreds of empty probes.
                if sequential or empty >= 3:
                    return
                # Several adjacent seeks can land on the same distant keyframe.
                stride = 1 if last > previous else min(4, stride * 2)
                # On high-bitrate movies spread the remaining reads over the
                # whole timeline rather than using up the quota halfway in.
                spent = min(_MIB * 2, budget - relay.remaining)
                typical = .75 * typical + .25 * spent
                spacing = math.ceil((seconds / step - i) * typical / max(1, relay.remaining))
                i = max(i + max(stride, spacing), math.floor(last / step) + 1)
    except (ValueError, TypeError, KeyError, RuntimeError, FileNotFoundError):
        return  # Missing tools and unsupported media are optional.
