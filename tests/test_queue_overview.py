import time
from types import SimpleNamespace

import pytest
from textual.widgets import TabbedContent, Static

from flow.capacity import capacity_label, capacity_snapshot
from flow.config import GIB, config
from flow.db import Database
from flow.queue_stats import display_group, group_totals, work_elapsed
from flow.queue_view import QueueTable, QueueTotals
from flow.ui import FlowApp


def job(jid, state="queued", size=1000, done=0, **extra):
    return {"id": jid, "state": state, "bytes_total": size, "bytes_done": done, "bytes_approx": 0,
            "meta": {}, "options": {}, "dest": "gdrive:own", "group_id": "own-group", "created": 1,
            **extra}


def timeline(*entries):
    return [{"at": at, "state": state} for at, state in entries]


def test_group_progress_counts_destination_once_and_includes_finished_files():
    jobs = [job("first", "done"), job("second", "uploading", 2000, 100)]
    events = {"first": timeline((0, "downloading"), (5, "uploading"), (15, "verifying"), (16, "done")),
              "second": timeline((20, "downloading"), (25, "uploading"))}
    totals = group_totals(jobs, events, now=30)
    assert totals["received"] == 1100 and totals["total"] == 3000
    assert totals["ready"] == 1 and totals["count"] == 2
    assert totals["fraction"] == pytest.approx(1100 / 3000)
    assert totals["average"] == pytest.approx(1100 / 26)
    assert totals["elapsed"] == 26
    assert totals["eta"] == pytest.approx(20)  # 1900 bytes at 100 B/s, then verification.
    # Staging bytes have not arrived at the cloud destination yet.
    jobs[1].update(state="downloading", bytes_done=1500)
    assert group_totals(jobs, events, now=30)["received"] == 1000


def test_unknown_size_never_produces_false_percent_or_eta():
    totals = group_totals([job("first", "done"), job("unknown", size=0)], {}, now=30)
    assert totals["unknown"] == 1 and totals["total"] == 1000
    assert totals["fraction"] is totals["eta"] is None
    assert group_totals([], {}) is None


def test_average_excludes_pauses_and_uses_union_of_parallel_work():
    jobs = [job("a", "done", 100), job("b", "done", 100)]
    events = {"a": timeline((0, "uploading"), (10, "paused"), (30, "uploading"), (40, "done")),
              "b": timeline((5, "uploading"), (15, "done"))}
    totals = group_totals(jobs, events, now=50)
    assert totals["average"] == pytest.approx(200 / 25)
    assert totals["elapsed"] == 25
    assert work_elapsed([jobs[0]], events, now=90) == 20
    assert totals["fraction"] == 1 and totals["eta"] == 0


def test_group_does_not_mix_unrelated_history_and_retains_completed_summary():
    old = job("old", "done", group_id="old", created=0)
    first, second = job("first", "done"), job("second", "uploading")
    cancelled = job("cancelled", "cancelled")
    assert display_group([old, first, second, cancelled]) == [first, second]
    second["state"] = "done"
    assert display_group([old, first, second, cancelled]) == [first, second]


@pytest.mark.parametrize("width", [64, 80, 120])
def test_capacity_labels_keep_each_storage_and_never_duplicate_internal_disk(width):
    data = {"mac": 80 * 10**9, "storage": 240 * 10**9, "storage_state": "ready",
            "cloud": 1250 * 10**9, "cloud_state": "ready"}
    label = capacity_label(data, 12, 15, width)
    assert label.count("MacBook") == 1
    assert "Storage 240 ГБ" in label and "Google Диск 1250 ГБ" in label
    assert "ГиБ" not in label
    assert "Свободно" in label and all(len(line) <= width for line in label.splitlines())


def test_quota_failure_is_unavailable_instead_of_zero(monkeypatch):
    from flow import capacity
    monkeypatch.setattr(capacity.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=""))
    monkeypatch.setattr(capacity, "tool", lambda name: name)
    monkeypatch.setattr(capacity, "json_run", lambda *a, **kw: (_ for _ in ()).throw(ConnectionError()))
    data = capacity_snapshot("gdrive:own")
    assert data["cloud"] is None and data["cloud_state"] == "unavailable"
    assert "недоступно" in capacity_label(data, 1, 15, 100)


def test_only_network_storage_is_read_and_simulator_images_are_ignored(monkeypatch):
    from flow import capacity
    mounts = ("/dev/disk9 on /Library/Developer/CoreSimulator/Volumes/Fixture (apfs, read-only)\n"
              "//fixture@nas.test/Storage on /Volumes/Storage (smbfs, nodev)\n")
    reads = []

    def run(args, **kwargs):
        reads.append(args)
        return SimpleNamespace(stdout=mounts if args[0] == "/sbin/mount" else
                               "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                               "//fixture/Storage 900000000 100000000 800000000 12% /Volumes/Storage\n")

    monkeypatch.setattr(capacity.subprocess, "run", run)
    monkeypatch.setattr(capacity, "tool", lambda name: name)
    calls = []

    def quota(args, **kwargs):
        calls.append((args, kwargs))
        return {"total": 2000 * GIB, "used": 500 * GIB}

    monkeypatch.setattr(capacity, "json_run", quota)
    data = capacity_snapshot("gdrive:own")
    assert data["storage"] == 800000000 * 1024 and data["storage_state"] == "ready"
    assert [args[-1] for args in reads if args[0] == "/bin/df"] == ["/Volumes/Storage"]
    assert "Simulator" not in capacity_label(data, 1, 15, 120)
    assert data["cloud"] == 1500 * GIB
    assert len(calls) == 1 and calls[0][1]["timeout"] <= 15


@pytest.mark.parametrize("size", [(120, 40), (80, 24), (64, 22)])
async def test_full_width_graph_click_selects_file_and_footer_stays_below_list(monkeypatch, tmp_path, size):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.ui.capacity_snapshot", lambda *a: {
        "mac": 80 * GIB, "storage": 240 * GIB, "storage_state": "ready",
        "cloud": 1250 * GIB, "cloud_state": "ready"})
    db = Database()
    ids = [db.add("video", f"https://example.test/{n}", f"Own {n}", str(tmp_path), config(), group_id="own")
           for n in range(2)]
    db.update(ids[0], state="uploading", bytes_total=10000, bytes_done=5000, progress=0.5,
              speed=1000, progress_at=time.time())
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        table = app.query_one("#jobs", QueueTable)
        assert table.row_count == 2
        lines = table.inline_graphs[ids[0]]
        assert len(lines) == 3 and all("Прогресс" not in line.plain and "2 мин" not in line.plain for line in lines)
        assert len(lines[0].plain) > table.content_size.width / 2
        table.move_cursor(row=1)
        await pilot.pause()
        await pilot.click("#jobs", offset=(4, 2))
        await pilot.pause()
        assert app.selected_job()["id"] == ids[0]
        assert table.get_component_styles("datatable--cursor").background.a <= 0.15
        footer = app.query_one("#queue-totals", QueueTotals)
        assert footer.region.y >= table.region.bottom
        assert app.query_one("#pause").region.bottom <= size[1]
        assert "Средняя" in footer.render().plain and "Прошло" in footer.render().plain
        assert "Прошло" in [column.label.plain for column in table.columns.values()]
        assert table.get_row(ids[0])[-1] != "—"
        assert table.get_row(ids[1])[-1] == "—"
        assert "Google Диск" in str(app.query_one("#health", Static).render())


def test_elapsed_keeps_completed_phases_and_freezes_during_pause():
    own = job("own", "uploading")
    history = {"own": timeline((0, "queued"), (5, "downloading"), (15, "paused"),
                               (50, "uploading"))}
    assert work_elapsed([own], history, now=55) == 15
    history["own"].append({"at": 60, "state": "waiting_network"})
    assert work_elapsed([own], history, now=500) == 20
    assert work_elapsed([job("queued")], {}, now=500) is None
    history["own"] = timeline((10, "analyzing"))
    assert work_elapsed([own], history, now=10) == 0
