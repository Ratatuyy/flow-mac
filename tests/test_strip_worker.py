"""Synthetic files only. No account, real activity probes or decoding."""
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow import strip_prepare
from flow import strip_worker as sw
from flow.config import config
from flow.db import Database
from flow.worker import perform


@pytest.fixture
def calls(tmp_path, monkeypatch):
    recorded = []
    monkeypatch.setattr(sw, "_PENDING", tmp_path / "pending")
    monkeypatch.setattr(sw, "_mac_idle", lambda: True)
    monkeypatch.setattr(sw, "_on_ac", lambda: True)
    monkeypatch.setattr(sw, "_generation", lambda: 0)
    monkeypatch.setattr(sw, "shutil", SimpleNamespace(disk_usage=lambda path: SimpleNamespace(free=100 * sw.GIB)))
    monkeypatch.setattr(strip_prepare, "watching", lambda: False)
    monkeypatch.setattr(strip_prepare, "prepare",
                        lambda path, stop, origin=None: recorded.append((path, origin)) or True)
    return recorded


def save(*paths):
    outputs = sw.Outputs({})
    for path in paths:
        outputs.add(path)
    outputs.commit({"kind": "video", "id": "fixture"}, None)


def run(**cfg):
    with sw.StripWorker(threading.Event()) as worker:
        worker.due = 0
        worker.poll({"min_free_gib": 1, **cfg})
        worker.thread.join(3)
        assert not worker.running


def test_only_verified_final_youtube_file_queued(calls, tmp_path, monkeypatch):
    def video(source, stage, *args):
        file = stage / "download.mp4"
        file.write_bytes(b"fixture")
        return file

    monkeypatch.setattr("flow.engines.video", video)
    monkeypatch.setattr("flow.variants.probe", lambda path: {})
    db = Database()
    jid = db.add("video", "https://example.test/film", "Film", str(tmp_path),
                 {**config(), "movie_folders": False, "name": "Film"}, {})
    perform(db.claim())
    assert db.get(jid)["state"] == "done"
    assert not calls and not (Path(config()["temp_dir"]) / jid).exists()
    run()
    assert calls == [(str(tmp_path / "Film.mp4"), None)]
    assert not list(sw._PENDING.glob("*.json"))


def test_torrent_only_selected_file_after_stop(calls, tmp_path, monkeypatch):
    from test_torrent import FakeTransmission, add
    tr = FakeTransmission()
    monkeypatch.setattr("flow.torrent.Transmission", lambda: tr)
    db, jid = add(tmp_path)
    perform(db.claim())
    assert db.get(jid)["state"] == "done"
    assert not tr.running and not calls
    run()
    assert calls == [(str(tmp_path / "series/two.mp4"), None)]


def test_optional_storage_failure_never_fails_verified_move(calls, tmp_path, monkeypatch):
    original = tmp_path / "Film.mp4"
    original.write_bytes(b"synthetic")
    dest = tmp_path / "destination"
    dest.mkdir()
    monkeypatch.setattr("flow.variants.probe", lambda path: {})
    monkeypatch.setattr(sw, "_write", lambda *a: (_ for _ in ()).throw(OSError("full")))
    db = Database()
    jid = db.add("upload", str(original), original.name, str(dest),
                 {**config(), "delete_original": True, "movie_folders": False}, {})
    perform(db.claim())
    assert db.get(jid)["state"] == "done"
    assert not original.exists()
    assert (dest / original.name).read_bytes() == b"synthetic"
    run()
    assert calls == []


@pytest.mark.parametrize("change", ["same", "replaced", "deleted"])
def test_remote_origin_used_only_while_unchanged(calls, tmp_path, change):
    file = tmp_path / "source.mov"
    file.write_bytes(b"original")
    outputs = sw.Outputs({})
    outputs.add("drive:Videos/destination.mov", file, "digest")
    outputs.commit({"kind": "upload", "id": "fixture"}, None)
    if change == "replaced":
        file.write_bytes(b"totally different")
    if change == "deleted":
        file.unlink()
    run()
    assert calls == [("drive:Videos/destination.mov", (str(file), "digest") if change == "same" else None)]
    assert list(sw._PENDING.iterdir()) == []


def test_stop_yields_immediately_and_restarts_pending_only(calls, monkeypatch):
    save("drive:a.mp4", "drive:b.mp4", "drive:c.mp4")
    active, released = threading.Event(), threading.Event()

    def simulate(path, stop, origin=None):
        calls.append(path)
        if path.endswith("b.mp4"):
            active.set()
            assert released.wait(2)
            return not stop()
        return True

    with monkeypatch.context() as m, sw.StripWorker(threading.Event()) as worker:
        m.setattr(strip_prepare, "prepare", simulate)
        worker.due = 0
        worker.poll({})
        assert active.wait(2)
        worker.due = 0
        worker.poll({})  # don't start a second processor
        worker.pause()  # cannot wait on a decoder or network call
        assert worker.running
        released.set()
    assert calls == ["drive:a.mp4", "drive:b.mp4"]
    run()
    assert calls[2:] == [("drive:b.mp4", None), ("drive:c.mp4", None)]


def test_shutdown_cancels_active_job_and_keeps_backlog(calls, monkeypatch):
    save("drive:video.mp4")
    active = threading.Event()

    def simulate(path, stop, origin=None):
        active.set()
        while not stop():
            time.sleep(.005)
        return False

    quit_event = threading.Event()
    with monkeypatch.context() as m, sw.StripWorker(quit_event) as worker:
        m.setattr(strip_prepare, "prepare", simulate)
        worker.due = 0
        worker.poll({})
        assert active.wait(2)
        quit_event.set()
    assert not worker.running
    run()
    assert calls == [("drive:video.mp4", None)]


def test_failed_or_interrupted_source_does_not_block_others(calls, monkeypatch):
    save("drive:a.mp4", "drive:b.mp4", "drive:c.mp4")

    def unstable(path, stop, origin=None):
        if "a.mp4" in path:
            raise RuntimeError("temporary")
        return path.endswith("c.mp4")

    with monkeypatch.context() as m:
        m.setattr(strip_prepare, "prepare", unstable)
        run()
    run()
    assert calls == [("drive:a.mp4", None), ("drive:b.mp4", None)]


@pytest.mark.parametrize("cause", ["busy", "battery", "watching", "space"])
def test_wait_for_safe_conditions(calls, monkeypatch, cause):
    save("drive:test.mp4")
    with monkeypatch.context() as m:
        if cause == "busy" or cause == "battery":
            m.setattr(sw, "_mac_idle" if cause == "busy" else "_on_ac", lambda: False)
        if cause == "watching":
            m.setattr(strip_prepare, "watching", lambda: True)
        run(min_free_gib=10**9 if cause == "space" else 1)
    assert not calls
    run()
    assert calls == [("drive:test.mp4", None)]


def test_folder_direct_children_only_once_across_restarts(calls, tmp_path, monkeypatch):
    selected = tmp_path / "Videos"
    selected.mkdir()
    item = selected / "clip.mp4"
    item.write_bytes(b"old")
    (selected / "linked.mp4").symlink_to(item)
    (selected / "cover.jpg").write_bytes(b"jpg")
    (selected / "folder").mkdir()
    (selected / "folder/child.mp4").write_bytes(b"nested")
    alias = tmp_path / "alias"
    alias.symlink_to(selected)
    cfg = dict(strip_auto=False, strip_folders=[str(selected), str(alias / "folder")])
    save("drive:ignore.mov")
    run(**cfg)
    run(**cfg)
    assert calls == [(str(item), None)]
    item.write_bytes(b"replacement")
    run(**cfg)
    assert calls == [(str(item), None)] * 2
    save("drive:old-auto.mov")
    marker = time.time_ns()
    monkeypatch.setattr(sw, "_generation", lambda: marker)
    run(strip_folders=[str(selected)])
    assert len(calls) == 2
    new = selected / "next.mov"
    new.write_bytes(b"new")
    run(**cfg)
    assert calls[2:] == [(str(new), None)]


def test_only_selected_own_drive_folder_and_downloadable_files(calls, monkeypatch):
    listed = []

    def listing(folder, *, cancel):
        listed.append(folder)
        return [dict(Name=name, Path=name, IsDir=False, ID="id", Size=256, ModTime="1", CanDownload=allowed)
                for name, allowed in [("video.mp4", True), ("blocked.mp4", False),
                                      ("a/b.mp4", True), ("archive.zip", True)]]

    monkeypatch.setattr(sw, "listing", listing)
    monkeypatch.setattr("flow.drive_upload.remote_config", lambda f: {"type": "drive"} if f.startswith("own:") else None)
    run(strip_folders=["own:Videos", "own:", "own:../Videos", "flowshare-hidden:folder", "alias:folder", "/"])
    assert listed == ["own:Videos"] and calls == [("own:Videos/video.mp4", None)]
    assert "video.mp4" not in next(sw._PENDING.glob("*.seen")).read_text()


def test_empty_queue_stops_polling_until_next_transfer(calls):
    with sw.StripWorker(threading.Event()) as worker:
        worker.due = 0
        worker.poll({})
        worker.thread.join(3)
        assert worker.due == float("inf")
        worker.pause()
        assert worker.due < float("inf")
    assert not calls


def test_queue_starts_transfer_without_waiting_for_slow_decoder(calls, monkeypatch, tmp_path):
    from test_update_handoff import start_worker, stop_worker, wait_for

    save("drive:selected.mp4")
    started, cancelled, release = threading.Event(), threading.Event(), threading.Event()

    def decode(path, stop, origin=None):
        started.set()
        while not stop() and not release.wait(.005):
            pass
        if stop():
            cancelled.set()
        release.wait(5)
        return False

    db = Database()
    monkeypatch.setattr(sw, "_IDLE", 0)
    monkeypatch.setattr(strip_prepare, "prepare", decode)
    monkeypatch.setattr("flow.worker.perform", lambda job: db.update(job["id"], state="done"))
    thread = start_worker(monkeypatch)
    try:
        assert started.wait(4)
        jid = db.add("direct", "https://example.test/fixture", "test", str(tmp_path), {})
        wait_for(lambda: db.get(jid)["state"] == "done")
        assert cancelled.wait(1)
    finally:
        release.set()
        stop_worker(thread)
    assert list(sw._PENDING.glob("*.json"))


def test_cloud_folder_uses_only_the_exact_verified_local_outputs(calls, tmp_path):
    destination = tmp_path / "dest"
    destination.mkdir()
    for name in ("first.mp4", "note.txt", "unrelated.mov"):
        (destination / name).write_bytes(b"synthetic")
    rows = [{"directory": False, "path": p} for p in ("first.mp4", "note.txt")]
    db = SimpleNamespace(get=lambda job_id: {"output": str(destination), "meta": {"cloud_contents": rows}})
    sw.Outputs({}).commit({"id": "fixture", "kind": "cloud"}, db)
    run()
    assert calls == [(str(destination / "first.mp4"), None)]


def test_disabling_folder_cancels_preparation(calls, monkeypatch):
    started, interrupted = threading.Event(), threading.Event()

    def listing(path, *, cancel):
        started.set()
        while not cancel():
            time.sleep(.005)
        interrupted.set()
        return []

    monkeypatch.setattr(sw, "listing", listing)
    monkeypatch.setattr("flow.drive_upload.remote_config", lambda f: {"type": "drive"})
    with sw.StripWorker(threading.Event()) as worker:
        worker.due = 0
        worker.poll({"strip_folders": ["drive:Film"]})
        assert started.wait(2)
        worker.poll({"strip_folders": []})
        assert interrupted.wait(2)
    assert not calls


def test_clear_skips_old_pending_folder_items_but_accepts_new_arrivals(calls, tmp_path, monkeypatch):
    folder = tmp_path / "media"
    folder.mkdir()
    (folder / "old.mp4").write_bytes(b"old")
    with monkeypatch.context() as m:
        m.setattr(strip_prepare, "prepare", lambda path, stop, origin=None: False)
        run(strip_folders=[str(folder)])
    monkeypatch.setattr(sw, "_generation", lambda: 100)
    new = folder / "new.mov"
    new.write_bytes(b"new")
    run(strip_folders=[str(folder)])
    assert calls == [(str(new), None)]


def test_offline_retry_backs_off(calls, monkeypatch):
    save("drive:video.mp4")
    monkeypatch.setattr(strip_prepare, "prepare", lambda path, stop, origin=None: False)
    with sw.StripWorker(threading.Event()) as worker:
        for delay in [60, 120, 240]:
            worker.due = 0
            before = time.monotonic()
            worker.poll({})
            worker.thread.join(3)
            assert before + delay <= worker.due <= time.monotonic() + delay
