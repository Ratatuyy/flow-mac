import time
from pathlib import Path
import pytest
from flow.config import config
from flow.db import Database
from flow.worker import perform
from flow.safety import Interrupted
from flow.process import monitored


def test_direct_local_pipeline_and_stage_cleanup(tmp_path, source_server):
    db = Database()
    dest = tmp_path / "out"
    dest.mkdir()
    jid = db.add("direct", source_server, "file.bin", str(dest), config(), {"id": "fixture", "title": "file.bin"})
    job = db.claim()
    perform(job)
    assert db.get(jid)["state"] == "done", db.get(jid)["error"]
    assert (dest / "file.bin").read_bytes() == b"Flow payload" * 1000
    assert not (Path(config()["temp_dir"]) / jid).exists()
    assert len(db.media()) == 1


def test_failed_upload_preserves_original_and_retries(tmp_path, monkeypatch):
    p = tmp_path / "important"
    p.write_bytes(b"original")
    import flow.worker as worker

    def fail(*args, **kwargs):
        raise ConnectionError("network unavailable")

    monkeypatch.setattr(worker, "transfer", fail)
    db = Database()
    jid = db.add("upload", str(p), "important", str(tmp_path / "dest"), {**config(), "delete_original": True}, {})
    perform(db.claim())
    assert p.read_bytes() == b"original"
    assert db.get(jid)["state"] == "waiting_network"
    assert db.get(jid)["next_try"] > time.time()


def test_cancel_terminates_subprocess():
    import sys, time

    start = time.monotonic()

    def guard():
        if time.monotonic() - start > 0.3:
            raise Interrupted("pause")

    with pytest.raises(Interrupted):
        monitored([sys.executable, "-c", "import time;time.sleep(30)"], guard)
    assert time.monotonic() - start < 5


def test_successful_move_verifies_then_removes(tmp_path):
    p = tmp_path / "owned"
    p.write_bytes(b"only test file")
    dest = tmp_path / "copy"
    dest.mkdir()
    db = Database()
    jid = db.add("upload", str(p), "owned", str(dest), {**config(), "delete_original": True}, {})
    perform(db.claim())
    assert db.get(jid)["state"] == "done", db.get(jid)["error"]
    assert not p.exists() and (dest / "owned").read_bytes() == b"only test file"


def test_offline_external_never_falls_back(tmp_path):
    p = tmp_path / "input"
    p.write_text("test")
    db = Database()
    jid = db.add("upload", str(p), "test", "/Volumes/Flow-test-absent-9421/out", config(), {})
    perform(db.claim())
    assert db.get(jid)["state"] == "waiting_disk"
    assert not Path("/Volumes/Flow-test-absent-9421").exists()
    assert p.exists()


def test_quota_waits_without_deleting(tmp_path, monkeypatch):
    p = tmp_path / "source"
    p.write_bytes(b"preserve")
    import flow.worker as worker
    from flow.safety import FlowError

    monkeypatch.setattr(
        worker, "transfer", lambda *a, **kw: (_ for _ in ()).throw(FlowError("Quota exceeded rateLimitExceeded"))
    )
    db = Database()
    jid = db.add("upload", str(p), "source", str(tmp_path / "out"), {**config(), "delete_original": True}, {})
    perform(db.claim())
    assert db.get(jid)["state"] == "waiting_network"
    assert "OAuth" in db.get(jid)["error"]
    assert p.read_bytes() == b"preserve"


def test_move_to_itself_cannot_delete_only_copy(tmp_path):
    p = tmp_path / "precious.txt"
    p.write_bytes(b"only copy")
    db = Database()
    jid = db.add("upload", str(p), "precious", str(tmp_path), {**config(), "delete_original": True}, {})
    perform(db.claim())
    assert db.get(jid)["state"] == "error"
    assert p.read_bytes() == b"only copy"


def test_folder_cannot_copy_inside_itself(tmp_path):
    source = tmp_path / "folder"
    source.mkdir()
    (source / "original").write_text("preserve")
    db = Database()
    jid = db.add("upload", str(source), "folder", str(source / "nested"), config(), {})
    perform(db.claim())
    assert db.get(jid)["state"] == "error"
    assert not (source / "nested").exists()
    assert (source / "original").read_text() == "preserve"


@pytest.mark.parametrize("translated", [False, True])
def test_tool_network_timeout_is_retryable(tmp_path, monkeypatch, translated):
    import subprocess
    import flow.worker as worker

    p = tmp_path / "original"
    p.write_bytes(b"keep")

    def timeout(*a, **kw):
        if translated:
            from flow.process import ToolTimeout

            raise ToolTimeout("Источник не ответил за 30 с")
        raise subprocess.TimeoutExpired(["rclone", "copyto"], 30)

    monkeypatch.setattr(worker, "transfer", timeout)
    db = Database()
    jid = db.add("upload", str(p), "original", str(tmp_path / "out"), config(), {})
    perform(db.claim())
    assert db.get(jid)["state"] == "waiting_network"
    assert p.read_bytes() == b"keep"


def test_failed_notice_does_not_requeue_completed_file(tmp_path, monkeypatch):
    from flow.worker import Executor

    original = tmp_path / 'original'
    original.write_bytes(b'content')
    def broken_notice(self):
        raise TimeoutError('Notification timed out')

    monkeypatch.setattr(Executor, 'completed_notice', broken_notice)
    db = Database()
    jid = db.add('upload', str(original), 'item', str(tmp_path / 'out'), config())
    perform(db.claim_next())
    assert db.get(jid)['state'] == 'done'
    assert (tmp_path / 'out/original').read_bytes() == original.read_bytes()
    assert db.claim_next() is None
