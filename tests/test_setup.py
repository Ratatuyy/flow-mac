import asyncio
import json
import subprocess

import pytest
from textual.widgets import Select, Static, Checkbox

from flow import setup_view, capacity
from flow.config import config, save_config
from flow.db import Database
from flow.safety import FlowError
from flow.ui import FlowApp


@pytest.fixture(autouse=True)
def programs(monkeypatch):
    monkeypatch.setattr(setup_view, "check_tools", lambda: dict.fromkeys(["brew", *setup_view.PACKAGES], "ok"))


async def ready_setup(app, pilot, selector="#setup-next"):
    # A probe can finish before the compositor has placed its new buttons.
    async with asyncio.timeout(5):
        while True:
            await pilot.pause(.05)
            screen = app.screen
            if not isinstance(screen, setup_view.QuickSetup) or not screen.is_mounted or not screen.tools or screen.checking:
                continue
            button = screen.query_one(selector)
            region = button.region
            if not button.display or not region.area or not screen.region.contains_region(region):
                continue
            if screen.get_widget_at(region.x, region.y)[0] is button:
                return screen


def test_choose_named_volume_with_spaces_and_skip_disconnected(monkeypatch):
    calls = []
    def run(args, **kw):
        calls.append(args)
        if args[0] == "/sbin/mount":
            out = ("//host/M on /Volumes/Film SSD (smbfs, nodev)\n"
                   "/dev/disk on /Volumes/Recovery (apfs, local, journaled, nobrowse)\n"
                   "/dev/disk on /Library/Developer/CoreSimulator/Volumes/Test (apfs)\n")
        else:
            out = "//host/Film SSD 1000 500 500 50% /Volumes/Film SSD\n"
        return subprocess.CompletedProcess(args, 0, out)
    monkeypatch.setattr(capacity.subprocess, "run", run)
    assert capacity.mounted_volumes() == ["/Volumes/Film SSD"]
    item = capacity.capacity_snapshot("", "", "/Volumes/Film SSD")
    assert item["storage"] == 500 * 1024
    assert "Film SSD" in capacity.capacity_label(item, 1, 15, 100)
    assert "Storage" not in capacity.capacity_label(capacity.capacity_snapshot("", "", ""), 1, 15, 100)
    assert not capacity.capacity_snapshot("", "", "/Volumes/Other")["storage"]
    assert len([a for a in calls if a[0] == "/bin/df"]) == 1
    with pytest.raises(ValueError):
        save_config({"header_volume": "/Volumes/../private"})


def test_drive_creation_uses_new_name_and_verifies_read(monkeypatch):
    calls = []
    def command(*args, **kwargs):
        calls.append(args)
        if args == ("listremotes",):
            return "work:\n"
        if args[0] == "listremotes":
            return json.dumps([{"name": calls[1][2], "type": "drive"}, {"name": "other", "type": "s3"}])
        return ""
    monkeypatch.setattr(setup_view, "drive_command", command)
    selected = setup_view.connect_drive("")
    assert selected.startswith("flow-")
    assert calls[1][:3] == ("config", "create", selected[:-1]) and "--no-output" in calls[1]
    template = next(a for a in calls[1] if a.startswith('config_template='))
    assert '{{ if .OK }}' in template and '{{ else }}' in template
    assert 'data:image/svg+xml;base64,' in template and '\n' not in template
    assert selected not in template and '<script' not in template
    assert calls[-1][:2] == ("lsf", selected)
    with pytest.raises(FlowError):
        setup_view.connect_drive("other:")


def test_setup_does_not_echo_oauth_output(monkeypatch):
    def fail(*a, **kw):
        assert kw["stderr"] == subprocess.DEVNULL
        raise subprocess.CalledProcessError(1, "rclone", output="secret")
    monkeypatch.setattr(setup_view, "tool", lambda name: name)
    monkeypatch.setattr(setup_view.subprocess, "run", fail)
    with pytest.raises(FlowError) as error:
        setup_view.drive_names()
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("size", [(64, 22), (108, 39)])
async def test_first_run_local_then_reopen_and_connect(monkeypatch, tmp_path, size):
    db = Database()
    with db.connect() as conn:
        conn.execute("DELETE FROM settings")
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    monkeypatch.setattr(setup_view, "drive_names", lambda: ["personal:"])
    monkeypatch.setattr(setup_view, "connect_drive", lambda name: name)
    monkeypatch.setattr(setup_view, "drive_email", lambda name: "test@example.org")
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: ["/Volumes/Portable"])
    monkeypatch.setattr(setup_view, "choose_folder", lambda start: str(tmp_path))
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        setup = await ready_setup(app, pilot)
        assert setup.query_one("#setup-next").region.bottom <= size[1]
        assert await pilot.click("#setup-next")
        await pilot.pause(.15)
        monkeypatch.setattr(setup_view.Path, "home", lambda: tmp_path)
        assert await pilot.click("#setup-documents")
        await pilot.pause(.2)
        assert setup.folder == str(tmp_path / "Documents/Flow")
        assert (tmp_path / "Documents/Flow").is_dir()
        assert setup_view.documents_folder() == setup.folder
        assert setup.query_one("#storage-help").region.y > setup.query_one("#setup-volume").region.bottom
        setup.query_one("#setup-folder").press()
        await pilot.pause(.2)
        setup.query_one("#setup-volume", Select).value = "/Volumes/Portable"
        for _ in range(3):
            assert await pilot.click("#setup-next")
            await pilot.pause(.15)
        assert config()["destination"] == str(tmp_path)
        assert config()["header_volume"] == "/Volumes/Portable"
        assert not setup_view.first_run()
        app.query_one("#setup-open").press()
        assert await ready_setup(app, pilot) is not setup
        assert await pilot.click("#setup-next")
        await pilot.pause(.15)
        assert await pilot.click("#setup-next")
        await pilot.pause(.15)
        app.screen.query_one("#setup-verify").press()
        await pilot.pause(.2)
        assert app.screen.drive == "personal:"
        assert not app.screen.query_one("#setup-login").display
        assert app.screen.query_one("#setup-use-drive").display and app.screen.query_one("#setup-other").display
        assert "✓" in str(app.screen.query_one("#setup-drive-note").render())
        assert "MacBook" in str(app.screen.query_one("#setup-save-hint").render())
        await pilot.click("#setup-next")
        await pilot.pause(.15)
        await pilot.click("#setup-next")
        await pilot.pause()
        assert config()["watch_root"] == "personal:"
        assert config()["destination"] == str(tmp_path)


async def test_new_user_can_skip_without_changing_existing_choices(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    save_config({"watch_root": "own:Films"})
    assert not setup_view.first_run()
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        assert app.check_action("add", ())
        app.open_setup()
        await pilot.pause(.2)
        assert not app.check_action("add", ())
        await pilot.press("escape")
        await pilot.pause()
        assert config()["watch_root"] == "own:Films"
        for source in ("torrent", "upload", "cloud", "link"):
            app.query_one("#source-kind", Select).value = source
            await pilot.pause()
            assert app.variant_options()["video_variants"] is None
            assert "сжатие выключено" in str(app.query_one("#version-plan", Static).content)
            assert app.query_one("#variant-dest-original", Checkbox).value


def test_brew_install_only_uses_requested_packages(monkeypatch):
    from flow import components

    calls = []

    def run(args, **kw):
        assert kw["stdin"] == subprocess.DEVNULL and not kw.get("shell")
        calls.append(args)
        if args[-1] == "deno":
            raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(components, "tool", lambda name: "/test/bin/" + name)
    monkeypatch.setattr(components.subprocess, "run", run)
    with pytest.raises(ValueError):
        components.install_tools(["--force"], lambda p: None)
    assert components.install_tools(["deno", "iina"], lambda p: None) == ["deno"]
    assert calls == [["/test/bin/brew", "install", "deno"], ["/test/bin/brew", "install", "--cask", "iina"]]
    calls.clear()
    result = components.check_tools()
    assert result["brew"] == "ok" and result["ffmpeg"] == "ok"
    assert ["/test/bin/transmission-daemon", "--version"] in calls
    assert all(args[-1] in ("-version", "--version", "version") for args in calls)


async def test_quick_setup_ignores_results_delivered_during_dismissal(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    app = FlowApp()
    async with app.run_test(size=(92, 39)) as pilot:
        app.open_setup()
        screen = await ready_setup(app, pilot)
        screen.show_drives([])
        assert screen.accepts_results and not screen.drive_error
        screen.dismiss()
        # A thread may already have posted its result before the screen was popped.
        screen.show_drives(None)
        screen.show_packages(dict.fromkeys(screen.tools, "missing"), ())
        assert not screen.drive_error
        assert screen.tools["brew"] == "ok"


async def test_ready_setup_keeps_guidance_and_updates_after_recheck(monkeypatch):
    tools = dict.fromkeys(["brew", *setup_view.PACKAGES], "ok")
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "check_tools", tools.copy)
    app = FlowApp()
    async with app.run_test(size=(80, 24)) as pilot:
        app.open_setup()
        screen = await ready_setup(app, pilot, "#setup-recheck")
        progress = screen.query_one("#setup-step", Static)
        ready = screen.query_one("#setup-ready", Static)
        assert "Homebrew готов" in str(ready.content)
        assert "●  ○  ○  ○" in str(progress.content)
        assert not screen.query_one("#setup-content").max_scroll_y
        assert not screen.query_one("#setup-brew-actions").display
        for topic in ("brew", "start"):
            help_box = screen.query_one(f"#setup-{topic}-help")
            title = f"#{help_box.id} CollapsibleTitle"
            await ready_setup(app, pilot, title)
            assert await pilot.click(title)
            assert not help_box.collapsed
            await pilot.wait_for_scheduled_animations()
            await ready_setup(app, pilot, title)
            assert await pilot.click(title)
            await pilot.wait_for_scheduled_animations()
        await ready_setup(app, pilot)
        assert await pilot.click("#setup-next")
        assert "●  ●  ○  ○" in str(progress.content)
        assert not screen.query_one("#setup-recheck").display
        assert await pilot.click("#setup-back")
        tools["brew"] = "missing"
        assert await pilot.click("#setup-recheck")
        await ready_setup(app, pilot, "#setup-recheck")
        assert "Homebrew не установлен" in str(ready.content)
        assert not screen.query_one("#setup-recheck").has_class("-active")
        assert not screen.query_one("#setup-brew").display
        tools["iina"] = "missing"
        assert await pilot.click("#setup-recheck")
        await ready_setup(app, pilot, "#setup-brew")
        assert screen.query_one("#setup-manual-help").display
        assert not screen.query_one("#setup-start-help").display


@pytest.mark.parametrize("size", [(64, 22), (92, 39)])
async def test_missing_brew_then_install_selected_and_recheck(monkeypatch, size):
    from textual.widgets import Button

    tools = dict.fromkeys(["brew", *setup_view.PACKAGES], "missing")
    opened, installed = [], []
    stages = []
    publish = setup_view.QuickSetup.installation_stage

    def stage(screen, *args):
        publish(screen, *args)
        stages.append((screen.installing, list(screen.install_results), screen.install_fraction))

    monkeypatch.setattr(setup_view.QuickSetup, "installation_stage", stage)

    def install(selected, progress):
        for package in selected:
            installed.append(package)
            progress(package, 0.75)
            if package != "iina":
                tools[package] = "ok"

    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "check_tools", tools.copy)
    monkeypatch.setattr(setup_view, "install_tools", install)
    monkeypatch.setattr(setup_view.webbrowser, "open", lambda url: opened.append(url) or True)
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.open_setup()
        screen = await ready_setup(app, pilot, "#setup-brew")
        assert not screen.query_one("#setup-install").display
        assert await pilot.click("#setup-brew")
        assert opened == [setup_view.brew_page()] and not installed
        tools["brew"] = tools["deno"] = "ok"
        assert await pilot.click("#setup-recheck")
        await ready_setup(app, pilot, "#setup-install")
        assert not screen.query_one("#pkg-deno").display
        assert not screen.query_one("#pkg-transmission-cli", Checkbox).value
        screen.query_one("#pkg-rclone", Checkbox).value = False
        await pilot.pause()
        install_button = screen.query_one("#setup-install", Button)
        assert str(install_button.label) == "Установить · 3"
        recheck = screen.query_one("#setup-recheck", Button)
        assert install_button.region.width == recheck.region.width
        assert install_button.region.height == 2 and recheck.region.height == 3
        assert install_button.content_region.width >= len(str(install_button.label))
        assert install_button.region.y - screen.query_one("#pkg-transmission-cli").region.bottom == 1
        assert screen.query_one("#setup-help").region.y - install_button.region.bottom == 1
        assert install_button.styles.border_bottom[0] == "wide"
        install_button.focus()
        await pilot.pause()
        assert install_button.content_region.height == 1
        assert screen.query_one("#setup-content").region.contains_region(install_button.region)
        assert await pilot.click("#setup-install")
        async with asyncio.timeout(5):
            while not installed or screen.checking:
                await pilot.pause(.05)
        assert installed == ["yt-dlp", "ffmpeg", "iina"]
        assert stages == [(current, installed[:i], None) for i, current in enumerate([*installed, None])]
        assert "iina" in str(screen.query_one("#setup-status", Static).content)
        assert not screen.query_one("#setup-next", Button).disabled
        assert screen.query_one("#setup-iina").display
        assert not screen.query_one("#pkg-rclone", Checkbox).value
        await pilot.press("escape")


async def test_search_help_and_open_setup(monkeypatch):
    from textual.widgets import Input

    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    app = FlowApp()
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("f1")
        await pilot.pause()
        search = app.query_one("#help-search", Input)
        search.value = "ФЛЕШКА"
        await pilot.pause()
        cards = [c for c in app.query("#help-questions Collapsible") if c.display]
        assert len(cards) == 1 and not cards[0].collapsed
        search.value = "ничегонет"
        await pilot.pause()
        assert app.query_one("#help-empty").display
        assert await pilot.click("#help-setup")
        await pilot.pause()
        assert isinstance(app.screen, setup_view.QuickSetup)
        await pilot.press("escape")


def test_late_tab_event_after_shutdown_does_not_refresh_bindings(monkeypatch):
    app = FlowApp()
    assert not app.screen_stack
    monkeypatch.setattr(app, "refresh_bindings", lambda: pytest.fail("No screen remains to refresh"))
    app.watch_tab(None)


def test_trial_does_not_inherit_cloud_connections(monkeypatch, tmp_path):
    from pathlib import Path
    from flow.trial import environment

    monkeypatch.setenv("RCLONE_CONFIG", "/tmp/old.conf")
    monkeypatch.setenv("RCLONE_CONFIG_EXISTING_TYPE", "drive")
    first, second = environment(tmp_path), environment(tmp_path)
    root = Path(first["FLOW_HOME"])
    assert root != Path(second["FLOW_HOME"]) and root.parent == tmp_path
    assert root.stat().st_mode & 0o077 == 0
    assert Path(first["RCLONE_CONFIG"]) == root / "rclone.conf"
    assert "RCLONE_CONFIG_EXISTING_TYPE" not in first and not list(root.iterdir())


async def test_first_run_shows_upgradable_tools_without_install_or_browser(monkeypatch):
    from flow import updates, video_tools
    with Database().connect() as conn:
        conn.execute("DELETE FROM settings")
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(updates, "installed", lambda: True)
    monkeypatch.setattr(updates, "should_check", lambda: False)
    item = video_tools.Program("yt-dlp", "2026.01.01", "2026.02.01", False)
    calls = []
    monkeypatch.setattr(video_tools, "inspect", lambda refresh: calls.append(refresh) or [item])
    monkeypatch.setattr(video_tools, "upgrade", lambda *a: pytest.fail("unexpected install"))
    app = FlowApp()
    async with app.run_test(size=(90, 32)) as pilot:
        wizard = await ready_setup(app, pilot)
        async with asyncio.timeout(4):
            while not wizard.query_one("#setup-video-upgrade").display:
                await pilot.pause(.05)
        assert calls == [False]
        assert "2026.02.01" in str(wizard.query_one("#setup-video-versions", Static).render())
        assert not config()["youtube_safari"] and not config()["youtube_chrome_flow"]
        assert await pilot.click("#setup-next")


async def test_first_setup_offers_public_video_without_disk_access(monkeypatch):
    from flow import youtube_profile
    with Database().connect() as conn:
        conn.execute("DELETE FROM settings")
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(youtube_profile, "open_signin", lambda: pytest.fail("unexpected browser"))
    app = FlowApp()
    async with app.run_test(size=(80, 28)) as pilot:
        setup = await ready_setup(app, pilot)
        assert not setup.query("#setup-access-privacy")
        note = str(setup.query_one("#setup-youtube-note", Static).render())
        assert "без входа" in note and "Chrome" in note and "YouTube" in note
        assert setup.query_one("#setup-youtube").collapsed
        await ready_setup(app, pilot, "#setup-youtube-login")
        assert not setup.query_one("#setup-youtube-use").display
        assert not config()["youtube_safari"] and not config()["youtube_chrome_flow"]
        assert await pilot.click("#setup-next")


async def test_setup_chrome_install_then_login_requires_explicit_consent(monkeypatch):
    from flow import youtube_profile

    opened = []
    installed = None
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(youtube_profile, "chrome", lambda: installed)
    monkeypatch.setattr(youtube_profile, "open_signin", lambda: opened.append(installed))
    app = FlowApp()
    async with app.run_test(size=(80, 28)) as pilot:
        app.open_setup()
        setup = await ready_setup(app, pilot, "#setup-youtube-login")
        login = setup.query_one("#setup-youtube-login")
        consent = setup.query_one("#setup-youtube-use", Checkbox)
        assert "Скачать Chrome" in str(login.label) and not opened
        assert await pilot.click("#setup-youtube-login")
        assert opened == [None] and not consent.display
        assert "Проверить Chrome" in str(login.label)
        installed = "Chrome.app"
        await ready_setup(app, pilot, "#setup-youtube-login")
        async with asyncio.timeout(5):
            while login.has_class("-active"):
                await pilot.pause(.03)
        assert await pilot.click("#setup-youtube-login")
        assert opened == [None, installed]
        assert not setup.query_one("#setup-youtube").collapsed
        assert consent.display and not consent.value
        assert not config()["youtube_chrome_flow"]


def test_account_and_install_status(monkeypatch):
    import os
    from types import SimpleNamespace
    from flow.components import installation_status
    monkeypatch.setattr(setup_view, "drive_command", lambda *a, **kw: '{"email":"test@example.org"}')
    assert setup_view.drive_email("sample:") == "test@example.org"
    monkeypatch.setattr(setup_view, "drive_command", lambda *a, **kw: 'invalid')
    assert setup_view.drive_email("sample:") == ""
    activity = dict(name="IINA", done=1, total=2, at=10, pid=os.getpid())
    db = SimpleNamespace(setting=lambda *a: activity)
    assert installation_status(db, 12) == dict(name="IINA", done=1, total=2)
    assert installation_status(db, 2000) is None
    activity["total"] = 0
    assert installation_status(db, 12) is None


def test_brew_progress_only_uses_the_requested_binary():
    from flow.components import download_fraction as parse

    assert parse("deno", "Bottle deno (1.0) #### Downloading  3.5MB/ 10.0MB") == .35
    assert parse("yt-dlp", "\x1b[32mBottle yt-dlp (2026) Downloading 500KB/  1.0MB\x1b[0m") == .5
    assert parse("iina", "Cask iina (1) Downloading 5,0MB/50,0MB") == .1
    assert parse("deno", "Bottle Manifest deno (1.0) Downloading 1MB/1MB") is None
    assert parse("ffmpeg", "Bottle x264 (3) Downloading 12MB/15MB") is None
    assert parse("ffmpeg", "Bottle ffmpeg (8) Downloading 12MB/-------") is None


def test_brew_progress_stream_handles_split_lines():
    import sys
    from flow.components import run_brew

    values = []
    code = """import sys,time
for text in ['Bottle deno (2) Downloading ', '2MB/10MB\\r', 'Bottle deno (2) Downloading 7MB/10MB\\n']:
    sys.stdout.write(text)
    sys.stdout.flush()
    time.sleep(.05)
"""
    run_brew([sys.executable, "-c", code], "deno", lambda _, value: values.append(value))
    assert values == [.2, .7]
