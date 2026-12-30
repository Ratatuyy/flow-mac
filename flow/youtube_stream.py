"""Session-only, read-only range relay for IINA and optional simultaneous export."""
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, Future, wait
from contextlib import closing, contextmanager, suppress
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import socket
import sys
import threading
import time
from urllib.parse import urlsplit

import httpx

from .i18n import translate as _t
from .playback_stats import PlaybackStats
from .safety import FlowError
from .youtube_buffer import DiskBuffer, PAGE as _PAGE

# Deliver small pages as soon as they arrive, in larger, pooled CDN requests.
_WINDOW = 4 * 1024**2
_SUB_LIMIT = 4 * 1024**2
_RANGE = re.compile(r"bytes=([0-9]{0,19})-([0-9]{0,19})", re.I)
_CONTENT = re.compile(r"bytes ([0-9]{1,19})-([0-9]{1,19})/([0-9]{1,19})", re.I)
_MIME = {"mp4": "video/mp4", "m4a": "audio/mp4", "webm": "video/webm", "vtt": "text/vtt"}
_ALLOWED = {"accept", "accept-language", "user-agent"}


def _media_priority(response, enabled):
    # Darwin sys/socket.h: SO_NET_SERVICE_TYPE, NET_SERVICE_TYPE_AV / BE.
    # Best effort only. Reset a pooled socket when playback catches up.
    if sys.platform == "darwin":
        with suppress(AttributeError, OSError, ValueError, TypeError):
            stream = response.extensions.get("network_stream")
            if stream:
                sock = stream.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, 0x1116, 6 if enabled else 0)


def _failure():
    return FlowError(_t("Облачный поток прерван. Повторите открытие видео."))


def _cache_limit(cache_mb):
    return max(0, min(int(cache_mb), 512)) * 1024**2


def _url(name, value):
    # Check every hop before constructing the request. No userinfo, custom
    # ports, proxies, other origins, or caller-controlled request targets.
    if not isinstance(value, str) or not value.isascii() or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        raise _failure()
    try:
        parsed = urlsplit(value)
        host = parsed.netloc.lower().removesuffix(":443")
        if parsed.scheme == "https" and not parsed.fragment:
            if name == "sub":
                if host == "www.youtube.com" and parsed.path == "/api/timedtext":
                    return value
            elif re.fullmatch(r"(?:[a-z0-9-]+\.)*googlevideo\.com", host):
                return value
    except ValueError:
        pass
    raise _failure()


def _validate(tracks):
    if not isinstance(tracks, dict) or "video" not in tracks or tracks.keys() - {"video", "audio", "sub"}:
        raise _failure()
    result = {}
    for name, track in tracks.items():
        ext = track.get("ext")
        if ext not in (_MIME if name != "sub" else {"vtt"}) or not track.get("format_id"):
            raise _failure()
        headers = {k.lower(): v for k, v in track.get("headers", {}).items()
                   if k.lower() in _ALLOWED and isinstance(v, str) and v.isascii() and v.isprintable()}
        headers["accept-encoding"] = "identity"
        size = track.get("size") or 0
        if not isinstance(size, int) or not 0 <= size < 2**63:
            raise _failure()
        result[name] = dict(url=_url(name, track["url"]), ext=ext, headers=headers,
                            size=size, format_id=track["format_id"])
    return result


def _requested(header, size):
    """A single byte range, with an exclusive stop. Supports suffix seeks."""
    if header is None:
        return 0, size
    match = _RANGE.fullmatch(header.strip())
    if not match or not any(match.groups()):
        raise ValueError
    left, right = match.groups()
    start = int(left) if left else max(0, size - int(right))
    stop = min(size, int(right) + 1) if right and left else size
    if start >= stop:
        raise ValueError
    return start, stop


class Stream:
    def __init__(self, tracks, refresh, *, cache_mb=64, standby=False):
        self._tracks = _validate(tracks)
        self._refresh = refresh
        self._refresh_lock = threading.Lock()
        self._last_refresh = -float("inf")
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._pending = {}
        self._slots = threading.BoundedSemaphore(8)
        self._cache = OrderedDict()
        self._cached = self._epoch = 0
        self._limit = _cache_limit(cache_mb)
        self._policy = self._disk = None
        self._retired = threading.Event()
        self._accelerated = self._priority = self._preparing_all = False
        self._full = False
        self._ahead = threading.BoundedSemaphore(2)
        self._last_player = None
        self._stats = PlaybackStats()
        self._stats.source("stream", "youtube", None)
        # Use the low-level pool so httpx never logs a signed URL at INFO,
        # persists cookies, or follows a redirect on behalf of this stream.
        self._pool = httpx.HTTPTransport(trust_env=False, limits=httpx.Limits(max_connections=10))
        self.urls = {}
        self._server = None
        if not standby:
            self._listen()

    def _listen(self):
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.stream = self
        self._host = "127.0.0.1:" + str(self._server.server_port)
        self._paths = {key: f"/{secrets.token_urlsafe(24)}/{key}.{track['ext']}"
                       for key, track in self._tracks.items()}
        self.urls = {key: "http://" + self._host + path for key, path in self._paths.items()}
        self._thread = threading.Thread(target=self._server.serve_forever, args=(.1,),
                                        name="Flow YouTube", daemon=True)
        self._thread.start()

    def prime(self):
        """Claim two pages of each A/V input. No local server until playback."""
        with self._lock:
            if self._server or self._closed.is_set():
                return
            for name in ("video", "audio"):
                if name in self._tracks:
                    self._page(name, 0, 2 * _PAGE, prime=True)

    def prepare_playback(self, *, timeout=18):
        """Prove both selected streams work before opening a waiting player.

        A cover and preview frames come from different servers. Join the
        existing first-page reads, including any speculative warm-up, and
        keep those bytes for IINA. Never wait for optional subtitles here.
        """
        deadline = time.monotonic() + timeout
        pending = {}
        names = [key for key in ("video", "audio") if key in self.urls]
        try:
            while names or pending:
                for name in names:
                    page = self._page(name, 0, _PAGE, startup=True)
                    if isinstance(page, Future):
                        pending[page] = name
                names.clear()
                if not pending:
                    return
                ready, _ = wait(pending, timeout=max(0, deadline - time.monotonic()), return_when=FIRST_COMPLETED)
                if not ready:
                    raise TimeoutError
                for future in ready:
                    name = pending.pop(future)
                    if future.result() is None:
                        # A speculative read failed. Retry with the normal
                        # playback policy, including one shared URL refresh.
                        names.append(name)
        except TimeoutError:
            raise FlowError(_t("YouTube не ответил вовремя. Проверьте подключение и нажмите «Повторить».")) from None
        except FlowError:
            raise FlowError(_t("YouTube не передал видео или звук. Нажмите «Повторить» или выберите другое качество.")) from None

    def activate(self, tracks, refresh, *, cache_mb):
        """Adopt a pending or completed warm-up, including its open connections."""
        current = _validate(tracks)
        with self._lock:
            if self._server or self._closed.is_set():
                raise _failure()
            for name in ("video", "audio"):
                previous, selected = self._tracks.get(name), current.get(name)
                if previous and selected and not selected["size"]:
                    selected["size"] = previous["size"]
                if previous != selected:
                    raise _failure()
            self._tracks = current
            self._refresh = refresh
            self._limit = _cache_limit(cache_mb)
            if self._cached > self._limit:
                self.clear_cache()
            # The time spent choosing quality isn't part of the speed graph.
            self._stats = PlaybackStats()
            self._stats.source("stream", "youtube", None)
            self._stats.received("stream", self._cached)
            self._listen()
        return self

    def configure(self, video_id, policy, *, full=False):
        """Enable storage only after Play, never while a link is being edited."""
        with self._lock:
            self._policy = policy
            self._priority = policy.priority
            self._accelerated = policy.adaptive
        try:
            self._attach_disk(video_id, full)
        except BlockingIOError:
            # Open the new movie first. The previous IINA session releases
            # its lease only *after* this player successfully starts.
            with suppress(RuntimeError):
                threading.Thread(target=self._retry_disk, args=(video_id, full),
                                 name="Flow video cache handover", daemon=True).start()

    def _retry_disk(self, video_id, full):
        for delay in (.25, .5, 1, 2, 3, 5, 10, 15):
            if self._retired.wait(delay):
                return
            try:
                self._attach_disk(video_id, full)
                return
            except BlockingIOError:
                continue

    def _attach_disk(self, video_id, full):
        store = DiskBuffer.open(self._policy, video_id, report_busy=True)
        with self._lock:
            if self._retired.is_set():
                if store:
                    store.close(wait=False)
                return
            self._disk = store
            self._full = bool(full and store)
            if store:
                for (name, offset), data in self._cache.items():
                    store.submit(name, offset, data, self._tracks[name])

    def observe(self, player):
        """Respond to real player pressure, not a low speed on a full buffer."""
        with self._lock:
            if self._retired.is_set() or not self._policy or not player.get("fresh"):
                return
            policy = self._policy
            previous, self._last_player = self._last_player, player
            reserve = player.get("reserve")
            active = player.get("state") == "playing" and not player.get("paused")
            low = min(policy.maximum * .5, max(policy.minimum * 2, 5))
            high = min(policy.maximum * .9, max(policy.minimum * 4, 12))
            if not active or player.get("remaining_cached"):
                pressure = False
            elif player.get("buffering") or reserve is None or reserve < low:
                pressure = True
            else:
                earlier = (previous or {}).get("reserve")
                falling = earlier is not None and reserve <= earlier - .5
                pressure = reserve < high and (self._accelerated or self._priority or falling)
            self._accelerated = policy.adaptive and pressure
            self._priority = policy.priority and pressure
            if self._full and active and self._disk and all(
                    t["size"] for key, t in self._tracks.items() if key != "sub"):
                self._full = False
                self._preparing_all = True
                try:
                    threading.Thread(target=self._prepare_all, name="Flow YouTube buffer", daemon=True).start()
                except RuntimeError:
                    self._preparing_all = False

    def _prepare_all(self):
        # At most one extra range at a time. Alternate by relative position
        # so a video larger than the limit also gets its matching audio.
        try:
            with self._lock:
                sizes = {k: t["size"] for k, t in self._tracks.items() if k != "sub"}
                store = self._disk
            if not store:
                return
            offsets = dict.fromkeys(sizes, 0)
            budget = store.capacity
            while offsets and budget >= _PAGE and not self._retired.is_set():
                if store.full or store.failed:
                    break
                if self._priority or store.writes.qsize() > 8:
                    self._retired.wait(.15)
                    continue
                name = min(offsets, key=lambda key: offsets[key] / sizes[key])
                offset = offsets[name]
                stop = min(sizes[name], offset + min(_WINDOW, budget))
                data = self._page(name, offset, stop, background=True)
                if not data:
                    break
                if not store.contains(name, offset) and not self._retired.is_set():
                    # Revisit hot RAM pages that arrived before disk handover.
                    store.submit(name, offset, data, self._track(name))
                offsets[name] += len(data)
                budget -= _PAGE
                if offsets[name] >= sizes[name]:
                    del offsets[name]
        except (FlowError, OSError, RuntimeError):
            pass  # The optional fill must never interrupt the player's own request.
        finally:
            self._preparing_all = False

    def snapshot(self):
        result = self._stats.snapshot("stream")
        with self._lock:
            sizes = [track["size"] for key, track in self._tracks.items() if key != "sub"]
            result.update(size=sum(sizes) if all(sizes) else 0, cached=self._cached)
            if self._policy:
                disk = self._disk
                result.update(minimum=self._policy.minimum, maximum=self._policy.maximum,
                              target=self._policy.maximum, adaptive=self._policy.adaptive,
                              priority=self._policy.priority, accelerated=self._accelerated,
                              preparing_all=self._preparing_all, disk_limit=disk.capacity if disk else 0,
                              disk_cached=disk.current if disk else 0, disk_full=bool(disk and (disk.full or disk.failed)))
        return result

    def clear_cache(self):
        with self._lock:
            self._epoch += 1
            self._cache.clear()
            self._cached = 0

    def retire(self):
        """IINA ended. Let an existing export finish without retaining media."""
        with self._lock:
            if self._retired.is_set():
                return
            self._retired.set()
            self._accelerated = self._priority = False
            disk, self._disk = self._disk, None
            self.clear_cache()
        if disk:
            disk.close(wait=False)

    def close(self):
        self.retire()
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self.clear_cache()
            self._refresh = None
            self._tracks.clear()
            self.urls.clear()
            for waiting in self._pending.values():
                waiting.set_exception(_failure())
            self._pending.clear()
        if self._server:
            if self._thread.is_alive():
                self._server.shutdown()
            self._server.server_close()
        self._pool.close()

    def _track(self, name):
        with self._lock:
            if self._closed.is_set():
                raise _failure()
            return self._tracks[name]

    def _renew(self, name, expired):
        # A/V can expire simultaneously. Refresh both with one resolver call.
        with self._refresh_lock:
            if self._track(name) is not expired:
                return
            callback = self._refresh
            if not callback or time.monotonic() - self._last_refresh < 10:
                raise _failure()
            self._last_refresh = time.monotonic()
            try:
                fresh = _validate(callback())
            except Exception:
                raise _failure() from None
            with self._lock:
                if self._closed.is_set() or fresh.keys() != self._tracks.keys():
                    raise _failure()
                for key, old in self._tracks.items():
                    new = fresh[key]
                    if (new["format_id"] != old["format_id"] or new["ext"] != old["ext"]
                            or old["size"] and new["size"] and old["size"] != new["size"]):
                        raise _failure()
                    new["size"] = old["size"] or new["size"]
                self._tracks = fresh

    @contextmanager
    def _request(self, name, track, start, stop, *, prime=False):
        url = track["url"]
        headers = track["headers"].copy()
        if name != "sub":
            headers["range"] = f"bytes={start}-{stop - 1}"
        timeout = httpx.Timeout(2) if prime else httpx.Timeout(12, connect=6, pool=4)
        for _ in range(1 if prime else 3):
            if self._closed.is_set():
                raise _failure()
            req = httpx.Request("GET", url, headers=headers, extensions={"timeout": timeout.as_dict()})
            with closing(self._pool.handle_request(req)) as response:
                if response.status_code not in (301, 302, 303, 307, 308):
                    _media_priority(response, self._priority)
                    yield response
                    return
                url = _url(name, response.headers.get("location", ""))
        raise _failure()

    def _size(self, name, total):
        with self._lock:
            target = self._track(name)
            if total <= 0 or target["size"] not in (0, total):
                raise _failure()
            target["size"] = total

    def _fetch(self, name, start, stop, *, prime=False):
        """Retry only bytes that were not published. Never splice another format."""
        renewed = False
        for attempt in range(5):
            track = self._track(name)
            try:
                with self._request(name, track, start, stop, prime=prime) as response:
                    status = response.status_code
                    if prime and status not in (200, 206):
                        raise _failure()  # No retry or sign-in for speculative reads.
                    if status in (401, 403, 410) and not renewed:
                        renewed = True
                    elif status == 408 or 500 <= status <= 599:
                        raise httpx.ReadError("Temporary upstream failure")
                    elif name == "sub" and status == 200:
                        payload = bytearray()
                        for data in response.iter_bytes(65536):
                            if len(payload) + len(data) > _SUB_LIMIT or self._closed.is_set():
                                raise _failure()
                            payload.extend(data)
                        self._size(name, len(payload))
                        self._stats.received("stream", len(payload))
                        yield bytes(payload)
                        return
                    elif status in (200, 206):
                        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                            raise _failure()
                        # Captive portals and provider error pages can return
                        # HTTP 200. Do not offer HTML to IINA as a movie.
                        mime = response.headers.get("Content-Type", "").partition(";")[0].lower().strip()
                        if name != "sub" and (mime.startswith("text/") or mime in {
                                "application/json", "application/xml", "application/xhtml+xml"}):
                            raise _failure()
                        length = response.headers.get("Content-Length")
                        match = _CONTENT.fullmatch(response.headers.get("Content-Range", ""))
                        if status == 206 and match:
                            first, last, total = map(int, match.groups())
                            if first != start or last + 1 != min(stop, total):
                                raise _failure()
                        elif status == 200 and start == 0 and length and 0 < int(length) <= stop and not match:
                            # Some small objects are served as a single complete response.
                            total = int(length)
                        else:
                            raise _failure()
                        stop = min(stop, total)
                        if stop <= start or (length is not None and int(length) != stop - start):
                            raise _failure()
                        self._size(name, total)
                        for data in response.iter_bytes(_PAGE):
                            if self._closed.is_set():
                                raise _failure()
                            if not prime:
                                self._stats.received("stream", len(data))
                            if len(data) != min(_PAGE, stop - start):
                                raise httpx.ReadError("Truncated page")
                            start += len(data)
                            yield data
                            if start == stop:
                                return
                        raise httpx.ReadError("Truncated range")
                    else:
                        raise _failure()
                self._renew(name, track)
            except httpx.TransportError:
                if prime or attempt == 4 or self._closed.wait(.25 * 2**attempt):
                    break
        raise _failure()

    def _fill(self, name, claims, stop, epoch, prime=False, speculative=False):
        # Read independently of the local socket. A paused IINA process must
        # not stall another reader saving the same movie.
        done = 0
        try:
            start = claims[0][1]
            with closing(self._fetch(name, start, stop, prime=prime)) as incoming:
                for index, data in enumerate(incoming):
                    key = claims[index]
                    with self._lock:
                        if self._closed.is_set():
                            return
                        if prime:
                            self._stats.received("stream", len(data))
                        if epoch == self._epoch and self._disk:
                            self._disk.submit(name, key[1], data, self._tracks[name])
                        if epoch == self._epoch and len(data) <= self._limit and not self._retired.is_set():
                            while self._cached + len(data) > self._limit:
                                self._cached -= len(self._cache.popitem(last=False)[1])
                            self._cache[key] = data
                            self._cached += len(data)
                        self._pending.pop(key).set_result(data)
                        done += 1
        except Exception:
            # Unfulfilled requests below are woken with a redacted error.
            pass
        finally:
            with self._lock:
                for key in claims[done:]:
                    waiting = self._pending.pop(key, None)
                    if waiting:
                        if prime:
                            # A playback reader may have joined a speculative
                            # request. Give it the normal retry policy on miss.
                            waiting.set_result(None)
                        else:
                            waiting.set_exception(_failure())
            self._slots.release()
            if speculative:
                self._ahead.release()

    def _page(self, name, offset, stop, *, prime=False, background=False, startup=False):
        key = (name, offset)
        if self._disk:
            # A slow volume cannot hold up UI snapshots, seeks or retirement.
            with self._lock:
                store = self._disk if key not in self._cache and key not in self._pending else None
            if store and store.contains(name, offset):
                if prime:
                    return
                data = store.read(name, offset)
                if data and not self._retired.is_set():
                    return data
        with self._lock:
            if self._closed.is_set():
                raise _failure()
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            waiting = self._pending.get(key)
            if waiting is None:
                # Claim one contiguous window. Limit speculative reads after
                # seeks and split the cache between video, sound and export.
                speculative = (prime or background) and self._server is not None
                if speculative and (self._retired.is_set() or not self._ahead.acquire(False)):
                    return
                if not self._slots.acquire(False):
                    if speculative:
                        self._ahead.release()
                        return
                    raise _failure()
                known = self._tracks[name]["size"]
                window = _PAGE if self._retired.is_set() else min(_WINDOW, max(_PAGE, self._limit // 4))
                finish = min(stop, offset + window)
                if known:
                    finish = min(known, (finish + _PAGE - 1) // _PAGE * _PAGE)
                claims = []
                for at in range(offset, finish, _PAGE):
                    candidate = (name, at)
                    if candidate in self._pending or candidate in self._cache or (
                            at != offset and self._disk and self._disk.contains(name, at)):
                        finish = at
                        break
                    claims.append(candidate)
                    self._pending[candidate] = Future()
                waiting = self._pending[key]
                try:
                    threading.Thread(target=self._fill, args=(name, claims, finish, self._epoch, prime or background,
                                                             speculative),
                                     name="Flow media range", daemon=True).start()
                except RuntimeError:
                    for claimed in claims:
                        self._pending.pop(claimed)
                    self._slots.release()
                    if speculative:
                        self._ahead.release()
                    raise _failure() from None
        if startup:
            return waiting
        if not prime:
            data = waiting.result()
            return self._page(name, offset, stop) if data is None and not background else data

    def _pages(self, name, offset, stop, *, export=False):
        window = min(_WINDOW, max(_PAGE, self._limit // 4))
        next_ahead = offset
        while offset < stop:
            if export and self._priority:
                # Only our own optional save request yields, never IINA. Keep
                # serving it even when a slow connection cannot fill the buffer.
                self._retired.wait(.08)
            data = self._page(name, offset, stop)
            if (not export and name == "video" and self._accelerated and offset >= next_ahead
                    and offset + window < stop):
                next_ahead = offset + window
                with suppress(FlowError):
                    self._page(name, next_ahead, stop, prime=True)
            yield offset, data
            offset += len(data)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(12)
        self.active = set()
        self.lock = threading.Lock()
        super().__init__(*args)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        request.settimeout(12)
        with self.lock:
            self.active.add(request)
        super().process_request(request, address)

    def shutdown_request(self, request):
        with self.lock:
            if request in self.active:
                self.active.remove(request)
                self.slots.release()
        super().shutdown_request(request)

    def server_close(self):
        with self.lock:
            for request in self.active:
                with suppress(OSError):
                    request.shutdown(socket.SHUT_RDWR)
        super().server_close()

    def handle_error(self, *args):
        # Never print a traceback containing a private URL or a local token.
        pass


class _Handler(BaseHTTPRequestHandler):
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def _reply(self, code, **headers):
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), str(value))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        stream = self.server.stream
        if (self.headers.get_all("Host") != [stream._host] or "Origin" in self.headers
                or not self.path.isascii() or len(self.headers.get_all("Range", [])) > 1):
            return self._reply(403)
        name = next((key for key, path in stream._paths.items() if hmac.compare_digest(path, self.path)), None)
        if not name:
            return self._reply(404)
        started = False
        try:
            track = stream._track(name)
            size = track["size"]
            if not size:
                stream._page(name, 0, _PAGE)
                size = stream._track(name)["size"]
            header = self.headers.get("Range")
            try:
                start, stop = _requested(header, size)
            except ValueError:
                return self._reply(416, Content_Range=f"bytes */{size}")
            mime = _MIME.get(track["ext"], "application/octet-stream")
            if name == "audio":
                mime = mime.replace("video/", "audio/")
            headers = dict(Accept_Ranges="bytes", Content_Length=stop - start, Content_Type=mime)
            if header is not None:
                headers["Content_Range"] = f"bytes {start}-{stop - 1}/{size}"
            if self.command == "HEAD":
                return self._reply(206 if header else 200, **headers)
            offset = 0 if name == "sub" else start // _PAGE * _PAGE
            self.connection.settimeout(None)  # Playback may be paused indefinitely.
            export = self.headers.get("X-Flow-Export") == "1"
            with closing(stream._pages(name, offset, stop, export=export)) as pages:
                for at, block in pages:
                    if not started:
                        self._reply(206 if header else 200, **headers)
                        started = True
                    part = memoryview(block)[max(start - at, 0):stop - at]
                    self.wfile.write(part)
                    stream._stats.delivered("stream", len(part))
        except (FlowError, httpx.HTTPError, OSError, ValueError, StopIteration):
            if not started:
                self._reply(502)
