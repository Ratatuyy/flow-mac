"""Interrupted yt-dlp transfers using only a local stand-in and a temporary queue."""
import json
import sys
import time
from pathlib import Path

import pytest

from flow import engines, i18n, process, worker
from flow.config import config
from flow.db import Database
from flow.safety import FlowError, Interrupted
from flow.source_issues import explain


def child(*lines, code=1):
    return [sys.executable, "-c", f"print({chr(10).join(lines)!r}); raise SystemExit({code})",
            "--progress-template", "download:FLOW:%(progress)j"]


def packet(status="downloading", count=20):
    return "FLOW:" + json.dumps(dict(filename="/private/sample.mp4", downloaded_bytes=count,
                                    total_bytes=100, status=status))


@pytest.mark.parametrize("last", ["ERROR: ", packet("finished", 100)])
def test_interrupted_component_never_becomes_the_error(last):
    progress = []
    args = child("[Cookies] Extracted 42 cookies", packet(), last)
    with pytest.raises(process.DownloadInterrupted) as caught:
        process.monitored(args, lambda: None, progress.append)
    assert any(p.startswith("FLOW:") for p in progress)
    message = str(caught.value)
    assert "код 1" in message and "sample" not in message and "cookie" not in message
    assert explain(message)["title"] == "Загрузка видео прервалась"
    # Old records must not expose a path or a raw packet in the UI either.
    assert "sample" not in str(explain(last)) and "Продолжить" in explain(last)["steps"]


@pytest.mark.parametrize("reason", ["HTTP Error 403: Forbidden", "No space left on device",
                                    "Sign in to confirm your age", "Requested format is not available"])
def test_real_failure_survives_burst_and_trailing_blank(reason):
    args = child("ERROR: " + reason, *([packet()] * 100), "ERROR: ")
    with pytest.raises(FlowError) as caught:
        process.monitored(args, lambda: None)
    assert type(caught.value) is FlowError and reason in str(caught.value)
    assert "sample" not in str(caught.value)


def test_no_retry_without_progress_and_localized_signal(monkeypatch):
    monkeypatch.setattr(i18n, "LANGUAGE", "en")
    assert type(process._video_failure(1, ["ERROR: "], False)) is FlowError
    exc = process._video_failure(-9, [], True)
    assert isinstance(exc, process.DownloadInterrupted) and "signal 9" in str(exc)
    assert explain(exc)["title"] == "Video download interrupted"


def test_burst_keeps_packets_and_honors_stop_before_return(monkeypatch):
    checks, packets = [], []
    def guard():
        checks.append(1)
        if len(packets) == 200:
            raise Interrupted("stop")

    # At a frozen clock only the initial and final checks are due.
    from types import SimpleNamespace
    monkeypatch.setattr(process, "time", SimpleNamespace(monotonic=lambda: 1.0))
    with pytest.raises(Interrupted):
        process.monitored(child(*([packet()] * 200)), guard, packets.append)
    assert len(checks) == 2 and len(packets) == 200


def test_retry_resumes_same_stage_and_stops_at_limit(tmp_path, monkeypatch):
    db = Database()
    options = dict(config(), retries=1, quality=720, skip_mode="original")
    jid = db.add("video", "https://example.org/video", "Demo", str(tmp_path), options, {})
    sizes = iter([20, 40, 40])
    parts = []

    def run_local(cmd, guard, progress):
        assert "--continue" in cmd and "%(progress)j" not in cmd[cmd.index("--progress-template")+1]
        part = Path(cmd[cmd.index("--paths")+1]) / "media.mp4.part"
        parts.append(part)
        if len(parts) > 1:
            assert part.read_bytes() == b"kept"
        part.write_bytes(b"kept")
        process.monitored(child(packet(count=next(sizes)), "ERROR: "), guard, progress)

    monkeypatch.setattr(engines, "tool", lambda name: name)
    monkeypatch.setattr(engines, "monitored", run_local)
    for state in ["waiting_network", "waiting_network", "error"]:
        worker.perform(db.claim())
        row = db.get(jid)
        assert row["state"] == state, row["error"]
        assert "sample" not in row["error"]
        if state == "waiting_network":
            assert 0 < row["next_try"] - time.time() <= 2
            db.update(jid, next_try=0)
    assert "Продолжить" in row["error"]
    assert len(set(parts)) == 1 and parts[-1].read_bytes() == b"kept"


@pytest.mark.parametrize("action,state", [("pause", "paused"), ("cancel", "cancelled")])
def test_user_control_wins_over_interruption(tmp_path, monkeypatch, action, state):
    db = Database()
    jid = db.add("video", "https://example.org/video", "Demo", str(tmp_path), config(), {})
    def fail(self):
        db.control(jid, action)
        raise process.DownloadInterrupted("stopped")
    monkeypatch.setattr(worker.Executor, "execute", fail)
    worker.perform(db.claim())
    assert db.get(jid)["state"] == state and not db.get(jid)["next_try"]


@pytest.mark.parametrize("reason", ["IncompleteRead(10 bytes read, 20 more expected)",
                                    "Remote end closed connection without response",
                                    "EOF occurred in violation of protocol"])
def test_partial_network_reads_retry(reason):
    assert worker.transient_network_error(FlowError(reason), reason.lower())
