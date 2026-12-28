"""Offline checks for the installed desktop entry points."""
import plistlib
import sys

import pytest

from flow import desktop, installation, mac_agent, services, updates, uninstall
from flow.source_issues import explain


def bundle(tmp_path, monkeypatch):
    app = tmp_path / "Applications/Flow.app"
    target = app / mac_agent.MAIN
    target.parent.mkdir(parents=True)
    target.touch()
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(
        dict(CFBundleIdentifier=mac_agent.IDENTIFIER, CFBundleExecutable="Flow")))
    monkeypatch.setattr(desktop, "app_paths", lambda: (app,))
    return target


def test_only_recognize_install_locations(tmp_path, monkeypatch):
    target = bundle(tmp_path, monkeypatch)
    assert desktop.recognized(target)
    assert not desktop.recognized(tmp_path / "Volumes/Flow/Flow.app" / mac_agent.MAIN)
    assert not desktop.recognized(target.with_name("FlowMenu"))
    (target.parent.parent / "Info.plist").write_bytes(b"broken")
    assert not desktop.recognized(target)


def test_dmg_uninstall_keeps_shared_bundle(tmp_path, monkeypatch):
    target = bundle(tmp_path, monkeypatch)
    base = tmp_path / "profile"
    launcher = tmp_path / ".local/bin/flow"
    installation.switch_link(launcher, target)
    monkeypatch.setattr(services, "owns_services", lambda: False)
    assert installation.current_target(base, launcher) == target
    assert uninstall.plan(base, launcher) == ([], {})


def test_desktop_update_opens_confirmed_tag_without_installing_source(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(updates, "frozen", lambda: True)
    monkeypatch.setattr(updates, "installed", lambda: True)
    monkeypatch.setattr(updates, "location", lambda: (tmp_path, None))
    monkeypatch.setattr(updates, "latest", lambda: "v2.0.0")
    monkeypatch.setattr(updates.subprocess, "run", lambda cmd, **kw: seen.append(cmd))
    for tag in ("v2.0.1", "v2.0.0?bad"):
        with pytest.raises(installation.InstallError):
            updates.apply_release(tag)
    assert not seen
    assert updates.apply_release("v2.0.0") is None
    assert seen == [["/usr/bin/open", "https://github.com/" + updates.REPO + "/releases/tag/v2.0.0"]]
    for outcome in ("installed", True):
        monkeypatch.setattr(updates, "download_image", lambda tag, report, result=outcome: result)
        assert updates.apply_release("v2.0.0", image=True) == outcome
    assert len(seen) == 1


@pytest.mark.parametrize(("message", "action"), [
    ("Нет доступа к cookies Safari", "privacy"),
    ("Safari sign-in data not found", "signin"),
    ("Sign in to confirm your age", "signin"),
    ("YouTube просит подтвердить, что вы не робот в Safari.", "challenge"),
    ("CAPTCHA required", "challenge"),
])
def test_specific_youtube_recovery(message, action):
    result = explain(message, "https://youtu.be/example_123?si=private")
    assert result["recovery"] == action
    assert result["youtubeID"] == "example_123"
    assert "private" not in str(result)


def test_identical_translocated_update_uses_verified_original(tmp_path, monkeypatch):
    import shutil
    from flow import desktop_update
    target = bundle(tmp_path, monkeypatch)
    app = target.parents[2]
    launcher = tmp_path / "flow"
    launcher.symlink_to(target)
    monkeypatch.setattr(installation, "location", lambda: (tmp_path, launcher))
    resources = app / "Contents/_CodeSignature/CodeResources"
    resources.parent.mkdir()
    resources.write_bytes(b"sealed resources")
    relocated = tmp_path / "AppTranslocation/id/d/Flow.app"
    shutil.copytree(app, relocated)
    calls = []
    monkeypatch.setattr(desktop_update, "check_bundle", lambda bundle, version: calls.append(bundle))
    assert desktop.installed_original(relocated) == app
    assert calls == [relocated, app]
    for item in (mac_agent.MAIN, "Contents/_CodeSignature/CodeResources", "Contents/Info.plist"):
        desktop.installed_original.cache_clear()
        original = (relocated / item).read_bytes()
        (relocated / item).write_bytes(b"changed")
        assert desktop.installed_original(relocated) == relocated
        (relocated / item).write_bytes(original)
    desktop.installed_original.cache_clear()
    monkeypatch.setattr(desktop_update, "check_bundle", lambda *args: (_ for _ in ()).throw(OSError()))
    assert desktop.installed_original(relocated) == relocated
    disk = tmp_path / "Volumes/Flow/Flow.app"
    assert desktop.installed_original(disk) == disk


def test_terminal_shortcut_in_new_zsh_window(tmp_path, monkeypatch):
    import os
    import subprocess
    from flow import shell
    monkeypatch.delenv("ZDOTDIR", raising=False)
    home = tmp_path / "test home"
    command = home / ".local/bin/flow"
    command.parent.mkdir(parents=True)
    command.write_text("#!/bin/sh\necho FlowTerminal")
    command.chmod(0o700)
    file = home / ".zshrc"
    file.write_text("# user's existing config")
    assert shell.configure(home, "zsh") and shell.configure(home, "zsh")
    assert file.read_bytes() == b"# user's existing config\n" + shell.LINE
    if os.path.isfile("/bin/zsh"):
        env = dict(HOME=str(home), ZDOTDIR=str(home), PATH="/usr/bin:/bin", TERM="dumb")
        result = subprocess.check_output(["/bin/zsh", "-ic", "flow"], env=env, text=True, timeout=5)
        assert result.strip() == "FlowTerminal"
        with file.open("wb") as handle:
            handle.write(b"flow() { echo existing; }\n" + shell.LINE)
        result = subprocess.check_output(["/bin/zsh", "-ic", "flow"], env=env, text=True, timeout=5)
        assert result.strip() == "existing"
    source = home / "other"
    source.write_bytes(b"unchanged")
    file.unlink()
    file.symlink_to(source)
    with pytest.raises(OSError):
        shell.configure(home, "zsh")
    assert source.read_bytes() == b"unchanged"
    assert shell.configure(home, "bash")
    assert (home / ".bash_profile").read_bytes() == shell.LINE


@pytest.mark.parametrize("attributes", [b"", b"com.apple.provenance\n", b"com.apple.quarantine\n", None])
def test_image_update_preserves_system_verification(tmp_path, monkeypatch, attributes):
    import subprocess
    from flow import desktop_update as updater

    app = bundle(tmp_path, monkeypatch).parents[2]
    image = tmp_path / "Flow test.dmg"
    image.touch()
    monkeypatch.setattr(desktop, "frozen", lambda: True)
    monkeypatch.setattr(desktop, "application", lambda: app)
    monkeypatch.setattr(updater, "location", lambda: (tmp_path, None))
    events = []
    monkeypatch.setattr(updater, "check_bundle", lambda path, version: events.append(("check", path)))
    monkeypatch.setattr(updater, "run", lambda *args: events.append(tuple(args)))
    monkeypatch.setattr(updater, "switch_and_launch", lambda base, app, path, *args: events.append(("switch", path)))

    def inspect(args, **kwargs):
        assert args[0] == "/usr/bin/xattr"
        assert args[1] == events[-1][-1] and events[-1][0] == "/usr/bin/ditto"
        events.append(("read", args[1]))
        if attributes is None:
            raise subprocess.CalledProcessError(1, args)
        return attributes

    monkeypatch.setattr(subprocess, "check_output", inspect)
    if attributes is None:
        with pytest.raises(subprocess.CalledProcessError):
            updater.install_image(image, "2.0.0", lambda _: None)
        assert events[-1][:2] == ("/usr/bin/hdiutil", "detach")
        assert not any(e[0] == "switch" for e in events)
        return
    assert updater.install_image(image, "2.0.0", lambda _: None)
    action, candidate = events[-1]
    assert action == "switch" and ("check", candidate) in events
    writes = [e for e in events if e[0] == "/usr/bin/xattr"]
    assert len(writes) == int(b"com.apple.quarantine" not in attributes)
    if writes:
        assert writes[0][1:3] == ("-w", "com.apple.quarantine") and writes[0][-1] == str(candidate)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended attributes")
def test_native_quarantine_roundtrip(tmp_path):
    import subprocess
    from flow import desktop_update as updater

    candidate = tmp_path / "Test App.app"
    candidate.mkdir()
    updater.ensure_quarantine(candidate)
    read = ["/usr/bin/xattr", "-p", "com.apple.quarantine", str(candidate)]
    original = subprocess.check_output(read)
    assert b";Flow;" in original
    updater.ensure_quarantine(candidate)
    assert subprocess.check_output(read) == original
