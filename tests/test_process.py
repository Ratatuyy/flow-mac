import sys
import threading
import time

import pytest

from flow.process import run
from flow.safety import FlowError, Interrupted


def test_cancelled_draft_does_not_launch_another_process(monkeypatch):
    monkeypatch.setattr("flow.process.subprocess.Popen", lambda *a, **kw: pytest.fail("stale request"))
    with pytest.raises(Interrupted):
        run(["yt-dlp"], cancel=lambda: True)


def test_process_cancel_terminates_child():
    cancel = threading.Event()
    timer = threading.Timer(0.25, cancel.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(Interrupted):
            run([sys.executable, "-c", "import time; time.sleep(20)"], cancel=cancel.is_set)
        assert time.monotonic() - started < 4
    finally:
        timer.cancel()


def test_process_timeout_has_readable_error():
    with pytest.raises(FlowError, match="не ответили"):
        run([sys.executable, "-c", "import time; time.sleep(20)"], timeout=0.1)
