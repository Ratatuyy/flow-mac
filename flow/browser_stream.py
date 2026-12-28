"""On-demand HLS for browsers; original cloud files are read-only.

Encode 48-second batches on demand, not an entire movie. Keep at most four
completed batches per session, two sessions, and expire idle sessions.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

from . import drive_links
from .config import GIB, HOME, config, tool
from .process import terminate
from .safety import FlowError, redacted
from .i18n import translate as _t

SEGMENT = 6
BATCH = 8
ROOT = HOME / "watch-browser"


def probe(url):
    try:
        result = subprocess.run(
            [
                tool("ffprobe"),
                "-v",
                "error",
                "-rw_timeout",
                "20000000",
                "-probesize",
                "2097152",
                "-analyzeduration",
                "3000000",
                "-show_entries",
                "format=duration,format_name:stream=codec_type,codec_name,width,height",
                "-of",
                "json",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
    except subprocess.TimeoutExpired:
        raise FlowError(_t("Не удалось вовремя подготовить видео. Повторите открытие или используйте IINA.")) from None
    if result.returncode:
        raise FlowError(_t("Не удалось прочитать формат видео. Повторите открытие или используйте IINA."))
    data = json.loads(result.stdout)
    duration = float(data.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or not 0 < duration < 7 * 86400:
        raise FlowError(_t("У видео не определена длительность. Откройте оригинал в IINA."))
    video = next((s for s in data.get("streams", []) if s["codec_type"] == "video"), None)
    if not video:
        return {"duration": duration, "audio_only": True}
    audio = next((s for s in data.get("streams", []) if s["codec_type"] == "audio"), None)
    direct = "mp4" in data.get("format", {}).get("format_name", "").split(",") and (not audio or audio.get("codec_name") in ("aac", "mp3"))
    return {"duration": duration, "audio_only": False, "direct": direct, "height": video.get("height", 1080),
            "width": video.get("width", 1920), "codec": video.get("codec_name")}


def original_command(url, start=0):
    """Only repackage video; preserve resolution, frame rate and HDR bitstream."""
    return [tool('ffmpeg'), '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-rw_timeout', '60000000', '-probesize', '2097152', '-analyzeduration', '3000000',
            '-ss', str(start), '-i', url, '-map', '0:v:0', '-map', '0:a:0?',
            '-c:v', 'copy', '-tag:v', 'hvc1', '-c:a', 'aac', '-b:a', '256k',
            '-sn', '-dn', '-movflags', 'frag_keyframe+empty_moov+default_base_moof',
            '-f', 'mp4', 'pipe:1']


class BrowserSession:
    def __init__(self, manager, root, rel, url, metadata):
        self.manager = manager
        self.root = root
        self.rel = rel
        self.url = url
        self.metadata = metadata
        self.duration = metadata["duration"]
        self.count = math.ceil(self.duration / SEGMENT)
        self.id = secrets.token_hex(16)
        self.folder = ROOT / self.id
        self.folder.mkdir(mode=0o700)
        self.jobs = {}
        self.processes = set()
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.touched = time.monotonic()

    def playlist(self, token, start=0):
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{SEGMENT}",
            "#EXT-X-MEDIA-SEQUENCE:0",
            "#EXT-X-PLAYLIST-TYPE:VOD",
            "#EXT-X-INDEPENDENT-SEGMENTS",
        ]
        if math.isfinite(start) and 0 < start < self.duration - 5:
            lines.append(f"#EXT-X-START:TIME-OFFSET={start:.6f},PRECISE=YES")
        from .watch_library import share_params
        query = {"session": self.id, "token": token, **share_params(self.root)}
        for index in range(self.count):
            if index and index % BATCH == 0:
                lines.append("#EXT-X-DISCONTINUITY")
            lines += [
                f"#EXTINF:{min(SEGMENT, self.duration - index * SEGMENT):.6f},",
                "/browser-segment?" + urlencode({**query, "number": index}),
            ]
        return ("\n".join(lines) + "\n#EXT-X-ENDLIST\n").encode()

    def batch(self, number):
        with self.lock:
            if self.closed.is_set():
                raise FlowError(_t("Просмотр завершён. Откройте видео заново."))
            existing = self.jobs.get(number)
            if existing and existing.done() and existing.exception():
                self.jobs.pop(number)
            if number not in self.jobs:
                self.jobs[number] = self.manager.pool.submit(self._encode, number)
            self._prune(number)
            return self.jobs[number]

    def _prune(self, current):
        for n, job in list(self.jobs.items()):
            if abs(n - current) > 1 and not job.running() and not job.done() and job.cancel():
                self.jobs.pop(n)
        completed = [n for n, job in self.jobs.items() if job.done() and abs(n - current) > 1]
        for n in completed:
            if len(self.jobs) <= 4:
                break
            self.jobs.pop(n)
            folder = self.folder / str(n)
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)

    def _encode(self, number):
        import logging
        import os
        import re

        if self.closed.is_set():
            return
        if not drive_links.is_shared(self.root) and config()["watch_root"] != self.root:
            raise FlowError("Library changed; reopen the video")
        if shutil.disk_usage(ROOT).free < float(config()["min_free_gib"]) * GIB + 64 * 1024**2:
            raise FlowError("Not enough temporary space for browser playback; use IINA")
        published = self.folder / str(number)
        start = number * BATCH * SEGMENT
        duration = min(BATCH * SEGMENT, self.duration - start)
        expected = math.ceil(duration / SEGMENT)
        encoders = (
            ["h264_videotoolbox", "h264_videotoolbox", "libx264"] if sys.platform == "darwin" else ["libx264"] * 3
        )
        deadline = time.monotonic() + 90
        detail = ""
        for attempt, encoder in enumerate(encoders, 1):
            if self.closed.is_set():
                return
            staging = self.folder / ("pending-" + str(number) + "-" + secrets.token_hex(4))
            staging.mkdir(mode=0o700)
            try:
                filters = (
                    "scale=w='min(1920,iw)':h='min(1080,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,"
                    "fps=30,tpad=stop_mode=clone:stop_duration=1,trim=duration="
                    + str(duration)
                    + ",setpts=PTS-STARTPTS"
                )
                args = [
                    tool("ffmpeg"),
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-rw_timeout",
                    "60000000",
                    "-ss",
                    str(start),
                    "-i",
                    self.url,
                    "-t",
                    str(duration),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0?",
                    "-vf",
                    filters,
                    "-c:v",
                    encoder,
                    "-b:v",
                    "5M",
                    "-maxrate",
                    "6M",
                    "-bufsize",
                    "10M",
                    "-pix_fmt",
                    "yuv420p",
                    "-g",
                    "180",
                    "-force_key_frames",
                    "expr:gte(t,n_forced*6)",
                    "-c:a",
                    "aac",
                    "-ac",
                    "2",
                    "-b:a",
                    "160k",
                    "-af",
                    "apad=pad_dur=1,atrim=duration=" + str(duration) + ",asetpts=PTS-STARTPTS",
                    "-sn",
                    "-dn",
                    "-output_ts_offset",
                    str(start),
                    "-f",
                    "hls",
                    "-hls_time",
                    str(SEGMENT),
                    "-hls_playlist_type",
                    "vod",
                    "-hls_flags",
                    "independent_segments+temp_file",
                    "-start_number",
                    str(number * BATCH),
                    "-hls_segment_filename",
                    str(staging / "segment-%06d.ts"),
                    "-y",
                    str(staging / "index.m3u8"),
                ]
                if encoder == "libx264":
                    args[args.index("-b:v") : args.index("-b:v")] = ["-preset", "veryfast", "-threads", "2"]
                with tempfile.TemporaryFile() as error:
                    with self.lock:
                        if self.closed.is_set():
                            return
                        process = subprocess.Popen(
                            args, stdout=subprocess.DEVNULL, stderr=error, start_new_session=True
                        )
                        self.processes.add(process)
                    try:
                        while process.poll() is None:
                            if self.closed.wait(0.1):
                                return
                            if time.monotonic() > deadline:
                                raise FlowError("Browser fragment preparation timed out; use IINA")
                        error.seek(0)
                        detail = redacted(error.read(4096).decode(errors="replace"))
                    finally:
                        terminate(process)
                        with self.lock:
                            self.processes.discard(process)
                playlist = staging / "index.m3u8"
                lengths = (
                    [float(x) for x in re.findall(r"#EXTINF:([0-9.]+)", playlist.read_text())]
                    if playlist.exists()
                    else []
                )
                complete = (
                    process.returncode == 0
                    and len(lengths) == expected
                    and abs(sum(lengths) - duration) < 0.12
                    and all(abs(x - SEGMENT) < 0.08 for x in lengths[:-1])
                    and all((staging / f"segment-{number * BATCH + i:06d}.ts").is_file() for i in range(expected))
                )
                if complete:
                    # Publish a whole verified batch atomically. Early EOF can otherwise
                    # leave a short last segment that corrupts the browser timeline.
                    with self.lock:
                        if self.closed.is_set():
                            return
                        os.replace(staging, published)
                    return
                logging.warning(
                    "browser batch=%s attempt=%s incomplete=%s detail=%s", number, attempt, lengths, detail[-200:]
                )
                if time.monotonic() > deadline:
                    break
            finally:
                if staging.is_dir() and not staging.is_symlink():
                    shutil.rmtree(staging)
        raise FlowError("Browser fragment could not be prepared; use IINA. " + detail[-200:])

    def segment(self, index):
        if not 0 <= index < self.count:
            raise FlowError(_t("Неверный номер фрагмента"))
        self.touched = time.monotonic()
        batch = index // BATCH
        future = self.batch(batch)
        # Start the next batch while preparing a seek near this batch's end.
        if index % BATCH >= 2 and (batch + 1) * BATCH < self.count:
            self.batch(batch + 1)
        path = self.folder / str(batch) / f"segment-{index:06d}.ts"
        deadline = time.monotonic() + 105
        while not path.is_file():
            if self.closed.wait(0.1):
                raise FlowError(_t("Просмотр завершён"))
            if future.done():
                future.result()
                if not path.is_file():
                    raise FlowError(_t("Фрагмент не создан. Откройте видео заново или используйте IINA."))
            if time.monotonic() > deadline:
                raise FlowError(_t("Облако долго отвечает. Повторите открытие видео."))
        return path.read_bytes()

    def ready_seconds(self, position):
        """Use real completed segments: native HLS can report the whole VOD as buffered."""
        if not math.isfinite(position):
            return 0
        position = max(0, min(position, self.duration))
        index = int(position // SEGMENT)
        end = position
        while index < self.count:
            path = self.folder / str(index // BATCH) / f"segment-{index:06d}.ts"
            if not path.is_file():
                break
            end = min(self.duration, (index + 1) * SEGMENT)
            index += 1
        return max(0, end - position)

    def close(self):
        self.closed.set()
        with self.lock:
            processes = list(self.processes)
            jobs = list(self.jobs.values())
        for job in jobs:
            job.cancel()
        for process in processes:
            terminate(process)
        # Wait for owned encoders to finish before removing their output directory.
        for job in jobs:
            try:
                job.result(timeout=7)
            except Exception:
                pass
        if self.folder.is_dir() and not self.folder.is_symlink():
            shutil.rmtree(self.folder)


class BrowserStreams:
    def __init__(self):
        if ROOT.is_symlink():
            raise FlowError(_t("Небезопасная папка кэша просмотра"))
        ROOT.mkdir(mode=0o700, exist_ok=True)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="flow-browser")
        self.sessions = {}
        self.metadata = {}
        self.lock = threading.RLock()

    def describe(self, root, rel, url):
        key = (root, rel)
        with self.lock:
            cached = self.metadata.get(key)
            if cached and time.monotonic() - cached[0] < 60:
                return cached[1]
        metadata = probe(url)
        with self.lock:
            self.metadata[key] = (time.monotonic(), metadata)
            while len(self.metadata) > 16:
                self.metadata.pop(next(iter(self.metadata)))
        return metadata

    def start(self, root, rel, url):
        metadata = self.describe(root, rel, url)
        with self.lock:
            # Independent tabs must not stop each other's session. Only metadata is shared.
            if metadata.get("audio_only"):
                return None
            if len(self.sessions) >= 2:
                oldest = min(self.sessions.values(), key=lambda s: s.touched)
                self.sessions.pop(oldest.id)
                oldest.close()
            session = BrowserSession(self, root, rel, url, metadata)
            self.sessions[session.id] = session
            return session

    def get(self, identifier):
        with self.lock:
            session = self.sessions.get(identifier)
        if not session or session.closed.is_set():
            raise FlowError(_t("Сеанс просмотра завершён. Откройте видео заново."))
        session.touched = time.monotonic()
        return session

    def stop(self, identifier, *, root=None):
        with self.lock:
            session = self.sessions.get(identifier)
            if session and root is not None and session.root != root:
                raise FlowError(_t("Сеанс просмотра завершён. Откройте видео заново."))
            self.sessions.pop(identifier, None)
        if session:
            session.close()

    def expire(self):
        with self.lock:
            stale = [s.id for s in self.sessions.values() if time.monotonic() - s.touched > 600]
        for identifier in stale:
            self.stop(identifier)

    def close(self):
        for identifier in list(self.sessions):
            self.stop(identifier)
        self.pool.shutdown(wait=True, cancel_futures=True)
