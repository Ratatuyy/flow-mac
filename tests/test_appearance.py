import asyncio
import threading

import pytest
from textual.widgets import Input, Select, Static, TabbedContent

from flow import setup_view
from flow.appearance import DOWNLOAD_ICON, PALETTES, UPLOAD_ICON
from flow.config import config, save_config
from flow.settings_view import GROUPS, Preferences
from flow.ui import FlowApp


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])


async def test_live_themes_cancel_save_restart_without_touching_jobs(monkeypatch):
    started = []
    monkeypatch.setattr("flow.services.configure_autostart", lambda enabled: started.append(enabled))
    monkeypatch.setattr("flow.services.ensure_worker", lambda: started.append(True))
    original = config()
    assert original["theme"] == "flow-dark" and original["ui_layout"] == "classic"
    app = FlowApp()
    async with app.run_test(size=(120, 40)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "settings"
        await pilot.pause()
        for name in PALETTES:
            assert await pilot.click("#palette-" + name)
            assert app.theme == name
            mark = app.query_one("#logo", Static).content
            assert mark.plain.startswith("▪▮┃▮▪  Flow")
            assert mark.spans[0].style == PALETTES[name].primary
            assert len(app.query(".chosen")) == 1
        app.query_one("#prefs-layout", Select).value = "focus"
        await pilot.pause()
        assert app.has_class("focus-ui") and not app.query_one("#brand").display
        assert config() == original
        assert await pilot.click("#prefs-undo")
        await pilot.pause()
        assert app.theme == original["theme"] and app.query_one("#brand").display
        assert await pilot.click("#palette-flow-fjord")
        app.query_one("#prefs-layout", Select).value = "compact"
        await pilot.pause()
        assert await pilot.click("#save-settings")
        assert config() == {**original, "theme": "flow-fjord", "ui_layout": "compact"}
    app = FlowApp()
    async with app.run_test(size=(88, 30)):
        assert app.theme == "flow-fjord" and app.has_class("dense-ui")
    assert started == []


@pytest.mark.parametrize("size", [(64, 22), (120, 40)])
async def test_sections_keep_save_visible_and_jump_to_invalid_setting(size):
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one("#tabs", TabbedContent).active = "settings"
        prefs = app.query_one(Preferences)
        await pilot.pause()
        for section in GROUPS:
            if size[0] < 85:
                prefs.query_one("#prefs-picker", Select).value = section
            else:
                assert await pilot.click("#nav-" + section)
            await pilot.pause()
            assert prefs.page == section and prefs.query_one("#page-" + section).region.area
            assert sum(page.display for page in prefs.query(".prefs-page")) == 1
            assert app.screen.region.contains_region(prefs.query_one("#save-settings").region)
        field = prefs.query_one("#setting-parallelism", Input)
        field.value = "0"
        assert await pilot.click("#save-settings")
        await pilot.pause()
        assert prefs.page == "downloads"
        assert "Одновременно" in str(prefs.query_one("#prefs-error", Static).content)
        assert config()["parallelism"] == 2
        field.value = "3"
        app.save_settings()
        assert config()["parallelism"] == 3
        assert not str(prefs.query_one("#prefs-error", Static).content)


async def test_setup_separates_available_selected_and_verifies_install(monkeypatch):
    tools = dict.fromkeys(["brew", *setup_view.PACKAGES], "ok")
    tools.update(deno="missing", iina="missing")
    wait = threading.Event()

    def install(names, progress):
        if names == ["deno"]:
            tools["deno"] = "ok"
        else:
            wait.wait(timeout=8)
        return []  # A successful command alone is insufficient to mark IINA ready.

    monkeypatch.setattr(setup_view, "check_tools", tools.copy)
    monkeypatch.setattr(setup_view, "install_tools", install)
    app = FlowApp()
    async with app.run_test(size=(105, 39)) as pilot:
        app.open_setup()
        async with asyncio.timeout(6):
            while not getattr(app.screen, "tools", None):
                await pilot.pause(.05)
        setup = app.screen
        logo = setup.query_one("#setup-logo", Static)
        assert logo.region.height == 1 and logo.region.width <= 14
        assert logo.content.plain == "▪▮┃▮▪  Flow"
        assert not setup.query_one("#setup-installed").display
        assert "FFmpeg" in str(setup.query_one("#setup-ready", Static).content)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert setup.query_one("#setup-logo").region.height == 1
        assert setup.query_one("#setup-content").region.contains_region(setup.query_one("#setup-install").region)
        await pilot.resize_terminal(105, 39)
        await pilot.pause()
        assert setup.query_one("#state-ffmpeg").display
        assert not setup.query_one("#pkg-ffmpeg").display
        assert setup.query_one("#pkg-iina").display
        try:
            setup.query_one("#setup-install").press()
            async with asyncio.timeout(5):
                while setup.installing != "iina":
                    await pilot.pause(.05)
            assert "2 из 2" in str(setup.query_one("#setup-tools-note", Static).content)
            assert "Устанавливается" in str(setup.query_one("#setup-live", Static).content)
            assert DOWNLOAD_ICON in str(setup.query_one("#setup-live", Static).content)
            assert setup.busy and setup.query_one("#setup-actions").disabled
        finally:
            wait.set()
        async with asyncio.timeout(5):
            while setup.checking:
                await pilot.pause(.05)
        assert setup.query_one("#state-deno").display
        assert "iina" in str(setup.query_one("#setup-status", Static).content)
        assert setup.query_one("#pkg-iina").display and not setup.busy


def test_unsupported_styles_rejected():
    for key in ("theme", "ui_layout"):
        with pytest.raises(ValueError):
            save_config({key: "bad-style"})


async def test_resize_active_queue_preserves_progress_and_controls():
    import time
    from flow.db import Database
    from flow.queue_view import QueueTable, QueueTotals

    db = Database()
    job = db.add("direct", "https://example.org/test", "Short", "/tmp/local", config())
    db.update(job, state="downloading", progress=.67, speed=2500000, progress_at=time.time(),
              bytes_total=10000, bytes_done=6700)
    app = FlowApp()
    async with app.run_test(size=(132, 41)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        table = app.query_one(QueueTable)
        assert table.get_row(job)[0].plain == f"{DOWNLOAD_ICON} Short"
        assert "67%" in str(table.get_row(job)[2]) and "━" in str(table.get_row(job)[2])
        for width, height in [(64, 22), (88, 28), (120, 32)]:
            await pilot.resize_terminal(width, height)
            await pilot.pause()
            assert app.query_one(QueueTotals).layout_width == width
            assert "67%" in str(table.get_row(job)[2])
            assert not table.show_horizontal_scrollbar
            assert app.query_one("#queue-actions").region.bottom <= height
            assert job in table.inline_graphs
        db.update(job, state="uploading")
        app.refresh_queue()
        assert table.get_row(job)[0].plain == f"{UPLOAD_ICON} Short"
        db.update(job, state="paused")
        app.refresh_queue()
        assert table.get_row(job)[0].plain == "Short"
