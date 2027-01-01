"""Synthetic space measurements only. Never allocate gigabytes or contact a service."""
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow import safety, worker
from flow.config import DEFAULTS, GIB, config, save_config
from flow.db import Database


def disk(monkeypatch, free=80 * GIB):
    monkeypatch.setattr(safety.shutil, "disk_usage", lambda path: SimpleNamespace(free=free))


def queued(db, folder, total=4_200_000_000, approximate=False):
    options = {**config(), "skip_mode": "original", "strip_auto": False, "expected_bytes": total}
    return db.add("video", "https://youtu.be/example_123", "Sample", str(folder), options,
                  {"id": "example_123", "title": "Sample", "_size": {"bytes": total, "approximate": approximate}})


def test_auto_only_for_new_settings_and_reserve_is_always_required(monkeypatch):
    assert DEFAULTS["temp_limit_gib"] == 0
    save_config({"temp_limit_gib": 20})
    save_config({"quality": "720"})
    assert config()["temp_limit_gib"] == 20  # Never quietly raise a previously stored cap.
    save_config({"temp_limit_gib": 0})
    for key, value in [("temp_limit_gib", -1), ("temp_limit_gib", .8), ("temp_limit_gib", float("inf")),
                       ("temp_limit_gib", False), ("min_free_gib", True),
                       ("min_free_gib", 0), ("min_free_gib", float("nan"))]:
        with pytest.raises(ValueError):
            save_config({key: value})
    root = Path(config()["temp_dir"])
    monkeypatch.setattr(safety, "workspace_bytes", lambda _: pytest.fail("unneeded scan in automatic mode"))
    disk(monkeypatch, 25 * GIB)
    safety.space_guard(root, 1, 0, 24 * GIB)
    with pytest.raises(safety.WaitSpace, match="Освободите"):
        safety.space_guard(root, 1, 0, 24 * GIB + 1)
    disk(monkeypatch, GIB - 1)
    with pytest.raises(safety.WaitSpace, match="резерв"):
        safety.space_guard(root, 1, 0)


def test_workspace_counts_retained_parts_but_never_follows_links(tmp_path):
    stage = Path(config()["temp_dir"])
    partial = stage / ("a" * 32) / "picture" / "media.mkv.part"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"old")
    partial.with_name("linked").hardlink_to(partial)
    meta = stage / ("metadata-" + "b" * 16)
    meta.mkdir()
    (meta / "record").write_bytes(b"ab")
    (stage / "unrelated").write_bytes(b"not part of a download")
    (tmp_path / "original").write_bytes(b"private")
    (partial.parent / "link").symlink_to(tmp_path / "original")
    (stage / ("f" * 32)).symlink_to(tmp_path, target_is_directory=True)
    assert safety.workspace_bytes(stage) == 5
    with pytest.raises(safety.FlowError):
        safety.extra_output_bytes(partial, 10)
    with pytest.raises(safety.FlowError):
        safety.extra_output_bytes(partial.parent / "link", 10)
    previously_written = partial.parent / "media-audio.tmp.mkv"
    previously_written.write_bytes(b"part")
    assert safety.extra_output_bytes(previously_written, 10) == 6
    assert (tmp_path / "original").read_bytes() == b"private"


@pytest.mark.parametrize("new_limit", [0, 32])
def test_full_shared_workspace_at_zero_bytes_then_resume_after_edit(tmp_path, monkeypatch, new_limit):
    disk(monkeypatch)
    save_config({"temp_limit_gib": 20})
    db = Database()
    jid = queued(db, tmp_path)
    original = db.get(jid)
    calls = []
    monkeypatch.setattr(safety, "workspace_bytes", lambda stage: 18 * GIB)
    monkeypatch.setattr("flow.variants.probe", lambda *_: {})

    def download(source, stage, options, guard, progress):
        calls.append(1)
        guard()
        path = stage / "media.mkv"
        path.write_bytes(b"download")
        return path

    monkeypatch.setattr(worker.engines, "video", download)
    worker.perform(db.claim_next())
    job = db.get(jid)
    assert not calls and job["state"] == "waiting_space" and job["next_try"] > time.time()
    assert job["bytes_done"] == 0 and job["bytes_total"] == 4_200_000_000
    problem = safety.space_problem(job)
    assert problem["action"] == "space" and "укажите 0" in problem["steps"]
    assert all(amount in problem["title"] for amount in ("19.3", "4.2", "21.5"))
    assert "сборки" not in problem["steps"]
    assert db.claim_next() is None
    save_config({"temp_limit_gib": new_limit})
    assert db.get(jid)["next_try"] == 0
    claimed = db.claim_next()
    assert claimed["id"] == jid and "workspace_limit" not in claimed["meta"]
    assert claimed["options"] == original["options"]  # Executor must read current limits.
    worker.perform(claimed)
    assert calls == [1] and db.get(jid)["state"] == "done"
    assert Path(db.get(jid)["output"]).read_bytes() == b"download"


def test_recheck_only_workspace_waiters_preserves_queue_and_pauses(tmp_path):
    db = Database()
    deadline = time.time() + 600
    ids = []
    for state, error, control in [
        ("paused", safety.LEGACY_WORKSPACE_ERRORS[0], ""),
        ("waiting_space", "Free disk space", ""),
        ("waiting_space", safety.LEGACY_WORKSPACE_ERRORS[1], "pause"),
        ("waiting_space", safety.LEGACY_WORKSPACE_ERRORS[0], ""),
        ("waiting_space", safety.LEGACY_WORKSPACE_ERRORS[1], ""),
    ]:
        jid = queued(db, tmp_path)
        ids.append(jid)
        db.update(jid, state=state, next_try=deadline, error=error, control=control)
    assert safety.space_problem(db.get(ids[-1]))["action"] == "space"
    save_config({"temp_limit_gib": 1})
    assert all(db.get(jid)["next_try"] == deadline for jid in ids)
    save_config({"temp_limit_gib": 0})
    assert [db.get(jid)["next_try"] for jid in ids] == [deadline] * 3 + [0, 0]
    assert db.get(ids[0])["state"] == "paused" and db.claim_next() is None


def test_limit_change_while_failure_is_being_recorded(tmp_path):
    db = Database()
    jid = queued(db, tmp_path)
    db.claim_next()
    save_config({"temp_limit_gib": 0})
    assert db.fail_attempt(jid, "waiting_space", "limit", time.time() + 60, {}, workspace_limit=2)
    assert db.claim_next()["id"] == jid
    assert db.fail_attempt(jid, "waiting_space", "disk", time.time() + 60, {})
    assert "action" not in safety.space_problem(db.get(jid))


async def test_old_queue_error_links_to_auto_mode_and_rechecks_with_worker_off(tmp_path, monkeypatch):
    from flow.menu_ui import Workspace
    from test_menu_workspace import act, find, tab

    save_config({"check_updates": False, "temp_limit_gib": 20})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    db = Database()
    jid = queued(db, tmp_path)
    db.update(jid, state="waiting_space", error=safety.LEGACY_WORKSPACE_ERRORS[0], next_try=time.time() + 600)
    app = Workspace()
    started = []
    monkeypatch.setattr(app, "start_worker", lambda: started.append(True))
    async with app.run_test(size=(140, 45)) as pilot:
        view = await tab(app, pilot, "queue")
        problem = find(view, "jobs")["transfers"][0]["problem"]
        assert problem["action"] == "space" and "0" in problem["steps"]
        assert app.apply(dict(op="tab", value="settings", id=problem["action"]))
        await pilot.pause(.12)
        assert find(app.view(), "prefs-picker")["facts"]["section"] == "space"
        await act(app, pilot, "setting-temp_limit_gib", "edit", "0")
        await act(app, pilot, "save-settings")
        assert config()["temp_limit_gib"] == 0 and config()["min_free_gib"] == 1
        assert started == [True] and db.get(jid)["next_try"] == 0
        await act(app, pilot, "setting-min_free_gib", "edit", "0")
        await act(app, pilot, "save-settings")
        assert config()["min_free_gib"] == 1 and started == [True]


def test_partial_download_only_requires_remaining_input_and_keeps_reserve(tmp_path, monkeypatch):
    db = Database()
    jid = queued(db, tmp_path, 50)
    stage = Path(config()["temp_dir"]) / jid
    stage.mkdir(parents=True)
    (stage / "media.mkv.part").write_bytes(b"a" * 30)
    (stage / "media.info.json").write_bytes(b"metadata")
    db.update(jid, bytes_done=30)
    disk(monkeypatch, GIB + 19)
    calls = []

    def download(source, stage, options, guard, progress):
        calls.append(1)
        options["before_mux"](50)
        pytest.fail("An additional output doesn't fit on this volume")

    monkeypatch.setattr(worker.engines, "video", download)
    worker.perform(db.claim_next())
    stopped = db.get(jid)
    assert stopped["state"] == "waiting_space" and stopped["bytes_done"] == 30 and not calls
    assert "action" not in safety.space_problem(stopped)
    disk(monkeypatch, GIB + 20)
    db.control(jid, "resume")
    worker.perform(db.claim_next())
    assert db.get(jid)["state"] == "waiting_space" and calls == [1]
    assert (stage / "media.mkv.part").read_bytes() == b"a" * 30


@pytest.mark.parametrize("error", ["ERROR: [Errno 28] No space left on device", "ffmpeg: Disk quota exceeded"])
def test_tool_storage_failures_are_not_google_rate_limits(tmp_path, monkeypatch, error):
    disk(monkeypatch)
    db = Database()
    jid = queued(db, tmp_path, approximate=True)

    def failed(*args):
        raise safety.FlowError(error)

    monkeypatch.setattr(worker.engines, "video", failed)
    worker.perform(db.claim_next())
    job = db.get(jid)
    assert job["state"] == "waiting_space" and "OAuth" not in job["error"]
    assert "action" not in safety.space_problem(job)


@pytest.mark.parametrize("container", ["mkv", "mp4"])
def test_interrupted_builtin_merge_waits_for_output_before_new_probe(tmp_path, monkeypatch, container):
    db = Database()
    save_config({"container": container})
    jid = queued(db, tmp_path, total=8100, approximate=True)
    stage = Path(config()["temp_dir"]) / jid
    stage.mkdir(parents=True)
    (stage / "media.f401.mp4").write_bytes(b"v" * 8000)
    (stage / "media.f251.webm").write_bytes(b"a" * 100)
    partial = stage / ("media.temp." + container)
    partial.write_bytes(b"o" * 6300)
    db.update(jid, bytes_done=8000, progress=.98)
    assert worker.engines.merge_growth(stage, container) == 1800
    calls = []

    def probe(*args):
        calls.append(True)
        raise safety.Interrupted("stop before accessing a source")

    monkeypatch.setattr(worker.engines, "video", probe)
    disk(monkeypatch, GIB + 1799)
    worker.perform(db.claim_next())
    waiting = db.get(jid)
    assert waiting["state"] == "waiting_space" and not calls
    assert waiting["bytes_done"] == 8000 and waiting["progress"] == .98
    assert waiting["error"] == safety.space_message(GIB + 1799, GIB, 1800)
    disk(monkeypatch, GIB + 1800)
    db.update(jid, next_try=0)
    worker.perform(db.claim_next())
    assert calls == [True] and partial.read_bytes() == b"o" * 6300


def test_merge_checks_only_the_completed_pair(tmp_path, monkeypatch):
    from flow import engines
    import json

    stage = tmp_path / "stage"
    stage.mkdir()

    def download(args, guard, line):
        for name, size in (("media.f399.mp4", 82), ("media.f140.m4a", 18)):
            part = stage / name
            part.write_bytes(b"x" * size)
            line("FLOW:" + json.dumps({"status": "finished", "filename": str(part),
                                       "downloaded_bytes": size, "total_bytes": size}))
        pytest.fail("must check mux space before accepting the result")

    def check(growth):
        assert growth == 100
        raise safety.WaitSpace("mux")

    monkeypatch.setattr(engines, "monitored", download)
    monkeypatch.setattr(engines, "tool", lambda name: name)
    with pytest.raises(safety.WaitSpace, match="mux"):
        engines._download_video("https://example.invalid/media", stage, {"before_mux": check},
                                lambda: None, lambda *args, **kwargs: None)
    (stage / "media.f401.mp4.part").touch()
    assert not engines.merge_growth(stage, "mkv")
    (stage / "media.f401.mp4.part").unlink()
    (stage / "media.temp.mkv").symlink_to(stage / "media.f399.mp4")
    with pytest.raises(safety.FlowError):
        engines.merge_growth(stage, "mkv")
    (stage / "output.json").write_text("{}")
    assert not engines.merge_growth(stage, "mkv")
