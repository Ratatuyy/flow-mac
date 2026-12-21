"""Disposable progressive MP4 pipe. No video encoding and no movie on disk."""
import os
import selectors
import subprocess
import tempfile
import threading
import time

from .process import terminate
from .safety import FlowError
from .i18n import translate as _t


class RemuxStream:
    def __init__(self, args, prefill=32 * 1024**2):
        self.args = args
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.process = None
        self.prefill = prefill

    def cancel(self):
        self.stop.set()
        with self.lock:
            if self.process:
                terminate(self.process)

    def __iter__(self):
        with tempfile.TemporaryFile() as errors:
            with self.lock:
                if self.stop.is_set():
                    return
                self.process = subprocess.Popen(self.args, stdout=subprocess.PIPE, stderr=errors,
                                                start_new_session=True)
            p = self.process
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(p.stdout, selectors.EVENT_READ)
                    last = time.monotonic()
                    pending = bytearray()
                    ready = False
                    while not self.stop.is_set():
                        if not selector.select(.2):
                            if time.monotonic() - last > 75:
                                raise FlowError(_t('Облако долго не отвечает. Повторите просмотр.'))
                            continue
                        data = os.read(p.stdout.fileno(), 256 * 1024)
                        if not data:
                            if p.wait(timeout=5):
                                raise FlowError(_t('Не удалось упаковать оригинал для браузера. Откройте его в IINA.'))
                            if pending:
                                yield bytes(pending)
                            return
                        if not ready:
                            pending.extend(data)
                            if len(pending) >= self.prefill:
                                ready = True
                                yield bytes(pending)
                                pending.clear()
                        else:
                            yield data
                        last = time.monotonic()
            finally:
                self.cancel()
                p.stdout.close()
