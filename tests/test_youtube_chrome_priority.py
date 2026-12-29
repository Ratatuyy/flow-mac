"""Exercise the actual argument paths without ever opening a real browser profile."""
import json

import pytest

from flow import catalog, engines, process, youtube_media
from flow.config import save_config
from flow.safety import FlowError, Interrupted
from flow.source_issues import explain

VIDEO = "https://youtu.be/example_123"
BANNER = "[Cookies] Extracting cookies from chrome\n[Cookies] Extracted 12 cookies from chrome\n"


@pytest.fixture
def direct(tmp_path, monkeypatch):
    save_config(dict(youtube_chrome_flow=True, youtube_chrome_first=True))
    monkeypatch.setattr("flow.youtube_profile.profile", lambda: tmp_path / "Bound")
    for mod in (catalog, engines, youtube_media):
        monkeypatch.setattr(mod, "tool", lambda name: name)
    return tmp_path / "Bound"


def test_selected_profile_used_on_first_request_for_every_phase(direct, monkeypatch, tmp_path):
    calls = []

    def inspect(cmd, *args, **kwargs):
        calls.append(cmd)
        return json.dumps(dict(id="example_123", title="Sample", duration=10,
                               formats=[dict(format_id="18", protocol="https", ext="mp4", height=360,
                                             vcodec="avc", acodec="aac", url="https://video.googlevideo.com/demo")]))

    def transfer(cmd, *args):
        calls.append(cmd)
        raise FlowError("test stop")

    monkeypatch.setattr(process, "run", inspect)
    monkeypatch.setattr(youtube_media, "run", inspect)
    monkeypatch.setattr(engines, "monitored", transfer)
    assert catalog.analyze(VIDEO)["items"]
    assert youtube_media.resolve(VIDEO).heights == [360]
    with process.video_session():
        assert catalog.video_details(VIDEO)["duration"] == 10
        with pytest.raises(FlowError, match="test stop"):
            engines._download_video(VIDEO, tmp_path, {}, lambda: None, lambda *a, **kw: None)
    assert len(calls) == 4
    for cmd in calls:
        assert cmd[cmd.index("--cookies-from-browser")+1] == "chrome:" + str(direct)
        assert "--cookies" not in cmd and "--write-info-json" not in cmd
        assert "--no-playlist" in cmd and "--no-embed-info-json" in cmd


def test_priority_never_uses_a_stale_snapshot_or_an_unrelated_url(direct):
    def flags(args):
        return args
    stale = dict(youtube_chrome_flow=True, youtube_chrome_first=True)
    assert process.video_request(VIDEO, stale, flags, public_only=True) == list(process.PUBLIC_YOUTUBE)
    for other in ("https://youtube.com/playlist?list=example", "https://youtu.be.evil.invalid/example_123",
                  "http://youtu.be/example_123"):
        assert not process.video_request(other, stale, flags)
    save_config({"youtube_chrome_flow": False})
    assert not process.video_request(VIDEO, stale, flags)


def test_lost_profile_allows_public_video_but_reports_login_for_restricted_one(direct, monkeypatch):
    def missing():
        raise FlowError("Chrome profile missing")
    monkeypatch.setattr("flow.youtube_profile.profile", missing)
    assert process.video_request(VIDEO, {}, list) == list(process.PUBLIC_YOUTUBE)
    with pytest.raises(process.BrowserUnavailable, match="Chrome profile missing"):
        process.video_request(VIDEO, {}, lambda _: (_ for _ in ()).throw(FlowError("Sign in to confirm your age")))


@pytest.mark.parametrize("failure", ["HTTP Error 403: Forbidden", "HTTP Error 429: Too many requests",
                                     "Requested format is not available", "connection reset by peer"])
def test_chrome_startup_banner_never_masks_real_failure(direct, failure):
    calls = []

    def fail(args):
        calls.append(args)
        raise FlowError(BANNER + "WARNING: sign in to confirm your age\nERROR: " + failure + "\n[debug] exit")
    with pytest.raises(FlowError) as caught:
        process.video_request(VIDEO, {}, fail)
    assert len(calls) == 1 and "--cookies-from-browser" in calls[0]
    assert str(caught.value) == "ERROR: " + failure
    assert explain(caught.value, VIDEO).get("chromeAction") is None


def test_never_falls_back_after_first_byte_or_after_verified_choice(direct, monkeypatch, tmp_path):
    calls = []

    def fail(cmd, guard, progress):
        calls.append(cmd)
        progress('FLOW:{"status":"downloading","downloaded_bytes":10,"total_bytes":20}')
        raise FlowError(BANNER + "ERROR: database is locked")

    monkeypatch.setattr(engines, "monitored", fail)
    with pytest.raises(process.MediaStarted):
        engines._download_video(VIDEO, tmp_path, {}, lambda: None, lambda *a, **kw: None)
    assert len(calls) == 1
    with process.video_session():
        assert "--cookies-from-browser" in process.video_request(VIDEO, {}, list)
        def busy(args):
            calls.append(args)
            raise FlowError("database is locked")
        with pytest.raises(process.BrowserUnavailable):
            process.video_request(VIDEO, {}, busy)
    assert len(calls) == 2


@pytest.mark.parametrize(("error", "attempts"), [("connection reset", 2), ("HTTP Error 429", 1),
                                                  ("sign in to confirm your age", 1), ("not a bot", 1)])
def test_only_retry_interrupted_player_metadata(direct, monkeypatch, error, attempts):
    calls = []

    def fail(cmd, **kwargs):
        calls.append(cmd)
        raise FlowError(BANNER + "ERROR: " + error)
    monkeypatch.setattr(youtube_media, "run", fail)
    with pytest.raises(FlowError):
        youtube_media.resolve(VIDEO)
    assert len(calls) == attempts
    assert all("--cookies-from-browser" in cmd for cmd in calls)
    if attempts > 1:
        calls.clear()
        with pytest.raises(Interrupted):
            youtube_media.resolve(VIDEO, cancel=lambda: True)
        assert len(calls) == 1
