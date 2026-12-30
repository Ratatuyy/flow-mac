"""Let the queue reuse an active player's bytes, never its remote URLs.

The persisted ticket is a random lookup name, not an HTTP capability. A
short-lived owner-only Unix socket in Flow's private directory returns the
in-memory loopback endpoints to the queue worker. After the player is gone,
an ordinary yt-dlp download of the selected rendition still works.
"""
from contextlib import closing, suppress
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import tempfile
import threading
import time

import httpx

from . import config
from .audio import mux
from .process import json_run
from .safety import FlowError, Interrupted, WaitDisk, WaitSpace
from .source_issues import youtube_video_id


def _socket_path(ticket):
    if not isinstance(ticket, str) or not re.fullmatch("[a-f0-9]{32}", ticket):
        return None
    folder = config.HOME
    info = folder.lstat()
    path = folder / ("yt-" + ticket)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or len(os.fsencode(path)) > 103):
        return None
    return path


class Share:
    def __init__(self, stream, video_id, tracks):
        self.ticket = ""
        self._listener = None
        self._path = None
        if set(tracks) not in ({"video"}, {"video", "audio"}) or any(not t.get("size") for t in tracks.values()):
            return
        ticket = secrets.token_hex(16)
        try:
            path = _socket_path(ticket)
            if not path:
                return
            items = [(key, tracks[key]["format_id"], tracks[key]["size"], stream.urls[key])
                     for key in ("video", "audio") if key in tracks]
            payload = json.dumps([video_id, items]).encode()
            self._listener = server = socket.socket(socket.AF_UNIX)
            server.settimeout(.5)
            server.bind(str(path))
            self._path = path
            path.chmod(0o600)
            server.listen(3)
            threading.Thread(target=self._serve, args=(server, payload),
                             name="Flow player handoff", daemon=True).start()
            self.ticket = ticket
        except (KeyError, OSError, RuntimeError):
            self.close()  # Playback must not depend on the optimization.

    @staticmethod
    def _serve(server, payload):
        while True:
            try:
                client, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with client, suppress(OSError):
                client.settimeout(.5)
                client.sendall(payload)

    def close(self):
        self.ticket = ""
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        if self._path:
            with suppress(OSError):
                self._path.unlink()
            self._path = None


def _lookup(source, options):
    if not source.startswith("https://") or not (video := youtube_video_id(source)):
        return
    try:
        path = _socket_path(options["youtube_ticket"])
        if not path:
            return
        st = path.lstat()
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(.5)
            conn.connect(str(path))
            with conn.makefile("rb") as reader:
                identity, items = json.loads(reader.read(2048))
        if identity != video or [row[0] for row in items] not in (["video"], ["video", "audio"]):
            return
        if "+".join(row[1] for row in items) != options.get("format_id"):
            return
        for name, fmt, size, address in items:
            match = re.fullmatch(r"http://127\.0\.0\.1:(\d{4,5})/[A-Za-z0-9_-]{32}/" + name +
                                 r"\.(?:mp4|webm|m4a)", address)
            if (not match or not 1024 <= int(match[1]) <= 65535 or not re.fullmatch(r"[\w.-]{1,64}", fmt)
                    or type(size) is not int or not 0 < size <= 2**53):
                return
        return items
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return


class _Miss(Exception):
    """The optional handoff was missing or no longer usable."""


def _copy(items, folder, guard, progress):
    started, checked = time.monotonic(), 0
    total = sum(row[2] for row in items)
    received = 0
    files = {}
    # Fetch audio first so exporting a long video won't evict cached sound.
    with httpx.HTTPTransport(trust_env=False) as pool:
        for name, _, size, address in reversed(items):
            guard()
            request = httpx.Request("GET", address, headers={"X-Flow-Export": "1"},
                                    extensions={"timeout": httpx.Timeout(5, connect=1).as_dict()})
            files[name] = folder / (name + Path(address).suffix)
            with closing(pool.handle_request(request)) as response, files[name].open("xb") as dest:
                if (response.status_code != 200 or response.headers.get("Content-Length") != str(size)
                        or "Content-Encoding" in response.headers):
                    raise _Miss
                for part in response.iter_bytes(256 * 1024):
                    now = time.monotonic()
                    if now - checked >= .25:
                        guard()
                        checked = now
                    if dest.tell() + len(part) > size:
                        raise _Miss
                    dest.write(part)
                    received += len(part)
                    elapsed = now - started
                    progress(received / total, received / elapsed if elapsed > 0 else 0,
                             downloaded=received, total=total, approximate=False)
                if dest.tell() != size:
                    raise _Miss
    return files


def _checked_mux(folder, files, duration, guard, progress):
    extra = [files["audio"]] if "audio" in files else []
    media = mux(folder, files["video"], extra, [(f"{len(extra)}:a:0", None)], "mkv", guard, progress)
    info = json_run([config.tool("ffprobe"), "-v", "error", "-show_entries",
                     "format=format_name,duration:stream=codec_type", "-of", "json", str(media)], timeout=20)
    try:
        if ("matroska" in info["format"]["format_name"]
                and sorted(s["codec_type"] for s in info["streams"]) == ["audio", "video"]
                and abs(float(info["format"]["duration"]) - duration) <= 1.5):
            return media
    except (TypeError, ValueError, KeyError):
        pass
    raise _Miss


def reuse(source, stage, options, guard, progress):
    """Only ordinary, exact A/V copies. Keep all other yt-dlp features intact."""
    duration = options.get("youtube_duration")
    if (options.get("container", "mkv") != "mkv" or options.get("metadata", True)
            or any(options.get(key) for key in ("rate_limit", "thumbnail", "subtitles", "audio_only", "audio_tracks"))
            or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0
            or any(stage.iterdir())):
        return None
    items = _lookup(source, options)
    if not items:
        return None
    reserve = options.get("before_mux")
    total = sum(row[2] for row in items)
    guard()
    if reserve:
        reserve(total)
    with tempfile.TemporaryDirectory(prefix="playing-", dir=stage) as temp:
        folder = Path(temp)
        try:
            files = _copy(items, folder, guard, progress)
            guard()
            if reserve:
                reserve(total)
            media = _checked_mux(folder, files, duration, guard, progress)
        except (Interrupted, WaitSpace, WaitDisk):
            raise
        except (_Miss, httpx.HTTPError, FlowError):
            guard()
            return None
        guard()
        result = stage / "media.mkv"
        marker = folder / "output.json"
        marker.write_text(json.dumps({"name": result.name}))
        os.link(media, result)
        os.link(marker, stage / "output.json")
        return result
