import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from textual.widgets import Button, Select, Static, TabbedContent

import flow
from flow.config import config, save_config, set_strip_folder
from flow.menu_ui import Workspace
from flow.settings_view import Preferences
from flow.ui import Confirm, FlowApp
from flow.watch_view import WatchBrowser


@pytest.fixture
def isolated_controller(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr("flow.setup_view.drive_names", lambda: [])
    monkeypatch.setattr("flow.setup_view.mounted_volumes", lambda: [])
    save_config({"check_updates": False})


@pytest.fixture
def app(isolated_controller):
    return FlowApp()


async def wait_until(pilot, ready):
    async with asyncio.timeout(4):
        while not ready():
            await pilot.pause(.03)


def native_fields(page):
    return {item["key"]: item for item in page["fields"]}


def native_request(page, key, op="press", value=""):
    return dict(op=op, id=native_fields(page)[key]["id"], value=value, screen=page["screen"],
                revision=page["revision"], choices=page["choices"])


async def test_native_preview_controls_reject_stale_stop(isolated_controller, tmp_path):
    folders = ["gdrive:Films [test]", str(tmp_path)]
    save_config({"strip_folders": folders})
    workspace = Workspace()
    async with workspace.run_test(size=(110, 40)) as pilot:
        assert workspace.apply(dict(op="tab", value="settings", id="strips"))
        await wait_until(pilot, lambda: "strip-stop" in native_fields(workspace.view()))
        page = workspace.view()
        fields = native_fields(page)
        assert fields["prefs-picker"]["facts"]["section"] == "strips"
        assert fields["setting-strip_auto"]["on"] and fields["setting-strip_auto"]["facts"]["preference"]
        assert fields["setting-strip_limit_mb"]["index"] == 2
        assert "1 ГБ" in fields["setting-strip_limit_mb"]["options"]
        assert "Films [test]" in fields["strip-folder-list"]["options"][0]
        assert any("питанию" in f.get("text", "") for f in page["fields"])
        stale = native_request(page, "strip-stop")
        assert workspace.apply(native_request(page, "strip-folder-list", "choose", 1))
        await wait_until(pilot, lambda: native_fields(workspace.view())["strip-folder-list"]["index"] == 1)
        assert not workspace.apply(stale)
        assert config()["strip_folders"] == folders
        assert workspace.apply(native_request(workspace.view(), "strip-stop"))
        await wait_until(pilot, lambda: config()["strip_folders"] == folders[:1])
        await wait_until(pilot, lambda: "strip-stop" in native_fields(workspace.view()))
        assert not workspace.apply(stale)
        assert workspace.apply(native_request(workspace.view(), "setting-strip_auto", "check", False))
        assert workspace.apply(native_request(workspace.view(), "setting-strip_limit_mb", "choose", 1))
        assert workspace.apply(native_request(workspace.view(), "save-settings"))
        await wait_until(pilot, lambda: config()["strip_limit_mb"] == 512)
        assert not config()["strip_auto"]


async def test_late_usage_after_preview_controls_unmount(app):
    async with app.run_test(size=(110, 40)) as pilot:
        prefs = app.query_one(Preferences)
        prefs.go("strips")
        await wait_until(pilot, lambda: not prefs.strip_busy)
        await prefs.query_one("#strip-used").remove()
        assert prefs.is_mounted
        for pending in (False, True):
            prefs.strip_busy = True
            prefs.strip_trim_pending = pending
            prefs._strip_result([], 0, False)
            assert not prefs.strip_busy
        prefs.strip_action(trim=True)
        assert not prefs.strip_busy


async def test_native_watch_folder_action_follows_visible_directory(isolated_controller, monkeypatch):
    monkeypatch.setattr(WatchBrowser, "activate", lambda self: None)
    monkeypatch.setattr(WatchBrowser, "refresh_positions", lambda self: None)
    workspace = Workspace()
    async with workspace.run_test(size=(110, 40)) as pilot:
        assert workspace.apply(dict(op="tab", value="library"))
        browser = workspace.query_one(WatchBrowser)

        def show(path, shared=False):
            browser.generation += 1
            root = "flowshare-test:" if shared else "gdrive:"
            browser.show_folder(dict(root=root, path=path, entries=[], positions={}),
                                browser.generation, "shared" if shared else "drive")

        show("")
        assert "watch-strip" not in native_fields(workspace.view())
        show("Films")
        await wait_until(pilot, lambda: "watch-strip" in native_fields(workspace.view()))
        stale = native_request(workspace.view(), "watch-strip")
        show("Series")
        await wait_until(pilot, lambda: "watch-strip" in native_fields(workspace.view()))
        assert not workspace.apply(stale)
        assert workspace.apply(native_request(workspace.view(), "watch-strip"))
        await wait_until(pilot, lambda: isinstance(workspace.screen, Confirm) and workspace.screen.is_mounted)
        assert config()["strip_folders"] == []
        assert workspace.apply(native_request(workspace.view(), "yes"))
        await wait_until(pilot, lambda: browser.strip_enabled)
        assert config()["strip_folders"] == ["gdrive:Series"]
        assert native_fields(workspace.view())["watch-strip"]["text"] == "Не готовить кадры"
        show("Shared", shared=True)
        assert "watch-strip" not in native_fields(workspace.view())


def test_strip_defaults_and_invalid_options():
    cfg = config()
    assert cfg["strip_auto"] is True and cfg["strip_limit_mb"] == 1024
    assert cfg["strip_folders"] == []
    for value in ["/", "/a/../b", "drive:", "drive:/", "drive:films//archive", "drive:..",
                  "flowshare-test:shared", "https://example.com", "relative", None]:
        with pytest.raises(ValueError):
            save_config({"strip_folders": [value]})
    for invalid in [{"strip_auto": 1}, {"strip_limit_mb": "1024"}, {"strip_limit_mb": 0},
                    {"strip_folders": "drive:Films"}, {"strip_folders": ["/a", "/a"]}]:
        with pytest.raises(ValueError):
            save_config(invalid)
    assert config() == cfg


def test_folder_changes_and_form_save_keep_each_other():
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(set_strip_folder, "/Movies/Season 1", True)
        second = pool.submit(set_strip_folder, "drive:Films", True)
        form = pool.submit(save_config, {"strip_limit_mb": 512})
        for task in (first, second, form):
            task.result(timeout=5)
    assert sorted(config()["strip_folders"]) == ["/Movies/Season 1", "drive:Films"]
    assert config()["strip_limit_mb"] == 512


async def test_prepare_only_selected_watch_folder_with_consent(app, monkeypatch, tmp_path):
    monkeypatch.setattr(WatchBrowser, "activate", lambda self: None)
    monkeypatch.setattr(WatchBrowser, "refresh_positions", lambda self: None)
    async with app.run_test(size=(110, 40)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "library"
        browser = app.query_one(WatchBrowser)
        button = browser.query_one("#watch-strip", Button)

        def show(mode, root, path):
            browser.generation += 1
            browser.show_folder(dict(root=root, path=path, entries=[], positions={}), browser.generation, mode)

        show("drive", "gdrive:", "")
        assert not button.display
        show("shared", "flowshare-test:", "Folder")
        assert not button.display
        show("drive", "gdrive:", "Films/Season")
        await wait_until(pilot, lambda: button.display)
        button.press()
        await wait_until(pilot, lambda: isinstance(app.screen, Confirm) and app.screen.is_mounted)
        assert "трафик" in app.screen.message
        app.screen.query_one("#no", Button).press()
        await pilot.pause()
        assert config()["strip_folders"] == []
        button.press()
        await wait_until(pilot, lambda: isinstance(app.screen, Confirm) and app.screen.is_mounted)
        app.screen.query_one("#yes", Button).press()
        await wait_until(pilot, lambda: browser.strip_enabled)
        assert config()["strip_folders"] == ["gdrive:Films/Season"]
        show("custom", str(tmp_path), "")
        await wait_until(pilot, lambda: button.display)
        button.press()
        await wait_until(pilot, lambda: isinstance(app.screen, Confirm) and app.screen.is_mounted)
        app.screen.query_one("#yes", Button).press()
        await wait_until(pilot, lambda: browser.strip_enabled)
        assert config()["strip_folders"] == ["gdrive:Films/Season", str(tmp_path)]
        button.press()
        await wait_until(pilot, lambda: not browser.strip_enabled)
        assert config()["strip_folders"] == ["gdrive:Films/Season"]


async def test_settings_keep_previews_off_ui_thread_and_preserve_selection(app, monkeypatch, tmp_path):
    folders = ["gdrive:Films [test]", str(tmp_path)]
    save_config({"strip_folders": folders})
    ui_thread = threading.get_ident()
    calls = []

    def record(action):
        calls.append((action, threading.get_ident()))
        return 0 if any(op == "clear" for op, _ in calls) else 1024**2

    cache = SimpleNamespace(usage=lambda: record("usage"), trim=lambda limit: record(limit),
                            clear=lambda: record("clear"))
    monkeypatch.setattr(flow, "strip_cache", cache, raising=False)
    async with app.run_test(size=(110, 40)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "settings"
        prefs = app.query_one(Preferences)
        prefs.go("strips")
        await wait_until(pilot, lambda: not prefs.strip_busy)
        choices = prefs.query_one("#strip-folder-list", Select)
        assert choices.value == folders[0]
        assert "1.0 МБ" in str(prefs.query_one("#strip-used", Static).content)
        prefs.query_one("#setting-strip_auto").value = False
        prefs.query_one("#setting-strip_limit_mb").value = "256"
        choices.value = folders[1]
        prefs.query_one("#strip-stop", Button).press()
        await wait_until(pilot, lambda: config()["strip_folders"] == folders[:1] and not prefs.strip_busy)
        assert prefs.values() == {"strip_limit_mb": 256, "strip_auto": False}
        app.save_settings()
        await wait_until(pilot, lambda: not prefs.strip_busy)
        assert config()["strip_limit_mb"] == 256 and config()["strip_auto"] is False
        assert any(op == 256 for op, _ in calls)
        prefs.query_one("#strip-clear", Button).press()
        await wait_until(pilot, lambda: isinstance(app.screen, Confirm) and app.screen.is_mounted)
        assert all(op != "clear" for op, _ in calls)
        app.screen.query_one("#yes", Button).press()
        await wait_until(pilot, lambda: any(op == "clear" for op, _ in calls) and not prefs.strip_busy)
        assert prefs.query_one("#strip-clear").disabled
        assert config()["strip_folders"] == folders[:1]
        assert all(thread != ui_thread for _, thread in calls)
