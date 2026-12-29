"""A readable login in Terminal is not proof of background folder access."""
from contextlib import contextmanager

import pytest

from flow import chrome_access, i18n, process
from flow.config import save_config
from flow.safety import FlowError, Interrupted
from flow.source_issues import explain

VIDEO = "https://youtu.be/example_123"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    save_config(dict(youtube_chrome_flow=True, youtube_chrome_first=True))
    directory = tmp_path / "SyntheticProfile"
    directory.mkdir()
    (directory / "Cookies").touch()
    monkeypatch.setattr("flow.youtube_profile.profile", lambda: directory)
    return directory


@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("failure", ["could not find chrome cookies database in", "Operation not permitted:",
                                     "Permission denied:"])
def test_blocked_worker_never_asks_for_login_or_leaks_path(profile, monkeypatch, failure, lang):
    monkeypatch.setattr(i18n, "LANGUAGE", lang)
    calls = []

    def request(args):
        calls.append("--cookies-from-browser" in args)
        if calls[-1]:
            raise FlowError(f'ERROR: {failure} "{profile}"')
        raise FlowError("ERROR: Sign in to confirm your age")

    with pytest.raises(process.BrowserUnavailable) as denied:
        process.video_request(VIDEO, {}, request)
    assert calls == [True, False] and str(denied.value) == chrome_access.blocked_message()
    assert profile.name not in str(denied.value)
    info = explain(denied.value, VIDEO)
    assert info["recovery"] == "chrome-folder" and info["browser"] == "Chrome"
    assert "chromeAction" not in info and info["action"] == "tools"
    assert ("Allow Chrome profile access" if lang == "en" else "Разрешить доступ к профилю Chrome") in info["steps"]
    assert explain(info["title"] + ". " + info["steps"])["recovery"] == "chrome-folder"


def test_preflight_denial_allows_one_public_try_only(profile, monkeypatch):
    @contextmanager
    def blocked(directory):
        assert directory == profile
        raise FlowError(chrome_access.blocked_message())
        yield

    monkeypatch.setattr(chrome_access, "read_access", blocked)
    assert process.video_request(VIDEO, {}, list) == list(process.PUBLIC_YOUTUBE)
    save_config(dict(youtube_chrome_first=False))
    calls = []

    def restricted(args):
        calls.append(args)
        raise FlowError("Sign in to watch")

    with pytest.raises(process.BrowserUnavailable):
        process.video_request(VIDEO, {}, restricted)
    assert calls == [list(process.PUBLIC_YOUTUBE)]


@pytest.mark.parametrize("error", [process.MediaStarted("could not find chrome cookies database"),
                                   Interrupted("cancelled"), FlowError("HTTP Error 403: Forbidden"),
                                   FlowError("ERROR: Login required"), FlowError("Keychain unavailable")])
def test_scope_ends_without_replaying_request(profile, monkeypatch, error):
    events = []

    @contextmanager
    def scope(directory):
        assert directory == profile
        events.append("start")
        try:
            yield
        finally:
            events.append("stop")

    def request(args):
        events.append("chrome" if "--cookies-from-browser" in args else "guest")
        raise error

    monkeypatch.setattr(chrome_access, "read_access", scope)
    with pytest.raises(type(error)) as caught:
        process.video_request(VIDEO, {}, request)
    assert events == ["start", "chrome", "stop"]
    if "Keychain" in str(error):
        info = explain(caught.value, VIDEO)
        assert "chromeAction" not in info and "связка ключей" in info["title"].lower()
