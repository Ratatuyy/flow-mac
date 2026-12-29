import asyncio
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


def test_auto_check_only_installed(monkeypatch):
    assert not updates.should_check()
    monkeypatch.setattr(updates, "installed", lambda: True)
    assert updates.should_check()
    assert not updates.should_check()
    Database().set_setting("last_release_check", 1)
    assert updates.should_check()


def test_release_probe_shared_between_menu_and_terminal(monkeypatch):
    from flow import menubar
    db = Database()
    calls = []
    responses = iter(["v1.0.0", "v1.0.1", "v1.0.1"])
    now = [2000.]
    monkeypatch.setattr(updates, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(updates, "installed", lambda: True)
    monkeypatch.setattr(updates, "__version__", "1.0.0")
    monkeypatch.setattr(updates, "api", lambda path: calls.append(path) or release("v1.0.1"))

    def probe(url, **settings):
        assert not settings["follow_redirects"] and not settings["trust_env"]
        assert url == f"https://github.com/{updates.REPO}/releases/latest"
        calls.append("head")
        return updates.httpx.Response(302, headers={"Location": url.removesuffix("latest") + "tag/" + next(responses)})

    monkeypatch.setattr(updates.httpx, "head", probe)
    monkeypatch.setattr(menubar, "config", lambda: {"check_updates": False})
    menubar.check_release(db)
    assert not calls
    monkeypatch.setattr(menubar, "config", lambda: {"check_updates": True})
    menubar.check_release(db)
    now[0] += 30
    updates.auto_check(db)
    assert calls == ["head"] and not updates.cached_tag(db)
    assert updates.recently_verified(db, now[0]) and not updates.recently_verified(db, now[0] + 120)
    now[0] += 30
    updates.auto_check(db)
    assert updates.cached_tag(db) == "v1.0.1"
    now[0] += 60
    menubar.check_release(db)
    assert calls == ["head", "head", "releases/latest", "head"]


@pytest.mark.parametrize("response", [
    updates.httpx.Response(302, headers={"Location": "https://example.org/releases/tag/v9.1.0"}),
    updates.httpx.Response(302, headers={"Location": f"/{updates.REPO}/releases/tag/v9.0.0-rc"}),
    updates.httpx.Response(429, headers={"Retry-After": "900"}),
    updates.httpx.ConnectError("offline"),
])
def test_auto_check_rejects_bad_redirect_and_backs_off(monkeypatch, response):
    db = Database()
    db.set_setting("available_release", "v9.0.0")
    monkeypatch.setattr(updates, "installed", lambda: True)
    monkeypatch.setattr(updates, "api", lambda _: pytest.fail("untrusted redirect"))
    calls = []

    def probe(*args, **kwargs):
        calls.append(True)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(updates.httpx, "head", probe)
    start = updates.time.time()
    updates.auto_check(db)
    expected = 900 if getattr(response, "status_code", None) == 429 else 300
    assert db.setting("release_retry_after") >= start + expected
    assert not updates.recently_verified(db, start)
    db.set_setting("last_release_check", start - 120)
    updates.auto_check(db)
    assert updates.cached_tag(db) == "v9.0.0" and len(calls) == 1
    monkeypatch.setattr(updates, "api", lambda _: release("v9.0.1"))
    updates.remember(db, updates.latest())
    assert updates.cached_tag(db) == "v9.0.1" and not db.setting("release_retry_after")


def test_release_verification_during_download_is_read_only(tmp_path, monkeypatch):
    db = Database()
    jid = db.add("direct", "https://example.org/test", "example", str(tmp_path), {})
    monkeypatch.setattr(updates, "installed", lambda: True)
    monkeypatch.setattr(updates, "latest", lambda: "v2.0.0")
    monkeypatch.setattr(updates, "checkout", lambda *_: pytest.fail("Changed tag"))
    for state in ("queued", "uploading", "downloading", "processing", "waiting_network", "verifying"):
        db.update(jid, state=state)
        previous = db.get(jid)
        with pytest.raises(InstallError, match="Список выпусков"):
            updates.apply_release("v3.0.0", lambda _: None)
        assert db.get(jid) == previous
        # Manual installation, uninstall and tool updates still require idle.
        with pytest.raises(InstallError, match="завершения"), installation.idle_queue(db.path.parent):
            pytest.fail("Live job")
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
        async def wait_for(condition):
            async with asyncio.timeout(6):
                while not condition():
                    await pilot.pause(.03)

        initial = app.screen
        app.query_one("#tabs", TabbedContent).active = "settings"
        await pilot.pause()
        app.query_one("#release-check").press()
        install = app.query_one("#release-install")
        await wait_for(lambda: install.display)
        assert Database().setting("available_release", "") == "v3.0.0"
        install.press()
        await wait_for(lambda: app.screen is not initial and app.screen.query("#install-yes"))
        await pilot.press("escape")
        await wait_for(lambda: app.screen is initial)
        assert calls == []
        install.press()
        await wait_for(lambda: app.screen is not initial and app.screen.query("#install-yes"))
        app.screen.query_one("#install-yes").press()
        await wait_for(lambda: not app.screen.query_one("#install-yes").display)
        assert calls == ["v3.0.0"]
        assert "Очередь занята" in str(app.screen.query_one("#install-progress").render())
        await pilot.press("escape")
        await wait_for(lambda: app.screen is initial)


def test_image_must_match_release_digest_before_open(tmp_path, monkeypatch):
    import contextlib
    import hashlib
    import platform

    name = f"Flow-9.0.0-{platform.machine()}-test.dmg"
    asset = dict(name=name, size=3, digest="sha256:" + "0" * 64)
    monkeypatch.setattr(updates, "api", lambda _: dict(release("v9.0.0"), assets=[asset]))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    response = SimpleNamespace(raise_for_status=lambda: None, url=SimpleNamespace(scheme="https"),
                               iter_bytes=lambda _: [b"a", b"bc"])
    monkeypatch.setattr(updates.httpx, "stream", lambda *a, **kw: contextlib.nullcontext(response))
    opens, tags, announcements = [], [], []
    monkeypatch.setattr("flow.desktop_update.run", lambda *a: tags.append(a))
    monkeypatch.setattr(updates.subprocess, "run", lambda cmd, **kw: opens.append(cmd))
    with pytest.raises(InstallError):
        updates.download_image("v9.0.0", announcements.append)
    assert not opens and not tags
    authenticated = []
    monkeypatch.setattr(updates, "authenticate", lambda *a: authenticated.append(a))
    first = tmp_path / "Downloads" / name
    first.write_bytes(b"old")
    asset["digest"] = "sha256:" + hashlib.sha256(b"abc").hexdigest()
    assert updates.download_image("v9.0.0", announcements.append)
    assert authenticated == [("v9.0.0", name, asset["digest"][7:])]
    assert tags[0][:3] == ("/usr/bin/xattr", "-w", "com.apple.quarantine") and announcements[-1].endswith("100%")
    assert first.read_bytes() == b"old" and Path(opens[0][1]).read_bytes() == b"abc"


def test_status_only_offers_a_newer_release():
    for tag, expected in (("v0.1.0", ""), ("oops", ""), ("v99.0.0", "v99.0.0")):
        assert updates.cached_tag(SimpleNamespace(setting=lambda *a, tag=tag: tag)) == expected


def test_release_signature_covers_version_name_and_contents(tmp_path, monkeypatch):
    import subprocess
    from flow import release_auth as auth

    tool = "/usr/bin/ssh-keygen"
    if not Path(tool).exists():
        pytest.skip("OpenSSH unavailable")
    key = tmp_path / "sign"
    subprocess.run([tool, "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    monkeypatch.setattr(auth, "PUBLIC_KEY", key.with_suffix(".pub").read_text().strip())
    good = auth.payload("v9.0.0", "source", "a" * 40)
    sig = subprocess.check_output([tool, "-Y", "sign", "-f", str(key), "-n", auth.NAMESPACE], input=good)
    auth.verify(good, sig)
    for bad in [auth.payload("v9.0.1", "source", "a" * 40), good[:-2] + b"b\n", good.replace(b"source", b"image")]:
        with pytest.raises(InstallError):
            auth.verify(bad, sig)


@pytest.mark.parametrize("opened", [True, False])
def test_desktop_swap_can_restore_previous_copy(tmp_path, monkeypatch, opened):
    from flow import desktop_update as updater, __version__
    import sys

    app, staged = (tmp_path / name for name in ("Flow.app", "new.app"))
    marker = tmp_path / "desktop-version"
    marker.write_text(__version__)
    for path, name in ((app, "old"), (staged, "new")):
        path.mkdir()
        (path / "id").write_text(name)
    if sys.platform != "darwin":
        def swap(a, b):
            third = tmp_path / "third"
            a.rename(third)
            b.rename(a)
            third.rename(b)
        monkeypatch.setattr(updater, "swap", swap)
    monkeypatch.setattr(updater.mac_agent, "installed_bundle", lambda **kw: app)
    monkeypatch.setattr(updater, "check_bundle", lambda *a: None)

    def launch(*args):
        assert args == ("/usr/bin/open", "-n", str(app))
        assert (app / "id").read_text() == "new"
        if not opened:
            raise OSError
        marker.write_text("9.0.0")

    monkeypatch.setattr(updater, "run", launch)
    if opened:
        updater.switch_and_launch(tmp_path, app, staged, "9.0.0")
    else:
        with pytest.raises(InstallError):
            updater.switch_and_launch(tmp_path, app, staged, "9.0.0")
    assert (app / "id").read_text() == ("new" if opened else "old")
    assert (staged / "id").read_text() == ("old" if opened else "new")


def test_source_update_hands_visible_menu_to_new_python(tmp_path, monkeypatch):
    import sys
    from flow import mac_agent, menubar

    base = tmp_path / "profile"
    base.mkdir()
    launcher = tmp_path / "flow"
    old = base / "venv/bin/flow"
    new = base / "versions/next/bin/flow"
    launcher.symlink_to(old)
    monkeypatch.setattr(installation, "location", lambda: (base, launcher))
    monkeypatch.setattr(installation, "sys", SimpleNamespace(platform="darwin", prefix=new.parent.parent,
                                                           executable=sys.executable))
    monkeypatch.setattr(mac_agent, "prepare", lambda _: None)
    monkeypatch.setattr(mac_agent, "link_application", lambda *args: None)
    monkeypatch.setattr(services, "running", lambda _: False)
    monkeypatch.setattr(services, "service_info", lambda _: None)
    calls = []
    monkeypatch.setattr(installation.subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)))
    for visible in (False, True):
        installation.switch_link(launcher, old)
        monkeypatch.setattr(menubar, "running", lambda visible=visible, **kw: visible)
        installation.activate(new)
        assert len(calls) == int(visible) and launcher.resolve() == new
    cmd, kw = calls[0]
    assert cmd == [sys.executable, "-I", "-m", "flow.menubar", "--after-update"]
    assert kw["start_new_session"] and kw["cwd"] == base
