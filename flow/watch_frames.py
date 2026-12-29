"""Hybrid Watch thumbnails. Only the active video can ask for one frame."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import secrets
import stat
import threading
import time

import httpx

from .config import tool
from . import strip_cache
from .safety import join
from .strip_prepare import foreground
from .watch_library import local_item, media_kind, share_params

HEADER_SIZE = 256 * 1024
INDEX_LIMIT = 8 * 1024**2


def mp4_header(data):
    """Estimate how much of a front-loaded MP4 index ffmpeg will need next."""
    if data[4:8] != b"ftyp":
        return 0
    pos = 0
    for _ in range(8):
        if pos + 8 > len(data):
            break
        length = int.from_bytes(data[pos:pos + 4], "big")
        if length < 8 or pos + length > INDEX_LIMIT:
            break
        if data[pos + 4:pos + 8] == b"moov":
            return pos + length
        pos += length
    return 0


class FrameIndex:
    """One file's demuxer probes in RAM. Never a persistent movie or shared-link cache."""
    def __init__(self):
        self.lock = threading.Lock()
        self.identity = None
        self.head, self.tail = bytearray(), bytearray()
        self.offset = 0

    def read(self, identity, start, count):
        with self.lock:
            if identity != self.identity:
                return b""
            if start < len(self.head):
                return self.head[start:start + count]
            if start >= self.offset:
                pos = start - self.offset
                return self.tail[pos:pos + count]
            return b""

    def extend(self, identity, start, block, size):
        # MP4 sample tables and Matroska cues often live at the end.
        # Bound both ends, including long HD movies with large sample tables.
        limit = INDEX_LIMIT
        with self.lock:
            if identity != self.identity:
                self.identity = identity
                self.head, self.tail = bytearray(), bytearray()
                self.offset = size
            if start < limit and start <= len(self.head):
                self.head += block[len(self.head) - start:limit - start]
            elif start >= size - limit:
                if start < self.offset:
                    self.offset, self.tail = start, bytearray()
                pos = start - self.offset
                if pos <= len(self.tail):
                    self.tail += block[len(self.tail) - pos:limit - pos]


class FrameLease:
    """Short-lived read authority for ffmpeg, never the general Watch token.

    A decoder usually seeks to the header, the index and then a keyframe.
    Account for all its HTTP ranges together, including overlapping reads.
    """
    def __init__(self, root, rel, size, file_id, lane=0):
        self.root, self.rel = root, rel
        self.size, self.file_id = size, file_id
        self.lane = lane
        self.index = None
        self.key = secrets.token_hex(24)
        self.deadline = time.monotonic() + 8
        self.remaining = 12 * 1024**2
        self.network_budget = (3 if lane else 12) * 1024**2
        # ffmpeg may keep the previous socket open until the next seek
        # responds. Stop feeding it when the new request is accepted.
        self.sequence = 0
        self.requests = 8
        self.header = b""
        self.identity = None
        self.lock = threading.Lock()

    def accept(self, key):
        with self.lock:
            if (not key.isascii() or not secrets.compare_digest(key, self.key)
                    or time.monotonic() >= self.deadline or not self.requests or not self.remaining):
                return False
            self.requests -= 1
            self.sequence += 1
            return True

    def take(self, count, *, network=False):
        with self.lock:
            amount = min(self.remaining, count)
            if network:
                amount = min(amount, self.network_budget)
                self.network_budget -= amount
            self.remaining -= amount
            return amount

    def remember(self, identity, start, block):
        # A seek back from the index to the first keyframe should not
        # download the same header again. Never share it between hovers.
        with self.lock:
            if start == len(self.header) and (not self.header or self.identity == identity):
                self.identity = identity
                self.header += block[:HEADER_SIZE - start]


class FramePool:
    """One exact seek and two bounded in-motion probes for the same private file."""
    def __init__(self):
        self.lock = threading.Lock()
        self.lanes = {}
        self.client = httpx.Client(trust_env=False, follow_redirects=False,
                                   limits=httpx.Limits(max_connections=6, max_keepalive_connections=3))

    def issue(self, frame):
        with self.lock:
            same = next((old for old in self.lanes.values()
                         if old.deadline > time.monotonic() and old.file_id and
                         (old.root, old.rel, old.size, old.file_id) ==
                         (frame.root, frame.rel, frame.size, frame.file_id)), None)
            owned = frame.file_id and not share_params(frame.root)
            if not (same and owned):
                self.lanes.clear()
            if owned:
                frame.index = same.index if same else FrameIndex()
            self.lanes[frame.lane] = frame

    def lookup(self, key):
        with self.lock:
            return next((frame for frame in self.lanes.values() if frame.accept(key)), None)

    def active(self, frame):
        with self.lock:
            return self.lanes.get(frame.lane) is frame and time.monotonic() < frame.deadline

    def expire(self):
        with self.lock:
            for lane, frame in list(self.lanes.items()):
                if time.monotonic() >= frame.deadline:
                    with frame.lock:
                        frame.header = b""
                    del self.lanes[lane]


def frame_blocks(handler, frame, path, info, access, local, start, count):
    """Follow decoder seeks sequentially. Drop a superseded fetch even during a Drive retry."""
    from .drive_stream import drive_ranges, shared_ranges

    class Stop:
        def is_set(self):
            return (not handler.server.frames.active(frame) or handler.frame_sequence != frame.sequence
                    or handler.disconnected())

        def wait(self, seconds):
            end = time.monotonic() + seconds
            while (delay := end - time.monotonic()) > 0 and not self.is_set():
                time.sleep(min(.1, delay))
            return self.is_set()

    stop = Stop()
    if stop.is_set():
        return
    if local:
        with local.open("rb") as media:
            media.seek(start)
            while not stop.is_set() and (amount := frame.take(min(count, 64 * 1024))):
                block = media.read(amount)
                if not block:
                    return
                yield block
                count -= len(block)
        return
    source = shared_ranges(info, access) if access else drive_ranges(path, info)
    if not source:
        return
    try:
        identity = (info.get("ID"), info.get("ModTime"))
        index = frame.index
        if index and identity[1] and not access and getattr(source, "drive", None):
            # Read the current account for each seek before reusing private bytes.
            # Only the connection pool lives longer than a file. Never store auth
            # or shared resource headers on that pool.
            identity += (source.drive.account, hashlib.sha256(source.drive.token.encode()).digest())
            source.preview_client = handler.server.frames.client
            cached = index.read(identity, start, count)
        else:
            # Shared access was rechecked for this request, even for a hit.
            index = None
            with frame.lock:
                cached = frame.header[start:start+count] if frame.identity == identity else b""
        header_end = mp4_header(cached) if not start and index else 0
        if cached:
            for offset in range(0, len(cached), 64 * 1024):
                if stop.is_set():
                    return
                amount = frame.take(min(64 * 1024, len(cached) - offset))
                if not amount:
                    return
                yield cached[offset:offset + amount]
                start += amount
                count -= amount
            if not count or stop.wait(.065):
                return
        # A tiny post-probe wait avoids wasting a round trip if ffmpeg has
        # already sought elsewhere or has enough bytes to decode the frame.
        chunk = HEADER_SIZE if not start else (768 * 1024 if frame.lane else 2 * 1024**2)
        while not stop.is_set():
            # A single read for the rest of moov avoids repeated round trips.
            wanted = header_end + HEADER_SIZE - start if start < header_end else chunk
            amount = frame.take(min(count, wanted), network=True)
            if not amount:
                return
            for block in source.iter_range(start, amount, stop):
                if not start and index:
                    header_end = mp4_header(block)
                if index:
                    index.extend(identity, start, block, frame.size)
                elif start < HEADER_SIZE:
                    frame.remember(identity, start, block)
                yield block
                start += len(block)
                count -= len(block)
            if count and stop.wait(.065):
                return
            chunk = min(chunk * 4, 2 * 1024**2)
    finally:
        source.close()


def youtube_media(view, *, sheet=None):
    """A live viewer can show a different video from the link being edited."""
    if sheet is None:
        if view.resolving:
            return None
        entry, media = view.entry, view.media
    else:
        if (not sheet.entry.get("youtube") or not sheet.session or sheet.session is not view.viewing
                or not getattr(view, "active", None)):
            return None
        entry, media = sheet.entry, view.active.media
    if entry and entry.get("youtube") and media and media.video_id == entry.get("rel"):
        return media
    return None


def frame_source(screen):
    if screen.entry.get("youtube"):
        return "youtube" if youtube_media(screen.browser, sheet=screen) else None
    if media_kind(screen.entry) != "video" or (screen.entry.get("Info") or {}).get("audio_only"):
        return None
    owner = screen.session or screen.browser
    if owner.local:
        return "local"
    return "shared" if share_params(owner.root) else "drive"


def strip_key(root, entry):
    if not entry.get("rel") or share_params(root):
        return None
    return strip_cache.fingerprint(join(root, entry["rel"]), entry)


def strip_available(screen):
    if screen.entry.get("youtube"):
        return False
    owner = screen.session or screen.browser
    return strip_cache.available(strip_key(owner.root, screen.entry))


def _load_strip(root, entry, local, key):
    if not key or not strip_cache.available(key):
        return None
    if local:
        file = _file(root, entry)
        if file is None:
            return None
        file.close()
    return strip_cache.read(key, strip_cache.scope(join(root, entry["rel"])))


def _file(root, entry):
    path = local_item(root, entry["rel"])
    # Pass the validated, seekable descriptor instead of reopening the
    # pathname in ffmpeg. A replacement cannot change the object mid-seek.
    media = open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK))
    attrs = os.fstat(media.fileno())
    if (stat.S_ISREG(attrs.st_mode) and attrs.st_size == entry["Size"]
            and attrs.st_mtime_ns == entry["mtime"]):
        return media
    media.close()
    return None


async def _url(root, entry, lane=0):
    from .watch import address

    # A previous Watch process may still be playing. Do not restart it or
    # fall back to /media (which would buffer ahead and alter player stats).
    base, query = (await asyncio.to_thread(address)).split("/?", 1)
    if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", base):
        return None
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
        result = await client.post(
            # Older servers understand only exact seeks. A separate route
            # means a probe cannot invalidate their active decoder.
            base + ("/api/frame-sample" if lane else "/api/frame"),
            params={"token": query.removeprefix("token="), **share_params(root)},
            json={"path": entry["rel"], "root": root, "size": entry["Size"], "id": entry.get("ID"), "lane": lane})
        if result.is_success:
            key = result.json().get("key")
            if isinstance(key, str) and re.fullmatch("[0-9a-f]{48}", key):
                return base + "/frame-media?key=" + key
    return None


async def extract(root, entry, local, seconds, *, lane=0):
    async with asyncio.timeout(3 if local else 8):
        ffmpeg = tool("ffmpeg")
        source = await asyncio.to_thread(_file, root, entry) if local else await _url(root, entry, lane)
        if not source:
            return b""
        # Allow containers, not playlists or external references. Never
        # combine local-file and network access in one decoder.
        args = [
            ffmpeg, "-nostdin", "-v", "error", "-filter_threads", "1", "-threads", "1" if lane else "3",
            "-protocol_whitelist", "file" if local else "http,tcp",
            "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts",
            "-probesize", "262144" if local else "65536", "-analyzeduration", "500000" if local else "50000",
            *(["-noaccurate_seek"] if lane else []),
            "-ss", f"{seconds:.3f}", "-i", "/dev/fd/0" if local else source, "-map", "0:V:0", "-an", "-sn", "-dn",
            "-frames:v", "1", "-vf", "scale=320:180:force_original_aspect_ratio=decrease:flags=fast_bilinear",
            *(["-fps_mode", "passthrough"] if lane else []),
            "-threads", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1"]
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy") and k != "FFREPORT"}
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdin=source if local else asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=env)
        finally:
            if local:
                source.close()
        try:
            jpeg, _ = await process.communicate()
            if not process.returncode and len(jpeg) <= 128 * 1024 and jpeg.startswith(b"\xff\xd8"):
                return jpeg
            return b""
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()


def youtube_frame_screen(app, screen, media):
    # The tab stays mounted across links. Bind the transient request to one
    # resolved item, without passing a URL or stream credentials to the menu.
    return app.handle(screen) + ".yt." + app.handle(media)


def _youtube_jpeg(media, seconds):
    try:
        data = media.frame(seconds)
        if isinstance(data, bytes) and len(data) <= 128 * 1024 and data.startswith(b"\xff\xd8"):
            return data
    except Exception:
        pass  # Optional preview. Never expose network diagnostics in the UI.
    return b""


class FrameRequests:
    """The current sheet owns every in-flight seek. Edits never wait on a frame."""
    def __init__(self, app, send):
        self.app, self.send = app, send
        self.tasks = {}
        self.strip = self.strip_id = None
        self.screen = None
        self.media = None
        self.storyboard = None

    def youtube_target(self, screen):
        from .watch_view import WatchActions
        app = self.app
        if isinstance(screen, WatchActions):
            return youtube_media(screen.browser, sheet=screen)
        if len(app.screen_stack) == 1 and app.query_one("#tabs").active == "youtube":
            return youtube_media(app.query_one("#youtube-view"))
        return None

    def visible(self):
        app = self.app
        return (app.visible_panel and app.screen_stack and app.screen is self.screen
                and self.screen.is_mounted and not app.picker
                and (self.media is None or self.youtube_target(self.screen) is self.media))

    async def stop(self, lane=None):
        pending = []
        for slot in list(self.tasks):
            if lane is None or lane == slot:
                _, task = self.tasks.pop(slot)
                task.cancel()
                pending.append(task)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if lane is None:
            self.screen = None
            self.media = None
            self.strip = self.strip_id = None

    async def submit(self, request):
        from .watch_view import WatchActions

        key, seconds = request.get("id"), request.get("value")
        lane = request.get("lane", 0)
        if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9-]{1,64}", key):
            return
        if type(lane) is not int or lane not in (0, 1, 2, 3):
            self.send(dict(thumbnail=key, jpeg=""))
            return
        if seconds is None:
            if lane in self.tasks and self.tasks[lane][0] == key:
                await self.stop(lane)
            return
        app = self.app
        screen = app.screen if app.screen_stack else None
        if (screen and screen.is_mounted and app.visible_panel and not app.picker
                and not lane and type(seconds) in (int, float) and 0 <= seconds <= 7 * 86400
                and (media := self.youtube_target(screen)) and seconds <= media.duration
                and request.get("screen") == youtube_frame_screen(app, screen, media)):
            await self.stop()
            self.screen, self.media = screen, media
            if self.visible():
                task = asyncio.create_task(self.load_youtube(key, media, seconds))
                self.tasks[0] = (key, task)
                return
        if (isinstance(screen, WatchActions) and request.get("screen") == app.handle(screen)
                and not screen.entry.get("youtube")
                and (source := frame_source(screen))
                and (not lane or source == "drive" or (lane == 3 and source == "local"))
                and type(seconds) in (int, float) and 0 <= seconds <= 7 * 86400):
            duration = ((screen.playback or {}).get("player", {}).get("duration")
                        or (screen.entry.get("Info") or {}).get("duration"))
            if type(duration) in (int, float) and duration > 0 and seconds <= duration:
                await self.stop(lane if screen is self.screen else None)
                self.screen = screen
                if self.visible():
                    foreground()
                    owner = screen.session or screen.browser
                    at = min(seconds, max(0, duration - .1))
                    task = asyncio.create_task(self.load(key, lane, owner.root, screen.entry, owner.local, at))
                    self.tasks[lane] = (key, task)
                    return
        self.send(dict(thumbnail=key, jpeg=""))

    async def load_youtube(self, key, media, seconds):
        # Cancelling a hover cannot interrupt a blocking HTTP read. Keep at
        # most one such read alive, replacing only the waiting pointer target.
        if self.storyboard:
            await asyncio.shield(self.storyboard)
        data = b""
        if self.visible():
            self.storyboard = asyncio.create_task(self.read_storyboard(media, seconds))
            data = await asyncio.shield(self.storyboard)
        self.finish(key, 0, data)

    async def read_storyboard(self, media, seconds):
        try:
            return await asyncio.to_thread(_youtube_jpeg, media, seconds)
        finally:
            self.storyboard = None

    async def load(self, key, lane, root, entry, local, seconds):
        try:
            if lane == 3:
                digest = strip_key(root, entry)
                identity = (digest, strip_cache.generation())
                if self.strip_id != identity:
                    self.strip = await asyncio.to_thread(_load_strip, root, entry, local, digest)
                    self.strip_id = identity
                data = self.strip.nearest(seconds) if self.strip and self.strip.complete else b""
            else:
                extra = {"lane": lane} if lane else {}
                data = await extract(root, entry, local, seconds, **extra)
        except Exception:
            # Optional preview only. Never log paths or URLs.
            data = b""
        self.finish(key, lane, data)

    def finish(self, key, lane, data):
        if self.tasks.get(lane) == (key, asyncio.current_task()):
            del self.tasks[lane]
            if self.visible():
                self.send(dict(thumbnail=key, jpeg=base64.b64encode(data).decode("ascii")))
