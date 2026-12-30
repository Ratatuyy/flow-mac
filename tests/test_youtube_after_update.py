"""Exercise a new Flow process with a synthetic binding. Never launch a browser."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow import chrome_access as access, process, youtube_profile as profile
from flow.config import save_config
from flow.safety import FlowError
from flow.source_issues import explain

VIDEO = "https://youtu.be/example_123"


@pytest.fixture
def bound(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    monkeypatch.setattr(profile, "HOME", root / "Flow")
    monkeypatch.setattr(profile, "_chrome_root", lambda: root / "Synthetic")
    monkeypatch.setattr(access, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(access, "_GRANT", root / "saved.bookmark")
    monkeypatch.setattr(access, "_CHECKS", root / "checks")
    monkeypatch.setattr(access, "_choose", lambda *args: pytest.fail("automatic picker"))
    save_config({"youtube_chrome_flow": True, "youtube_chrome_first": True})
    folder = profile.profile(create=True)
    (folder / "Network").mkdir(parents=True)
    (folder / "Network/Cookies").touch()
    access._save(b"synthetic")
    return folder


def test_reopen_grant_before_inspecting_the_store_and_hold_through_transfer(bound, monkeypatch):
    events = []

    @contextmanager
    def grant(folder, data):
        assert (folder, data) == (bound, b"synthetic")
        events.append("open")
        try:
            yield
        finally:
            events.append("close")

    original = Path.stat

    def gated(path, *args, **kwargs):
        if bound in path.parents and events[-1:] != ["open"]:
            raise PermissionError(str(path))
        return original(path, *args, **kwargs)

    def transfer(args):
        assert "chrome:" + str(bound) in args
        assert events[-1] == "open"
        events.append("transfer")

    monkeypatch.setattr(access, "_resolve", grant)
    monkeypatch.setattr(Path, "stat", gated)
    access._CHECKS.mkdir()
    pending = access._CHECKS / ("1" * 24 + ".pending")
    pending.touch(mode=0o600)
    access.answer_checks()
    assert pending.with_suffix(".ok").exists()
    process.video_request(VIDEO, {}, transfer)
    assert events == ["open", "close", "open", "transfer", "close"]


def test_denied_store_after_update_offers_exact_folder_not_another_login(bound, monkeypatch):
    def stale(*args):
        raise ValueError("expired")

    original = Path.lstat

    def denied(path):
        if path == bound / "Network/Cookies":
            raise PermissionError(str(path))
        return original(path)

    monkeypatch.setattr(access, "_resolve", stale)
    monkeypatch.setattr(Path, "lstat", denied)
    with pytest.raises(process.BrowserUnavailable) as failure, process.cookie_options(source=VIDEO):
        pytest.fail("no request while blocked")
    assert str(failure.value) == access.blocked_message()
    info = explain(failure.value, VIDEO)
    assert info["recovery"] == "chrome-folder" and "chromeAction" not in info
    assert bound.name not in str(info)


@pytest.mark.parametrize("change", ["folder", "store", "consent"])
def test_recheck_consent_and_binding_before_request(bound, monkeypatch, change):
    @contextmanager
    def changed(folder, data):
        if change == "folder":
            (profile.HOME / "youtube-chrome-profile").write_text("Flow YouTube-" + "a" * 32)
        elif change == "store":
            (bound / "Cookies").symlink_to(bound / "Network/Cookies")
        else:
            save_config({"youtube_chrome_flow": False})
        yield

    monkeypatch.setattr(access, "_resolve", changed)
    with pytest.raises(FlowError), process.cookie_options(source=VIDEO):
        pytest.fail("selection changed before request")


@pytest.mark.parametrize("error", ["HTTP Error 403: Forbidden", "Video unavailable",
                                   "Источник сообщает, что видео удалено или недоступно.",
                                   "Selected quality or format unavailable."])
def test_open_only_failed_video_without_offering_login_for_media_errors(error):
    info = explain(error + " https://youtu.be/another_123", VIDEO + "?si=SECRET")
    assert info["youtubeID"] == "example_123"
    assert "chromeAction" not in info and "SECRET" not in str(info)
    assert "youtubeID" not in explain(error, "https://youtu.be.invalid/example_123")
