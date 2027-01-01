"""Native progress ticks must not rebuild unrelated history or terminal graphs."""

import time

from flow.config import save_config
from flow.db import Database
from flow.menu_ui import Workspace


async def test_progress_refresh_keeps_history_cursor_chart_and_completed_siblings(tmp_path, monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    db = Database()

    def add(name):
        return db.add("http", "https://example.invalid/" + name, name, str(tmp_path), {"expected_bytes": 1000})

    old = add("old")
    db.update(old, state="done", finished=1)
    active, sibling = add("current"), add("sibling")
    db.update(sibling, state="done", finished=2, progress=1)
    db.update(active, state="downloading")
    db.update(active, speed=120, progress_at=time.time(), progress=.2, bytes_done=200)
    app = Workspace()
    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="queue"))
        await pilot.pause()
        history = app.query_one("#history-table")
        history.move_cursor(row=1)
        original = history.ordered_rows[1]
        events = Database.job_events
        reads = []

        def trace(self, ids):
            reads.append(set(ids))
            return events(self, ids)

        monkeypatch.setattr(Database, "job_events", trace)
        db.update(active, speed=240, progress_at=time.time(), progress=.5, bytes_done=500)
        app.refresh_queue()
        assert reads == [{active, sibling}]
        assert history.cursor_row == 1 and history.ordered_rows[1] is original
        assert not app.query_one("#jobs").inline_graphs
        fields = {field["key"]: field for field in app.view()["fields"]}
        assert fields["jobs"]["samples"]
        assert fields["jobs"]["transfers"][0]["fraction"] == .5
        assert fields["queue-totals"]["summary"]["ready"] == 1
        db.update(active, state="done", finished=3, progress=1)
        app.refresh_queue()
        assert app.query_one("#jobs").row_count == 0
        assert [r.key.value for r in history.ordered_rows] == [active, sibling, old]
        assert history.cursor_row == 2
        db.control(old, "forget")
        app.refresh_queue()
        assert [r.key.value for r in history.ordered_rows] == [active, sibling]
