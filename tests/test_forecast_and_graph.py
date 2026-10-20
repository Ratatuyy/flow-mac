import pytest

from flow.capacity import capacity_label, capacity_snapshot
from flow.queue_stats import group_totals, remaining_time
from flow.transfer_graph import TransferGraphs, line_chart


def video(jid, state, size=1000, **extra):
    return dict(id=jid, state=state, kind="video", bytes_total=size, bytes_done=0, meta={}, options={},
                dest="gdrive:own", group_id="own", created=0, **extra)


def events(*pairs):
    return [dict(at=at, state=state) for at, state in pairs]


def test_chart_starts_on_left_and_then_scrolls_without_stretching():
    first = line_chart([0, 1], 8, 2, 1)
    assert any(row[0] != " " for row in first)
    assert all(row[2:] == " " * 6 for row in first)
    values = [0, 1, 2, 3, 4, 5, 6]
    assert line_chart(values, 4, 3, 6) == line_chart(values[-4:], 4, 3, 6)


def test_peak_and_mean_describe_visible_curve_and_use_aligned_values():
    graphs = TransferGraphs()
    own = dict(id="own", state="uploading", speed=1000000, progress=0.5, progress_at=0)
    for now in range(50):
        graphs.sample([{**own, "speed": 9000000 if now == 0 else 1000000, "progress_at": now}], now)
    lines = graphs.lines(own, 40)
    assert "ПИК" in lines[0].plain and "СРЕДНЯЯ" in lines[0].plain
    assert "9,0" not in lines[1].plain  # The old peak has scrolled out of view.
    assert "1,0" in lines[1].plain and "МБ/с" in lines[2].plain


def test_forecast_adapts_to_recent_files_and_live_speed_without_changing_all_time_mean():
    jobs, history = [], {}
    for i, start in enumerate((0, 110, 220, 240, 260)):
        jobs.append(video(str(i), "done", finished=start + (100 if i < 2 else 14)))
        history[str(i)] = (events((start, "uploading"), (start + 100, "done")) if i < 2 else
                           events((start, "downloading"), (start + 2, "uploading"),
                                  (start + 12, "verifying"), (start + 14, "done")))
    current = video("current", "uploading", speed=200, progress_at=600)
    current["bytes_done"] = 100
    jobs.append(current)
    history["current"] = events((540, "uploading"))
    totals = group_totals(jobs, history, now=600)
    assert totals["eta"] == pytest.approx(900 / 170 + 2)
    assert totals["average"] < 30  # All-time mean still includes the old slow files.
    current["progress_at"] = 500
    assert remaining_time(jobs, history, 600) == pytest.approx(900 / 100 + 2)


def test_forecast_includes_future_download_and_upload_and_never_guesses_an_unknown_phase():
    first = video("first", "done", finished=17)
    second = video("second", "queued")
    history = {"first": events((0, "downloading"), (5, "processing"), (6, "uploading"),
                               (16, "verifying"), (17, "done"))}
    assert remaining_time([first, second], history, 20) == pytest.approx(5 + 1 + 10 + 1)
    assert remaining_time([second], {}, 20) is None
    second["state"] = "paused"
    assert remaining_time([first, second], history, 20) is None


def test_storage_is_not_replaced_with_macbook_free_space_when_disconnected(monkeypatch):
    from types import SimpleNamespace
    from flow import capacity
    monkeypatch.setattr(capacity.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=""))
    data = capacity_snapshot("/own/local")
    assert data["storage"] is None and data["storage_state"] == "disconnected"
    label = capacity_label(data, 0, 15, 120)
    assert "Storage не подключён" in label and "Simulator" not in label
    # Decimal gigabytes, not a relabelling of binary gigabytes.
    assert "MacBook 80 ГБ" in capacity_label({**data, "mac": 80000000000}, 0, 15, 120)
