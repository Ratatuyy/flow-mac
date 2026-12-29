"""Transient Watch thumbnails. Only the current sheet can ask for one video frame."""
from __future__ import annotations

import asyncio
import base64
import os
import re
import secrets
import stat
import threading
import time

import httpx

from .config import tool
from .watch_library import local_item, media_kind, share_params

HEADER_SIZE = 256 * 1024


class FrameLease:
    """Short-lived read authority for ffmpeg, never the general Watch token.

    A decoder usually seeks to the header, the index and then a keyframe.
    Account for all its HTTP ranges together, including overlapping reads.
    """
    def __init__(self, root, rel, size, file_id):
        self.root, self.rel = root, rel
        self.size, self.file_id = size, file_id
        self.key = secrets.token_hex(24)
        self.deadline = time.monotonic() + 8
        self.remaining = 12 * 1024**2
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
            return True

    def take(self, count):
        with self.lock:
            amount = min(self.remaining, count)
            self.remaining -= amount
            return amount

    def remember(self, identity, start, block):
        # A seek back from the index to the first keyframe should not
        # download the same header again. Never share it between hovers.
        with self.lock:
            if start == len(self.header) and (not self.header or self.identity == identity):
                self.identity = identity
                self.header += block[:HEADER_SIZE - start]


def frame_blocks(handler, frame, path, info, access, local, start, count):
    """Follow decoder seeks sequentially. Drop a superseded fetch even during a Drive retry."""
    from .drive_stream import drive_ranges, shared_ranges

    class Stop:
        def is_set(self):
            return (time.monotonic() >= frame.deadline or handler.server.frame is not frame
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
    # Shared access was rechecked for this HTTP request, including a hit.
    identity = (info.get("ID"), info.get("ModTime"))
    with frame.lock:
        header = frame.header if frame.identity == identity else b""
    if start < len(header):
        amount = frame.take(min(count, len(header) - start))
        if not amount:
            return
        yield header[start:start + amount]
        start += amount
        count -= amount
        if not count or stop.wait(.008):
            return
    source = shared_ranges(info, access) if access else drive_ranges(path, info)
    if source:
        try:
            # Reserve each range before requesting it. The initial probe is
            # often abandoned as soon as ffmpeg finds the container index.
            chunk = HEADER_SIZE if not start else 1024**2
            while not stop.is_set() and (amount := frame.take(min(count, chunk))):
                for block in source.iter_range(start, amount, stop):
                    if start < HEADER_SIZE:
                        frame.remember(identity, start, block)
                    yield block
                    start += len(block)
                    count -= len(block)
                # Let a decoder that just read the index close its socket
                # before committing to the first large media request.
                if chunk == HEADER_SIZE and count and stop.wait(.008):
                    return
                chunk = min(chunk * 4, 2 * 1024**2)
        finally:
            source.close()


def frame_source(screen):
    if media_kind(screen.entry) != "video" or (screen.entry.get("Info") or {}).get("audio_only"):
        return None
    owner = screen.session or screen.browser
    if owner.local:
        return "local"
    return "shared" if share_params(owner.root) else "drive"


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


async def _url(root, entry):
    from .watch import address

    # A previous Watch process may still be playing. Do not restart it or
    # fall back to /media (which would buffer ahead and alter player stats).
    base, query = (await asyncio.to_thread(address)).split("/?", 1)
    if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", base):
        return None
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
        result = await client.post(
            base + "/api/frame", params={"token": query.removeprefix("token="), **share_params(root)},
            json={"path": entry["rel"], "root": root, "size": entry["Size"], "id": entry.get("ID")})
        if result.is_success:
            key = result.json().get("key")
            if isinstance(key, str) and re.fullmatch("[0-9a-f]{48}", key):
                return base + "/frame-media?key=" + key
    return None


async def extract(root, entry, local, seconds):
    async with asyncio.timeout(3 if local else 8):
        ffmpeg = tool("ffmpeg")
        source = await asyncio.to_thread(_file, root, entry) if local else await _url(root, entry)
        if not source:
            return b""
        # Allow containers, not playlists or external references. Never
        # combine local-file and network access in one decoder.
        args = [
            ffmpeg, "-nostdin", "-v", "error", "-filter_threads", "1", "-threads", "3",
            "-protocol_whitelist", "file" if local else "http,tcp",
            "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts",
            "-probesize", "262144", "-analyzeduration", "500000",
            "-ss", f"{seconds:.3f}", "-i", "/dev/fd/0" if local else source, "-map", "0:V:0", "-an", "-sn", "-dn",
            "-frames:v", "1", "-vf", "scale=320:180:force_original_aspect_ratio=decrease:flags=fast_bilinear",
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


class FrameRequests:
    """A single cancellable operation on the private menu pipe, independent of edit ACKs."""
    def __init__(self, app, send):
        self.app, self.send = app, send
        self.task = self.key = self.screen = None

    def visible(self):
        app = self.app
        return (app.visible_panel and app.screen_stack and app.screen is self.screen
                and self.screen.is_mounted and not app.picker)

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = self.key = self.screen = None

    async def submit(self, request):
        from .watch_view import WatchActions

        key, seconds = request.get("id"), request.get("value")
        if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9-]{1,64}", key):
            return
        if seconds is None:
            if key == self.key:
                await self.stop()
            return
        app = self.app
        screen = app.screen if app.screen_stack else None
        if (isinstance(screen, WatchActions) and request.get("screen") == app.handle(screen)
                and frame_source(screen) and type(seconds) in (int, float) and 0 <= seconds <= 7 * 86400):
            duration = ((screen.playback or {}).get("player", {}).get("duration")
                        or (screen.entry.get("Info") or {}).get("duration"))
            if type(duration) in (int, float) and duration > 0 and seconds <= duration:
                await self.stop()
                self.key, self.screen = key, screen
                if self.visible():
                    owner = screen.session or screen.browser
                    at = min(seconds, max(0, duration - .1))
                    self.task = asyncio.create_task(self.load(owner.root, screen.entry, owner.local, at))
                    return
        self.send(dict(thumbnail=key, jpeg=""))

    async def load(self, root, entry, local, seconds):
        try:
            data = await extract(root, entry, local, seconds)
        except Exception:
            # Optional preview only. The existing time label still works if
            # a codec, network or permission is unavailable. Never log URLs.
            data = b""
        if self.visible():
            self.send(dict(thumbnail=self.key, jpeg=base64.b64encode(data).decode("ascii")))
