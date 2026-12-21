import json
import threading
import time
from unittest.mock import Mock

import pytest
from textual.widgets import DataTable, TabbedContent

from flow.config import config
from flow.db import Database
from flow.queue_sizes import QueueSizes
from flow.transfer_graph import TransferGraphs, line_chart
from flow.ui import FlowApp, queue_title
from flow.worker import Executor


def video_job(db, dest, n=1):
    return db.add("video", f"https://example.test/{n}", f"Own episode {n}", str(dest), config(),
                  {"id": str(n), "webpage_url": f"https://example.test/{n}"})


def test_episode_number_stays_visible_before_long_series_title():
    job = {"kind": "video", "title": "Сериал Пример – 5 сезон 7 серия / Example", "meta": {}, "options": {}}
    assert queue_title(job) == "S05E07 · Пример"
    job["options"] = {"episode": "8"}
    assert queue_title(job).startswith("S05E08")
    job["title"] = "Own ordinary video"
    assert queue_title(job) == job["title"]


def test_upload_logs_cannot_reset_real_progress(tmp_path):
    db = Database()
    jid = video_job(db, tmp_path)
    executor = Executor(db.get(jid))
    executor.state("uploading")
    executor.transfer_total = 2000
    executor.upload_progress(json.dumps({"stats": {"bytes": 1000, "speed": 100, "eta": 10}}))
    before = db.get(jid)
    assert (before["bytes_done"], before["progress"], before["speed"]) == (1000, 0.5, 100)
    executor.last_progress = 0
    executor.upload_progress(json.dumps({"level": "info", "msg": "one object copied"}))
    after = db.get(jid)
    assert (after["bytes_done"], after["progress"], after["speed"], after["progress_at"]) == (
        before["bytes_done"], before["progress"], before["speed"], before["progress_at"])


def test_rclone_statistics_are_emitted_at_enabled_log_level(tmp_path, monkeypatch):
    from flow import storage
    source = tmp_path / "own.bin"
    source.write_bytes(b"owned test payload")
    calls = []
    monkeypatch.setattr(storage, "tool", lambda name: name)
    monkeypatch.setattr(storage, "stat_file", lambda dest: None)
    monkeypatch.setattr(storage, "verify", lambda *args: None)
    monkeypatch.setattr(storage, "monitored", lambda args, *rest: calls.append(args))
    storage.transfer(source, "gdrive:own.bin", lambda: None)
    args = calls[0]
    assert args[args.index("--stats-log-level") + 1] == "NOTICE"
    assert "--use-json-log" in args
    assert "--bwlimit" not in args


def test_background_sizes_continue_while_first_video_is_uploading(tmp_path, monkeypatch):
    gate, stop = threading.Event(), threading.Event()
    db = Database()
    ids = [video_job(db, tmp_path, n) for n in range(5)]
    db.update(ids[0], state="uploading", bytes_done=50, bytes_total=100, progress=0.5)

    def resolve(item, options, *, cancel):
        gate.wait(2)
        assert not cancel()
        return {"bytes": 1000, "approximate": True}

    monkeypatch.setattr("flow.queue_sizes.size_details", resolve)
    with QueueSizes(db, stop) as sizes:
        sizes.poll()
        assert len(sizes.pending) == 2
        assert db.get(ids[-1])["bytes_total"] == 0
        gate.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not all(db.get(j)["meta"].get("_size") for j in ids):
            sizes.last_poll = 0
            sizes.poll()
            time.sleep(0.01)
        assert all(db.get(j)["meta"]["_size"]["bytes"] == 1000 for j in ids)
        assert db.get(ids[0])["bytes_done"] == 50 and db.get(ids[0])["bytes_total"] == 100
        for jid in ids[1:]:
            row = db.get(jid)
            assert (row["state"], row["attempts"], row["bytes_total"]) == ("queued", 0, 1000)
            assert row["options"]["expected_bytes"] == 1000
        assert db.claim_next() is None  # Size probing never bypasses the serial barrier.


@pytest.mark.parametrize("directory", [False, True])
def test_queued_local_upload_size_is_resolved_without_reading_media(tmp_path, monkeypatch, directory):
    db, stop = Database(), threading.Event()
    first = video_job(db, tmp_path)
    db.update(first, state="uploading", bytes_done=50, bytes_total=100, progress=0.5,
              meta={"_size": {"bytes": 100}})
    source = tmp_path / "own-folder" if directory else tmp_path / "own-film.mkv"
    if directory:
        source.mkdir()
        (source / "part.bin").write_bytes(b"x" * 37)
        (source / "nested").mkdir()
        (source / "nested" / "part.bin").write_bytes(b"y" * 63)
    else:
        source.write_bytes(b"x" * 100)
    second = db.add("upload", str(source), source.name, "gdrive:Own films", config())
    monkeypatch.setattr("flow.queue_sizes.size_details", lambda *a, **kw: pytest.fail("No extractor for local files"))
    monkeypatch.setattr("pathlib.Path.open", lambda *a, **kw: pytest.fail("Size probing must not read media"))
    with QueueSizes(db, stop) as sizes:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and db.get(second)["bytes_total"] == 0:
            sizes.last_poll = 0
            sizes.poll()
            time.sleep(0.01)
        row = db.get(second)
        assert (row["state"], row["bytes_total"], row["bytes_approx"], row["attempts"]) == ("queued", 100, 0, 0)
        assert db.get(first)["progress"] == 0.5
        assert db.claim_next() is None


def test_directory_size_scan_can_be_cancelled(tmp_path):
    from flow.safety import tree_size, Interrupted

    (tmp_path / "own.bin").write_bytes(b"owned")
    with pytest.raises(Interrupted):
        tree_size(tmp_path, cancel=lambda: True)


@pytest.mark.parametrize("state", ["uploading", "done", "cancelled"])
def test_late_estimate_preserves_live_counters_and_new_metadata(tmp_path, state):
    db = Database()
    jid = video_job(db, tmp_path)
    db.update(jid, state=state, bytes_done=80, bytes_total=100, meta={"new_field": True})
    db.size_estimate(jid, {"bytes": 1000, "approximate": True})
    row = db.get(jid)
    assert row["meta"]["new_field"] is True
    assert (row["bytes_done"], row["bytes_total"], row["state"]) == (80, 100, state)
    assert ("_size" in row["meta"]) == (state == "uploading")


def test_unavailable_size_does_not_retry_on_every_poll(tmp_path, monkeypatch):
    db, stop = Database(), threading.Event()
    jid = video_job(db, tmp_path)
    calls = []
    monkeypatch.setattr("flow.queue_sizes.size_details", lambda *a, **kw: calls.append(1) or {"bytes": 0})
    with QueueSizes(db, stop) as sizes:
        for _ in range(30):
            sizes.last_poll = 0
            sizes.poll()
            time.sleep(0.005)
        assert len(calls) == 1
        assert db.get(jid)["meta"]["_size"]["bytes"] == 0
        assert db.get(jid)["state"] == "queued"


def test_line_graph_is_connected_bounded_and_resets_for_next_stage():
    graph = line_chart([0, 100, 0, 50], 8, 2, 100)
    assert len(graph) == 2 and all(len(row) == 8 for row in graph)
    assert any(ord(c) > 0x2801 for row in graph for c in row)
    graphs = TransferGraphs()
    job = {"id": "own", "title": "Own", "state": "downloading", "speed": 100, "progress": 0.5, "progress_at": 100}
    for now in range(100, 800):
        graphs.sample([job], now)
    assert len(graphs.histories["own"][1]) == 600
    assert graphs.histories["own"][1][-1][1] == 0  # No frozen speed after missing updates.
    job.update(state="uploading", progress=0, progress_at=800)
    graphs.sample([job], 800)
    assert len(graphs.histories["own"][1]) == 1
    graphs.sample([job], 2000)
    assert len(graphs.histories["own"][1]) == 1
    graphs.sample([])
    assert not graphs.histories


@pytest.mark.parametrize("size", [(120, 40), (80, 24), (64, 22)])
async def test_graph_follows_active_row_without_stealing_selection(tmp_path, monkeypatch, size):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    first, second = [video_job(db, tmp_path, n) for n in (1, 2)]
    db.update(first, state="uploading", progress=0.5, speed=1024**2, bytes_done=1024,
              bytes_total=2048, progress_at=time.time())
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        table = app.query_one("#jobs", DataTable)
        assert table.rows[first].height == 4
        assert table.rows[second].height == 1
        table.move_cursor(row=1)
        db.update(first, progress=0.6)
        app.refresh_queue()
        assert app.selected_job()["id"] == second
        db.update(first, state="done")
        db.update(second, state="downloading", speed=1000, progress_at=time.time())
        app.refresh_queue()
        await pilot.pause()
        assert table.rows[second].height == 4
        assert app.selected_job()["id"] == second
        assert app.query_one("#pause").region.bottom <= size[1]


@pytest.mark.parametrize("failure", [False, True])
def test_idle_sleep_assertion_is_released_even_on_failure(monkeypatch, failure):
    from flow import power
    process = Mock()
    popen = Mock(return_value=process)
    monkeypatch.setattr(power.sys, "platform", "darwin")
    monkeypatch.setattr(power.subprocess, "Popen", popen)
    try:
        with power.active_transfer():
            assert popen.call_args.args[0][1] == "-i"
            assert "-d" not in popen.call_args.args[0]  # Screen may turn off.
            if failure:
                raise RuntimeError("own simulated failure")
    except RuntimeError:
        assert failure
    process.terminate.assert_called_once()
    process.wait.assert_called_once()


def test_missing_power_utility_does_not_break_transfer(monkeypatch):
    from flow import power
    monkeypatch.setattr(power.sys, "platform", "darwin")
    monkeypatch.setattr(power.subprocess, "Popen", Mock(side_effect=FileNotFoundError))
    with power.active_transfer():
        pass


@pytest.mark.parametrize("name", ["worker", "watch"])
def test_user_requested_services_are_not_background_throttled(tmp_path, monkeypatch, name):
    import plistlib
    from flow import services

    # The global fixture normally disables service management. Use the actual
    # implementation explicitly, writing only an isolated plist and no launchd.
    import importlib.util
    spec = importlib.util.spec_from_file_location("flow.test_service_impl", services.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = tmp_path / "own-service.plist"
    monkeypatch.setattr(module, "owns_services", lambda: True)
    monkeypatch.setattr(module, "service_file", lambda name: target)
    monkeypatch.setattr(module, "tool", lambda name: "/synthetic/" + name)
    monkeypatch.setattr(module, "HOME", tmp_path)
    (tmp_path / "worker.lock").write_text("123")
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **kw: Mock(returncode=0, stdout="state = running\npid = 123"))
    module.install_service(name, enabled=True)
    assert plistlib.loads(target.read_bytes())["ProcessType"] == "Interactive"


def test_resumed_upload_keeps_confirmed_progress_during_source_hashing(tmp_path, monkeypatch):
    db = Database()
    path = tmp_path / "owned.bin"
    path.write_bytes(b"x" * 1000)
    dest = "gdrive:owned.bin"
    jid = video_job(db, tmp_path)
    db.update_meta(jid, upload_resume_supported=True, upload_confirmed_bytes=400, upload_dest=dest)
    executor = Executor(db.get(jid))
    observed = []

    def transfer(*args, **kwargs):
        j = db.get(jid)
        observed.append((j["bytes_done"], j["bytes_total"], j["progress"]))
        return {"md5": "verified"}

    monkeypatch.setattr("flow.worker.transfer", transfer)
    executor.publish(path, dest, {"id": "owned", "title": "Owned"})
    assert observed == [(400, 1000, .4)]
