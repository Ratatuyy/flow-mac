"""Stop the foreground torrent daemon when its worker's pipe closes."""

from __future__ import annotations

import os
import logging
import select
import subprocess
import sys
import time
from contextlib import contextmanager
from threading import Lock

from .config import HOME
from .safety import FlowError, Lock as FileLock
from .i18n import translate as _t


_lock = Lock()
_owner_active = False
_supervisor: subprocess.Popen | None = None
_REQUEST = "torrent_daemon_request"


def request_daemon():
    """Start locally from the worker, or hand off a UI request through its private queue."""
    from .db import Database
    from .services import ensure_worker, install_service, torrent_command

    if _owner_active:
        install_service("torrent")
        return
    torrent_command()  # Report a missing tool directly to the UI before starting the worker.
    ensure_worker()
    Database().set_setting(_REQUEST, time.time())


def poll_daemon_request(db):
    requested = db.setting(_REQUEST, 0)
    if not requested:
        return
    with db.connect() as c:
        c.execute("DELETE FROM settings WHERE key=? AND value=?", (_REQUEST, str(requested)))
    if not 0 <= time.time() - requested <= 15:
        return
    from .services import install_service

    try:
        install_service("torrent")
    except (FlowError, OSError) as error:
        logging.warning(_t("Не удалось запустить торрент-клиент: %s"), error)


@contextmanager
def worker_owns_daemon():
    global _owner_active, _supervisor
    with _lock:
        _owner_active = True
    try:
        yield
    finally:
        with _lock:
            _owner_active = False
            supervisor, _supervisor = _supervisor, None
            if supervisor is not None:
                supervisor.stdin.close()
        if supervisor is not None:
            supervisor.wait(timeout=8)


def start_daemon(args, log_path):
    global _supervisor
    with _lock:
        if not _owner_active:
            raise FlowError(_t("Сначала запустите торрент через очередь Flow."))
        if _supervisor is not None and _supervisor.poll() is None:
            return
        if _supervisor is not None:
            _supervisor.stdin.close()
        with log_path.open("ab") as log:
            from .desktop import frozen
            command = ["--torrent-monitor"] if frozen() else ["-m", "flow.torrent_supervisor", *args]
            _supervisor = subprocess.Popen(
                [sys.executable, *command],
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )


def supervise(args, owner_fd):
    """The daemon never inherits the pipe. Worker exit closes its write end in the kernel."""
    if select.select([owner_fd], [], [], 0)[0]:
        return
    child = subprocess.Popen(args, stdin=subprocess.DEVNULL)
    try:
        while child.poll() is None:
            if select.select([owner_fd], [], [], 0.2)[0]:
                # The worker sends no data. Readability means closure or a broken lease.
                os.read(owner_fd, 1)
                break
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def monitor(args):
    with FileLock(HOME / "torrent-supervisor.lock", _t("Предыдущий торрент-демон ещё останавливается.")):
        supervise(args, sys.stdin.fileno())


if __name__ == "__main__":
    monitor(sys.argv[1:])
