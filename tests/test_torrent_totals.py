import pytest

from flow.queue_stats import display_group, group_totals
from flow.queue_view import QueueTotals, remaining_label
from test_queue_overview import job, timeline


def torrent(jid, state="downloading", size=1000, done=0, **extra):
    return job(jid, state, size, done, kind="torrent", **extra)


def test_single_torrent_counts_download_and_predicts_before_cloud_speed_known():
    own = torrent("own", done=400, speed=10, progress_at=40)
    events = {"own": timeline((0, "downloading"))}
    totals = group_totals([own], events, now=40)
    assert totals["received"] == 400 and totals["fraction"] == .4
    assert totals["delivered"] == 0 and totals["average"] == 10
    assert totals["eta"] == 60 and totals["eta_scope"] == "Скачать"
    assert totals["elapsed"] == 40 and totals["ready"] == 0


def test_cloud_upload_counts_destination_bytes_and_uses_live_upload_eta():
    own = torrent("own", "uploading", size=1000, done=250, speed=25, progress_at=20)
    events = {"own": timeline((0, "downloading"), (10, "uploading"))}
    totals = group_totals([own], events, now=20)
    assert totals["received"] == 250 and totals["fraction"] == .25
    assert totals["delivered"] == 250 and totals["cloud_total"] == 1000
    assert totals["average"] == 12.5 and totals["elapsed"] == 20
    assert totals["eta"] == 32 and totals["eta_scope"] == "До Диска"
    own.update(state="paused")
    events["own"].append({"at": 20, "state": "paused"})
    paused = group_totals([own], events, now=200)
    assert paused["received"] == 250 and paused["delivered"] == 250
    assert paused["eta"] is None and paused["elapsed"] == 20


def test_multiple_torrents_include_separate_additions_and_videos_but_exclude_history():
    old = torrent("old", "done", group_id="history")
    done = torrent("done", "done", size=500, group_id="current")
    active = torrent("active", done=250, group_id="current")
    queued = torrent("queued", "queued", size=2000, group_id="other")
    video = job("video", group_id="video")
    chosen = display_group([old, done, active, queued, video])
    assert chosen == [done, active, queued, video]
    events = {"active": timeline((10, "downloading"))}
    totals = group_totals(chosen, events, now=20)
    assert totals["count"] == 4 and totals["ready"] == 1
    assert totals["received"] == 500 and totals["total"] == 4500
    assert totals["delivered"] == 500


def test_completed_local_seed_counts_ready_even_when_seeding_paused():
    own = torrent("own", "paused", dest="/owned", meta={"torrent_download_complete": True})
    totals = group_totals([own], {"own": timeline((0, "downloading"), (10, "paused"))}, now=100)
    assert totals["ready"] == 1 and totals["eta"] == 0
    assert totals["fraction"] == 1 and totals["cloud_total"] == 0


@pytest.mark.parametrize("width", [64, 80, 120])
def test_torrent_footer_fits_and_displays_all_metrics(width):
    own = torrent("own", size=17 * 10**9, done=4 * 10**9, speed=10**6, progress_at=100)
    totals = group_totals([own], {"own": timeline((0, "downloading"))}, now=100)
    footer = QueueTotals()
    footer.set_totals(totals, width)
    lines = footer.render().plain.splitlines()
    assert len(lines) == 2 and all(len(line) <= width for line in lines)
    text = "\n".join(lines)
    assert "Средняя" in text and "Прошло" in text and "Скачать" in text
    assert "4.0ГБ / 17.0ГБ" in text
    assert "ТОРРЕНТЫ" not in text and "Средняя↓" not in text
    if width >= 114:
        from flow.queue_view import column_layout
        offset = 0
        columns = column_layout(width)[1]
        for index, label in ((2, "Готово"), (3, "Получено / всего"), (4, "Средняя"),
                             (5, "Скачать"), (6, "Прошло")):
            offset = sum(w + 2 for _, w in columns[:index]) + 1
            assert lines[0].index(label) == offset


def test_unknown_torrent_size_does_not_fake_cloud_percent_or_time():
    own = torrent("own", size=0, done=100)
    totals = group_totals([own], {}, now=100)
    assert totals["received"] == 100
    assert totals["eta"] is None and totals["fraction"] is None
    footer = QueueTotals()
    footer.set_totals(totals, 120)
    assert "—" in footer.render().plain and "0%" not in footer.render().plain


def test_duration_supports_days_and_empty():
    assert remaining_label(90061) == "1д01ч"
    assert remaining_label(3661) == "1ч01м"
    assert remaining_label(61) == "1м01с"
    assert remaining_label(None) == "—"



@pytest.mark.parametrize("size", [(120, 40), (80, 24), (64, 22)])
async def test_torrent_footer_stays_visible_for_individually_added_jobs(monkeypatch, size):
    import time
    from textual.widgets import TabbedContent
    from flow.config import config
    from flow.db import Database
    from flow.queue_view import QueueTable
    from flow.ui import FlowApp

    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    first = db.add("torrent", "owned-one.torrent", "Owned one", "gdrive:owned", config())
    db.add("torrent", "owned-two.torrent", "Owned two", "gdrive:owned", config(),
           {"torrent_total_bytes": 10000})
    db.update(first, state="downloading", bytes_total=10000, bytes_done=5000,
              progress=.5, speed=1000, progress_at=time.time())
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        footer = app.query_one("#queue-totals", QueueTotals)
        table = app.query_one("#jobs", QueueTable)
        assert footer.region.y >= table.region.bottom
        assert app.query_one("#pause").region.bottom <= size[1]
        assert footer.totals["count"] == 2
        text = footer.render().plain
        assert ("0 из 2 торрентов" in text if size[0] >= 114 else "ИТОГО 0/2" in text)
        assert "25%" in text
        assert "Прошло" in text and "Средняя" in text
        assert all(len(line) <= footer.content_size.width for line in text.splitlines())
