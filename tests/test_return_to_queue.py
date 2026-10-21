import pytest
from textual.widgets import Button, TabbedContent
from flow.config import config
from flow.db import Database
from flow.ui import FlowApp
from flow.queue_view import QueueTable


@pytest.mark.parametrize("manual", [False, True])
def test_return_to_queue_waits_for_active_and_preserves_progress(tmp_path, manual):
    db = Database()
    first, second = [db.add("torrent", "owned.torrent", "Owned", str(tmp_path), config()) for _ in range(2)]
    if manual:
        db.control(first, "resume")
    db.claim_next()
    db.update(first, state="uploading", bytes_done=75, bytes_total=100, progress=.75)
    db.control(second, "pause")
    db.update(second, bytes_done=20, bytes_total=100, progress=.2)
    before = db.get(first)
    db.control(second, "queue")
    queued = db.get(second)
    assert queued["state"] == "queued" and not queued["run_requested"]
    assert queued["bytes_done"] == 20 and queued["progress"] == .2
    assert {k: db.get(first)[k] for k in before if k != "run_requested"} == {
        k: before[k] for k in before if k != "run_requested"}
    assert db.claim_next() is None
    db.update(first, state="done")
    assert db.claim_next()["id"] == second


def test_queue_active_or_finished_cannot_stop_or_reset_other_jobs(tmp_path):
    db = Database()
    first, second = [db.add("video", "https://example.test/owned", "Owned", str(tmp_path), config()) for _ in range(2)]
    db.control(first, "resume")
    db.claim_next()
    before = db.get(first)
    db.control(first, "queue")
    assert db.get(first) == before
    db.update(second, state="done")
    db.control(second, "queue")
    assert db.get(first) == before and db.get(second)["state"] == "done"


@pytest.mark.parametrize("size", [(120, 40), (80, 24), (64, 22)])
async def test_queue_button_visible_clickable_and_does_not_start_parallel(monkeypatch, tmp_path, size):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    db = Database()
    first, second = [db.add("torrent", "owned.torrent", "Owned", str(tmp_path), config()) for _ in range(2)]
    db.control(first, "resume")
    db.claim_next()
    db.update(first, state="downloading", bytes_done=30, bytes_total=100)
    db.control(second, "pause")
    db.update(second, bytes_done=10, bytes_total=100)
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        table = app.query_one("#jobs", QueueTable)
        table.move_cursor(row=1)
        await pilot.pause()
        button = app.query_one("#queue-later", Button)
        assert not button.disabled and str(button.label) == "В очередь"
        assert button.region.x >= 0 and button.region.right <= size[0]
        assert button.region.bottom <= size[1]
        assert await pilot.click("#queue-later")
        await pilot.pause()
        assert db.get(second)["state"] == "queued" and db.get(second)["bytes_done"] == 10
        assert db.get(first)["state"] == "downloading" and db.get(first)["bytes_done"] == 30
        assert db.claim_next() is None
        assert button.disabled  # already in the automatic queue
        table.move_cursor(row=0)
        await pilot.pause()
        assert button.disabled  # never pause a running file by returning it
