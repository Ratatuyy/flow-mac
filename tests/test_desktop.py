"""Offline checks for the installed desktop entry points."""
import plistlib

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
