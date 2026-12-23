"""Never launch a browser or read a real browser profile in these checks."""
import json
import pytest

from flow import catalog, engines, process
from flow.config import save_config
from flow.db import Database
from flow.safety import FlowError
from flow.source_issues import explain

VIDEO = "https://youtu.be/example_123"


def test_safari_requires_saved_consent_and_a_youtube_video():
    with process.cookie_options(source=VIDEO) as args:
        assert not args
    with pytest.raises(ValueError):
        save_config({"youtube_safari": "false"})
    save_config({"youtube_safari": True})
    for source in ("http://youtu.be/example_123", "https://youtube.com.evil.invalid/watch?v=example_123",
                   "https://www.youtube.com@elsewhere.invalid/watch?v=example_123", "https://youtube.com/redirect",
                   "https://rutube.ru/video/example_123", "https://example.invalid/?next=" + VIDEO):
        with process.cookie_options(source=source) as args:
            assert not args
    for source in (VIDEO, "https://youtube.com/watch?v=example_123", "https://m.youtube.com/shorts/example_123"):
        with process.cookie_options("unused-file", source=source) as args:
            assert args[args.index("--cookies-from-browser") + 1] == "safari"
            assert "--cookies" not in args


def test_safari_metadata_size_and_transfer_use_live_setting(tmp_path, monkeypatch):
    calls = []

    def fake_json(args, timeout, **kwargs):
        calls.append(args)
        return json.dumps({"title": "Demo", "webpage_url": VIDEO, "cookies": "private",
                           "formats": [{"http_headers": {"Cookie": "private"}, "format_id": "1"}]})

    def transfer(args, *rest):
        calls.append(args)
        raise FlowError("test stop")

    monkeypatch.setattr(catalog, "tool", lambda name: name)
    monkeypatch.setattr(engines, "tool", lambda name: name)
    monkeypatch.setattr(process, "run", fake_json)
    monkeypatch.setattr(engines, "monitored", transfer)
    save_config({"youtube_safari": True})
    assert "private" not in str(catalog.analyze(VIDEO))
    assert "private" not in str(Database().playlists())
    assert "private" not in str(catalog.video_details(VIDEO, options={}))
    with pytest.raises(FlowError, match="test stop"):
        engines._download_video(VIDEO, tmp_path, {}, None, None)
    assert len(calls) == 3
    for args in calls:
        assert args[args.index("--cookies-from-browser") + 1] == "safari"
        assert "--cookies" not in args and "--write-info-json" not in args
        assert "--no-embed-info-json" in args and args[-2:] == ["--", VIDEO]
    save_config({"youtube_safari": False})
    with pytest.raises(FlowError, match="test stop"):
        engines._download_video(VIDEO, tmp_path, {"youtube_safari": True}, None, None)
    assert "--cookies-from-browser" not in calls[-1]


@pytest.mark.parametrize("error", ["[Errno 1] Operation not permitted: /private/Cookies.binarycookies",
                                   "[youtube] Sign in to confirm you're not a bot"])
def test_browser_failures_keep_paths_private_and_explain_next_step(error):
    save_config({"youtube_safari": True})
    with pytest.raises(FlowError) as result:
        with process.cookie_options(source=VIDEO):
            raise FlowError(error)
    info = explain(result.value, VIDEO)
    assert info["action"] == "tools" and "Safari" in info["title"]
    assert "private" not in str(info) and error not in str(result.value)


def test_denied_safari_only_retries_once_without_any_account():
    save_config({"youtube_safari": True})
    seen = []

    def fetch(args):
        seen.append(args)
        if "safari" in args:
            raise FlowError("Operation not permitted: Cookies.binarycookies")
        assert "--cookies" not in args and "--cookies-from-browser" not in args
        return "public"

    assert process.video_request(VIDEO, {"cookie_file": "private"}, fetch) == "public"
    assert len(seen) == 2
    seen.clear()

    def denied(args):
        fetch(args)
        raise FlowError("Sign in to confirm you're not a bot")

    with pytest.raises(FlowError, match="Safari"):
        process.video_request(VIDEO, {}, denied)
    assert len(seen) == 2
    seen.clear()

    def challenge(args):
        seen.append(args)
        raise FlowError("Sign in to confirm you're not a bot")

    with pytest.raises(FlowError, match="Safari"):
        process.video_request(VIDEO, {}, challenge)
    assert len(seen) == 1


def test_chrome_profile_is_isolated_opt_in_and_revocable(tmp_path, monkeypatch):
    from flow import youtube_profile as yp
    monkeypatch.setattr(yp, "HOME", tmp_path)
    fake = tmp_path / "youtube-browser" / "Default"
    fake.mkdir(parents=True)
    (fake / "Cookies").touch()
    with process.cookie_options(source=VIDEO) as args:
        assert not args
    save_config({"youtube_chrome_flow": True})
    with pytest.raises(ValueError):
        save_config({"youtube_safari": True})
    with process.cookie_options("unused-file", source=VIDEO) as args:
        assert args[args.index("--cookies-from-browser") + 1] == "chrome:" + str(fake)
        assert "--cookies" not in args and "--no-embed-info-json" in args
    for url in ("https://youtube.com.evil.invalid/watch?v=example_123", "http://youtu.be/example_123"):
        with process.cookie_options(source=url) as args:
            assert not args
    fake.rename(tmp_path / "outside")
    fake.symlink_to(tmp_path / "outside")
    with pytest.raises(FlowError, match="Chrome"):
        with process.cookie_options(source=VIDEO):
            pytest.fail("followed symlink")
    save_config({"youtube_chrome_flow": False})
    with process.cookie_options(source=VIDEO) as args:
        assert not args


def test_profile_launcher_never_opens_personal_chrome_for_login(tmp_path, monkeypatch):
    from flow import youtube_profile as yp
    calls = []
    monkeypatch.setattr(yp, "HOME", tmp_path)
    monkeypatch.setattr(yp.subprocess, "run", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(yp, "chrome", lambda: None)
    yp.open_signin()
    assert calls == [["/usr/bin/open", yp.INSTALL_URL]]
    monkeypatch.setattr(yp, "chrome", lambda: "Chrome.app")
    yp.open_signin()
    assert f"--user-data-dir={tmp_path.resolve() / 'youtube-browser'}" in calls[-1]
    assert "--disable-sync" in calls[-1]
    with pytest.raises(FlowError):
        yp.profile()


def test_unsupported_chrome_data_falls_back_without_login_and_explains(monkeypatch, tmp_path):
    from flow import youtube_profile
    monkeypatch.setattr(youtube_profile, "profile", lambda: tmp_path / "Default")
    save_config({"youtube_chrome_flow": True})
    calls = []

    def run(args):
        calls.append(args)
        if "--cookies-from-browser" in args:
            raise FlowError("ERROR: cannot use a string pattern on a bytes-like object")
        raise FlowError("Sign in to confirm you're not a bot")

    with pytest.raises(FlowError) as exc:
        process.video_request(VIDEO, {}, run)
    assert len(calls) == 2 and "--cookies-from-browser" not in calls[1]
    info = explain(exc.value, VIDEO)
    assert info["action"] == "tools" and "Chrome" in info["title"]
    assert "yt-dlp" in info["steps"]
