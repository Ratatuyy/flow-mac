"""Coordinate a signed app switch without treating it as a crash or a user pause.

The updater owns update.request. The worker owns queue.use exclusively while
it can dispatch work. It releases queue.use only after all executors return,
including their finally blocks. A shared lock then spans activation and rollback.
Kernel locks, not the contents of old files, decide whether an update is live.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable
import fcntl
import threading
import time

from .i18n import translate as _t
from .safety import FlowError, Interrupted


class Postponed(Exception):
    """User chose Later while waiting for a safe switch."""


@dataclass
class Progress:
    display: Callable[[str, bool], None]
    postponed: threading.Event
    measured: Callable[[str, float], None] | None = None

    def __call__(self, message):
        self.display(message, False)


def milestone(report, message, completed, total):
    """Keep plain CLI reporters and the optional live dialog in sync."""
    if isinstance(report, Progress) and report.measured:
        report.measured(message, completed / total)
    else:
        report(message)


class Checkpoint(Interrupted):
    """Only raised inside resumable download loops."""


_requested = threading.Event()


def checkpoint():
    if _requested.is_set():
        raise Checkpoint()


def _try_lock(file, operation):
    try:
        fcntl.flock(file, operation | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def pending(base):
    try:
        with (base / "update.request").open() as file:
            if not _try_lock(file, fcntl.LOCK_SH):
                return file.read().strip() or "preparing"
    except FileNotFoundError:
        pass
    return ""


def hold_playback(base):
    """The YouTube relay is part of the current UI, unlike the Drive server."""
    lease = (base / "youtube.use").open("a")
    if _try_lock(lease, fcntl.LOCK_SH):
        return lease
    lease.close()
    raise FlowError(_t("Flow перезапускается. Откройте видео после обновления."))


@contextmanager
def switch_window(base, version, report):
    """Wait for a live stream before asking the queue to stop work."""
    with (base / "youtube.use").open("a") as gate:
        if not _try_lock(gate, fcntl.LOCK_EX):
            if pending(base):
                from .installation import InstallError
                raise InstallError(_t("Установка Flow уже запущена."))
            text = _t("Обновление готово. Flow перезапустится после закрытия видео YouTube в IINA.")
            if isinstance(report, Progress):
                report.display(text, True)
            else:
                report(text)
            while not _try_lock(gate, fcntl.LOCK_EX):
                if isinstance(report, Progress) and report.postponed.wait(.1):
                    raise Postponed
                if not isinstance(report, Progress):
                    time.sleep(.1)
        with _switch_queue(base, version, report):
            yield


@contextmanager
def _switch_queue(base, version, report):
    """Called only after authenticating and preparing the replacement."""
    from .installation import InstallError

    with (base / "update.request").open("a+") as request:
        # A worker probing the request file holds a shared lock very briefly.
        if not _try_lock(request, fcntl.LOCK_EX):
            time.sleep(.05)
            if not _try_lock(request, fcntl.LOCK_EX):
                raise InstallError(_t("Установка Flow уже запущена."))
        request.truncate(0)
        with (base / "queue.use").open("a") as lease:
            start = time.monotonic()
            waiting = False
            dialog = report if isinstance(report, Progress) else None
            while not _try_lock(lease, fcntl.LOCK_SH):
                if not waiting and time.monotonic() - start >= 2:
                    text = _t("Ждём завершения обработки или передачи, которую нельзя прерывать. "
                              "Flow перезапустится сам. Можно отложить обновление.")
                    if dialog:
                        dialog.display(text, True)
                    else:
                        report(text)
                    waiting = True
                if dialog and dialog.postponed.is_set():
                    raise Postponed
                time.sleep(.1)
            request.write(version)
            request.flush()
            # Removing Later runs synchronously on the UI thread. Honour a
            # last click that raced with the worker releasing its lease.
            milestone(report, _t("Перезапускаем Flow…"), 1, 1)
            if dialog and dialog.postponed.is_set():
                raise Postponed
            yield


@contextmanager
def activation(base, version):
    """Pin the switch even if the old UI exits while the new app starts."""
    if pending(base) == version:
        with (base / "queue.use").open("a") as lease:
            if _try_lock(lease, fcntl.LOCK_SH) and pending(base) == version:
                yield True
                return
    yield False


class QueueLease:
    def __init__(self, base, stop):
        self.base, self.stop = base, stop
        self.held = False

    def __enter__(self):
        self.file = (self.base / "queue.use").open("a")
        return self

    def __exit__(self, *args):
        _requested.clear()
        self.file.close()

    def ready(self, busy=False):
        while not self.stop.is_set():
            if pending(self.base):
                if busy:
                    _requested.set()
                    return False
                if self.held:
                    fcntl.flock(self.file, fcntl.LOCK_UN)
                    self.held = False
            elif self.held or _try_lock(self.file, fcntl.LOCK_EX):
                self.held = True
                _requested.clear()
                return True
            self.stop.wait(.1)
        return False
