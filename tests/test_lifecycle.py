import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow import services, uninstall
from flow.installation import InstallError
from flow.safety import FlowError


def test_wait_for_actual_worker_and_unregistration(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("flow.fake_services", services.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "HOME", tmp_path)
    monkeypatch.setattr(module, "owns_services", lambda: True)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    calls = []
    def run(command, **kwargs):
        calls.append(command[1])
        return SimpleNamespace(returncode=0, stdout="")
    monkeypatch.setattr(module.subprocess, "run", run)
    statuses = iter(["state = stopping", "state = not running", ""])
    monkeypatch.setattr(module, "service_info", lambda name: next(statuses))
    assert module.stop_service("worker") and calls == ["bootout"]
    assert list(statuses) == []
    (tmp_path / "worker.lock").write_text("17")
    statuses = iter(["", "state = running\npid = 2", "state = running\npid = 17", "state = running\npid = 17"])
    module.wait_for_worker(4)
    monkeypatch.setattr(module, "service_info", lambda name: "state = running\npid = 99")
    with pytest.raises(FlowError):
        module.wait_for_worker(3)


@pytest.fixture
def managed(tmp_path, monkeypatch):
    base, launcher = tmp_path / "support", tmp_path / "bin/flow"
    root = base / "versions/1.0.0-test"
    launcher.parent.mkdir()
    (root / "bin").mkdir(parents=True)
    (root / "bin/flow").touch()
    (root / "pyvenv.cfg").touch()
    meta = root / "lib/python3.13/site-packages/flow_mac-1.dist-info/METADATA"
    meta.parent.mkdir(parents=True)
    meta.touch()
    launcher.symlink_to(root / "bin/flow")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(uninstall, "location", lambda: (base, launcher))
    monkeypatch.setattr(services, "owns_services", lambda: False)
    return base, launcher, root


def test_uninstall_only_trashes_managed_installations(managed, tmp_path):
    base, launcher, root = managed
    untouched = [base / "history", base / "versions/other", tmp_path / "Downloads"]
    for p in untouched:
        p.write_bytes(b"owned")
    uninstall.uninstall(preview=True, confirmed=True)
    assert launcher.exists() and not (tmp_path / ".Trash").exists()
    uninstall.uninstall(confirmed=True)
    assert not launcher.is_symlink() and not root.exists()
    assert len(list((tmp_path / ".Trash").glob("Flow-*/1.0.0-test/bin/flow"))) == 1
    assert all(p.read_bytes() == b"owned" for p in untouched)


def test_uninstall_rejects_active_queue_and_unmanaged_files(managed):
    import sqlite3
    base, launcher, root = managed
    with sqlite3.connect(base / "flow.sqlite3") as db:
        db.execute("create table jobs (state text)")
        db.execute("insert into jobs values ('uploading')")
    with pytest.raises(InstallError):
        uninstall.uninstall(confirmed=True)
    assert launcher.exists() and root.exists()
    (root / "pyvenv.cfg").unlink()
    with pytest.raises(FlowError):
        uninstall.uninstall(confirmed=True)
    assert launcher.exists()


def test_uninstall_rolls_back_failed_move(managed, monkeypatch):
    _, launcher, root = managed
    rename = Path.rename
    def fail(path, destination):
        if path == launcher:
            raise OSError("test")
        return rename(path, destination)
    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError):
        uninstall.uninstall(confirmed=True)
    assert launcher.exists() and root.exists()


@pytest.mark.parametrize("owned", [True, False])
def test_uninstall_preserves_other_shortcuts(managed, tmp_path, owned):
    _, _, folder = managed
    link = tmp_path / "Applications/Flow.app"
    link.parent.mkdir()
    link.symlink_to((folder if owned else tmp_path) / "Flow.app")
    uninstall.uninstall(confirmed=True)
    assert link.is_symlink() != owned
