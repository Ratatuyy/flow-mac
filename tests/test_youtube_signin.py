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
        if "--cookies-from-browser" not in args:
            raise FlowError("ERROR: [youtube] Sign in to confirm your age")
        return json.dumps({"title": "Demo", "webpage_url": VIDEO, "cookies": "private",
                           "formats": [{"http_headers": {"Cookie": "private"}, "format_id": "1"}]})

    def transfer(args, *rest):
        calls.append(args)
        if "--cookies-from-browser" not in args:
            raise FlowError("ERROR: [youtube] Sign in to confirm your age")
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
    assert len(calls) == 6
    assert all("--cookies-from-browser" not in args for args in calls[::2])
    for args in calls[1::2]:
        assert args[args.index("--cookies-from-browser") + 1] == "safari"
        assert "--cookies" not in args and "--write-info-json" not in args
        assert "--no-embed-info-json" in args and args[-2:] == ["--", VIDEO]
    save_config({"youtube_safari": False})
    with pytest.raises(FlowError, match="Sign in"):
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


def test_public_first_retries_only_on_an_explicit_gate():
    save_config({"youtube_safari": True})
    seen = []

    def fetch(args):
        seen.append(args)
        if "safari" in args:
            raise FlowError("Operation not permitted: Cookies.binarycookies")
        assert "--cookies" not in args and "--cookies-from-browser" not in args
        return "public"

    assert process.video_request(VIDEO, {"cookie_file": "private"}, fetch) == "public"
    assert len(seen) == 1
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
    assert len(seen) == 2
    assert "safari" not in seen[0] and "safari" in seen[1]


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
    root = tmp_path.resolve() / "Chrome"
    monkeypatch.setattr(yp, "_chrome_root", lambda: root)
    monkeypatch.setattr(yp.subprocess, "run", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(yp, "chrome", lambda: None)
    yp.open_signin()
    assert calls == [["/usr/bin/open", yp.INSTALL_URL]]
    assert not (tmp_path / "youtube-chrome-profile").exists()
    monkeypatch.setattr(yp, "chrome", lambda: "Chrome.app")
    yp.open_signin()
    bound = yp.profile(create=True)
    assert bound.parent == root and bound.name.startswith("Flow YouTube-")
    assert f"--profile-directory={bound.name}" in calls[-1]
    assert not any(arg.startswith("--user-data-dir") for arg in calls[-1])
    assert calls[-1][-1] == "https://www.youtube.com/signin"
    assert (tmp_path / "youtube-chrome-profile").stat().st_mode & 0o077 == 0
    personal = root / "Default"
    personal.mkdir(parents=True)
    (personal / "Cookies").touch()
    with pytest.raises(FlowError):
        yp.profile()
    (bound / "Network").mkdir(parents=True)
    (bound / "Network/Cookies").touch()
    yp.open_signin()
    assert calls[-1] == calls[-2]
    yp.open_signin(change_account=True)
    other = yp.profile(create=True)
    assert other != bound and other.parent == root and other.name.startswith("Flow YouTube-")
    assert f"--profile-directory={other.name}" in calls[-1]
    assert calls[-1][-1] == yp.SIGNIN_URL and yp.previous_available()
    with pytest.raises(FlowError):
        yp.profile()  # The new profile is not ready. Never fall back to the old account.
    (other / "Network").mkdir(parents=True)
    (other / "Network/Cookies").touch()
    yp.open_signin()
    assert calls[-1] == calls[-2] and yp.profile() == other
    save_config({"youtube_chrome_flow": True})
    with process.cookie_options(source=VIDEO) as args:
        assert args[args.index("--cookies-from-browser") + 1] == "chrome:" + str(other)
    yp.open_signin(previous=True)
    assert f"--profile-directory={bound.name}" in calls[-1]
    with pytest.raises(FlowError):
        yp.open_signin(change_account=True, video_id="example_123")
    yp.open_signin(video_id="example_123")
    assert calls[-1][:-1] == calls[-2][:-1] and calls[-1][-1] == "https://www.youtube.com/watch?v=example_123"
    with pytest.raises(FlowError):
        yp.open_signin(video_id="example_123&next=untrusted")
    assert yp.profile() == bound
    save_config({"youtube_chrome_flow": True})
    with process.cookie_options(source=VIDEO) as args:
        assert args[args.index("--cookies-from-browser") + 1] == "chrome:" + str(bound)
    (bound / "Network/Cookies").unlink()
    with pytest.raises(FlowError):
        yp.profile()


def test_missing_binding_cannot_open_default_chrome(monkeypatch):
    from flow import youtube_profile as yp
    monkeypatch.setattr(yp, "_binding", lambda create: None)
    monkeypatch.setattr(yp, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(yp.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected Chrome launch"))
    with pytest.raises(FlowError, match="Chrome"):
        yp.open_signin()


@pytest.mark.parametrize("entry", ["Network", "Cookies", "Network/Cookies"])
def test_chrome_rejects_redirected_stores_on_open_and_on_use(monkeypatch, tmp_path, entry):
    from flow import youtube_profile as yp
    monkeypatch.setattr(yp, "HOME", tmp_path)
    monkeypatch.setattr(yp, "_chrome_root", lambda: tmp_path.resolve() / "Chrome")
    target = yp.profile(create=True) / entry
    target.parent.mkdir(parents=True)
    target.symlink_to(tmp_path / "outside")
    for create in (False, True):
        with pytest.raises(FlowError, match="Chrome"):
            yp.profile(create=create)


@pytest.mark.parametrize("bad", ["Default", "Profile 1", "../Default", "Flow YouTube-" + "a"*31 + "/x", ""])
def test_never_accept_personal_profile_or_arbitrary_path(tmp_path, monkeypatch, bad):
    from flow import youtube_profile as yp
    monkeypatch.setattr(yp, "HOME", tmp_path)
    monkeypatch.setattr(yp, "_chrome_root", lambda: tmp_path.resolve() / "Chrome")
    (tmp_path / "youtube-chrome-profile").write_text(bad)
    for create in (False, True):
        with pytest.raises(FlowError, match="Chrome"):
            yp.profile(create=create)


def test_old_incompatible_profile_points_to_signin_and_stays_untouched(tmp_path, monkeypatch):
    from flow import youtube_profile as yp
    monkeypatch.setattr(yp, "HOME", tmp_path)
    monkeypatch.setattr(yp, "_chrome_root", lambda: tmp_path.resolve() / "Chrome")
    old = tmp_path / "youtube-browser/Default"
    old.mkdir(parents=True)
    (old / "Cookies").write_bytes(b"test")
    save_config({"youtube_chrome_flow": True})
    with pytest.raises(FlowError) as exc:
        with process.cookie_options(source=VIDEO):
            raise FlowError("cannot use a string pattern on a bytes-like object")
    info = explain(exc.value, VIDEO)
    assert info["browser"] == "Chrome" and "Войти в YouTube" in info["steps"]
    new = yp.profile(create=True)
    assert new != old and (old / "Cookies").read_bytes() == b"test"
    with pytest.raises(FlowError):
        yp.profile()


def test_unsupported_chrome_data_after_guest_request_explains(monkeypatch, tmp_path):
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
    assert len(calls) == 2 and "--cookies-from-browser" not in calls[0]
    info = explain(exc.value, VIDEO)
    assert info["action"] == "tools" and "Chrome" in info["title"]
    assert "yt-dlp" in info["steps"]


@pytest.mark.parametrize("browser", ["youtube_chrome_flow", "youtube_safari"])
def test_public_success_does_not_open_a_profile_or_cookie_file(monkeypatch, browser):
    save_config({browser: True})
    monkeypatch.setattr("flow.youtube_profile.profile", lambda: pytest.fail("profile touched"))
    seen = []
    assert process.video_request(VIDEO, {"cookie_file": "missing"}, lambda flags: seen.append(flags) or True)
    assert seen == [list(process.PUBLIC_YOUTUBE)]


def test_changing_browser_during_public_request_does_not_authorize_retry(monkeypatch):
    save_config({"youtube_safari": True})
    monkeypatch.setattr("flow.youtube_profile.profile", lambda: pytest.fail("profile touched"))

    def change(args):
        assert "--cookies-from-browser" not in args
        save_config({"youtube_safari": False, "youtube_chrome_flow": True})
        raise FlowError("ERROR: Login required")

    with pytest.raises(FlowError, match="изменился"):
        process.video_request(VIDEO, {}, change)


def test_session_reuses_only_the_method_within_one_job_and_still_honors_revocation():
    calls = []
    save_config({"youtube_safari": True})

    def fetch(args):
        calls.append("safari" in args)
        if not calls[-1]:
            raise FlowError("ERROR: [youtube] Sign in to confirm you're not a bot")
        return True

    with process.video_session():
        assert process.video_request(VIDEO, {}, fetch)
        assert process.video_request(VIDEO, {}, fetch)
        assert calls == [False, True, True]
        assert process.video_request("https://youtu.be/another_123", {}, fetch)
        assert calls[-2:] == [False, True]
        save_config({"youtube_safari": False})
        with pytest.raises(FlowError, match="Sign in"):
            process.video_request(VIDEO, {}, fetch)
        assert calls[-1] is False
    save_config({"youtube_safari": True})
    assert process.video_request(VIDEO, {}, fetch)
    assert calls[-2:] == [False, True]


def test_no_browser_replay_after_transfer_starts(tmp_path, monkeypatch):
    save_config({"youtube_safari": True})
    monkeypatch.setattr(engines, "tool", lambda name: name)
    attempts = []

    def fail(cmd, guard, line):
        attempts.append(cmd)
        line('FLOW:{"status":"downloading","downloaded_bytes":8,"total_bytes":16}')
        raise FlowError("ERROR: Sign in to confirm your age")

    monkeypatch.setattr(engines, "monitored", fail)
    with pytest.raises(FlowError, match="Sign in"):
        engines._download_video(VIDEO, tmp_path, {}, lambda: None, lambda *a, **kw: None)
    assert len(attempts) == 1 and "--cookies-from-browser" not in attempts[0]


@pytest.mark.parametrize(("reason", "action"), [
    ("Permission denied: Safari/Cookies.binarycookies", "privacy"),
    ("No such file: Safari/Cookies.binarycookies", "signin"),
    ("Failed to load cookies from Safari", None),
])
def test_safari_failures_only_send_permission_denial_to_settings(reason, action):
    save_config({"youtube_safari": True})
    with pytest.raises(FlowError) as error:
        with process.cookie_options(source=VIDEO):
            raise FlowError(reason)
    assert explain(error.value, VIDEO).get("recovery") == action


def test_queued_estimates_never_sign_in_or_probe_paused_jobs(tmp_path, monkeypatch):
    import threading
    from flow.queue_sizes import QueueSizes

    db = Database()
    save_config({"youtube_safari": True})
    for state in ("paused", "error", "downloading", "waiting_disk"):
        jid = db.add("video", VIDEO, state, str(tmp_path), {})
        db.update(jid, state=state)
    queued = db.add("video", VIDEO, "test", str(tmp_path), {"cookie_file": "missing"})
    attempts = []

    def gated(args, *a, **kw):
        attempts.append(args)
        raise FlowError("ERROR: Sign in to confirm your age")

    monkeypatch.setattr(catalog, "tool", lambda name: name)
    monkeypatch.setattr(catalog, "json_run", gated)
    with QueueSizes(db, threading.Event()) as sizes:
        sizes.poll()
        assert list(sizes.pending.values()) == [queued]
        assert next(iter(sizes.pending)).result(timeout=3)["bytes"] == 0
    assert len(attempts) == 1 and "--cookies-from-browser" not in attempts[0] and "--cookies" not in attempts[0]


@pytest.mark.parametrize(("method", "marker", "expected"), [
    (None, b"", "без входа"),
    ("youtube_safari", b"", "не подтверждён"),
    ("youtube_chrome_flow", b"[debug] [youtube] Found YouTube account cookies\n"
     b"WARNING: [youtube] The provided YouTube account cookies are no longer valid.", "не подтверждён"),
    ("youtube_chrome_flow", b"notice: [debug] [youtube] Found YouTube account cookies", "не подтверждён"),
    ("youtube_chrome_flow", b"[debug] [youtube] Found YouTube account cookies", "Chrome"),
])
def test_manual_diagnostic_never_confuses_a_guest_response_with_login(monkeypatch, tmp_path, method, marker, expected):
    from flow import youtube_profile as yp
    from subprocess import CompletedProcess
    from types import SimpleNamespace

    if method:
        save_config({method: True})
    monkeypatch.setattr(yp, "profile", lambda: tmp_path / "Default")
    monkeypatch.setattr(yp, "tool", lambda name: name)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert "--simulate" in args and "--skip-download" in args and "--cookies" not in args
        assert ("--cookies-from-browser" in args) == bool(method)
        assert args[-1].endswith(yp.CHECK_ID)
        assert kwargs["capture_output"] and kwargs["timeout"] == 40
        return CompletedProcess(args, 0, yp.CHECK_ID.encode(), marker + b"\nprivate")

    monkeypatch.setattr(yp, "subprocess", SimpleNamespace(run=run, DEVNULL=-3))
    phases = []
    message = yp.check_access(progress=phases.append)
    assert phases == (["profile", "queue", "video"] if method == "youtube_chrome_flow" else ["profile", "video"])
    assert expected in message and "private" not in message
    assert len(calls) == 1


def test_manual_check_never_discloses_a_path_on_failure(monkeypatch):
    from flow import youtube_profile as yp
    from subprocess import CompletedProcess
    monkeypatch.setattr(yp, "tool", lambda name: name)
    monkeypatch.setattr(yp.subprocess, "run", lambda *a, **kw:
                        CompletedProcess([], 1, b"private", b"ERROR: /private/profile/unknown\n"))
    with pytest.raises(FlowError) as exc:
        yp.check_access()
    assert "private" not in str(exc.value)


def test_switch_is_reversible_and_failed_launcher_does_not_move_the_binding(tmp_path, monkeypatch):
    import subprocess
    from flow import youtube_profile as yp, youtube_history as history

    monkeypatch.setattr(yp, "HOME", tmp_path)
    monkeypatch.setattr(yp, "_chrome_root", lambda: tmp_path.resolve() / "Chrome")
    monkeypatch.setattr(yp, "chrome", lambda: "Chrome.app")
    save_config({"youtube_chrome_flow": True})
    original = yp.profile(create=True)
    original.mkdir(parents=True)
    (original / "Cookies").touch()
    login = history.binding(VIDEO)
    with pytest.raises(FlowError):
        yp.open_signin(previous=True)

    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "open")

    monkeypatch.setattr(yp.subprocess, "run", failed)
    with pytest.raises(FlowError):
        yp.open_signin(change_account=True)
    assert yp.profile() == original and login == history.binding(VIDEO)
    assert not yp.previous_available()

    monkeypatch.setattr(yp.subprocess, "run", lambda *a, **kw: None)
    yp.open_signin(change_account=True)
    selected = yp.profile(create=True)
    switched = history.binding(VIDEO)
    assert selected != original and switched != login
    assert yp.previous_available()
    assert (tmp_path / "youtube-chrome-previous").stat().st_mode & 0o077 == 0
    yp.open_signin(previous=True)
    assert yp.profile() == original
    assert history.binding(VIDEO) not in (switched, login)
    assert not yp.previous_available()  # the cancelled profile was never created by Chrome


@pytest.mark.parametrize("target", ["Default", "../Default", "Profile 1", "Flow YouTube-" + "a"*32])
def test_previous_cannot_select_a_personal_profile_or_redirect(tmp_path, monkeypatch, target):
    from flow import youtube_profile as yp
    root = tmp_path.resolve() / "Chrome"
    root.mkdir()
    monkeypatch.setattr(yp, "HOME", tmp_path)
    monkeypatch.setattr(yp, "_chrome_root", lambda: root)
    monkeypatch.setattr(yp, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(yp.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected launch"))
    (tmp_path / "youtube-chrome-previous").write_text(target)
    if target.startswith("Flow YouTube-"):
        (root / target).symlink_to(tmp_path.resolve())
    assert not yp.previous_available()
    with pytest.raises(FlowError):
        yp.open_signin(previous=True)


@pytest.mark.parametrize("code", [0, 1])
def test_signed_in_response_from_a_different_generation_is_not_success(monkeypatch, tmp_path, code):
    from subprocess import CompletedProcess
    from flow import youtube_profile as yp, youtube_history as history

    save_config({"youtube_chrome_flow": True})
    monkeypatch.setattr(yp, "profile", lambda: tmp_path / "Default")
    monkeypatch.setattr(yp, "tool", lambda name: name)

    def switched(*a, **kw):
        history.new_login()
        return CompletedProcess([], code, yp.CHECK_ID.encode(), b"[debug] [youtube] Found YouTube account cookies")

    monkeypatch.setattr(yp.subprocess, "run", switched)
    with pytest.raises(FlowError, match="изменился"):
        yp.check_access()
