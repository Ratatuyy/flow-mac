"""One Flow-owned IINA player and private local IPC for shared resume positions."""
import json
import math
import socket
import subprocess
import threading
import time
from pathlib import Path

from .config import HOME
from .safety import FlowError


def iina_cli():
    for base in (Path('/Applications'), Path.home() / 'Applications'):
        path = base / 'IINA.app/Contents/MacOS/iina-cli'
        if path.is_file():
            return path
    return None


class PlayerSync:
    def __init__(self):
        self.lock = threading.RLock()
        self.sock = None
        self.reader = None
        self.current = None
        self.serial = 0
        self.closed = threading.Event()
        self.thread = None

    def request(self, command):
        self.serial += 1
        self.sock.sendall((json.dumps({'command': command, 'request_id': self.serial}) + '\n').encode())
        while True:
            line = self.reader.readline(1024 * 1024)
            if not line:
                raise OSError('Player closed')
            value = json.loads(line)
            if value.get('request_id') == self.serial:
                if value.get('error') != 'success':
                    raise FlowError('IINA: ' + str(value.get('error')))
                return value.get('data')

    def disconnect(self):
        if self.reader:
            self.reader.close()
        if self.sock:
            self.sock.close()
        self.reader = self.sock = None

    def connect(self):
        self.disconnect()
        sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(2)
        try:
            sock.connect(str(HOME / 'iina.sock'))
        except OSError:
            sock.close()
            raise
        self.sock = sock
        self.reader = sock.makefile('rb')

    def sample(self):
        if not self.current or self.sock is None:
            return
        root, rel, expected = self.current
        try:
            if self.request(['get_property', 'path']) != expected:
                return  # Never attribute unrelated files opened in IINA to this movie.
            pos = self.request(['get_property', 'time-pos'])
        except FlowError:
            return  # Properties are unavailable while IINA initially buffers/loads.
        try:
            duration = self.request(['get_property', 'duration'])
        except FlowError:
            duration = None
        if isinstance(pos, (float, int)) and math.isfinite(pos) and pos >= 0:
            from .watch import watch_positions
            watch_positions(root, rel, pos)
            if duration and math.isfinite(duration):
                from .db import Database
                Database().set_setting('watch-duration:' + root + '/' + rel, duration)

    def poll(self):
        while not self.closed.wait(1):
            with self.lock:
                try:
                    if self.sock:
                        self.sample()
                except (OSError, ValueError, FlowError):
                    self.disconnect()

    def open(self, root, rel, url, position):
        cli = iina_cli()
        if not cli:
            raise FlowError('Установите IINA для просмотра с общей позицией.')
        with self.lock:
            if not self.sock:
                try:
                    self.connect()
                except OSError:
                    pass
            reused = False
            if self.sock:
                try:
                    self.sample()
                    # mpv 0.38+: playlist index precedes per-file options.
                    self.request(['loadfile', url, 'replace', -1, {'start': str(position)}])
                    self.request(['set_property', 'pause', False])
                    reused = True
                except (OSError, ValueError, FlowError):
                    self.disconnect()
            if not reused:
                # HOME is mode 0700; the socket grants access only to this user.
                sockpath = HOME / 'iina.sock'
                sockpath.unlink(missing_ok=True)
                args = [str(cli), '--no-stdin', '--mpv-input-ipc-server=' + str(sockpath),
                        '--mpv-start=' + str(position), '--mpv-resume-playback=no',
                        '--mpv-cache=yes', '--mpv-cache-secs=180',
                        '--mpv-demuxer-max-bytes=' + str(512 * 1024**2),
                        '--mpv-demuxer-readahead-secs=180', '--mpv-cache-pause-wait=30',
                        '--mpv-network-timeout=60', url]
                result = subprocess.run(args, capture_output=True, timeout=10)
                if result.returncode:
                    raise FlowError('Не удалось открыть IINA.')
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        self.connect()
                        break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise FlowError('IINA открылась, но сохранение позиции не подключилось. Повторите открытие.')
            self.current = (root, rel, url)
            if self.thread is None:
                self.thread = threading.Thread(target=self.poll, daemon=True)
                self.thread.start()
            # Bring the reused player forward without opening another video.
            subprocess.run(['/usr/bin/open', '-a', 'IINA'], capture_output=True, timeout=5)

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
