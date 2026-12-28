import time
import pytest
from textual.widgets import Select, Button, TabbedContent, Static
from flow.db import Database
from flow.config import config
from flow.history import history_window, observed_point, ceiling, trend_rate
from flow.history_view import HistoryGraph
from flow.ui import FlowApp, Details


def own(db, tmp_path):
    return db.add('direct', 'https://example.test/owned', 'Own synthetic file', str(tmp_path), config())


def sample(db, jid, at, speed, done=10):
    db.update(jid, progress_at=at, speed=speed, bytes_done=done, bytes_total=1000, progress=done / 1000)


def test_durable_samples_capture_old_worker_sql_without_interface_and_forget_cleans(tmp_path):
    db = Database();jid = own(db, tmp_path)
    db.update(jid, state='downloading')
    # An already running worker uses its old SQL, not a newly imported method.
    with db.connect() as c:
        c.execute('UPDATE jobs SET progress_at=?,speed=?,bytes_done=?,bytes_total=? WHERE id=?', (10.25, 12345.6789, 10, 1000, jid))
    db.update(jid, speed=0)  # no new timestamp: UI/state polling is not a sample
    other = Database()
    with other.connect() as c:
        rows = c.execute('SELECT * FROM transfer_samples WHERE job_id=?', (jid,)).fetchall()
        assert len(rows) == 1 and rows[0]['at'] == 10.25 and rows[0]['speed'] == 12345.6789
    db.update(jid, state='paused');db.control(jid, 'forget')
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM transfer_samples WHERE job_id=?', (jid,)).fetchone()[0] == 0


def test_windows_preserve_exact_peak_zero_and_real_hover_across_dense_columns(tmp_path):
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    for at, rate in [(1, 10), (100, 20), (101, 9000.125), (102, 0), (3700, 30)]:sample(db, jid, at, rate)
    with db.connect() as c:
        all_time = history_window(c, jid, 'downloading', None, 4)
        assert all_time['count'] == 5 and all_time['peak'] == 9000.125
        assert all_time['average'] == pytest.approx(9060.125 / 5)
        column = all_time['buckets'][0]
        assert column['low'] == 0 and column['high'] == 9000.125
        p = observed_point(c, jid, 'downloading', all_time, column['x'], 9000)
        assert p['at'] == 101 and p['speed'] == 9000.125
        assert history_window(c, jid, 'downloading', 60, 10)['count'] == 1
        assert history_window(c, jid, 'downloading', 600, 10)['count'] == 1
        assert history_window(c, jid, 'downloading', 3600, 10)['count'] == 4
        assert history_window(c, jid, 'uploading', None, 10) is None
        assert observed_point(c, jid, 'downloading', all_time, 2, 1) is None
    assert ceiling(9000.125) == 10000


def test_history_zoom_requeries_hidden_readings_and_stays_inside_period(tmp_path):
    db = Database()
    jid = own(db, tmp_path)
    db.update(jid, state="downloading")
    for at, speed in [(100, 10), (905, 80), (905.25, 30), (905.5, 20), (1000, 40)]:
        sample(db, jid, at, speed)
    with db.connect() as conn:
        def window(**kwargs):
            return history_window(conn, jid, "downloading", 600, 10, **kwargs)
        full = window()
        assert full["start"] == 400 and full["peak"] == 80
        assert full["buckets"][0]["count"] == 3
        selected = window(zoom=(905.1, 905.45))
        assert selected["zoomed"] and selected["count"] == 1
        assert selected["peak"] == selected["average"] == 30
        assert selected["plot_end"] == 905.45
        assert window(zoom=(100, 906)) == full
        assert window(zoom=(905.1, 905.45), live=True, now=1000) == full


def test_short_window_grows_from_left_and_phase_changes_pauses_are_not_faked(tmp_path):
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    sample(db, jid, 100, 10)
    sample(db, jid, 105, 20)
    db.update(jid, state='paused', speed=0, progress_at=200)
    with db.connect() as c:
        w = history_window(c, jid, 'downloading', 60, 60, now=300)
        assert w['start'] == 100 and w['plot_end'] == 160
        assert w['buckets'][-1]['x'] == 5 and w['count'] == 2
    db.update(jid, state='uploading', speed=0, progress_at=300)
    sample(db, jid, 301, 99)
    with db.connect() as c:
        assert history_window(c, jid, 'downloading', None, 50)['count'] == 2
        assert history_window(c, jid, 'uploading', None, 50)['count'] == 1


def test_long_views_fit_available_history_and_then_scroll(tmp_path):
    db = Database();jid = own(db, tmp_path);db.update(jid, state='uploading')
    for at in range(100, 401):sample(db, jid, at, 1000)
    with db.connect() as c:
        for seconds in (600, 3600, None):
            w = history_window(c, jid, 'uploading', seconds, 80, now=400, live=True)
            assert w['start'] == 100 and w['plot_end'] == 400
            assert w['buckets'][-1]['x'] == 79
        minute = history_window(c, jid, 'uploading', 60, 80, now=400, live=True)
        assert minute['start'] == 340 and minute['plot_end'] == 400
    sample(db, jid, 1000, 2000)
    with db.connect() as c:
        w = history_window(c, jid, 'uploading', 600, 80, now=1000, live=True)
        assert w['start'] == 400 and w['plot_end'] == 1000
        assert w['buckets'][-1]['x'] == 79


def test_long_trend_softens_dense_oscillation_without_changing_raw_extrema(tmp_path):
    db = Database();jid = own(db, tmp_path);db.update(jid, state='uploading')
    for at in range(120):sample(db, jid, at, 100 if at % 2 else 900)
    with db.connect() as c:
        w = history_window(c, jid, 'uploading', None, 8)
        rates = [trend_rate(w['buckets'], i) for i in range(len(w['buckets']))]
        assert max(rates) - min(rates) < 100
        assert w['peak'] == 900 and all(b['low'] == 100 for b in w['buckets'])
        b = w['buckets'][3]
        assert observed_point(c, jid, 'uploading', w, b['x'], 900)['speed'] == 900
        assert observed_point(c, jid, 'uploading', w, b['x'], 100)['speed'] == 100
        # Real changes in sustained speed survive averaging.
        for at in range(120, 240):sample(db, jid, at, 3000)
        w = history_window(c, jid, 'uploading', None, 8)
        assert trend_rate(w['buckets'], 6) == 3000


@pytest.mark.parametrize('size', [(120, 42), (80, 24), (64, 22)])
async def test_details_periods_hover_and_completed_history_work(monkeypatch, tmp_path, size):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    now = time.time()
    for offset, rate in [(1200, 10), (200, 50), (20, 1234567.125), (10, 500000)]:
        sample(db, jid, now - offset, rate)
    db.update(jid, state='done', finished=now)
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'history'
        await pilot.pause()
        await pilot.click('#history-details')
        await pilot.pause()
        assert isinstance(app.screen, Details)
        dialog = app.screen
        assert dialog.query_one('#close', Button).region.bottom <= size[1]
        graph = dialog.query_one('#detail-graph', HistoryGraph)
        assert graph.window['count'] == 4 and graph.window['peak'] == 1234567.125
        dialog.query_one('#detail-period', Select).value = '60'
        await pilot.pause()
        assert graph.window['count'] == 2
        dialog.query_one('#detail-period', Select).value = '600'
        await pilot.pause()
        assert graph.window['count'] == 3
        dialog.query_one('#detail-period', Select).value = '3600'
        await pilot.pause()
        assert graph.window['count'] == 4
        dialog.query_one('#detail-period', Select).value = 'all'
        await pilot.pause()
        b = max(graph.window['buckets'], key=lambda b: b['high'])
        graph.scroll_visible(animate=False)
        await pilot.pause()
        # Real mouse event in the graph, not a fabricated point in a mocked tooltip.
        y = min(2, graph.region.height - 1)
        await pilot.hover('#detail-graph', offset=(graph.AXIS + b['x'], y))
        await pilot.pause()
        assert graph.tooltip and '1234567.125' in str(graph.tooltip)
        assert 'Б/с' in str(graph.tooltip)
        await pilot.press('escape')
        assert not isinstance(app.screen, Details)


async def test_old_completed_job_never_invents_a_graph_and_live_dialog_refreshes(monkeypatch, tmp_path):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    db = Database();jid = own(db, tmp_path);db.update(jid, state='done')
    app = FlowApp()
    async with app.run_test() as pilot:
        app.push_screen(Details(db.get(jid)))
        await pilot.pause()
        graph = app.screen.query_one('#detail-graph', HistoryGraph)
        assert graph.window is None and 'невозможно' in graph.render().plain
        db.update(jid, state='downloading')
        sample(db, jid, time.time(), 100)
        await pilot.pause(1.2)
        assert graph.window['count'] == 1


def test_hover_does_not_borrow_next_columns_boundary_sample(tmp_path):
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    sample(db, jid, 100, 1)
    sample(db, jid, 110, 9999)
    with db.connect() as c:
        w = history_window(c, jid, 'downloading', 60, 6)
        assert observed_point(c, jid, 'downloading', w, 0, 9999)['speed'] == 1
        assert observed_point(c, jid, 'downloading', w, 1, 9999)['speed'] == 9999
        stale = history_window(c, jid, 'downloading', 60, 6, now=300, live=True)
        assert stale['count'] == 0


async def test_live_tooltip_survives_chart_refresh(monkeypatch, tmp_path):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    sample(db, jid, time.time(), 100)
    app = FlowApp()
    async with app.run_test() as pilot:
        app.push_screen(Details(db.get(jid)))
        await pilot.pause()
        graph = app.screen.query_one('#detail-graph', HistoryGraph)
        await pilot.hover('#detail-graph', offset=(graph.AXIS, 0))
        await pilot.pause()
        assert graph.tooltip
        await pilot.pause(1.2)
        assert graph.tooltip and '100.0' in str(graph.tooltip)


async def test_details_estimates_upload_eta_when_heartbeat_has_no_eta(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    db = Database();jid = own(db, tmp_path);db.update(jid, state='uploading')
    # There is no worker to renew this heartbeat during UI startup.
    at = time.time()
    clock = SimpleNamespace(time=lambda: at + 1)
    monkeypatch.setattr('flow.queue_stats.time', clock)
    sample(db, jid, at, 10, 100)
    app = FlowApp()
    async with app.run_test(size=(120, 42)) as pilot:
        app.push_screen(Details(db.get(jid)));await pilot.pause()
        info = str(app.screen.query_one('#detail-file', Static).render())
        assert 'Осталось: ≈ 1м30с' in info


async def test_current_speed_is_fresh_phase_specific_and_independent_of_period(monkeypatch, tmp_path):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    sample(db, jid, time.time() - 100, 99_000_000)
    sample(db, jid, time.time(), 2_000_000)
    app = FlowApp()
    async with app.run_test(size=(120, 42)) as pilot:
        app.push_screen(Details(db.get(jid)))
        await pilot.pause()
        dialog = app.screen
        def current():
            text = str(dialog.query_one('#detail-current-speed', Static).render())
            assert str(dialog.query_one('#detail-stats', Static).render()).startswith(text + '\n')
            return text
        assert current() == 'Сейчас: 2.0 МБ/с'
        graph = dialog.query_one('#detail-graph', HistoryGraph)
        assert 'Б/с' not in graph.render().plain
        assert dialog.query_one('#detail-current-speed').region.y > dialog.query_one('#detail-selectors').region.bottom
        dialog.query_one('#detail-period', Select).value = '60'
        await pilot.pause()
        assert current() == 'Сейчас: 2.0 МБ/с'
        sample(db, jid, time.time(), 0)
        dialog.refresh_details()
        assert current() == 'Сейчас: 0.0 Б/с'
        sample(db, jid, time.time() - 9, 2_000_000)
        dialog.refresh_details()
        assert 'нет свежего замера' in current()
        sample(db, jid, time.time(), 3_000_000)
        dialog.query_one('#detail-phase', Select).value = 'uploading'
        await pilot.pause()
        assert current() == 'Сейчас: —'
        dialog.query_one('#detail-phase', Select).value = 'downloading'
        await pilot.pause()
        assert current() == 'Сейчас: 3.0 МБ/с'
        for state in ('paused', 'done'):
            db.update(jid, state=state)
            dialog.refresh_details()
            assert current() == 'Сейчас: —'


def test_short_period_connects_normal_sample_spacing_but_never_fakes_gap_values(tmp_path):
    db = Database();jid = own(db, tmp_path);db.update(jid, state='downloading')
    sample(db, jid, 100, 10)
    sample(db, jid, 101, 30)
    sample(db, jid, 110, 90)
    with db.connect() as c:
        w = history_window(c, jid, 'downloading', 60, 120)
        point = observed_point(c, jid, 'downloading', w, 1, 20)
        assert point['nearby'] and point['at'] == 101 and point['speed'] == 30
        assert observed_point(c, jid, 'downloading', w, 10, 50) is None
