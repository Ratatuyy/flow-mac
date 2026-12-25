import subprocess
import sys
import time

import pytest


def test_missing_client_does_not_interrupt_the_worker(monkeypatch):
    from flow import services, torrent_supervisor as supervisor
    from flow.db import Database
    from flow.safety import FlowError

    def missing(name):
        raise RuntimeError(name)

    db = Database()
    monkeypatch.setattr(services, "tool", missing)
    monkeypatch.setattr(services, "ensure_worker", lambda: pytest.fail("No reason to launch a worker"))
    with pytest.raises(FlowError, match="transmission-daemon"):
        supervisor.request_daemon()
    assert not db.setting(supervisor._REQUEST)
    # A queued request can also outlive the installation of the tool.
    db.set_setting(supervisor._REQUEST, time.time())
    supervisor.poll_daemon_request(db)
    assert not db.setting(supervisor._REQUEST)


def test_daemon_stops_when_worker_is_killed(tmp_path):
    ready = tmp_path / "daemon-ready"
    stopped = tmp_path / "daemon-stopped"
    daemon_code = """
import signal, sys
from pathlib import Path

def stop(*_):
    Path(sys.argv[2]).touch()
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
Path(sys.argv[1]).touch()
signal.pause()
"""
    supervisor_code = """
import sys
from flow.torrent_supervisor import supervise
supervise(sys.argv[1:], sys.stdin.fileno())
"""
    worker_code = """
import subprocess, sys
owner = subprocess.Popen(
    [sys.executable, "-c", sys.argv[1], sys.executable, "-c", *sys.argv[2:]],
    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    start_new_session=True,
)
owner.wait()
"""

    def await_marker(path):
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert path.exists(), path.name

    with subprocess.Popen(
        [sys.executable, "-c", worker_code, supervisor_code, daemon_code, str(ready), str(stopped)]
    ) as worker:
        try:
            await_marker(ready)
            worker.kill()
            worker.wait(timeout=5)
            await_marker(stopped)
        finally:
            if worker.poll() is None:
                worker.kill()
