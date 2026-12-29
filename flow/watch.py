from __future__ import annotations

import math
import hmac
import json
import mimetypes
import re
import secrets
import subprocess
import tempfile
import threading
import time
import webbrowser
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlencode
from .config import HOME, config, tool
from .db import Database
from .safety import FlowError, Lock, join, safe_relative
from .storage import listing, stat_file
from .cloud_errors import cloud_problem
from . import __version__, drive_links, i18n
from .i18n import translate as _t
from .web_language import asset
from .watch_cache import using_prepared


class MetadataCache:
    def __init__(self):
        self.values = {}
        self.lock = threading.RLock()
        self.loading = {}

    def put(self, key, value):
        with self.lock:
            self.values[key] = (time.monotonic(), value)
            while len(self.values) > 256:
                self.values.pop(next(iter(self.values)))

    def get(self, key, loader):
        # A slow Drive folder must not stall reads for the current video or
        # another folder. Only callers asking for this same key wait together.
        while True:
            with self.lock:
                cached = self.values.get(key)
                if cached and time.monotonic() - cached[0] < 30:
                    return cached[1]
                pending = self.loading.get(key)
                if pending is None:
                    self.loading[key] = pending = threading.Event()
                    break
            pending.wait()
        try:
            value = loader()
            if value is not None:
                self.put(key, value)
            return value
        finally:
            with self.lock:
                self.loading.pop(key).set()


METADATA = MetadataCache()
STREAM_ERRORS = MetadataCache()


def media_info(path):
    if drive_links.is_shared(path):
        # A listing or a prepared copy is not proof of current access.
        from .drive_stream import require_shared_file
        return require_shared_file(stat_file(path))
    return METADATA.get(("stat", path), lambda: stat_file(path))


def folder_entries(path, *, refresh=False):
    if drive_links.is_shared(path):
        return drive_links.list_folder(path)
    if refresh:
        with METADATA.lock:
            METADATA.values.pop(("list", path), None)

    def load():
        items = listing(path, cancel=lambda: False)
        for f in items:
            METADATA.put(("stat", join(path, f["Path"])), f)
        return items

    return METADATA.get(("list", path), load)


def watch_positions(root, path=None, position=None):
    """Positions belong to a library root; atomic writes avoid losing other tabs' updates."""
    db = Database()
    with db.connect() as c:
        read = "SELECT value FROM settings WHERE key='watch_positions_v2'"
        if path is None:
            row = c.execute(read).fetchone()
            if row:
                return json.loads(row[0]).get(root, {})
        from .strip_prepare import foreground
        foreground()
        # Serialize legacy migration and updates, not routine reads.
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(read).fetchone()
        if row:
            libraries = json.loads(row[0])
        else:
            old = c.execute("SELECT value FROM settings WHERE key='watch_positions'").fetchone()
            legacy_root = config()['watch_root'] if root.startswith('/') or drive_links.is_shared(root) else root
            libraries = {legacy_root: json.loads(old[0]) if old else {}}
        values = libraries.setdefault(root, {})
        if path is not None:
            if not isinstance(position, (int, float)) or not math.isfinite(position) or not 0 <= position <= 1e7:
                raise FlowError(_t("Неверная позиция просмотра"))
            values.pop(path, None)
            values[path] = position
            while len(values) > 2000:
                values.pop(next(iter(values)))
        if path is None and row:
            return dict(values)
        c.execute(
            "INSERT OR REPLACE INTO settings VALUES('watch_positions_v2',?)",
            (json.dumps(libraries, ensure_ascii=False),),
        )
        return dict(values)


def external_player():
    for name in ("IINA", "VLC"):
        if any((base / (name + ".app")).is_dir() for base in (Path("/Applications"), Path.home() / "Applications")):
            return name
    return None


def player_command(player, url, rel):
    if player == 'IINA':
        # Deliver per-playback options to the running instance. iina-cli starts
        # another application process and leaves multiple independent players.
        url = 'iina://open?' + urlencode({'url': url, 'new_window': '1',
            'mpv_cache': 'yes', 'mpv_cache-secs': '180',
            'mpv_demuxer-max-bytes': str(512 * 1024**2),
            'mpv_demuxer-readahead-secs': '180', 'mpv_cache-pause-wait': '30',
            'mpv_network-timeout': '60'})
    # Launch Services also delivers the URL to an already-running player.
    return ["/usr/bin/open", "-a", player, url]


def token():
    db = Database()
    value = db.setting("watch_token")
    if not value:
        value = secrets.token_urlsafe(32)
        db.set_setting("watch_token", value)
    return value


def address():
    return f"http://127.0.0.1:{config()['watch_port']}/?token={token()}"


class Handler(BaseHTTPRequestHandler):
    server_version = "FlowWatch/1.0"
    # Pipe reads can be small. Nagle + delayed ACK otherwise throttles loopback playback.
    disable_nagle_algorithm = True

    def log_message(self, *args):
        # Never log signed URLs or the local access token.
        return

    def reply(self, code, data, ctype="application/json; charset=utf-8"):
        payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if code == 503:
            self.send_header("Retry-After", "60")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def authorized(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            self.reply(403, {"error": _t("Неверный адрес сервера")})
            return None
        if parsed.path == "/frame-media" and self.command in ("GET", "HEAD"):
            from .watch_library import share_params
            frame = self.server.frames.lookup(query.get("key", [""])[0])
            if not frame:
                self.reply(403, {})
                return None
            # The scoped key grants only this lease, never arbitrary paths
            # or a caller-supplied share, root or prepared cache key.
            self.frame = frame
            self.frame_sequence = frame.sequence
            self.root = frame.root
            self.share_args = share_params(frame.root)
            return parsed, query
        provided = query.get("token", [""])[0]
        if not provided.isascii() or not hmac.compare_digest(provided, token()):
            self.reply(403, {"error": _t("Откройте просмотр командой flow watch")})
            return None
        self.share_args = {}
        if "share" in query:
            shares = query["share"]
            if len(shares) != 1 or not re.fullmatch(r"[0-9a-f]{32}", shares[0]):
                self.reply(400, {"error": _t("Недопустимый путь")})
                return None
            self.root = f"flowshare-{shares[0]}:"
            try:
                self.share_title = drive_links.title(self.root)
            except FlowError as error:
                self.reply(404, {"error": str(error)})
                return None
            self.share_args = {"share": shares[0]}
        else:
            self.root = config()["watch_root"]
            if drive_links.is_shared(self.root):
                self.reply(400, {"error": _t("Недопустимый путь")})
                return None
        return parsed, query

    def media_url(self, rel, **options):
        query = urlencode({"path": rel, "token": token(), **self.share_args, **options})
        return f"http://127.0.0.1:{self.server.server_port}/media?{query}"

    def browser_session(self, identifier):
        session = self.server.browser.get(identifier)
        if session.root != self.root:
            raise FlowError(_t("Сеанс просмотра завершён. Откройте видео заново."))
        return session

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        auth = self.authorized()
        if not auth:
            return
        parsed, q = auth
        self.streaming_started = False
        try:
            if parsed.path in ("/", "/player", "/watch.js"):
                # A running local server follows language changes on the next page load.
                i18n.LANGUAGE = i18n.saved_language()
                name = {"/": "watch.html", "/player": "player.html", "/watch.js": "watch.js"}[parsed.path]
                self.reply(200, asset(name, i18n.LANGUAGE),
                           'text/html; charset=utf-8' if name.endswith('.html') else 'text/javascript; charset=utf-8')
            elif parsed.path == '/api/positions':
                data = {'positions': watch_positions(self.root), 'show_progress': config()['watch_show_progress']}
                if self.share_args and (rel := safe_relative(q.get("path", [""])[0])):
                    data['name'] = drive_links.folder_title(self.root, rel).rsplit('/', 1)[-1] or self.share_title
                self.reply(200, data)
            elif parsed.path == '/api/info':
                rel = safe_relative(q.get('path', [''])[0])
                if not rel:
                    raise FlowError(_t('Выберите файл'))
                root = self.root
                location = join(root, rel)
                actual = media_info(location)
                if not actual or actual.get('IsDir'):
                    raise FlowError(_t('Видео не найдено'))
                from .watch_catalog import cached, remember
                info = cached(location, actual['Size'])
                if not info:
                    url = self.media_url(rel)
                    # A single background metadata probe cannot multiply cloud traffic.
                    if not self.server.info_slot.acquire(blocking=False):
                        self.reply(202, {'info': {}})
                        return
                    try:
                        info = self.server.browser.describe(root, rel, url)
                        remember(location, actual['Size'], info)
                    finally:
                        self.server.info_slot.release()
                self.reply(200, {'info': info})
            elif parsed.path == "/health":
                self.reply(200, {"app": "flow-watch", "version": __version__, "shared": True})
            elif parsed.path == '/api/playback-status':
                rel = safe_relative(q.get('path', [''])[0])
                if not rel:
                    raise FlowError(_t('Выберите видео'))
                root = self.root
                # Cached local values only: no stat/probe/Drive request on this path.
                path = join(root, rel)
                player = (self.server.playback.browser_snapshot(path) if q.get("player") == ["browser"]
                          else self.server.player_sync.playback_snapshot(root, rel))
                self.reply(200, {'player': player, 'transfer': self.server.playback.snapshot(path)})
            elif parsed.path == '/api/prepare-status':
                rel = safe_relative(q.get('path', [''])[0])
                if not rel:
                    raise FlowError(_t('Выберите видео'))
                path = join(self.root, rel)
                info = media_info(path)
                if not info or info.get('IsDir'):
                    raise FlowError(_t('Видео не найдено'))
                self.reply(200, self.server.prepared.status(path, info))
            elif parsed.path == "/api/folder-size":
                rel = safe_relative(q.get("path", [""])[0])
                root = self.root
                if self.share_args:
                    self.reply(400, {"error": _t("Выберите файл")})
                    return
                result = self.server.folder_totals.get(join(root, rel) if rel else root,
                                                       refresh=q.get("refresh") == ["1"])
                self.reply(200, {"root": root, "path": rel, **result})
            elif parsed.path == "/api/list":
                rel = safe_relative(q.get("path", [""])[0])
                root = self.root
                self.reply(
                    200,
                    {
                        "root": root,
                        **({"shared": True, "title": self.share_title,
                            "breadcrumb": drive_links.folder_title(root, rel)} if self.share_args else {}),
                        "path": rel,
                        "entries": self.entries(root, rel, refresh=q.get("refresh") == ["1"]),
                        "show_progress": config()["watch_show_progress"],
                        "positions": watch_positions(root),
                        "player": external_player(),
                        "timeline": True,
                    },
                )
            elif parsed.path == "/frame-media":
                slots = self.server.probe_slots if self.frame.lane else self.server.frame_slots
                if not slots.acquire(timeout=.25):
                    self.reply(429, {})
                    return
                try:
                    if not self.server.frames.active(self.frame):
                        self.reply(404, {})
                        return
                    self.media(self.frame.rel, frame=self.frame)
                finally:
                    slots.release()
            elif parsed.path == "/media":
                self.media(
                    safe_relative(q.get("path", [""])[0]), prefill=(16 if q.get("prebuffer") == ["1"] else 1) * 1024**2,
                    prepared_key=q.get('prepared', [''])[0]
                )
            elif parsed.path == '/browser-original':
                self.original(safe_relative(q.get('path', [''])[0]), float(q.get('start', ['0'])[0]))
            elif parsed.path == "/api/media-error":
                rel = safe_relative(q.get("path", [""])[0])
                key = join(self.root, rel)
                self.reply(200, {"problem": STREAM_ERRORS.get(key, lambda: None)})
            elif parsed.path == "/hls.min.js":
                self.reply(200, Path(__file__).with_name("hls.min.js").read_bytes(), "text/javascript; charset=utf-8")
            elif parsed.path == "/browser-playlist":
                session = self.browser_session(q.get("session", [""])[0])
                self.reply(
                    200, session.playlist(token(), float(q.get("start", ["0"])[0])), "application/vnd.apple.mpegurl"
                )
            elif parsed.path == "/browser-segment":
                session = self.browser_session(q.get("session", [""])[0])
                if self.share_args:
                    media_info(join(self.root, session.rel))
                self.reply(200, session.segment(int(q.get("number", ["-1"])[0])), "video/mp2t")
            elif parsed.path == "/api/browser-status":
                session = self.browser_session(q.get("session", [""])[0])
                self.reply(200, {"ready_seconds": session.ready_seconds(float(q.get("position", ["0"])[0]))})
            else:
                self.reply(404, {"error": _t("Страница не найдена")})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:
            if parsed.path == "/frame-media":
                if not self.streaming_started:
                    self.reply(404, {})
                self.close_connection = True
                return
            problem = cloud_problem(e)
            if parsed.path == '/api/list' and isinstance(e, drive_links.MissingLink):
                problem['missing'] = True
            if self.share_args:
                detail = problem.pop("details", None)
                if detail and isinstance(e, FlowError):
                    problem["error"] = detail
            if parsed.path == "/media":
                try:
                    rel = safe_relative(q.get("path", [""])[0])
                    STREAM_ERRORS.put(join(self.root, rel), problem)
                except FlowError:
                    pass
            if self.streaming_started:
                self.close_connection = True
            else:
                try:
                    self.reply(503 if problem["code"] == "rate_limit" else 502, problem)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The player may close while the cloud request retries.

    def do_POST(self):
        auth = self.authorized()
        if not auth:
            return
        parsed, q = auth
        origin = self.headers.get("Origin", "")
        if origin and origin not in (
            f"http://127.0.0.1:{self.server.server_port}",
            f"http://localhost:{self.server.server_port}",
        ):
            self.reply(403, {"error": _t("Чужой источник запроса")})
            return
        length = int(self.headers.get("Content-Length", 0))
        if length > 4096:
            self.reply(413, {"error": _t("Слишком большой запрос")})
            return
        try:
            data = json.loads(self.rfile.read(length))
            if parsed.path in ("/api/frame", "/api/frame-sample"):
                from .safety import remote
                from .watch_frames import FrameLease
                from .watch_library import VIDEO
                rel = safe_relative(data["path"])
                if (self.root != data["root"] or not remote(self.root)
                        or Path(rel).suffix.lower() not in VIDEO or type(data["size"]) is not int
                        or data["size"] <= 0):
                    self.reply(400, {})
                    return
                lane = data.get("lane", 0)
                sample = parsed.path == "/api/frame-sample"
                if (type(lane) is not int or lane not in (0, 1, 2) or bool(lane) != sample
                        or (sample and (self.share_args or not isinstance(data.get("id"), str) or not data["id"]))):
                    self.reply(400, {})
                    return
                frame = FrameLease(self.root, rel, data["size"], data.get("id"), lane)
                self.server.frames.issue(frame)
                self.reply(200, {"key": frame.key})
            elif parsed.path == "/api/browser-sample":
                rel = safe_relative(str(data["path"]))
                if not rel:
                    raise FlowError(_t("Выберите видео"))
                self.server.playback.browser_report(join(self.root, rel), data)
                self.reply(200, {"ok": True})
            elif parsed.path == "/api/position":
                key = safe_relative(str(data["path"]))
                position = float(data["position"])
                watch_positions(self.root, key, position)
                self.reply(200, {"saved": True})
            elif parsed.path == '/api/prepare':
                rel = safe_relative(str(data['path']))
                if not rel:
                    raise FlowError(_t('Выберите видео'))
                path = join(self.root, rel)
                info = media_info(path)
                if not info or info.get('IsDir') or info.get('Size', 0) <= 0:
                    raise FlowError(_t('Видео не найдено'))
                if data.get('cancel'):
                    self.server.prepared.cancel(path, info)
                    self.reply(200, self.server.prepared.status(path, info))
                else:
                    from .drive_stream import drive_ranges
                    self.reply(200, self.server.prepared.prepare(path, info, lambda: drive_ranges(path, info)))
            elif parsed.path == "/api/open-player":
                rel = safe_relative(str(data["path"]))
                if not rel:
                    raise FlowError(_t("Выберите видео"))
                player = external_player()
                if not player:
                    self.reply(409, {"error": _t("Установите IINA или VLC либо скопируйте адрес потока.")})
                    return
                url = self.media_url(rel, prebuffer="1")
                prepared = getattr(self.server, "prepared", None)
                if self.share_args or prepared:
                    from .strip_prepare import foreground
                    foreground()
                    path = join(self.root, rel)
                    info = media_info(path)
                    if info and prepared and prepared.ready(path, info):
                        from .watch_cache import identity
                        url += '&prepared=' + identity(path, info)
                root = self.root
                if 'start' in data:
                    position = data['start']
                    if type(position) not in (int, float) or not 0 <= position <= 7 * 86400:
                        raise FlowError(_t('Неверная позиция просмотра'))
                else:
                    position = 0 if data.get('from_start') else watch_positions(root).get(rel, 0)
                if player == 'IINA' and hasattr(self.server, 'player_sync'):
                    self.server.player_sync.open(root, rel, url, position, **({'seek': True} if 'start' in data else {}))
                    result = subprocess.CompletedProcess([], 0)
                else:
                    result = subprocess.run(player_command(player, url, rel), capture_output=True, timeout=10)
                if result.returncode:
                    self.reply(502, {"error": _t("Плеер не открылся. Скопируйте адрес потока и откройте его в плеере.")})
                else:
                    self.reply(200, {"opened": player})
            elif parsed.path == "/api/browser-resume":
                rel = safe_relative(str(data['path']))
                if not rel:
                    raise FlowError(_t('Выберите видео'))
                root = self.root
                self.server.player_sync.handoff_to_browser(root, rel)
                self.reply(200, {'positions': watch_positions(root)})
            elif parsed.path == "/api/browser-start":
                rel = safe_relative(str(data["path"]))
                if not rel:
                    raise FlowError(_t("Выберите видео"))
                root = self.root
                if self.share_args:
                    media_info(join(root, rel))
                url = self.media_url(rel)
                if data.get('quality', 'compatible') == 'original':
                    metadata = self.server.browser.describe(root, rel, url)
                    if metadata.get('audio_only'):
                        self.reply(200, {'mode': 'direct'})
                        return
                    if metadata.get('codec') not in ('h264', 'hevc'):
                        raise FlowError(_t('Для этого кодека используйте IINA или совместимый режим.'))
                    self.reply(200, {'mode': 'direct' if metadata.get('direct') else 'original', **metadata})
                    return
                session = self.server.browser.start(root, rel, url)
                if session is None:
                    self.reply(200, {"mode": "direct"})
                else:
                    self.reply(200, {"mode": "hls", "session": session.id, **session.metadata})
            elif parsed.path == "/api/browser-stop":
                self.server.browser.stop(str(data.get("session", "")), root=self.root)
                self.reply(200, {"stopped": True})
            else:
                self.reply(404, {"error": _t("Не найдено")})
        except FlowError as e:
            self.reply(400, {'error': str(e)})
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            self.reply(400, {"error": _t("Не удалось подготовить просмотр. Повторите или откройте оригинал в IINA.")})

    def entries(self, root, rel, refresh=False):
        from .watch_library import with_info
        folder = join(root, rel) if rel else root
        return with_info(folder, folder_entries(folder, refresh=refresh))

    def original(self, rel, start):
        import math
        from .browser_stream import original_command
        from .remux import RemuxStream
        if not rel or not math.isfinite(start) or not 0 <= start <= 7 * 86400:
            raise FlowError(_t('Неверная позиция просмотра'))
        url = self.media_url(rel)
        if self.share_args:
            media_info(join(self.root, rel))
        if self.command == 'HEAD':
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return
        metadata = self.server.browser.describe(self.root, rel, url)
        if metadata.get('codec') not in ('h264', 'hevc'):
            raise FlowError(_t('Этот кодек нужно открыть в IINA.'))
        if not self.server.original_slots.acquire(blocking=False):
            raise FlowError(_t('Уже открыто два оригинальных потока. Закройте лишнее видео.'))
        args = original_command(url, start)
        if metadata['codec'] == 'h264':
            args[args.index('hvc1')] = 'avc1'
        reader = RemuxStream(args)
        self.server.active_streams.add(reader)
        stream = iter(reader)
        try:
            for block in stream:
                if not self.streaming_started:
                    self.streaming_started = True
                    self.send_response(200)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Referrer-Policy', 'no-referrer')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.close_connection = True
                self.wfile.write(block)
        finally:
            stream.close()
            self.server.active_streams.discard(reader)
            self.server.original_slots.release()

    def disconnected(self):
        import select
        import socket
        try:
            ready, _, _ = select.select([self.connection], [], [], 0)
            return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except (OSError, ValueError):
            return True

    def media(self, rel, *, prefill=1024**2, prepared_key='', frame=None):
        if not rel:
            raise FlowError(_t("Выберите файл"))
        if frame is None:
            from .strip_prepare import foreground
            foreground()
        with using_prepared(playback=bool(prepared_key)):
            return self._media_range(rel, prefill, prepared_key, frame)

    def _media_range(self, rel, prefill, prepared_key, frame):
        path = join(self.root, rel)
        prepared = getattr(self.server, 'prepared', None)
        snapshot = prepared.snapshot(path, prepared_key) if prepared and prepared_key else None
        if prepared_key and not snapshot:
            raise FlowError(_t('Подготовленная копия больше недоступна. Повторите открытие или подготовку.'))
        access = None
        if self.share_args:
            # One live permission check per request, including cached ranges.
            info, access = drive_links.read_info(path)
            if snapshot:
                from .watch_cache import identity
                if identity(path, info) != prepared_key:
                    raise FlowError(_t('Подготовленная копия больше недоступна. Повторите открытие или подготовку.'))
        else:
            info = snapshot[1] if snapshot else media_info(path)
        if frame and (not info or info.get("IsDir") or info.get("Size") != frame.size
                      or info.get("CanDownload") is False or info.get("Unavailable")
                      or (frame.file_id and info.get("ID") != frame.file_id)):
            self.reply(404, {})
            return
        if not info or info.get("IsDir"):
            problem = {
                "code": "not_found",
                "error": _t("Видео не найдено. Обновите список папки и повторите."),
                "retry": True,
            }
            STREAM_ERRORS.put(path, problem)
            self.reply(404, problem)
            return
        size = info["Size"]
        if size <= 0:
            self.reply(404, {"error": _t("Файл пуст")})
            return
        start = 0
        end = size - 1
        range_header = self.headers.get("Range")
        if range_header:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not m or not any(m.groups()):
                self.reply(416, {"error": _t("Неверный диапазон")})
                return
            if not m[1]:
                start = max(0, size - int(m[2]))
            else:
                start = int(m[1])
                end = min(size - 1, int(m[2])) if m[2] else size - 1
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        count = end - start + 1

        def headers():
            self.streaming_started = True
            self.send_response(206 if range_header else 200)
            self.send_header("Content-Type", mimetypes.guess_type(rel)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(count))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            if range_header:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()

        if self.command == "HEAD":
            headers()
            return
        prepared = getattr(self.server, 'prepared', None)
        local = prepared.ready(path, info) if prepared else None
        if frame:
            # No playback counters, player pin, error cache or parallel
            # readahead. A preview is a best-effort bounded range read.
            from .watch_frames import frame_blocks
            blocks = frame_blocks(self, frame, path, info, access, local, start, count)
            try:
                for block in blocks:
                    if not self.streaming_started:
                        headers()
                    self.wfile.write(block)
                if not self.streaming_started:
                    self.reply(404, {})
            finally:
                blocks.close()
                self.close_connection = True
            return
        playback = getattr(self.server, 'playback', None)
        if playback:
            playback.source(path, 'local' if local else 'cloud', size)
        if local:
            from .watch_cache import identity
            prepared.pinned = identity(path, info)
            with local.open('rb') as media:
                media.seek(start)
                headers()
                remaining = count
                while remaining:
                    block = media.read(min(256 * 1024, remaining))
                    if not block:
                        raise FlowError(_t('Подготовленная копия повреждена. Повторите подготовку.'))
                    self.wfile.write(block)
                    if playback:
                        playback.delivered(path, len(block))
                    remaining -= len(block)
            return
        from .drive_stream import drive_ranges, shared_ranges
        source = shared_ranges(info, access) if access else drive_ranges(path, info)
        if source and playback:
            source.on_bytes = lambda amount: playback.received(path, amount)
        elif playback:
            playback.source(path, 'relay', size)
        if source or count >= 8 * 1024**2:
            from .streaming import ParallelCloudStream

            def range_command(offset, length):
                return [
                    tool("rclone"),
                    "cat",
                    path,
                    "--offset",
                    str(start + offset),
                    "--count",
                    str(length),
                    "--buffer-size",
                    "1M",
                    "--retries",
                    "1",
                    "--low-level-retries",
                    "2",
                    "--contimeout",
                    "10s",
                    "--timeout",
                    "30s",
                ]

            if source:
                # Read ahead with bounded parallel ranges; mpv also prepares
                # a reserve measured in playback time.
                reader = ParallelCloudStream(range_command, count, prefill=1024**2,
                    chunk=4 * 1024**2, workers=8, lookahead=32, cancelled=self.disconnected,
                    fetch=lambda offset, length, stop: source.read(start + offset, length, stop))
            else:
                reader = ParallelCloudStream(range_command, count, prefill=prefill, cancelled=self.disconnected)
            active = getattr(self.server, "active_streams", set())
            active.add(reader)
            stream = iter(reader)
            try:
                for block in stream:
                    if not self.streaming_started:
                        STREAM_ERRORS.put(path, None)
                        headers()
                    self.wfile.write(block)
                    if playback:
                        if not source:
                            playback.received(path, len(block))
                        playback.delivered(path, len(block))
            finally:
                stream.close()
                active.discard(reader)
                if source:
                    source.close()
            return
        with tempfile.TemporaryFile() as errors:

            def open_source(offset):
                errors.seek(0)
                errors.truncate()
                return subprocess.Popen(
                    [
                        tool("rclone"),
                        "cat",
                        path,
                        "--offset",
                        str(start + offset),
                        "--count",
                        str(count - offset),
                        "--buffer-size",
                        "1M",
                        "--retries",
                        "1",
                        "--low-level-retries",
                        "2",
                        "--contimeout",
                        "10s",
                        "--timeout",
                        "5m",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    start_new_session=True,
                )

            p = open_source(0)

            def read_errors():
                errors.seek(0)
                return errors.read(8192).decode(errors="replace")

            from .streaming import BufferedCloudStream

            reader = BufferedCloudStream(p, count, read_errors, prefill=prefill, restart=open_source)
            active = getattr(self.server, "active_streams", set())
            active.add(reader)
            try:
                for block in reader:
                    if not self.streaming_started:
                        STREAM_ERRORS.put(path, None)
                        headers()
                    self.wfile.write(block)
                    if playback:
                        playback.received(path, len(block))
                        playback.delivered(path, len(block))
            finally:
                from .process import terminate

                terminate(p)
                p.stdout.close()
                active.discard(reader)


class WatchServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler=Handler):
        from .browser_stream import BrowserStreams

        super().__init__(address, handler)
        self.browser = BrowserStreams()
        from .player_sync import PlayerSync
        self.player_sync = PlayerSync()
        from .watch_cache import WatchCache
        self.prepared = WatchCache()
        from .playback_stats import PlaybackStats
        self.playback = PlaybackStats()
        from .watch_frames import FramePool
        self.frames = FramePool()
        self.probe_slots = threading.BoundedSemaphore(4)
        self.frame_slots = threading.BoundedSemaphore(2)
        self.info_slot = threading.BoundedSemaphore(1)
        from .folder_totals import FolderTotals
        self.folder_totals = FolderTotals()
        self.active_streams = set()
        self.original_slots = threading.BoundedSemaphore(2)
        self.last_expire = 0

    def service_actions(self):
        self.frames.expire()
        if time.monotonic() - self.last_expire > 15:
            self.browser.expire()
            self.last_expire = time.monotonic()

    def server_close(self):
        if hasattr(self, 'frames'):
            self.frames.client.close()
        if hasattr(self, 'folder_totals'):
            self.folder_totals.close()
        if hasattr(self, 'browser'):
            self.browser.close()
        if hasattr(self, 'player_sync'):
            self.player_sync.close()
        if hasattr(self, 'prepared'):
            self.prepared.close()
        for reader in list(getattr(self, 'active_streams', ())):
            reader.cancel()
        super().server_close()


def serve():
    Database()
    with Lock(HOME / "watch.lock"):
        from .browser_stream import ROOT
        import shutil

        if ROOT.is_symlink():
            raise FlowError(_t("Небезопасная папка кэша просмотра"))
        ROOT.mkdir(mode=0o700, exist_ok=True)
        for path in ROOT.iterdir():
            if re.fullmatch(r"[0-9a-f]{32}", path.name) and path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        server = WatchServer(("127.0.0.1", int(config()["watch_port"])))

        def stop(*_):
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            server.serve_forever()
        finally:
            server.server_close()


def start(root=None, open_browser=True):
    from .config import save_config
    from .services import install_service

    if root:
        from .safety import destination, remote

        if not remote(destination(root)) or drive_links.is_shared(destination(root)):
            raise FlowError(_t("Для просмотра выберите облачное расположение rclone"))
        save_config({"watch_root": destination(root)})
    import httpx

    endpoint = address()
    health = endpoint.replace("/?", "/health?")
    try:
        response = httpx.get(health, timeout=2, trust_env=False)
        if response.status_code != 200 or response.json().get("app") != "flow-watch":
            raise FlowError(_t("Порт просмотра занят другим приложением"))
    except httpx.RequestError:
        install_service("watch")
        for _ in range(40):
            time.sleep(0.25)
            try:
                if httpx.get(health, timeout=1, trust_env=False).status_code == 200:
                    break
            except httpx.RequestError:
                continue
        else:
            raise FlowError(_t("Не удалось запустить Flow Watch; смотрите диагностику"))
    if open_browser:
        webbrowser.open(endpoint)
    return endpoint
