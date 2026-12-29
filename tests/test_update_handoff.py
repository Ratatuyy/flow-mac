"""Exercise the updater against isolated workers and local media only."""
import contextlib
import http.server
import threading
import time

import pytest

from flow import __version__, engines, handoff, installation, services, worker
from flow.config import HOME, config
from flow.db import Database


def wait_for(predicate):
    end = time.monotonic() + 6
    while not predicate():
        assert time.monotonic() < end
        time.sleep(.02)


def start_worker(monkeypatch):
    monkeypatch.setattr(worker.signal, "signal", lambda *args: None)
    thread = threading.Thread(target=worker.worker, daemon=True)
    thread.start()
    return thread


def stop_worker(thread):
    worker.STOP.set()
    thread.join(6)
    assert not thread.is_alive()


@pytest.mark.parametrize("rollback", [False, True])
def test_partial_http_download_survives_switch_or_abort(tmp_path, monkeypatch, rollback):
    data = bytes(range(256)) * 4096
    chunk = 256 * 1024
    offsets = []
    db = Database()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            start = int(self.headers.get("Range", "bytes=0-")[6:-1])
            offsets.append(start)
            self.send_response(206 if start else 200)
            self.send_header("ETag", '"fixture"')
            self.send_header("Accept-Ranges", "bytes")
            if start:
                assert self.headers["If-Range"] == '"fixture"'
                self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            if start:
                self.wfile.write(data[start:])
            else:
                self.wfile.write(data[:chunk])
                assert handoff._requested.wait(6)
                self.wfile.write(data[chunk:chunk*2])

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        source = f"http://127.0.0.1:{server.server_port}/item.bin"
        paused = db.add("torrent", "ignore", "paused", str(tmp_path), {})
        db.control(paused, "pause")
        jid = db.add("direct", source, "item", str(tmp_path), config(), {"title": "item.bin"})
        thread = start_worker(monkeypatch)
        try:
            wait_for(lambda: db.get(jid)["bytes_done"] == chunk)
            delayed = db.add("torrent", "later", "retry", str(tmp_path), {})
            db.update(delayed, state="waiting_network", next_try=time.time() + 300)
            before = db.get(delayed)
            with pytest.raises(RuntimeError) if rollback else contextlib.nullcontext():
                with handoff.switch_window(HOME, __version__, lambda _: None):
                    with handoff.activation(HOME, __version__) as switching:
                        assert switching
                    with handoff.activation(HOME, "other") as switching:
                        assert not switching
                    with installation.idle_queue(HOME, switching=True):
                        assert db.get(jid)["state"] == "queued"
                    if rollback:
                        raise RuntimeError("mock activation failed")
                    stop_worker(thread)
                    thread = start_worker(monkeypatch)
                    wait_for(lambda: not worker.STOP.is_set())
                    time.sleep(.25)
                    assert offsets == [0]
            wait_for(lambda: db.get(jid)["state"] == "done")
            assert offsets == [0, chunk*2]
            assert (tmp_path / "item.bin").read_bytes() == data
            assert db.get(paused)["state"] == "paused"
            assert db.get(delayed) == before
            assert len(db.media()) == 1
        finally:
            stop_worker(thread)
            server.shutdown()


@pytest.mark.parametrize(("action", "state"), [("pause", "paused"), ("cancel", "cancelled"),
                                               ("remove", "cancelled"), (None, "queued")])
def test_update_checkpoint_obeys_user_control(action, state, tmp_path):
    db = Database()
    jid = db.add("torrent", "fixture", "test", str(tmp_path), {"torrent_files": [1]})
    db.control(jid, "resume")
    db.claim_next()
    db.update(jid, state="downloading", bytes_done=123, bytes_total=500, speed=1024)
    if action:
        db.control(jid, action)
    db.interrupted(jid, updating=True)
    job = db.get(jid)
    assert (job["state"], job["control"], job["speed"]) == (state, "", 0)
    assert job["bytes_done"] == 123 and job["options"]["torrent_files"] == [1]
    if not action:
        assert job["run_requested"]
        assert db.claim_next()["id"] == jid
        db.interrupted(jid)
        assert db.get(jid)["state"] == "paused"


def test_no_swap_over_active_rows_or_on_stale_request(tmp_path):
    db = Database()
    jid = db.add("upload", "sample", "example", str(tmp_path), {})
    for state in ("analyzing", "processing", "downloading", "uploading", "verifying", "seeding"):
        db.update(jid, state=state)
        with pytest.raises(installation.InstallError), installation.idle_queue(HOME, switching=True):
            pytest.fail("unsafe switch")
    with handoff.switch_window(tmp_path, __version__, lambda _: None):
        with pytest.raises(installation.InstallError), handoff.switch_window(tmp_path, "other", print):
            pytest.fail("second updater")
    assert not handoff.pending(tmp_path)
    with handoff.activation(tmp_path, __version__) as switching:
        assert not switching


def test_wait_for_youtube_before_pausing_queue(tmp_path):
    from flow.safety import FlowError
    with handoff.hold_playback(tmp_path) as player:
        def finish(text, waiting):
            if waiting:
                assert "YouTube" in text and not handoff.pending(tmp_path)
                player.close()

        with handoff.switch_window(tmp_path, __version__, handoff.Progress(finish, threading.Event())):
            assert player.closed
            with pytest.raises(FlowError):
                handoff.hold_playback(tmp_path)
    assert not handoff.pending(tmp_path)


def test_postpone_update_during_youtube_playback(tmp_path):
    later = threading.Event()
    with handoff.hold_playback(tmp_path) as player:
        report = handoff.Progress(lambda _text, waiting: later.set() if waiting else None, later)
        with pytest.raises(handoff.Postponed), handoff.switch_window(tmp_path, __version__, report):
            pytest.fail("Switched while watching")
        assert not player.closed and not handoff.pending(tmp_path)


def test_wait_for_final_processing_without_terminating_it(monkeypatch, tmp_path):
    db = Database()
    job = db.add("upload", "file", "test", str(tmp_path), {})
    finished = threading.Event()

    def deliver(row):
        db.update(row["id"], state="verifying")
        assert handoff._requested.wait(6)
        db.update(row["id"], state="done")
        time.sleep(.12)  # Final cleanup must finish even after the DB commit.
        finished.set()

    monkeypatch.setattr(worker, "perform", deliver)
    thread = start_worker(monkeypatch)
    try:
        wait_for(lambda: db.get(job)["state"] == "verifying")
        with handoff.switch_window(HOME, __version__, lambda _: None):
            assert finished.is_set()
            assert db.get(job)["state"] == "done"
    finally:
        stop_worker(thread)


@pytest.mark.parametrize("browser", [False, True])
def test_video_checkpoint_only_during_download_not_mux(monkeypatch, tmp_path, browser):
    monkeypatch.setattr(engines, "tool", lambda _: "synthetic")
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **kw: engines.subprocess.CompletedProcess(a, 0))
    monkeypatch.setattr(engines, "video_request", lambda s, o, fetch:
                        fetch(["--cookies-from-browser", "safari"] if browser else []))
    output = tmp_path / "media.mp4"
    partial = tmp_path / "media.mp4.part"
    commands = []

    def fetch(cmd, guard, line):
        commands.append(cmd)
        assert "--continue" in cmd
        if not partial.exists():
            partial.write_bytes(b"start")
            line('FLOW:{"status":"downloading","downloaded_bytes":5,"total_bytes":8}')
        line('FLOW:{"status":"finished","downloaded_bytes":8,"total_bytes":8}')
        output.write_bytes(partial.read_bytes() + b"end")

    def run():
        return engines._download_video("https://example.org/video", tmp_path, config(),
                                       lambda: None, lambda *a, **k: None)

    monkeypatch.setattr(engines, "monitored", fetch)
    monkeypatch.setattr(handoff, "_requested", threading.Event())
    handoff._requested.set()
    if not browser:
        with pytest.raises(handoff.Checkpoint):
            run()
        assert partial.read_bytes() == b"start" and not output.exists()
    assert run().read_bytes() == b"startend"
    assert len(commands) == (1 if browser else 2)


def test_activating_only_restarts_worker_not_watch(monkeypatch, tmp_path):
    db = Database()
    queued = db.add("direct", "fixture", "test", str(tmp_path), {})
    launcher = tmp_path / "flow"
    base = HOME.resolve()
    old = base / "venv/bin/flow"
    new = base / "versions/new/bin/flow"
    launcher.symlink_to(old)
    monkeypatch.setattr(installation, "location", lambda: (base, launcher))
    states = iter([True, False])
    monkeypatch.setattr(services, "running", lambda name: next(states))
    calls = []
    monkeypatch.setattr(services, "install_service", lambda name: calls.append(("start", name)))
    monkeypatch.setattr(services, "stop_service", lambda name: calls.append(("stop", name)))
    with handoff.switch_window(HOME, __version__, lambda _: None):
        installation.activate(new)
    assert calls == [("stop", "worker"), ("start", "worker")]
    assert launcher.resolve() == new and db.get(queued)["state"] == "queued"


def test_worker_restart_recovers_active_jobs_and_respects_late_controls(tmp_path, monkeypatch):
    """Race controls against the old startup snapshot before the queue can claim."""
    db = Database()
    jobs = {}
    for key, kind, state in (
        ("active", "torrent", "downloading"), ("parked", "torrent", "paused"),
        ("retry", "torrent", "waiting_network"), ("legacy", "torrent", "seeding"),
        ("pause", "torrent", "analyzing"), ("cancel", "direct", "downloading"),
        ("remove", "video", "processing"), ("disk", "upload", "waiting_disk"),
    ):
        jid = db.add(kind, "synthetic", key, str(tmp_path), {"torrent_files": [1]})
        db.update(jid, state=state, bytes_done=321, bytes_total=999, speed=0,
                  next_try=time.time() + 120 if state.startswith("waiting_") else 0)
        jobs[key] = jid

    snapshots = Database.jobs
    raced = False

    def pending(self, *a, **kw):
        nonlocal raced
        rows = snapshots(self, *a, **kw)
        if not raced:
            raced = True
            for action in ("pause", "cancel", "remove"):
                db.control(jobs[action], action)
        return rows

    monkeypatch.setattr(Database, "jobs", pending)
    monkeypatch.setattr(worker, "perform", lambda job: db.update(job["id"], state="done"))
    thread = start_worker(monkeypatch)
    try:
        wait_for(lambda: db.get(jobs["active"])["state"] == "done")
        for key, state in (("parked", "paused"), ("legacy", "paused"), ("retry", "waiting_network"),
                           ("disk", "waiting_disk"), ("pause", "paused"), ("cancel", "cancelled")):
            job = db.get(jobs[key])
            assert job["state"] == state and job["bytes_done"] == 321
        removed = db.get(jobs["remove"])
        assert not removed or removed["state"] == "cancelled"
    finally:
        stop_worker(thread)
