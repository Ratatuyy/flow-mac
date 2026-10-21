import pytest
from textual.widgets import TextArea, Input, TabbedContent, DataTable
from flow.ui import FlowApp, Browser, DestinationPicker


async def click_browse(app, pilot):
    app.query_one("#browse").scroll_visible(animate=False)
    await pilot.pause()
    assert await pilot.click("#browse")


@pytest.mark.parametrize("size", [(120, 45), (80, 24), (64, 22)])
async def test_ui_navigation_and_theme(size, monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: ["gdrive:"])
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        await pilot.pause(0.3)
        assert app.query_one("#sources", TextArea) is not None
        await pilot.press("ctrl+t")
        assert app.theme == "flow-light"
        app.query_one("#tabs", TabbedContent).active = "settings"
        await pilot.pause()
        assert app.query_one("#setting-min_free_gib", Input).value == "1.073741824"
        await pilot.press("ctrl+n")
        assert app.query_one("#tabs", TabbedContent).active == "new"


async def test_browser_and_ambiguous_selection(tmp_path, monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    (tmp_path / "Folder").mkdir()
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        app.push_screen(Browser(str(tmp_path)))
        await pilot.pause(0.5)
        assert len(app.screen.entries) == 1
        await pilot.click("#browser-select")
        await pilot.pause()
        assert len(app.screen_stack) == 1


async def test_add_job_through_interface(tmp_path, monkeypatch):
    from flow.db import Database
    from textual.widgets import DataTable

    p = tmp_path / "owned.txt"
    p.write_text("payload")
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    app = FlowApp([str(p)], upload=True)
    async with app.run_test(size=(120, 45)) as pilot:
        app.query_one("#destination", Input).value = str(dest)
        await pilot.press("f5")
        await pilot.pause(0.5)
        assert app.query_one("#analysis", DataTable).row_count == 1
        await pilot.press("f6")
        await pilot.pause(0.3)
        jobs = Database().jobs()
        assert len(jobs) == 1 and jobs[0]["source"] == str(p) and jobs[0]["dest"] == str(dest)
        assert jobs[0]["options"]["delete_original"] is False
        assert app.query_one("#tabs", TabbedContent).active == "queue"


@pytest.mark.parametrize("size", [(120, 45), (80, 24), (64, 22)])
async def test_destination_picker_native_and_cancel(tmp_path, monkeypatch, size):
    from flow.config import config

    monkeypatch.setattr("flow.ui.remotes", lambda: ["gdrive:"])
    selected = tmp_path / "Видео с пробелами"
    selected.mkdir()
    starts = []

    def picker(start):
        starts.append(start)
        return str(selected) if len(starts) == 1 else None

    monkeypatch.setattr("flow.ui.choose_folder", picker)
    app = FlowApp(["https://example.com/video.mp4"])
    async with app.run_test(size=size) as pilot:
        await click_browse(app, pilot)
        await pilot.pause(0.2)
        assert isinstance(app.screen, DestinationPicker)
        app.results = [
            {
                "selected": True,
                "kind": "direct",
                "group": "fixture",
                "state": "new",
                "file": None,
                "item": {"id": "fixture", "title": "Own file", "webpage_url": "https://example.org/own.bin"},
            }
        ]
        await pilot.click("#destination-local")
        await pilot.pause(0.2)
        assert app.query_one("#destination", Input).value == str(selected)
        assert config()["destination"] == str(selected)
        assert config()["recent"][0] == str(selected)
        assert len(app.results) == 1 and app.results[0]["selected"]
        assert app.query_one("#analysis", DataTable).row_count == 1
        assert app.query_one("#setting-destination", Input).value == str(selected)
        assert app.query_one("#sources", TextArea).text == "https://example.com/video.mp4"
        await click_browse(app, pilot)
        await pilot.click("#destination-external")
        await pilot.pause(0.2)
        assert starts[-1] == "/Volumes"
        assert app.query_one("#destination", Input).value == str(selected)
        assert config()["destination"] == str(selected)


async def test_destination_picker_cloud_and_keyboard_cancel(monkeypatch):
    from flow.config import save_config
    from textual.widgets import Select

    save_config({"destination": "gdrive:Менталист"})
    monkeypatch.setattr("flow.ui.remotes", lambda: ["gdrive:", "other:"])
    monkeypatch.setattr("flow.ui.listing", lambda path: [])
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        await click_browse(app, pilot)
        await pilot.pause(1.1)
        assert app.screen.query_one("#destination-cloud", Select).value == "gdrive:"
        await pilot.click("#destination-cloud-open")
        await pilot.pause(0.2)
        assert isinstance(app.screen, Browser)
        assert app.screen.query_one("#browser-path", Input).value == "gdrive:Менталист"
        await pilot.click("#browser-cancel")
        await click_browse(app, pilot)
        await pilot.press("escape")
        assert len(app.screen_stack) == 1


async def test_destination_picker_works_without_clouds(tmp_path, monkeypatch):
    from textual.widgets import Button

    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.ui.choose_folder", lambda start: str(tmp_path))
    app = FlowApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await click_browse(app, pilot)
        await pilot.pause(0.2)
        assert app.screen.query_one("#destination-cloud-open", Button).disabled
        await pilot.click("#destination-local")
        await pilot.pause(0.2)
        assert app.query_one("#destination", Input).value == str(tmp_path)
