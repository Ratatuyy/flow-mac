"""Flow's app is version-bound. Never grant TCC permissions in tests."""
import importlib.util
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow import mac_agent as agent, menubar, services
from flow.safety import FlowError


def environment(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    env = root / "versions/build"
    target = env / "bin/flow"
    target.parent.mkdir(parents=True)
    target.touch()
    launcher = root / "active"
    launcher.symlink_to(target)
    monkeypatch.setattr(agent, "location", lambda: (root, launcher))
    monkeypatch.setattr(agent, "sys", SimpleNamespace(platform="darwin", prefix=str(env)))
    return env / "Flow.app", launcher


def test_reveal_uses_verified_current_build_only(tmp_path, monkeypatch):
    bundle, launcher = environment(monkeypatch, tmp_path)
    assert agent.installed_bundle() is None
    exe = bundle / agent.MAIN
    exe.parent.mkdir(parents=True)
    exe.touch(mode=0o700)
    calls = []
    monkeypatch.setattr(agent, "verify", lambda path: calls.append(path))
    monkeypatch.setattr(agent, "_run", lambda *args: calls.append(args))
    assert menubar.menu_command() == [str(exe), "--menu"]
    agent.reveal(bundle)
    assert calls == [bundle, ("/usr/bin/open", "-R", str(bundle)),
                     ("/usr/bin/open", agent.SETTINGS_URL)]
    launcher.unlink()
    with pytest.raises(ValueError):
        agent.reveal(bundle)
    assert len(calls) == 3


def test_redirected_app_never_shown_or_used(tmp_path, monkeypatch):
    bundle, _ = environment(monkeypatch, tmp_path)
    outside = tmp_path / "other"
    (outside / agent.MAIN).parent.mkdir(parents=True)
    (outside / agent.MAIN).touch(mode=0o700)
    bundle.symlink_to(outside)
    assert agent.installed_bundle() is None
    with pytest.raises(ValueError):
        agent.installed_bundle(strict=True)


def test_only_worker_uses_native_application(tmp_path, monkeypatch):
    bundle, _ = environment(monkeypatch, tmp_path)
    exe = bundle / agent.MAIN
    exe.parent.mkdir(parents=True)
    exe.touch(mode=0o700)
    spec = importlib.util.spec_from_file_location("flow.native_service_test", services.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "owns_services", lambda: True)
    monkeypatch.setattr(module, "service_file", lambda name: tmp_path / name)
    monkeypatch.setattr(module, "wait_for_worker", lambda: None)
    monkeypatch.setattr(module, "subprocess", SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout="state = running"), SubprocessError=Exception))
    monkeypatch.setattr(agent, "verify", lambda app: None)
    for name in ("worker", "watch"):
        module.install_service(name, enabled=True)
    service = plistlib.loads((tmp_path / "worker").read_bytes())
    assert service["ProgramArguments"] == [str(exe), "--worker"]
    assert service["AssociatedBundleIdentifiers"] == [agent.IDENTIFIER]
    watch = plistlib.loads((tmp_path / "watch").read_bytes())
    assert "AssociatedBundleIdentifiers" not in watch
    assert watch["ProgramArguments"][-1] == "watch-server"

    def broken(app):
        raise ValueError("broken")

    monkeypatch.setattr(agent, "verify", broken)
    with pytest.raises(FlowError):
        module.install_service("worker", enabled=True)


def test_no_build_in_unrelated_python_or_without_developer_tools(monkeypatch, tmp_path):
    bundle, launcher = environment(monkeypatch, tmp_path)
    monkeypatch.setattr(agent, "build", lambda env: pytest.fail("unexpected build"))
    agent.prepare(Path("/unrelated/bin/flow"))

    def missing(*args):
        raise FileNotFoundError

    monkeypatch.setattr(agent, "_run", missing)
    agent.prepare(launcher.resolve())
    assert not bundle.exists()


def test_app_shortcut_follows_updates_and_preserves_foreign_files(tmp_path, monkeypatch):
    bundle, launcher = environment(monkeypatch, tmp_path)
    bundle.mkdir()
    link = tmp_path / "Applications/Flow.app"
    monkeypatch.setattr(agent, "shortcut", lambda: link)
    target = launcher.resolve()
    agent.link_application(target, None)
    assert link.readlink() == bundle
    old = tmp_path / "versions/old/bin/flow"
    link.unlink()
    link.symlink_to(old.parent.parent / "Flow.app")
    agent.link_application(target, old)
    assert link.readlink() == bundle
    link.unlink()
    link.write_text("another app")
    agent.link_application(target, old)
    assert link.read_text() == "another app"


def test_finder_opens_existing_menu_or_terminal_without_changing_preferences(monkeypatch):
    calls = []
    monkeypatch.setattr(agent, "installed_bundle", lambda **kw: Path("Flow.app"))
    monkeypatch.setattr(menubar, "enabled", lambda: True)
    monkeypatch.setattr(menubar, "request_panel", lambda: calls.append("show"))
    monkeypatch.setattr(menubar, "open_terminal", lambda queue: calls.append(("terminal", queue)))
    agent.open_interface()
    monkeypatch.setattr(menubar, "enabled", lambda: False)
    agent.open_interface()
    assert calls == ["show", ("terminal", False)]


def test_menu_request_only_signals_presentation(tmp_path, monkeypatch):
    monkeypatch.setattr(menubar, "HOME", tmp_path)
    def consume():
        request = tmp_path / "menu-actions/present"
        assert request.read_bytes() == b""
        request.unlink()
    monkeypatch.setattr(menubar, "start_if_enabled", consume)
    menubar.request_panel()


def test_register_only_the_replaced_internal_build(monkeypatch, tmp_path):
    active, launcher = environment(monkeypatch, tmp_path)
    old = active.parent.parent / "old/Flow.app"
    link = tmp_path / "Applications/Flow.app"
    monkeypatch.setattr(agent, "shortcut", lambda: link)
    calls = []
    monkeypatch.setattr(agent, "_run", lambda *args, **kw: calls.append(args[1:]))
    for app in (active, old):
        (app / agent.MAIN).parent.mkdir(parents=True)
        (app / agent.MAIN).touch()
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": agent.IDENTIFIER, "CFBundleExecutable": "Flow"}))
    previous = old.parent / "bin/flow"
    previous.parent.mkdir()
    previous.touch()
    link.parent.mkdir()
    link.symlink_to(old)
    agent.link_application(launcher.resolve(), previous)
    assert calls == [("-f", str(active)), ("-u", str(old))]
    assert old.is_dir() and previous.is_file() and link.resolve() == active
    calls.clear()
    agent._register_replacement(active, tmp_path / "foreign/bin/flow")
    agent._register_replacement(active, launcher.resolve())
    (old / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "other"}))
    agent._register_replacement(active, previous)
    (old / "Contents/Info.plist").write_bytes(b'<?xml version="1.0"?><plist><dict>')
    agent._register_replacement(active, previous)
    assert not calls
