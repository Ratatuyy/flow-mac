"""Exercise the companion using only the isolated queue and synthetic transfers."""
import fcntl
import json
import subprocess
import sys
import time

import pytest

from flow import menubar
from flow.config import config, save_config
from flow.db import Database
from flow.safety import FlowError


def add(db, state):
    jid = db.add("http", "https://example.invalid/a?private=1", "clip.mp4", "/dest", {})
    db.update(jid, state=state)
    return jid


def test_measurements_are_recent_phase_specific_and_private():
    db = Database()
    add(db, "done")
    add(db, "cancelled")
    add(db, "paused")
    add(db, "queued")
    jid = add(db, "downloading")
    db.update(jid, speed=1e7, progress_at=980)
    db.update(jid, state="uploading")
    db.update(jid, speed=5e6, progress_at=930)
    db.update(jid, progress=.29, bytes_done=29_000_000, bytes_total=100_000_000, speed=2e6, progress_at=998.2)
    db.update(jid, speed=1e6, progress_at=998.7)
    packet = menubar.snapshot(db, 1000)
    assert packet["count"] == 3
    job = packet["items"][0]
    assert job["id"] == jid and job["fraction"] == .29
    assert [p["age"] for p in job["graph"]] == pytest.approx([1.8, 1.3])
    assert job["graph"][0]["clock"] == time.strftime("%H:%M:%S", time.localtime(998.2))
    assert job["graph"][0]["value"] == 2e6 and job["graph"][0]["rate"] == job["peak"]
    assert job["graph"][1]["rate"] == job["rate"]
    assert job["rate"] != "—" and job["eta"] == "1 мин 11 с"
    assert "example.invalid" not in json.dumps(packet)
    stale = menubar.snapshot(db, 1010)["items"][0]
    assert stale["rate"] == stale["eta"] == "—"


def test_explicit_pause_freezes_both_charts_but_zero_speed_does_not():
    from flow.menu_ui import queue_chart

    db = Database()
    jid = add(db, "downloading")
    now = time.time()
    db.update(jid, speed=3000, bytes_total=120000, progress_at=now - 5)
    db.update(jid, speed=0, progress_at=now - 1)
    assert not queue_chart(jid, None)["paused"]
    db.update(jid, state="paused")
    assert queue_chart(jid, None)["paused"]
    job = menubar.snapshot(db, now + 1000)["items"][0]
    assert job["state"] == "paused" and [s["value"] for s in job["graph"]] == [3000, 0]
    assert job["graph"][-1]["age"] == 0


def test_pause_survives_resume_in_queue_compact_view_and_paged_history():
    from flow.history import history_window
    from flow.menu_ui import queue_chart, recorded_chart

    db = Database()
    jid = add(db, "downloading")
    now = time.time()
    db.update(jid, speed=1000, bytes_total=100000, progress_at=now-90)
    db.update(jid, speed=0, progress_at=now-85)
    db.update(jid, speed=2000, progress_at=now-80)
    db.control(jid, "pause")
    db.interrupted(jid)
    db.control(jid, "resume")
    db.update(jid, state="downloading")
    db.update(jid, speed=3000, progress_at=now-20)
    db.control(jid, "pause")
    db.fail_attempt(jid, "waiting_network", "", now, {})
    db.control(jid, "resume")
    db.update(jid, state="downloading")
    db.update(jid, speed=4000, progress_at=now)
    compact = menubar.snapshot(db, now)["items"][0]
    assert compact["pauses"] == [dict(at=now-20, age=20)]
    all_time = queue_chart(jid, 0)
    assert not all_time["paused"]
    assert [p["at"] for p in all_time["pauses"]] == [now-80, now-20]
    assert [p["age"] for p in all_time["pauses"]] == pytest.approx([60*80/90, 60*20/90])
    db.update(jid, state="done")
    with Database().connect() as conn:
        data = history_window(conn, jid, "downloading", None, 2)
        assert data["count"] == 5 and data["average"] == 2000
        assert recorded_chart(data, "downloading")["pauses"] == all_time["pauses"]
        assert history_window(conn, jid, "downloading", 60, 10, minute=1)["pauses"] == [now-80]
        assert history_window(conn, jid, "downloading", None, 10, zoom=(now-30, now))["pauses"] == [now-20]
    db.control(jid, "forget")
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM transfer_pauses WHERE job_id=?", (jid,)).fetchone()


def test_recovery_pause_is_not_a_user_marker():
    db = Database()
    jid = db.add("torrent", "https://example.invalid/a", "Example", "/dest", {})
    db.update(jid, state="downloading")
    db.update(jid, progress_at=10, bytes_total=1000, speed=100)
    db.interrupted(jid)
    assert db.get(jid)["state"] == "paused"
    assert not menubar.snapshot(db, 20)["items"][0]["pauses"]


def test_companion_rechecks_pause_and_resume_inside_transaction(monkeypatch):
    db = Database()
    jid = add(db, "downloading")
    before = menubar.snapshot(db)
    pause = {"id": jid, "state": "downloading", "action": "pause"}
    assert not menubar.dispatch(db, {**pause, "action": "cancel"}, before)
    assert not menubar.dispatch(db, {**pause, "id": "other"}, before)
    db.update(jid, state="uploading")
    assert not menubar.dispatch(db, pause, before)
    assert not db.job_control(jid)
    assert not menubar.snapshot(db)["items"][0]["action"]
    db.update_meta(jid, upload_resume_supported=True)
    assert menubar.dispatch(db, {**pause, "state": "uploading"}, menubar.snapshot(db))
    assert db.job_control(jid) == "pause"
    db.update(jid, state="paused", control="")
    after = menubar.snapshot(db)
    resume = {"id": jid, "state": "paused", "action": "resume"}
    db.update_meta(jid, upload_restart_key="confirmation-needed")
    assert not menubar.dispatch(db, resume, after)
    db.update_meta(jid, upload_restart_key="")
    calls = []
    monkeypatch.setattr("flow.services.ensure_worker", lambda: calls.append(True))
    assert menubar.dispatch(db, resume, menubar.snapshot(db))
    assert db.get(jid)["state"] == "queued" and calls == [True]
    assert not menubar.dispatch(db, resume, after)


def test_isolation_and_preferences(monkeypatch, tmp_path):
    assert config()["menu_bar"]
    assert not menubar.installed()
    with pytest.raises(FlowError):
        menubar.command(["on"])
    monkeypatch.setattr(menubar, "installed", lambda: True)
    monkeypatch.setattr(menubar, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(menubar, "BINARY", tmp_path / "helper")
    menubar.BINARY.touch()
    with menubar.LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock.write(str(menubar.BINARY))
        lock.flush()
        assert menubar.running()
        menubar.command(["status"])
        assert not menubar.dispatch(Database(), {"action": "hide"}, {"items": []})
        assert menubar.enabled()
        menubar.command(["off"])
        assert not menubar.enabled()
        menubar.start_if_enabled()
    assert not menubar.running()
    save_config({"menu_bar": True})
    assert menubar.enabled(Database())


@pytest.mark.parametrize("background", [True, False])
def test_quit_exits_controller_and_suppresses_recovery_until_launch(monkeypatch, tmp_path, background, capsys):
    from flow import mac_agent

    db = Database()
    save_config({"background": background, "check_updates": False})
    before = config()
    jid = add(db, "downloading")
    paused = add(db, "paused")
    stopped = []
    monkeypatch.setattr("flow.services.stop_service", stopped.append)
    monkeypatch.setattr(menubar, "installed", lambda: True)
    monkeypatch.setattr(menubar, "CLOSED", tmp_path / "closed")
    monkeypatch.setattr(menubar, "LOCK", tmp_path / "lock")
    client = """
import json, sys
packet = json.loads(input())
print(json.dumps({"action": "quit"}), flush=True)
assert sys.stdin.readline() == ""
"""
    with subprocess.Popen([sys.executable, "-c", client], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        assert not menubar.serve(db, proc)
        proc.stdin.close()
        assert proc.wait(timeout=5) == 0
    assert menubar.enabled() and not menubar.should_run()
    assert stopped == ([] if background else ["worker"])
    menubar.command(["status"])
    assert "Flow.app" in capsys.readouterr().out
    starts = []
    monkeypatch.setattr(menubar.subprocess, "Popen", lambda *a, **kw: starts.append(a))
    menubar.MenuSupervisor().poll()
    menubar.main()
    assert not starts
    monkeypatch.setattr(mac_agent, "installed_bundle", lambda **kw: tmp_path)
    monkeypatch.setattr(menubar, "request_panel", lambda: starts.append(menubar.should_run()))
    mac_agent.open_interface()
    assert starts == [True] and config() == before
    assert db.get(paused)["state"] == "paused" and db.get(jid)["state"] == "downloading"


def test_explicit_on_waits_for_quitting_helper(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(menubar, "installed", lambda: True)
    monkeypatch.setattr(menubar, "CLOSED", tmp_path / "closed")
    menubar.CLOSED.touch()
    save_config({"menu_bar": False})
    running = iter([True, False, True, True])
    monkeypatch.setattr(menubar, "running", lambda **kw: next(running))
    monkeypatch.setattr(menubar, "time", SimpleNamespace(sleep=lambda _: None))
    launches = []
    monkeypatch.setattr(menubar, "start_if_enabled", lambda: launches.append(menubar.should_run()))
    menubar.command(["on"])
    assert launches == [True] and menubar.enabled()


def test_supervisor_recovers_after_exit_without_reopening_hidden_menu(monkeypatch, tmp_path):
    from types import SimpleNamespace

    now = 10
    starts = []

    def start(*args, **kwargs):
        child = SimpleNamespace(poll=lambda: None)
        starts.append(child)
        return child

    monkeypatch.setattr(menubar, "installed", lambda: True)
    monkeypatch.setattr(menubar, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(menubar, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(menubar.subprocess, "Popen", start)
    save_config({"menu_bar": True})
    supervisor = menubar.MenuSupervisor()
    with menubar.LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        supervisor.poll()
        assert not starts and not menubar.running()  # Still compiling.
    now += 15
    supervisor.poll()
    now += 15
    supervisor.poll()
    assert len(starts) == 1
    starts[0].poll = lambda: 1
    now += 15
    supervisor.poll()
    assert len(starts) == 2
    starts[1].poll = lambda: 1
    now += 15
    supervisor.poll()
    assert len(starts) == 3
    starts[2].poll = lambda: 1
    now += 15
    supervisor.poll()
    assert len(starts) == 3  # Consecutive failures back off.
    save_config({"menu_bar": False})
    now += 120
    supervisor.poll()
    assert len(starts) == 3


def test_native_pipe_protocol_with_synthetic_client(monkeypatch):
    db = Database()
    jid = add(db, "downloading")
    monkeypatch.setattr(menubar, "installed", lambda: True)
    client = """
import json, sys
job = json.loads(input())["items"][0]
print(json.dumps({k: job[k] for k in ("id","state","action")}), flush=True)
assert not json.loads(input())["items"][0]["action"]
"""
    with subprocess.Popen([sys.executable, "-c", client], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        assert not menubar.serve(db, proc)
        assert proc.wait(timeout=5) == 0
    assert db.job_control(jid) == "pause"


def test_shortcuts_only_open_fixed_scripts(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(menubar, "BINARY", tmp_path / "helper")
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args))
    for action in ("add", "queue"):
        assert menubar.dispatch(Database(), {"action": action, "id": "not-a-command"}, {})
    for queue, args in enumerate(calls):
        assert args[:3] == ["/usr/bin/open", "-b", "com.apple.Terminal"]
        script = (tmp_path / ("Flow Queue.command" if queue else "Flow Add.command"))
        assert args[3] == str(script) and script.stat().st_mode & 0o777 == 0o700
        assert "not-a-command" not in script.read_text()
        assert ("FLOW_OPEN_QUEUE" in script.read_text()) == bool(queue)


def test_update_shows_new_menu_once_after_previous_releases_lock(monkeypatch):
    from types import SimpleNamespace
    calls = []
    ready = iter([False, False, False, True])
    monkeypatch.setattr(menubar, "running", lambda **kw: next(ready))
    monkeypatch.setattr(menubar, "enabled", lambda db=None: True)
    monkeypatch.setattr(menubar, "time", SimpleNamespace(sleep=lambda _: None))
    starts = iter([None, SimpleNamespace(poll=lambda: None)])
    monkeypatch.setattr(menubar, "start_if_enabled", lambda: calls.append("try") or next(starts))
    monkeypatch.setattr(menubar, "request_panel", lambda: calls.append("show"))
    menubar.reopen_after_update()
    assert calls == ["try", "try", "show"]
    monkeypatch.setattr(menubar, "enabled", lambda db=None: False)
    menubar.reopen_after_update()
    assert calls == ["try", "try", "show"]
