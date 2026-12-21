from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.widgets import TabbedContent

from flow import installation, services, updates
from flow.db import Database
from flow.installation import InstallError
from flow.ui import FlowApp


def release(tag):
    return {"draft": False, "prerelease": False, "tag_name": tag}


@pytest.mark.parametrize("tag", ["main", "v1.2.0-rc", "v1.0", "v1.2.3/other", "v01.2.3", None])
def test_reject_unknown_releases(tag):
    with pytest.raises(InstallError):
        updates.version_tuple(tag)


def test_stable_versions_only(monkeypatch):
    monkeypatch.setattr(updates, "__version__", "1.9.9")
    for value, expected in [("v1.10.0", "v1.10.0"), ("v1.9.9", ""), ("v1.9.8", "")]:
        monkeypatch.setattr(updates, "api", lambda route, value=value: release(value))
        assert updates.latest() == expected
    monkeypatch.setattr(updates, "api", lambda route: {**release("v2.0.0"), "prerelease": True})
    with pytest.raises(InstallError):
        updates.latest()


def test_changed_commit_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "api", lambda route: {"sha": "a" * 40})
    monkeypatch.setattr(updates.subprocess, "run", lambda *args, **kw: SimpleNamespace(stdout="b" * 40))
    with pytest.raises(InstallError, match="Коммит"):
        updates.checkout("v2.0.0", tmp_path)


def test_auto_check_daily_only_installed(monkeypatch):
    assert not updates.should_check()
    monkeypatch.setattr(updates, "installed", lambda: True)
    assert updates.should_check()
    assert not updates.should_check()
    Database().set_setting("last_release_check", 1)
    assert updates.should_check()


def test_update_never_interferes_with_queue(tmp_path, monkeypatch):
    db = Database()
    jid = db.add("direct", "https://example.org/test", "example", str(tmp_path), {})
    monkeypatch.setattr(updates, "location", lambda: (db.path.parent, tmp_path / "flow"))
    monkeypatch.setattr(updates, "installed", lambda: True)
    monkeypatch.setattr(updates, "latest", lambda: pytest.fail("Network while busy"))
    for state in ("queued", "uploading", "downloading", "processing", "waiting_network", "verifying"):
        db.update(jid, state=state)
        with pytest.raises(InstallError, match="завершения"):
            updates.apply_release("v2.0.0", lambda _: None)
    db.update(jid, state="paused")
    with installation.idle_queue(db.path.parent):
        assert db.get(jid)["state"] == "paused"


def test_refuses_foreign_launcher_and_failed_build_preserves_previous(tmp_path, monkeypatch):
    base, launcher = tmp_path / "support", tmp_path / "flow"
    monkeypatch.setattr(installation, "location", lambda: (base, launcher))
    launcher.write_text("other")
    with pytest.raises(InstallError, match="занята"):
        installation.install(Path.cwd())
    assert launcher.read_text() == "other"
    launcher.unlink()
    old = base / "venv/bin/flow"
    old.parent.mkdir(parents=True)
    old.write_text("old")
    launcher.symlink_to(old)
    def failed(*args, **kw):
        raise OSError("private details")
    monkeypatch.setattr(installation.subprocess, "run", failed)
    with pytest.raises(InstallError, match="окружение"):
        installation.install(Path.cwd())
    assert launcher.resolve() == old
    assert not list((base / "versions").iterdir())
    with pytest.raises(InstallError, match="совпадает"):
        installation.install(Path.cwd(), expected="99.0.0")


def test_switch_and_service_rollback(tmp_path, monkeypatch):
    base, launcher = tmp_path / "support", tmp_path / "flow"
    base.mkdir()
    old = base / "venv/bin/flow"
    new = base / "versions/latest/bin/flow"
    launcher.symlink_to(old)
    monkeypatch.setattr(installation, "location", lambda: (base, launcher))
    states = iter([True, False, False])
    monkeypatch.setattr(services, "running", lambda name: next(states))
    def fail(name):
        raise RuntimeError()
    monkeypatch.setattr(services, "install_service", fail)
    calls = []
    monkeypatch.setattr(installation.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    with pytest.raises(RuntimeError):
        installation.activate(new)
    assert launcher.resolve() == old and calls == [[str(old), "service", "start"]]
    monkeypatch.setattr(services, "running", lambda name: False)
    installation.activate(new)
    assert installation.current_target(base, launcher) == new


async def test_new_release_requires_confirmation_and_handles_error(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(updates, "latest", lambda: "v3.0.0")
    calls = []
    def apply(tag, report):
        calls.append(tag)
        raise InstallError("Очередь занята")
    monkeypatch.setattr(updates, "apply_release", apply)
    app = FlowApp()
    async with app.run_test(size=(80, 26)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "settings"
        await pilot.pause(.25)
        app.query_one("#release-check").press()
        await pilot.pause(.25)
        assert app.query_one("#release-install").display
        app.query_one("#release-install").press()
        await pilot.pause(.2)
        await pilot.press("escape")
        assert calls == []
        app.query_one("#release-install").press()
        await pilot.pause(.2)
        app.screen.query_one("#install-yes").press()
        await pilot.pause(.25)
        assert calls == ["v3.0.0"]
        assert not app.screen.query_one("#install-yes").display
        await pilot.press("escape")
