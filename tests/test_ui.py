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


@pytest.mark.parametrize("folder_source", [False, True])
async def test_add_from_google_drive_uses_native_destination_and_normal_queue(monkeypatch, tmp_path, folder_source):
    from textual.widgets import Button, Checkbox, DataTable, ListView, Select
    from flow.config import config, save_config
    from flow.db import Database

    save_config({"watch_root": "cloud:Watch"})
    directory = {"Name": "Collection", "IsDir": True, "Size": -1}
    video = {"Name": "Video.mp4", "Path": "Video.mp4", "IsDir": False, "Size": 123}
    monkeypatch.setattr("flow.cloud_picker.listing", lambda path: [directory] if path == "cloud:" else [video])
    def unexpected_listing(*args, **kwargs):
        pytest.fail("Listing the cloud contents must not block adding a job")

    monkeypatch.setattr("flow.cloud_download.listing", unexpected_listing)
    monkeypatch.setattr("flow.ui.choose_folder", lambda initial: str(tmp_path))
    db = Database()
    active_id = db.add("direct", "https://example.test/active", "Active", str(tmp_path), config())
    db.update(active_id, state="downloading")
    app = FlowApp()
    async with app.run_test(size=(80, 24)) as pilot:
        app.query_one("#source-kind", Select).value = "cloud"
        await pilot.pause()
        assert not app.query_one("#sources").display
        assert app.query_one("#viewing-options").display
        assert app.query_one("#native-file").display and app.query_one("#native-source-folder").display
        assert app.query_one("#variant-dest-original", Checkbox).value
        assert not app.query_one("#variant-dest-fhd", Checkbox).value
        app.query_one("#variant-dest-fhd", Checkbox).value = True
        app.query_one("#cloud-source-picker", Button).press()
        await pilot.pause(.25)
        app.screen.query_one("#directories", ListView).focus()
        await pilot.press("enter")
        await pilot.pause(.25)
        assert app.screen.path == "cloud:Collection"
        if folder_source:
            app.screen.query_one("#cloud-select-folder", Button).press()
        else:
            await pilot.press("enter")
        await pilot.pause(.2)
        assert app.cloud_source is not None
        app.query_one("#browse", Button).press()
        await pilot.pause(.2)
        assert isinstance(app.screen, DestinationPicker)
        assert not app.screen.query("#destination-cloud")
        app.screen.query_one("#destination-external", Button).press()
        await pilot.pause(.2)
        assert app.cloud_destination == str(tmp_path)
        app.query_one("#enqueue", Button).press()
        await pilot.pause(.3)
        active, job, version = db.jobs()
        assert active["id"] == active_id and active["state"] == "downloading"
        assert job["state"] == "queued" and db.claim_next() is None
        assert version["options"]["variant_profile"] == "fhd"
        assert job["source"] == ("cloud:Collection" if folder_source else "cloud:Collection/Video.mp4")
        assert job["kind"] == "cloud" and job["dest"] == str(tmp_path)
        assert job["bytes_total"] == (0 if folder_source else 123)
        assert job["meta"].get("cloud_folder", False) == folder_source
        assert "cloud_contents" not in job["meta"]
        assert app.query_one("#tabs", TabbedContent).active == "queue"
        table = app.query_one("#jobs", DataTable)
        assert table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value == job["id"]


async def test_queue_selects_new_job_before_first_frame_without_stealing_a_later_click(tmp_path, monkeypatch):
    from flow.config import config
    from flow.db import Database

    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    first = db.add("direct", "https://example.test/active", "Active", str(tmp_path), config())
    db.update(first, state="downloading")
    app = FlowApp()
    async with app.run_test(size=(80, 24)) as pilot:
        added = db.add("cloud", "cloud:Collection", "Collection", str(tmp_path), config())
        app.show_queue(added)
        assert app.selected_job()["id"] == added
        table = app.query_one("#jobs", DataTable)
        table.move_cursor(row=table.get_row_index(first))
        await pilot.pause()
        assert app.selected_job()["id"] == first
        # Selecting an existing item also works when the rows are unchanged.
        app.show_queue(added)
        assert app.selected_job()["id"] == added


async def test_late_source_change_after_drive_reset_does_not_touch_closed_form(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    app = FlowApp(["https://example.test/item"])
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        source = app.query_one("#sources", TextArea)
        changes = []
        post = source.post_message

        def track(message):
            result = post(message)
            if isinstance(message, TextArea.Changed) and result:
                changes.append(message)
            return result

        monkeypatch.setattr(source, "post_message", track)
        app.reset_submission()
        assert not source.text and not changes
        await app.query_one("#series").remove()
        app.source_changed(TextArea.Changed(source))
        app.cloud_finished("already-queued", True, "")


async def test_late_queue_events_after_table_is_removed_leave_job_intact(tmp_path, monkeypatch):
    from flow.config import config
    from flow.db import Database

    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    jid = db.add("cloud", "cloud:Clip.mp4", "Clip", str(tmp_path), config())
    app = FlowApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        table = app.query_one("#jobs", DataTable)
        assert table.row_count == 1
        await table.remove()
        app.job_highlighted()
        app.refresh_queue()
        assert db.get(jid)["state"] == "queued"


async def test_cloud_source_finder_uses_verified_remote_and_falls_back(tmp_path, monkeypatch):
    import asyncio
    from textual.widgets import Button, Select
    from flow.cloud_picker import CloudSourcePicker
    from flow.config import save_config
    from flow.safety import FlowError

    save_config({"watch_root": "cloud:Watch"})
    picked = tmp_path / "Video.mp4"
    picked.touch()
    entry = {"Name": picked.name, "IsDir": False, "Size": 123}
    monkeypatch.setattr("flow.drive_folders.finder_root", lambda remote: tmp_path)
    monkeypatch.setattr("flow.ui.choose_file", lambda *, initial: str(picked))
    monkeypatch.setattr("flow.drive_folders.verified_choice",
                        lambda remote, root, path, *, directory: ("cloud:Video.mp4", entry))
    monkeypatch.setattr("flow.cloud_picker.listing", lambda path: [entry])
    app = FlowApp()
    async with app.run_test(size=(100, 34)) as pilot:
        app.query_one("#source-kind", Select).value = "cloud"
        await pilot.pause()
        app.query_one("#native-file", Button).press()
        async with asyncio.timeout(5):
            while not app.cloud_source:
                await pilot.pause(.03)
        assert app.cloud_source == ("cloud:Video.mp4", entry)

        def missing(remote):
            raise FlowError("Finder недоступен в тесте")

        monkeypatch.setattr("flow.drive_folders.finder_root", missing)
        app.query_one("#native-source-folder", Button).press()
        # Opening the fallback screen and receiving its listing are separate
        # worker callbacks. Wait for both, including on a busy CI runner.
        async with asyncio.timeout(5):
            while not isinstance(app.screen, CloudSourcePicker) or not app.screen.entries:
                await pilot.pause(.03)
        assert app.screen.entries == [entry]
