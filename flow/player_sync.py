"""One Flow-owned IINA player and private local IPC for shared resume positions."""
from contextlib import suppress
import json
import math
import os
import socket
import secrets
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

from .config import HOME
from .safety import FlowError
from .i18n import translate as _t

PLAYBACK_OPTIONS = {
    'resume-playback': 'no', 'cache': 'yes', 'cache-secs': '600',
    'demuxer-max-bytes': str(1024**3), 'demuxer-readahead-secs': '600',
    'cache-pause-initial': 'yes', 'cache-pause-wait': '120', 'network-timeout': '120',
}

def iina_cli():
    for base in (Path('/Applications'), Path.home() / 'Applications'):
        path = base / 'IINA.app/Contents/MacOS/iina-cli'
        if path.is_file():
            return path
    return None


def _loopback_environment():
    """Do not let FFmpeg send a private localhost capability to an HTTP proxy."""
    env = os.environ.copy()
    for key in ("no_proxy", "NO_PROXY"):
        value = env.get(key, "")
        if "127.0.0.1" not in value.split(","):
            env[key] = "127.0.0.1" + ("," + value if value else "")
    return env


def activate_player(pid):
    """Activate the exact IINA instance connected through our private socket."""
    if not isinstance(pid, int) or not 0 < pid < 2**31:
        return False
    import sys
    try:
        from .desktop import frozen
        entry = '--focus-player' if frozen() else str(Path(__file__).with_name('player_focus.py'))
        result = subprocess.run([sys.executable, entry, str(pid)],
                                capture_output=True, timeout=5)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class PlayerSync:
    def __init__(self, *, local=False, streaming=False):
        # A Finder selection stays entirely inside the desktop process.
        self.local = local
        self.streaming = streaming
        self.on_position = None
        self.saved_position = None
        self.on_sample = None
        self.socket_key = 'watch_local_socket' if local else 'watch_player_socket'
        self.lock = threading.RLock()
        self.sock = None
        self.reader = None
        self.current = None
        self.serial = 0
        self.closed = threading.Event()
        self.thread = None
        self.metrics_lock = threading.Lock()
        self.metrics_target = None
        self.metrics_until = 0
        self.metrics = {}
        self.metrics_key = None
        from .db import Database
        saved = ('iina-' + secrets.token_hex(8) + '.sock' if streaming else
                 Database().setting(self.socket_key, 'iina-' + secrets.token_hex(8) + '.sock' if local else 'iina.sock'))
        self.socket_path = HOME / (saved if isinstance(saved, str) and re.fullmatch(r'iina(?:-[a-f0-9]{16})?\.sock', saved) else 'iina.sock')
        self._short_directory = None

    def _launch_socket(self):
        filename = 'iina-' + secrets.token_hex(8) + '.sock'
        path = HOME / filename
        if self.streaming and len(os.fsencode(path)) > 103:
            # Darwin's sockaddr_un.sun_path has 104 bytes including the
            # terminator. A long or non-ASCII home path can exceed that.
            if not self._short_directory:
                self._short_directory = Path(tempfile.mkdtemp(prefix="flow-iina-", dir="/tmp"))
            path = self._short_directory / filename
        return path

    def exchange(self, commands):
        """The caller holds self.lock. Send one packet and match replies by ID."""
        pending = {}
        lines = []
        for index, command in enumerate(commands):
            self.serial += 1
            pending[self.serial] = index
            lines.append(json.dumps({'command': command, 'request_id': self.serial}) + '\n')
        self.sock.sendall(''.join(lines).encode())
        replies = [None] * len(lines)
        while pending:
            line = self.reader.readline(1024 * 1024)
            if not line:
                raise OSError('Player closed')
            value = json.loads(line)
            index = pending.pop(value.get('request_id'), None)
            if index is not None:
                replies[index] = value
        return replies

    def request(self, command):
        value, = self.exchange([command])
        if value.get('error') != 'success':
            raise FlowError('IINA: ' + str(value.get('error')))
        return value.get('data')

    def disconnect(self):
        reader, sock = self.reader, self.sock
        self.reader = self.sock = None
        if reader:
            try:
                reader.close()
            except OSError:
                pass
        if sock:
            sock.close()
            self.inactive()

    def inactive(self):
        if self.current:
            with self.metrics_lock:
                self.metrics_key = self.current[:2]
                self.metrics = {'sampled': time.monotonic(), 'state': 'inactive'}

    def connect(self):
        self.disconnect()
        sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(2)
        try:
            sock.connect(str(self.socket_path))
        except OSError:
            sock.close()
            raise
        self.sock = sock
        self.reader = sock.makefile('rb')

    def sample(self):
        if not self.current or self.sock is None:
            return
        from .strip_prepare import foreground
        foreground()
        root, rel, expected = self.current
        try:
            if self.request(['get_property', 'path']) != expected:
                self.inactive()
                return  # Never attribute unrelated files opened in IINA to this movie.
            pos = self.request(['get_property', 'time-pos'])
        except FlowError:
            self.sample_metrics(root, rel, None, None)
            return  # Properties are unavailable while IINA initially buffers/loads.
        try:
            duration = self.request(['get_property', 'duration'])
        except FlowError:
            duration = None
        # Keep resume precision, but never rewrite the entire map each second
        # on pause. Duration is already available from the current player.
        if (isinstance(pos, (float, int)) and math.isfinite(pos) and pos >= 0
                and self.saved_position != (root, rel, pos)):
            if not self.streaming:
                from .watch import watch_positions
                watch_positions(root, rel, pos)
            if self.on_position:
                try:
                    self.on_position(root, rel, pos, duration)
                except Exception:
                    pass  # A history/analytics failure must not disconnect IINA.
            self.saved_position = root, rel, pos
        self.sample_metrics(root, rel, pos, duration)

    def playback_snapshot(self, root, rel):
        """HTTP/UI reads cached values only; it never waits for the IPC lock."""
        now = time.monotonic()
        with self.metrics_lock:
            self.metrics_target, self.metrics_until = (root, rel), now + 5
            if self.metrics_key != (root, rel):
                return {'state': 'waiting', 'fresh': False}
            result = dict(self.metrics)
            result['fresh'] = now - result.get('sampled', 0) < 4
            return result

    def sample_metrics(self, root, rel, position, duration):
        from .playback_stats import number
        key = (root, rel)
        now = time.monotonic()
        with self.metrics_lock:
            if self.metrics_target != key or now > self.metrics_until:
                return
            previous = dict(self.metrics) if self.metrics_key == key else {}
        # Read optional properties only while the UI subscribes.
        # Missing properties do not disconnect the player or affect playback.
        names = ['demuxer-cache-state', 'video-params', 'pause', 'paused-for-cache',
                 'frame-drop-count', 'decoder-frame-drop-count']
        if number(position) is None:
            names.append('idle-active')
        replies = self.exchange([['get_property', name] for name in names])
        get = {name: reply.get('data') for name, reply in zip(names, replies, strict=True)
               if reply.get('error') == 'success'}.get
        cache = get('demuxer-cache-state')
        cache = cache if isinstance(cache, dict) else {}
        video = get('video-params')
        video = video if isinstance(video, dict) else {}
        paused, buffering = get('pause'), get('paused-for-cache')
        inactive = get('idle-active') if number(position) is None else False
        reserve = number(cache.get('cache-duration'))
        known_reserves = [v for v in (number(previous.get('reserve_peak')), reserve) if v is not None]
        peak = max(known_reserves) if known_reserves else None
        stalls = previous.get('stalls') or 0
        if buffering is True and previous.get('buffering') is False and previous.get('has_played'):
            stalls += 1
        current_position, old_position = number(position), number(previous.get('position'))
        advanced = current_position is not None and old_position is not None and current_position > old_position + .05
        has_played = previous.get('has_played', False) or (advanced and buffering is False and paused is False)
        # mpv knows packet timestamps. Byte offsets cannot accurately describe
        # a seek in variable-rate video, especially with separate audio.
        segments = []
        ranges = cache.get('seekable-ranges')
        for region in ranges if isinstance(ranges, list) else []:
            if not isinstance(region, dict):
                continue
            start, end = region.get('start'), number(region.get('end'))
            if type(start) not in (int, float) or not math.isfinite(start) or end is None:
                continue
            start = max(0., start)
            end = min(end, number(duration) or end)
            if start < end:
                segments.append([start, end])
        merged = []
        for start, end in sorted(segments):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        remaining_cached = False
        if cache.get('eof-cached') and current_position is not None and number(duration) is not None:
            remaining_cached = any(start <= current_position + .1 and end >= duration - 1 for start, end in merged)
        # Optional mpv counters. A cache stall and a missed frame are
        # different problems. Do not estimate either from the transfer speed.
        value = {'sampled': now, 'dropped': number(get('frame-drop-count')),
                 'decoder_dropped': number(get('decoder-frame-drop-count')), 'state': 'inactive' if inactive else 'playing' if number(position) is not None else 'loading',
                 'position': number(position), 'duration': number(duration), 'reserve': reserve,
                 'reserve_peak': peak, 'buffer_bytes': number(cache.get('fw-bytes')),
                 'input_speed': number(cache.get('raw-input-rate')), 'idle': cache.get('idle'),
                 'eof': cache.get('eof-cached'), 'paused': paused, 'buffering': buffering,
                 'remaining_cached': remaining_cached, 'ranges': merged,
                 'has_played': has_played, 'stalls': stalls if buffering is not None else None,
                 'width': number(video.get('w')), 'height': number(video.get('h'))}
        with self.metrics_lock:
            self.metrics_key, self.metrics = key, value

    def poll(self):
        while not self.closed.wait(1):
            with self.lock:
                if not self.sock:
                    continue
                try:
                    self.sample()
                except (OSError, ValueError, FlowError):
                    self.disconnect()
            if self.on_sample is not None:
                self.on_sample()

    def _start_private_stream(self, url, options):
        """Give IINA first chance at the URL, then wake a confirmed empty core once."""
        deadline = time.monotonic() + 2
        queued_deadline = deadline + 13
        empty_since = None
        sent = False
        while True:
            # Only called on a freshly generated private IINA socket. Read in
            # one round trip so a slow decoder isn't mistaken for an idle one.
            path, idle, count = (r.get('data') for r in self.exchange([
                ['get_property', name] for name in ('path', 'idle-active', 'playlist-count')]))
            if path == url:
                return
            if path:
                break  # A different file is playing. Never replace it.
            now = time.monotonic()
            if idle is True and count == 0:
                if empty_since is None:
                    empty_since = now
            else:
                empty_since = None
            quiet = empty_since is not None and now - empty_since >= .25
            if not sent and (quiet or (now >= deadline and not count and idle is not False)):
                self.request(['loadfile', url, 'replace', -1, options])
                sent = True
                deadline = now + 2
            elif now >= (queued_deadline if count or idle is False else deadline):
                break
            else:
                time.sleep(.05)
        raise FlowError(_t('Не удалось открыть IINA.'))

    def open(self, root, rel, url, position, *, seek=False, stream_options=None, start_stream=None):
        cli = iina_cli()
        if not cli:
            raise FlowError(_t('Установите IINA для просмотра с общей позицией.'))
        # IINA normally reads local files directly. Do not force the cloud
        # read-ahead, disk pressure and initial buffering policy on a Mac file.
        options = {'resume-playback': 'no', 'force-media-title': PurePosixPath(rel).name}
        if self.streaming:
            options.update(stream_options or {})
        elif not self.local:
            from . import drive_links
            if drive_links.is_shared(root):
                options['force-media-title'] = drive_links.folder_title(root, rel).rsplit('/', 1)[-1] or drive_links.title(root)
            options.update(PLAYBACK_OPTIONS)
        with self.lock:
            if not self.sock and not self.streaming:
                try:
                    self.connect()
                except OSError:
                    pass
            reused = False
            old_socket = self.socket_path
            if self.sock:
                try:
                    self.sample()
                    if self.request(['get_property', 'idle-active']):
                        # Closing an IINA window leaves a live mpv core. Raw
                        # loadfile cannot recreate the native IINA window.
                        self.request(['quit'])
                        self.disconnect()
                    else:
                        if self.current == (root, rel, url) and self.request(['get_property', 'path']) == url:
                            try:
                                at = self.request(['get_property', 'time-pos'])
                            except FlowError:
                                at = None
                            if seek:
                                self.request(['seek', position, 'absolute+exact'])
                            if seek or not (position == 0 and isinstance(at, (int, float)) and at > 3):
                                # Clicking again during initial buffering must
                                # focus the same movie without discarding its reserve.
                                self.request(['set_property', 'pause', False])
                                self.focus()
                                return
                        self.request(['loadfile', url, 'replace', -1, {**options, 'start': str(position)}])
                        if not self.streaming:
                            self.request(['set_property', 'pause', False])
                        reused = True
                except (OSError, ValueError, FlowError):
                    self.disconnect()
            if not reused:
                # A fresh private socket cannot attach to a closing/old core.
                self.socket_path = self._launch_socket()
                args = [str(cli), '--no-stdin', '--mpv-input-ipc-server=' + str(self.socket_path),
                        '--mpv-start=' + str(position),
                        *['--mpv-' + k + '=' + v for k, v in options.items()], url]
                result = subprocess.run(args, capture_output=True, timeout=10,
                                        env=_loopback_environment() if self.streaming else None)
                if result.returncode:
                    raise FlowError(_t('Не удалось открыть IINA.'))
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    try:
                        self.connect()
                        break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise FlowError(_t('IINA открылась, но сохранение позиции не подключилось. Повторите открытие.'))
                # IPC can become ready before IINA has delivered its initial
                # URL. A live, empty core is not a successful movie opening.
                if self.streaming:
                    self.sock.settimeout(20)
                    self._start_private_stream(url, {**options, 'start': str(position)})
                    self.sock.settimeout(2)
                else:
                    deadline = time.monotonic() + 2
                    loaded = False
                    while time.monotonic() < deadline:
                        try:
                            loaded = self.request(['get_property', 'path']) == url
                        except FlowError:
                            loaded = False
                        if loaded:
                            break
                        time.sleep(.1)
                    if not loaded:
                        self.request(['loadfile', url, 'replace', -1, {**options, 'start': str(position)}])
                        self.request(['set_property', 'pause', False])
                from .db import Database
                if not self.streaming:
                    Database().set_setting(self.socket_key, self.socket_path.name)
                if old_socket != self.socket_path and not self.streaming:
                    old_socket.unlink(missing_ok=True)
            if self.streaming and start_stream:
                try:
                    self.sock.settimeout(20)
                    start_stream(self)
                except Exception:
                    self.stop_stream(url)
                    raise
                finally:
                    if self.sock:
                        self.sock.settimeout(2)
            self.current = (root, rel, url)
            self.saved_position = None
            with self.metrics_lock:
                self.metrics_key, self.metrics = None, {}
            if self.thread is None:
                self.thread = threading.Thread(target=self.poll, daemon=True)
                self.thread.start()
            self.focus()

    def focus(self):
        try:
            activate_player(self.request(['get_property', 'pid']))
        except (OSError, ValueError, FlowError):
            pass  # Never activate an unrelated IINA instance as a fallback.

    def stop_stream(self, expected):
        if not self.streaming:
            return
        with self.lock:
            try:
                if self.sock and self.request(['get_property', 'path']) == expected:
                    self.request(['stop'])
            except (OSError, ValueError, FlowError):
                pass
            self.close()
            with suppress(OSError):
                self.socket_path.unlink(missing_ok=True)
            if self._short_directory:
                with suppress(OSError):
                    self._short_directory.rmdir()
                self._short_directory = None

    def handoff_to_browser(self, root, rel):
        """Pause only our matching movie and stop publishing its old position."""
        with self.lock:
            if not self.current or self.current[:2] != (root, rel):
                return
            try:
                if self.sock and self.request(['get_property', 'path']) == self.current[2]:
                    self.request(['set_property', 'pause', True])
                    self.sample()
            except (OSError, ValueError, FlowError):
                self.disconnect()
            finally:
                self.current = None

    def close(self):
        self.closed.set()
        with self.lock:
            try:
                self.sample()
            except (OSError, ValueError, FlowError):
                pass
            self.disconnect()
