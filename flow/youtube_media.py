"""Resolve a single YouTube VOD for Flow's in-memory playback relay.

Only the choice labels, IDs and durations are suitable for UI snapshots.
Never serialize Media, pass a CDN URL to the player or store a raw yt-dlp dump.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from . import audio as tracks
from .config import config, tool
from .i18n import translate as _t
from .process import PUBLIC_YOUTUBE, run, video_request
from .safety import FlowError, Interrupted, redacted
from .source_issues import explain, temporary_failure, youtube_video_id


def canonical(source: str) -> str:
    source = source.strip() if isinstance(source, str) else ""
    video = youtube_video_id(source)
    if (not video or not source.startswith("https://") or any(c.isspace() or ord(c) < 32 for c in source)
            or len(parse_qs(urlsplit(source).query).get("v", [])) > 1):
        raise FlowError(_t("Вставьте HTTPS-ссылку на один ролик YouTube."))
    return "https://www.youtube.com/watch?v=" + video


def _positive(value):
    return value if type(value) in (int, float) and 0 < value <= 2**53 else 0


def _https(value, host):
    if not isinstance(value, str) or not value.isascii() or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return (parts.scheme == "https" and not parts.fragment
            and re.fullmatch(host + r"(?::443)?", parts.netloc, re.I) is not None)


def _asset(fmt, identifier, fallback_headers):
    # Retain only the headers a range request can actually need. In particular
    # never pass along account data, a signed Referer, or a custom Host.
    source = fmt.get("http_headers") or fallback_headers
    headers = {}
    if isinstance(source, dict):
        for key, value in source.items():
            if (key.lower() in {"user-agent", "accept-language", "accept"}
                    and isinstance(value, str) and value.isascii() and value.isprintable()):
                headers[key] = value
    size = fmt.get("filesize")
    return dict(format_id=identifier, ext=fmt["ext"], url=fmt["url"], headers=headers,
                estimate=int(_positive(fmt.get("filesize_approx"))),
                width=int(_positive(fmt.get("width"))), height=int(_positive(fmt.get("height"))),
                size=size if type(size) is int and 0 < size <= 2**53 else 0)


def _direct(fmt):
    return (isinstance(fmt, dict) and not fmt.get("has_drm") and not fmt.get("fragments")
            and fmt.get("protocol", "https") == "https" and fmt.get("ext") in ("mp4", "webm", "m4a")
            and re.fullmatch(r"[\w.-]{1,64}", str(fmt.get("format_id") or ""), re.ASCII)
            and _https(fmt.get("url"), r"(?:[a-z0-9-]+\.)*googlevideo\.com"))


def _captions(data):
    for kind in ("subtitles", "automatic_captions"):
        languages = data.get(kind)
        if not isinstance(languages, dict):
            continue
        auto = kind == "automatic_captions"
        for code, formats in languages.items():
            if not re.fullmatch(r"[a-zA-Z]{2,3}(?:[-_][\w-]{1,24})?", code, re.ASCII) or not isinstance(formats, list):
                continue
            for fmt in formats:
                if not isinstance(fmt, dict) or fmt.get("ext") != "vtt":
                    continue
                url = fmt.get("url")
                if not _https(url, r"www\.youtube\.com") or urlsplit(url).path != "/api/timedtext":
                    continue
                # YouTube lists hundreds of machine translations of one track.
                # Keep authored captions and the actual speech transcription.
                if auto and "tlang" in parse_qs(urlsplit(url).query):
                    continue
                label = str(fmt.get("name") or tracks.NAMES.get(tracks.language(code), code))
                label = redacted(" ".join(label.split()))[:80]
                if auto:
                    label += _t(" · авто")
                yield ("auto:" if auto else "") + code, label, fmt
                break


class Media:
    def __init__(self, data, video_id):
        if (not isinstance(data, dict) or data.get("id") != video_id or "entries" in data
                or str(data.get("extractor_key", "Youtube")).lower() != "youtube"):
            raise FlowError(_t("YouTube вернул другой ролик или подборку. Проверьте ссылку на одно видео."))
        self.video_id = video_id
        self.title = redacted(" ".join(str(data.get("title") or video_id).split()))[:320]
        self.duration = _positive(data.get("duration"))
        if (data.get("is_live") or data.get("live_status") in ("is_live", "is_upcoming", "post_live")
                or not self.duration or data.get("has_drm")):
            raise FlowError(_t("Для просмотра нужен опубликованный ролик YouTube без защиты DRM."))
        formats = data.get("formats")
        if not isinstance(formats, list):
            formats = []
        direct = [f for f in formats if _direct(f)]
        headers = data.get("http_headers") or {}
        sounds = [f for f in direct if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
        pictures = [f for f in direct if f.get("vcodec") not in ("none", None) and _positive(f.get("height"))]
        # Do not offer a silent video-only representation when the available
        # audio can only be played as part of a progressive file.
        if not sounds and any(isinstance(f, dict) and f.get("acodec") not in (None, "none") for f in formats):
            pictures = [f for f in pictures if f.get("acodec") not in (None, "none")]
        if not pictures:
            raise FlowError(_t("Для этого ролика нет прямого потока для IINA. Попробуйте скачать его."))
        # Drop the raw extractor response immediately, including per-format
        # cookies, account state, comments, and unselected caption translations.
        def rank(f):
            return f["height"], _positive(f.get("fps")), f.get("acodec") == "none"

        self._pictures = [(f["height"], f.get("acodec") == "none", _asset(f, str(f["format_id"]), headers))
                          for f in sorted(reversed(pictures), key=rank, reverse=True)]
        self.heights = sorted({int(f["height"]) for f in pictures}, reverse=True)
        self._sounds = {"format:" + str(f["format_id"]): _asset(f, str(f["format_id"]), headers) for f in sounds}
        rows = tracks.catalog({"extractor_key": "Youtube", "formats": sounds})
        self.audio = [(row["id"], redacted(row["label"])[:96]) for row in rows]
        self._captions = {}
        self.subtitles = []
        for key, label, fmt in _captions(data):
            self.subtitles.append((key, label))
            self._captions[key] = _asset(fmt, key, headers)
        self._board = _Storyboard(formats, self._pictures, self.duration)

    def select(self, height=0, audio="", subtitle=""):
        """Select the best format at this exact resolution. Never substitute another language."""
        if (height and height not in self.heights) or (audio and audio not in self._sounds) or (
                subtitle and subtitle not in self._captions):
            raise FlowError(_t("Выбранная дорожка или качество недоступны. Очистите поле и вставьте ссылку ещё раз."))
        # yt-dlp orders each rendition from least to most preferred.
        for resolution, separate, picture in self._pictures:
            if (not height or resolution == height) and (not audio or separate):
                streams = {"video": picture}
                break
        else:
            raise FlowError(_t("Выбранная дорожка или качество недоступны. Очистите поле и вставьте ссылку ещё раз."))
        if self._sounds and separate:
            default = self.audio[0][0] if self.audio else next(reversed(self._sounds))
            streams["audio"] = self._sounds[audio or default]
        elif separate:
            # Only an explicitly silent source may start without a selected
            # audio track. Missing audio on a normal movie remains an error.
            streams["video"] = {**picture, "silent": True}
        if subtitle:
            streams["sub"] = self._captions[subtitle]
        return {k: {**s, "headers": s["headers"].copy()} for k, s in streams.items()}

    def frame(self, seconds):
        return self._board.frame(seconds, self.duration)

    def preload_frames(self, at, cancel):
        """Warm small YouTube contact sheets only. Runs on a caller-owned worker."""
        self._board.preload(at, self.duration, cancel)


def resolve(source: str, *, cancel=None) -> Media:
    url = canonical(source)
    video_id = youtube_video_id(url)
    try:
        binary = tool("yt-dlp")
    except RuntimeError as exc:
        raise FlowError(str(exc)) from None

    def fetch(options):
        guards = [] if "--use-extractors" in options else PUBLIC_YOUTUBE
        # The relay only accepts seekable HTTPS files, so avoid unused manifests
        # and translated caption lists. Keep yt-dlp's normal player script cache.
        command = [binary, "--ignore-config", "--no-warnings", "--no-playlist", "--no-mark-watched",
                   "--extractor-args", "youtube:skip=hls,dash,translated_subs",
                   "--skip-download", "--dump-single-json", "--socket-timeout", "10", "--retries", "1",
                   "--extractor-retries", "1", "--format", "bv*+ba/bv*", *guards, *options, "--", url]
        return run(command, timeout=50, cancel=cancel)

    try:
        try:
            raw = video_request(url, config(), fetch)
        except FlowError as exc:
            # Match Add's bounded retry for interrupted metadata reads. Never
            # replay a verification prompt, a rate limit or a cancelled draft.
            if type(exc) is not FlowError or not temporary_failure(exc):
                raise
            for _ in range(10):
                if cancel and cancel():
                    raise Interrupted(_t("Подготовка отменена")) from None
                time.sleep(.1)
            raw = video_request(url, config(), fetch)
    except Interrupted:
        raise
    except FlowError as exc:
        # Allow the shared browser policy to interpret access gates first. Do
        # not expose raw subprocess diagnostics, local paths, or signed URLs.
        info = explain(exc, url)
        if info["steps"] != redacted(str(exc)).strip():
            failure = FlowError(info["title"] + ". " + info["steps"])
            failure.problem = info
            raise failure from None
        raise FlowError(_t("Не удалось получить сведения о ролике YouTube. Повторите попытку.")) from None
    except (OSError, UnicodeError):
        raise FlowError(_t("Не удалось получить сведения о ролике YouTube. Повторите попытку.")) from None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise FlowError(_t("Инструмент вернул неполный ответ")) from None
    return Media(data, video_id)


def _read(url, *, headers=None, expected=0, limit=2 * 1024**2, cancel=None):
    # Restrict both compressed size and time. No redirects or local proxy.
    data = bytearray()
    until = time.monotonic() + (12 if expected else 4)
    if expected:
        headers = {**(headers or {}), "Range": f"bytes=0-{expected - 1}", "Accept-Encoding": "identity"}
    # Avoid the client's INFO message, which includes the full signed URL.
    request = httpx.Request("GET", url, headers=headers, extensions={"timeout": httpx.Timeout(4).as_dict()})
    with httpx.HTTPTransport(trust_env=False) as pool, closing(pool.handle_request(request)) as response:
        if response.status_code == 206 and expected:
            if response.headers.get("content-range") != f"bytes 0-{expected - 1}/{expected}":
                return b""
        elif response.status_code != 200:
            return b""
        limit = expected or min(limit, 2 * 1024**2)
        if int(response.headers.get("content-length", "0")) > limit:
            return b""
        for block in response.iter_raw(32768):
            if len(data) + len(block) > limit or time.monotonic() > until or (cancel and cancel()):
                return b""
            data.extend(block)
    return data if not expected or expected == len(data) else b""


def _decode(data, demuxer, filters, count):
    # Decode a whole sheet once instead of once per frame. No signed URL or
    # account data in ffmpeg arguments, and no access to files or the network.
    if not data:
        return ()
    command = [tool("ffmpeg"), "-nostdin", "-loglevel", "quiet", "-threads", "1", "-filter_threads", "1",
               "-protocol_whitelist", "pipe", "-max_pixels", "4194304", "-f", demuxer, "-i", "pipe:0",
               "-an", "-sn", "-dn", "-vf", filters, "-frames:v", str(count), "-threads", "1",
               "-fps_mode", "passthrough", "-vcodec", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1"]
    p = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
                       env={k: v for k, v in os.environ.items() if k != "FFREPORT"})
    if p.returncode or len(p.stdout) > 3 * 1024**2:
        return ()
    frames = p.stdout.split(b"\xff\xd9")[:-1]
    if not all(f.startswith(b"\xff\xd8") and len(f) <= 128 * 1024 - 2 for f in frames):
        return ()
    return tuple(f + b"\xff\xd9" for f in frames)


def _fetch_board(url, cols, rows, *, read=None):
    data = (read or _read)(url)
    if data.startswith(b"\xff\xd8"):
        demuxer = "mjpeg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        demuxer = "webp_pipe"
    else:
        return ()
    return _decode(data, demuxer, f"untile={cols}x{rows}", cols * rows)


_SHEET_ERRORS = (OSError, RuntimeError, subprocess.SubprocessError, httpx.HTTPError, ValueError)


class _Storyboard:
    # At one image every five seconds a one-hour video takes 29 sheets
    # of 5x5. Bound both the compressed transfer and the retiled JPEGs.
    MAX_SHEETS = 48
    MAX_NETWORK = 8 * 1024**2
    MAX_CACHE = 10 * 1024**2

    def __init__(self, formats, pictures, duration):
        self.pages = []
        self.cache = OrderedDict()
        self.capacity = 3
        self.cached_bytes = 0
        self.lock = threading.Lock()
        self.hover = threading.Lock()
        self.warming = threading.Lock()
        self.pending = {}
        self.latest = None
        self.retry = 0
        best = 0
        for f in formats:
            if not isinstance(f, dict) or f.get("protocol") != "mhtml":
                continue
            width, height, cols, rows = (f.get(k) for k in ("width", "height", "columns", "rows"))
            if not all(type(x) is int and 0 < x <= 512 for x in (width, height, cols, rows)):
                continue
            if width <= best or cols * rows > 128 or width * height * cols * rows > 4194304:
                continue
            pages = f.get("fragments")
            if not pages or not isinstance(pages, list) or not _positive(f.get("fps")):
                continue
            if not all(isinstance(p, dict) and _https(p.get("url"), r"(?:[a-z0-9-]+\.)*ytimg\.com") for p in pages):
                continue
            self.pages = [p["url"] for p in pages]
            self.fps, self.cols, self.rows = f["fps"], cols, rows
            best = width
        # Very short videos may not have a storyboard. Allow a single small
        # video-only rendition on first hover, never a full-sized original.
        self.short = None
        if not self.pages and duration <= 120:
            self.short = next((s for h, separate, s in pictures
                               if separate and h <= 360 and 0 < s["size"] <= 2 * 1024**2), None)
            if self.short:
                self.cols, self.rows = 60, 1
                self.fps = min(2, 60 / duration)

    def load(self, page):
        if not self.short:
            return _fetch_board(self.pages[page], self.cols, self.rows)
        data = _read(self.short["url"], headers=self.short["headers"], expected=self.short["size"])
        fmt = "matroska" if self.short["ext"] == "webm" else "mov"
        return _decode(data, fmt, f"fps={self.fps},scale=240:136:force_original_aspect_ratio=decrease", 60)

    def store(self, page, frames, *, background=False):
        size = sum(map(len, frames))
        with self.lock:
            if page in self.cache:
                return True
            while len(self.cache) >= self.capacity or self.cached_bytes + size > self.MAX_CACHE:
                if background or not self.cache:
                    return False  # Never displace a hovered sheet for speculative work.
                _, old = self.cache.popitem(last=False)
                self.cached_bytes -= sum(map(len, old))
            self.cache[page] = frames
            self.cached_bytes += size
            return True

    def preload(self, at, duration, cancel):
        if (not self.pages or type(at) not in (int, float) or not 0 <= at <= duration
                or cancel() or not self.warming.acquire(blocking=False)):
            return
        try:
            self._preload(at, duration, cancel)
        except _SHEET_ERRORS:
            # A failed optimization shouldn't start the foreground retry timer.
            pass
        finally:
            self.warming.release()

    def _preload(self, at, duration, cancel):
        deadline = time.monotonic() + 25
        left = self.MAX_NETWORK

        def stopped():
            return cancel() or time.monotonic() >= deadline

        def read(url):
            nonlocal left
            data = _read(url, limit=left, cancel=stopped)
            left -= len(data)
            return b"" if stopped() else data

        cells = self.cols * self.rows
        count = max(1, round(duration * self.fps))
        pages = min(len(self.pages), (count + cells - 1) // cells)
        first = min(pages - 1, int(at * self.fps) // cells)
        with self.lock:
            self.capacity = self.MAX_SHEETS
        # Nearest sheets first, preferring the next one on ties. Do not
        # allocate or sort a list proportional to an untrusted video length.
        for distance in range(min(pages, self.MAX_SHEETS)):
            for page in ((first + distance, first - distance) if distance else (first,)):
                if not 0 <= page < pages:
                    continue
                while self.hover.locked() and not stopped():
                    time.sleep(.025)
                if not left or stopped() or time.monotonic() < self.retry:
                    return
                with self.lock:
                    if page in self.cache:
                        continue
                    if len(self.cache) >= self.MAX_SHEETS:
                        return
                    self.pending[page] = threading.Event()
                try:
                    frames = _fetch_board(self.pages[page], self.cols, self.rows, read=read)
                    if not frames or stopped() or not self.store(page, frames, background=True):
                        return
                finally:
                    with self.lock:
                        self.pending.pop(page).set()

    def frame(self, seconds, duration):
        if not (self.pages or self.short) or type(seconds) not in (float, int) or not 0 <= seconds <= duration:
            return None
        cells = self.cols * self.rows
        count = max(1, round(duration * self.fps))
        page, index = divmod(min(count - 1, int(seconds * self.fps)), cells)
        if not self.short and page >= len(self.pages):
            return None
        self.latest = page
        with self.hover:
            # Only join the exact same sheet. A slow background read never
            # holds the cache lock or delays a request elsewhere on the bar.
            with self.lock:
                pending = self.pending.get(page)
            if pending:
                pending.wait(.08)
            if page != self.latest:
                return None
            with self.lock:
                frames = self.cache.get(page)
                if frames:
                    self.cache.move_to_end(page)
                    return frames[min(index, len(frames) - 1)]
            if time.monotonic() < self.retry:
                return None
            try:
                frames = self.load(page)
            except _SHEET_ERRORS:
                frames = ()
            if not frames:
                self.retry = time.monotonic() + 8
                return None
            self.store(page, frames)
            return frames[min(index, len(frames) - 1)]
