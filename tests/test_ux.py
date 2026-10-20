import pytest
from textual.widgets import Button, Checkbox, DataTable, Select, Static, TabbedContent
from flow.ui import FlowApp
from flow.ui_torrent import TorrentPicker
from flow.config import config
from flow.db import Database


async def test_switch_source_type_drops_old_analysis_and_move_flag(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    app = FlowApp()
    async with app.run_test(size=(100, 36)) as pilot:
        app.query_one("#source-kind", Select).value = "upload"
        await pilot.pause()
        app.query_one("#delete-original", Checkbox).value = True
        app.results = [{"selected": True, "kind": "upload"}]
        app.query_one("#source-kind", Select).value = "link"
        await pilot.pause()
        assert not app.results
        assert not app.query_one("#delete-original", Checkbox).value
        assert not app.query_one("#source-actions").display
        assert app.query_one("#download-options").display


@pytest.mark.parametrize("size", [(120, 42), (64, 22)])
async def test_torrent_picker_selected_files_and_explicit_policy(size, monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    app = FlowApp()
    info = {"name": "Собственная тестовая серия", "files": [{"name": f"{i}.mp4", "length": 100} for i in range(12)]}
    choice = []
    async with app.run_test(size=size) as pilot:
        app.push_screen(TorrentPicker(info, "gdrive:own", launch=True), choice.append)
        await pilot.pause()
        assert app.screen.query_one("#tp-policy", Select).value == "cleanup"
        await pilot.press("space")
        assert 0 not in app.screen.selected
        app.screen.query_one("#tp-accept").scroll_visible(animate=False)
        await pilot.pause()
        assert await pilot.click("#tp-accept")
        await pilot.pause()
        assert choice[0]["indices"] == list(range(1, 12))
        assert choice[0]["policy"] == "cleanup"


async def test_queue_empty_actions_error_and_compact_columns(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    app = FlowApp()
    async with app.run_test(size=(64, 22)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        assert app.query_one("#resume", Button).disabled
        db = Database()
        jid = db.add("direct", "https://example.test/file", "Own item", "gdrive:own", config())
        db.update(jid, state="error", error="Проверочная причина ошибки")
        app.refresh_queue()
        await pilot.pause()
        assert len(app.query_one("#jobs", DataTable).columns) == 4
        assert app.query_one("#jobs", DataTable).region.height >= 4
        assert not app.query_one("#resume", Button).disabled
        assert "Проверочная причина" in str(app.query_one("#job-summary", Static).render())
        app.worker_status("Обработчик не запустился: проверка")
        app.refresh_queue()
        assert "не запустился" in str(app.query_one("#queue-status", Static).render())


async def test_saved_defaults_update_current_download_form(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.services.configure_autostart", lambda enabled: None)
    app = FlowApp()
    async with app.run_test(size=(100, 36)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "settings"
        app.query_one("#setting-quality", Select).value = "720"
        app.query_one("#setting-mode", Select).value = "fast"
        app.save_settings()
        await pilot.pause()
        assert config()["quality"] == "720"
        assert app.query_one("#quality", Select).value == "720"
        assert app.query_one("#mode", Select).value == "fast"
