import time

import pytest
from textual.widgets import Button, Collapsible, DataTable, Input, Static, TabbedContent

from flow.config import save_config
from flow.db import Database
from flow.safety import FlowError, Interrupted
from flow.ui import FlowApp


def source_jobs():
    return [j for j in Database().jobs() if j["kind"] != "variant"]


def metadata(playlist=False):
    items = [
        {"id": str(i), "title": f"Видео {i}", "webpage_url": f"https://example.org/watch?v={i}"}
        for i in range(2 if playlist else 1)
    ]
    return {"kind": "video", "items": items, "is_playlist": playlist}


def setup(monkeypatch, tmp_path, playlist=False):
    save_config({"destination": str(tmp_path)})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.ui.analyze", lambda source, **kw: metadata(playlist))
    monkeypatch.setattr(
        "flow.ui.compare_or_wait",
        lambda items, dest, **kw: [{"item": i, "state": "missing", "selected": True, "file": None} for i in items],
    )
    return FlowApp(["https://example.org/watch?v=0"])


@pytest.mark.parametrize("size", [(120, 45), (80, 24), (64, 22)])
async def test_one_click_start_and_no_duplicate(monkeypatch, tmp_path, size):
    app = setup(monkeypatch, tmp_path)
    async with app.run_test(size=size) as pilot:
        button = app.query_one("#enqueue", Button)
        assert button.region.bottom <= size[1]
        assert await pilot.click("#enqueue")
        await pilot.pause(0.4)
        assert len(source_jobs()) == 1
        assert len(Database().jobs()) == 1
        assert source_jobs()[0]["options"]["video_variants"] is None
        assert app.query_one("#tabs", TabbedContent).active == "queue"
        app.action_new()
        await pilot.pause()
        assert app.query_one("#sources").text == "" and not app.results
        assert app.query_one("#destination", Input).value == str(tmp_path)
        await pilot.click("#enqueue")
        await pilot.pause(0.4)
        assert len(source_jobs()) == 1


async def test_playlist_requires_selection_and_second_click(monkeypatch, tmp_path):
    app = setup(monkeypatch, tmp_path, playlist=True)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.click("#enqueue")
        await pilot.pause(0.4)
        assert not Database().jobs()
        assert not app.query_one("#selection", Collapsible).collapsed
        table = app.query_one("#analysis", DataTable)
        assert table.row_count == 2
        table.focus()
        await pilot.press("enter")
        await pilot.click("#enqueue")
        await pilot.pause(0.2)
        assert len(source_jobs()) == 1


async def test_existing_video_skips_download_and_source_edit_resets(monkeypatch, tmp_path):
    from textual.widgets import TextArea

    app = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "flow.ui.compare_or_wait",
        lambda items, dest, **kw: [{"item": i, "state": "present", "selected": False, "file": None} for i in items],
    )
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.click("#enqueue")
        await pilot.pause(0.3)
        assert not Database().jobs()
        assert "уже есть" in str(app.query_one("#analysis-status", Static).render())
        assert app.query_one("#enqueue", Button).disabled
        app.query_one("#sources", TextArea).load_text("https://example.org/another")
        await pilot.pause(0.2)
        assert not app.results
        assert not app.query_one("#enqueue", Button).disabled


@pytest.mark.parametrize("stage", ["source", "storage"])
async def test_inline_error_and_retry(monkeypatch, tmp_path, stage):
    app = setup(monkeypatch, tmp_path)

    def failed(*args, **kwargs):
        raise FlowError("Тестовая причина: нет ответа")

    target = "flow.ui.analyze" if stage == "source" else "flow.ui.compare_or_wait"
    from flow import ui

    success = ui.analyze if stage == "source" else ui.compare_or_wait
    with monkeypatch.context() as patcher:
        patcher.setattr(target, failed)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.click("#enqueue")
            await pilot.pause(0.3)
            assert "Тестовая причина" in str(app.query_one("#analysis-status", Static).render())
            assert not app.query_one("#enqueue", Button).disabled
            assert not Database().jobs()
            patcher.setattr(target, success)
            await pilot.click("#enqueue")
            await pilot.pause(0.3)
            assert len(source_jobs()) == 1


async def test_cancel_preparation_stops_before_queue(monkeypatch, tmp_path):
    app = setup(monkeypatch, tmp_path)

    def slow(source, *, cancel):
        while not cancel():
            time.sleep(0.02)
        raise Interrupted("Отменено")

    monkeypatch.setattr("flow.ui.analyze", slow)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.click("#enqueue")
        await pilot.pause(1.2)
        assert app.preparing
        assert "с" in str(app.query_one("#analysis-status", Static).render())
        await pilot.click("#stop-analysis")
        await pilot.pause(0.2)
        assert not app.preparing
        assert "отменена" in str(app.query_one("#analysis-status", Static).render())
        assert not Database().jobs()
        assert not app.query_one("#enqueue", Button).disabled
        assert not app.query_one("#stop-analysis", Button).display
        app.query_one("#destination", Input).value = str(tmp_path / "new")


async def test_one_click_local_upload_retains_size_before_worker_starts(monkeypatch, tmp_path):
    source = tmp_path / "own.mkv"
    source.write_bytes(b"own fixture" * 100)
    save_config({"destination": str(tmp_path / "destination")})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    app = FlowApp([str(source)], upload=True)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.click("#enqueue")
        await pilot.pause(0.4)
        job, = source_jobs()
        assert job["kind"] == "upload" and job["state"] == "queued"
        assert job["bytes_total"] == source.stat().st_size
        assert job["bytes_approx"] == 0
        assert job["meta"]["_size"]["approximate"] is False


def test_command_line_local_upload_retains_size_without_worker(tmp_path):
    from flow import cli

    source = tmp_path / "own.mkv"
    source.write_bytes(b"own fixture" * 100)
    args = cli.parser().parse_args(["--dest", str(tmp_path / "destination")])
    cli.enqueue([str(source)], args, upload=True)
    job, = Database().jobs()
    assert job["bytes_total"] == source.stat().st_size and job["bytes_approx"] == 0
