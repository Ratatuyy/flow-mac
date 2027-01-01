"""Exercise the native menu protocol against the real, isolated Flow controller."""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from flow import dialogs
from flow.config import config, save_config
from flow.db import Database
from flow.menu_ui import Workspace, queue_chart, queue_summary
from flow.ui_torrent import TorrentPicker
from flow.watch_view import WatchBrowser
from flow.worker import perform


@pytest.fixture
def app(monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: ["test-drive:"])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    return Workspace()


def find(view, key):
    return next(field for field in view["fields"] if field["key"] == key)


@pytest.mark.asyncio
async def test_pipe_only_presents_a_fully_mounted_dialog():
    """A partial Details frame used to shrink the native panel before it grew."""
    from types import SimpleNamespace
    from flow.menu_ui import serve

    page = SimpleNamespace(is_mounted=False)
    sent = []
    app = SimpleNamespace(is_running=True, visible_panel=True, screen=page, screen_stack=[page],
                          apply=lambda _: True, view=lambda: dict(complete=page.is_mounted),
                          pick_event=threading.Event(), exit=lambda: None)
    calls = iter([1, 2, None])

    async def read():
        seq = next(calls)
        if seq == 2:
            page.is_mounted = True
        return json.dumps(dict(seq=seq)).encode() if seq else b""

    await serve(app, SimpleNamespace(readline=read), sent.append)
    assert sent == [dict(complete=True, seq=2)]
    assert app.pick_event.is_set()


def request(view, key, op="press", value=None):
    return dict(op=op, value=value, id=find(view, key)["id"], screen=view["screen"],
                revision=view["revision"], choices=view["choices"])


async def act(app, pilot, key, op="press", value=None):
    assert app.apply(request(app.view(), key, op, value)), key
    if key in ("details", "history-details"):
        # Match serve(): Details joins the screen stack before its fields
        # are mounted. Read the same complete screen the native panel gets.
        from flow.ui import Details
        async with asyncio.timeout(4):
            while not isinstance(app.screen, Details) or not app.screen.is_mounted:
                await pilot.pause(.02)
    else:
        await pilot.pause(.12)
    return app.view()


async def tab(app, pilot, name):
    assert app.apply(dict(op="tab", value=name))
    await pilot.pause(.12)
    view = app.view()
    assert view["page"] == name and not view["modal"]
    return view


async def wait_for_fields(app, pilot, ready):
    # A native choice first sets the control value, then Textual delivers
    # Changed events to update dependent labels and visibility in later frames.
    async with asyncio.timeout(4):
        while True:
            page = app.view()
            if ready({field["key"]: field for field in page["fields"]}):
                return page
            await pilot.pause(.025)


async def open_sample_library(app, pilot, monkeypatch, sample):
    # TabbedContent.active changes before TabActivated populates WatchBrowser.
    # Read after our fixture supplied its data, even on a busy CI runner.
    ready = asyncio.Event()

    def activate(browser):
        sample(browser)
        ready.set()

    monkeypatch.setattr(WatchBrowser, "activate", activate)
    assert app.apply(dict(op="tab", value="library"))
    await asyncio.wait_for(ready.wait(), timeout=5)
    await pilot.pause()
    view = app.view()
    assert view["page"] == "library" and not view["modal"]
    return view


async def test_native_tab_wins_over_late_focus_and_audio_probe(app, tmp_path, monkeypatch):
    db = Database()
    for name, end in (("first", 20), ("second", 50), ("third", 30)):
        jid = db.add("http", "https://example.invalid/" + name, name, str(tmp_path), {})
        db.update(jid, state="done", finished=end)

    release = threading.Event()

    def probe(_):
        release.wait(5)
        raise ValueError("late audio result")

    monkeypatch.setattr("flow.ui.video_details", probe)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        await act(app, pilot, "sources", "edit", "https://example.invalid/video")
        pending = await act(app, pilot, "choose-audio-tracks")
        assert pending["loading"] == "audio"
        app.query_one("#sources").focus()
        try:
            await tab(app, pilot, "queue")
            history = await tab(app, pilot, "history")
            assert [r[0] for r in find(history, "history-table")["rows"]] == ["second", "third", "first"]
        finally:
            release.set()
        await pilot.pause(.2)
        result = app.view()
        assert result["page"] == "history" and not result["notice"] and not result["modal"]


async def test_file_drop_only_fills_current_add_form(app, tmp_path):
    docs = tmp_path / "Flow files"
    docs.mkdir()
    movie = tmp_path / "Clip.mp4"
    movie.write_bytes(b"test")
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        screen = app.view()["screen"]

        def drop(*files):
            return app.apply(dict(op="drop", screen=screen, value=list(files)))

        for bad in ("https://example.invalid/file", "relative", "/a\n/b", "/foo\0"):
            assert not drop(bad)
        assert drop(str(movie), str(docs))
        await pilot.pause(.15)
        view = app.view()
        assert find(view, "source-kind")["index"] == 2
        assert find(view, "sources")["value"] == f"{movie}\n{docs}"
        assert not find(view, "delete-original")["on"]
        await act(app, pilot, "delete-original", "check", True)
        assert drop(str(movie))
        await pilot.pause(.15)
        assert not find(app.view(), "delete-original")["on"]
        assert drop(str(tmp_path / "example.TORRENT"))
        await pilot.pause(.15)
        assert find(app.view(), "source-kind")["index"] == 1
        await tab(app, pilot, "queue")
        assert not drop(str(movie))
        assert not Database().jobs()


async def test_menu_history_has_only_recorded_phases_and_prefers_download(app, tmp_path):
    db = Database()
    job = db.add("http", "https://example.invalid/clip", "Clip", str(tmp_path), {})
    for phase, speed in [("downloading", 900), ("uploading", 400)]:
        db.update(job, state=phase)
        db.update(job, speed=speed, progress_at=time.time())
    db.update(job, state="done", finished=time.time())
    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "history")
        view = await act(app, pilot, "history-details")
        assert len(find(view, "detail-phase")["options"]) == 2
        assert find(view, "detail-graph")["style"] == "downloading"
        assert find(view, "detail-graph")["samples"][0]["value"] == 900
        view = await act(app, pilot, "detail-phase", "choose", 1)
        assert find(view, "detail-graph")["samples"][0]["value"] == 400
        view = await act(app, pilot, "detail-technical", "check", True)
        assert find(view, "detail-events")["rows"]
        assert "example.invalid" not in str(find(view, "detail-events"))
        await act(app, pilot, "close")
        with db.connect() as conn:
            conn.execute("DELETE FROM transfer_samples WHERE job_id=? AND phase='uploading'", (job,))
        view = await act(app, pilot, "history-details")
        assert not any(f["key"] == "detail-phase" for f in view["fields"])


async def test_history_graph_pages_gaps_and_zooms_real_readings(app, tmp_path):
    db = Database()
    job = db.add("http", "https://example.invalid/plot", "Plot", str(tmp_path), {})
    db.update(job, state="downloading")
    for at in (100, 108, 228, 232, 234):
        db.update(job, progress_at=at, speed=at)
    db.update(job, state="uploading")
    db.update(job, progress_at=240, speed=900)
    db.update(job, state="done", finished=250)

    def graph():
        return find(app.view(), "detail-graph")

    def navigate(action, **values):
        value = dict(source=graph()["viewport"]["source"], action=action, **values)
        return app.apply(request(app.view(), "detail-graph", "history-graph", value))

    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "history")
        await act(app, pilot, "history-details")
        assert navigate("zoom", start=227, end=233)
        assert [point["at"] for point in graph()["samples"]] == [228, 232]
        assert graph()["viewport"]["zoomed"] and graph()["span"] == 134
        assert not navigate("zoom", start=150, end=230)
        assert not navigate("zoom", start=232, end=229)
        assert not navigate("zoom", start=False, end=231)
        assert navigate("zoom", start=229, end=231)
        assert graph()["kind"] == "note" and graph()["viewport"]["zoomed"]
        assert navigate("reset")
        assert graph()["viewport"]["start"] == 100 and not graph()["viewport"]["zoomed"]

        await act(app, pilot, "detail-period", "choose", 0)
        assert graph()["viewport"]["pages"] == graph()["viewport"]["page"] == 3
        assert graph()["viewport"]["start"] == 174
        assert not navigate("zoom", start=228, end=232)
        assert navigate("older")
        assert graph()["kind"] == "note" and graph()["viewport"]["page"] == 2
        assert navigate("older")
        assert [point["at"] for point in graph()["samples"]] == [100, 108]
        assert navigate("older") and graph()["viewport"]["page"] == 1
        assert navigate("newer") and graph()["viewport"]["page"] == 2
        await act(app, pilot, "detail-phase", "choose", 1)
        assert graph()["viewport"]["pages"] == graph()["viewport"]["page"] == 1
        assert graph()["samples"][0]["value"] == 900
        await act(app, pilot, "detail-phase", "choose", 0)
        assert graph()["viewport"]["page"] == 3
        await act(app, pilot, "detail-period", "choose", 3)
        assert navigate("zoom", start=107, end=109)
        await act(app, pilot, "detail-period", "choose", 0)
        assert not graph()["viewport"]["zoomed"] and graph()["viewport"]["page"] == 3


async def test_deliberate_pause_has_no_error_banner_and_does_not_hide_a_real_error(app, tmp_path):
    db = Database()
    paused = db.add("http", "https://example.invalid/a", "Pause", str(tmp_path), {})
    db.update(paused, state="paused")
    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "queue")
        app.refresh_queue()
        assert not any(f["key"] == "queue-status" and f.get("text") for f in app.view()["fields"])
        assert not find(app.view(), "resume")["disabled"]
        failed = db.add("http", "https://example.invalid/b", "Broken", str(tmp_path), {})
        db.update(failed, state="error", error="test error")
        app.refresh_queue()
        banner = find(app.view(), "queue-status")["text"]
        assert "Broken" in banner and "Pause" not in banner


async def test_menu_local_file_to_history(app, tmp_path, monkeypatch):
    source = tmp_path / "A movie.txt"
    payload = b"local synthetic content" * 4096
    source.write_bytes(payload)
    dest = tmp_path / "output"
    dest.mkdir()
    monkeypatch.setattr(dialogs, "panel_picker", app.choose_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        await act(app, pilot, "source-kind", "choose", 2)
        await act(app, pilot, "native-file")
        assert app.picker and app.picker["kind"] == "file"
        assert not app.apply(dict(op="picked", id="old", value=""))
        assert app.apply(dict(op="picked", id=app.picker["id"], value=str(source)))
        await pilot.pause(.2)
        assert str(source) in find(app.view(), "sources")["value"]
        view = await act(app, pilot, "browse")
        assert view["modal"] == "DestinationPicker"
        assert not app.apply(dict(op="tab", value="queue"))
        await act(app, pilot, "destination-local")
        assert app.picker and app.picker["kind"] == "folder"
        assert app.apply(dict(op="picked", id=app.picker["id"], value=str(dest)))
        await pilot.pause(.2)
        await act(app, pilot, "analyze")
        await pilot.pause(.5)
        assert len(find(app.view(), "analysis")["rows"]) == 1
        assert not {"suggest-folder", "select-missing"}.intersection(f["key"] for f in app.view()["fields"])
        view = await act(app, pilot, "enqueue")
        assert view["page"] == "queue" and len(find(view, "jobs")["rows"]) == 1
        db = Database()
        job = db.claim()
        assert job["source"] == str(source) and job["dest"] == str(dest)
        await asyncio.to_thread(perform, job)
        assert db.get(job["id"])["state"] == "done"
        assert (dest / source.name).read_bytes() == source.read_bytes() == payload
        app.refresh_queue()
        assert find(app.view(), "jobs")["rows"] == []
        assert "queue-totals" not in {field["key"] for field in app.view()["fields"]}
        assert find(await tab(app, pilot, "history"), "history-table")["rows"][0][0] == source.name
        view = await act(app, pilot, "history-details")
        assert view["modal"] == "Details"
        status = find(view, "detail-status")
        assert status["progress"] == 1 and status["facts"]["percent"] == "100%"
        assert str(dest) in status["facts"]["destination"]
        await act(app, pilot, "close")
        assert not find(await tab(app, pilot, "new"), "sources")["value"]


async def test_menu_queue_totals_and_free_space_are_separate(app, tmp_path):
    db = Database()
    first = db.add("http", "https://example.invalid/one", "one", str(tmp_path), {})
    second = db.add("http", "https://example.invalid/two", "two", str(tmp_path), {})
    db.update(first, state="done", bytes_total=2_000_000_000)
    db.update(second, state="downloading", bytes_total=4_000_000_000, bytes_done=1_000_000_000)
    async with app.run_test(size=(140, 45)) as pilot:
        view = await tab(app, pilot, "queue")
        assert not {"health", "capacity"} & {f["key"] for f in view["fields"]}
        summary = find(view, "queue-totals")["summary"]
        assert (summary["ready"], summary["count"], summary["fraction"]) == (1, 2, .5)
        assert summary["amount"] == "3 ГБ / 6 ГБ"
        assert "1 ГБ / 4 ГБ" in [row[3] for row in find(view, "jobs")["rows"]]
        db.update(second, bytes_total=0, bytes_done=0)
        app.refresh_queue()
        assert "Размер уточняется" in [row[3] for row in find(app.view(), "jobs")["rows"]]
        settings = await tab(app, pilot, "settings")
        picker = find(settings, "prefs-picker")
        app.capacity_info = dict(mac=9_000_000_000, storage_label="SSD", storage_state="disconnected",
                                 cloud=50_000_000_000, cloud_state="ready", cloud_remote="gdrive-test:")
        settings = await act(app, pilot, "prefs-picker", "choose", picker["options"].index("Место на диске"))
        disks = dict(find(settings, "capacity")["rows"])
        assert disks["MacBook"].endswith("ГБ") and disks["SSD"] == "не подключён"
        assert disks["Google Диск"] == "50 ГБ"


def test_menu_partial_sizes_and_current_stage_eta(monkeypatch):
    from flow import i18n
    t = dict(fraction=None, ready=0, count=2, received=2_500_000_000, total=0, unknown=2,
             average=1_000_000, elapsed=90, eta=None, eta_scope="Осталось", target="На MacBook")
    info = queue_summary(t)
    assert info["fraction"] is None and info["amount"] == "2,5 ГБ / ≥ 2,5 ГБ"
    assert info["eta"] == "—" and info["elapsed"] == "1 мин 30 с"
    monkeypatch.setattr(i18n, "LANGUAGE", "en")
    info = queue_summary(dict(t, eta=3900, eta_scope="Encoding", target="Video versions",
                              unknown=0, total=10_000_000_000, approximate=True, fraction=.25))
    assert info["rate"] == "1 MB/s" and info["amount"] == "2.5 GB / ≈ 10 GB"
    assert info["scope"] == "Encoding" and info["eta"] == "≈ 1 h 5 min"


async def test_queue_plot_follows_active_job_until_manual_selection(app, tmp_path, monkeypatch):
    db = Database()
    one, two = [db.add("http", "https://example.invalid/" + name, name, str(tmp_path), {})
                for name in ("one", "two")]
    db.update(one, state="downloading", bytes_total=1000)
    now = time.time()
    for seconds, speed in [(3800, 800), (900, 300), (180, 200), (10, 100), (5, 70)]:
        db.update(one, progress_at=now - seconds, speed=speed)
    reads = []

    def read(jid, period):
        reads.append((jid, period))
        return queue_chart(jid, period)

    monkeypatch.setattr("flow.menu_ui.queue_chart", read)
    async with app.run_test(size=(140, 45)) as pilot:
        view = await tab(app, pilot, "queue")
        table = find(view, "jobs")
        assert reads[-1] == (one, None) and table["automatic"] and table["period"] == 60
        assert find(view, "jobs")["transfers"][0]["id"] == one
        for period, peak in [(60, 100), (600, 200), (3600, 300), (0, 800)]:
            view = await act(app, pilot, "jobs", "queue-plot", period)
            table = find(view, "jobs")
            assert reads[-1] == (one, period)
            assert table["period"] == period and not table["automatic"]
            assert table["span"] == pytest.approx(3795)
            assert max(s["value"] for s in table["samples"]) == peak
            assert table["style"] == "downloading"
            assert table["average"]
        for value in (False, -25, 9, "60"):
            assert not app.apply(request(view, "jobs", "queue-plot", value))
        old = request(view, "jobs", "queue-plot", 60)
        view = await act(app, pilot, "jobs", "choose", 1)
        assert "samples" not in find(view, "jobs")
        assert not app.apply(old)
        view = await act(app, pilot, "jobs", "queue-plot", 60)
        assert find(view, "jobs")["samples"] == []
        view = await act(app, pilot, "jobs", "queue-plot", -1)
        assert "period" not in find(view, "jobs")
        folded_reads = len(reads)
        assert "samples" not in find(app.view(), "jobs") and len(reads) == folded_reads
        assert db.get(two)["state"] == "queued"
        view = await act(app, pilot, "jobs", "queue-plot", -2)
        assert find(view, "jobs")["automatic"] and find(view, "jobs")["period"] == 0


def test_queue_auto_minute_uses_measured_phase_time(tmp_path):
    db = Database()
    jid = db.add("http", "https://example.invalid/test", "test", str(tmp_path), {})
    db.update(jid, state="downloading")
    start = time.time() - 61
    for offset in (0, 57, 59):
        db.update(jid, speed=100 + offset, progress_at=start + offset)
    short = queue_chart(jid, None)
    assert short["period"] == 0
    assert short["samples"][-1]["age"] == 0
    assert short["samples"] == queue_chart(jid, 0)["samples"]
    db.update(jid, speed=160, progress_at=start + 60)
    minute = queue_chart(jid, None)
    assert minute["period"] == 60 and minute["samples"][0]["at"] > start
    assert queue_chart(jid, 0)["samples"][0]["at"] == start
    db.update(jid, state="uploading")
    assert queue_chart(jid, None)["period"] == 0


def test_long_chart_smooths_only_drawing_without_losing_peak_or_pause(tmp_path):
    db = Database()
    jid = db.add("http", "https://example.invalid/one", "one", str(tmp_path), {})
    now = time.time()
    db.update(jid, state="done")
    with db.connect() as conn:
        conn.executemany("INSERT INTO transfer_samples(job_id,phase,at,speed,bytes_done,bytes_total,progress) "
                         "VALUES(?,'downloading',?,?,0,0,0)",
                         [(jid, now - i, 8000 if i == 15 else 100 * (i % 2)) for i in range(721) if not 200 < i < 380])
    chart = queue_chart(jid, 0)
    assert chart["span"] == 720
    assert max(chart["samples"], key=lambda s: s["value"])["at"] == now - 15
    assert max(s["value"] for s in chart["samples"]) == 8000
    assert max(s["value"] for s in chart["trend"]) < 2000
    assert not any(200 < now - s["at"] < 380 for s in chart["trend"])
    assert "trend" not in queue_chart(jid, 60)


def test_queue_plot_separates_transfer_phases_and_freezes_on_pause(tmp_path):
    db = Database()
    jid = db.add("http", "https://example.invalid/one", "one", str(tmp_path), {})
    now = time.time()
    db.update(jid, state="downloading")
    db.update(jid, speed=800, progress_at=now - 220)
    db.update(jid, state="uploading")
    assert queue_chart(jid, 60)["samples"] == []
    db.update(jid, speed=200, progress_at=now - 180)
    assert queue_chart(jid, 60)["samples"] == []
    db.update(jid, state="paused")
    chart = queue_chart(jid, 60)
    assert chart["style"] == "uploading"
    assert [s["value"] for s in chart["samples"]] == [200]
    assert chart["samples"][0]["clock"] == time.strftime("%H:%M:%S", time.localtime(now - 180))
    with db.connect() as conn:
        for phase in ("processing", "encoding"):
            conn.execute("INSERT INTO transfer_samples(job_id,phase,at,speed,bytes_done,bytes_total,progress) "
                         "VALUES(?,?,?,?,0,0,0)", (jid, phase, now, 1.5))
    assert queue_chart(jid, 60)["style"] == "encoding"


async def test_menu_stale_or_hidden_controls_and_confirmation(app, tmp_path):
    db = Database()
    jobs = []
    for name in ["one", "two"]:
        jid = db.add("http", "https://example.invalid/" + name, name, str(tmp_path), {})
        db.update(jid, state="paused")
        jobs.append(jid)
    async with app.run_test(size=(140, 45)) as pilot:
        view = await tab(app, pilot, "queue")
        stale = request(view, "remove")
        assert not app.apply(request(view, "pause"))
        view = await act(app, pilot, "jobs", "choose", 1)
        assert not app.apply(stale)
        assert not app.apply(dict(op="press", id="__import__", revision=view["revision"], screen=view["screen"]))
        view = await act(app, pilot, "remove")
        assert view["modal"] == "Confirm"
        confirm = request(view, "yes")
        assert "two" in str(view["fields"])
        await act(app, pilot, "no")
        assert not app.apply(confirm)
        assert not any(db.job_control(j) for j in jobs)
        assert app.apply(dict(op="visible", value=False))
        assert not app.apply(request(app.view(), "resume"))
    assert all(db.get(j)["state"] == "paused" for j in jobs)


async def test_menu_sources_versions_and_torrent_selection(app, tmp_path):
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        view = app.view()
        assert len(find(view, "source-kind")["options"]) == 4
        facts = find(view, "save-heading")["facts"]
        assert "MKV" in facts["video"] and facts["versions"] == "Оригинал"
        await act(app, pilot, "download-options", "check", True)
        await act(app, pilot, "quality", "choose", 1)
        await act(app, pilot, "container", "choose", 1)
        folded = await act(app, pilot, "download-options", "check", False)
        assert find(folded, "save-heading")["facts"]["video"] == "4K · MP4"
        link = "https://example.invalid/foo?secret=1"
        await act(app, pilot, "sources", "edit", link)
        await tab(app, pilot, "history")
        assert find(await tab(app, pilot, "new"), "sources")["value"] == link
        view = await act(app, pilot, "viewing-options", "check", True)
        assert len([f for f in view["fields"] if f["kind"] == "version"]) == 5
        assert find(view, "variant-dest-original")["on"] and not find(view, "variant-dest-high")["on"]
        assert not app.apply(request(view, "variant-dest-original", "check", False))
        await act(app, pilot, "variant-dest-high", "check", True)
        await act(app, pilot, "variant-dest-original", "check", False)
        assert not app.apply(request(app.view(), "variant-dest-high", "check", False))
        await act(app, pilot, "variant-dest-original", "check", True)
        assert app.version_plan()["high"] == ["destination"]
        view = await act(app, pilot, "variant-local-qhd", "check", True)
        assert find(view, "variants-local-dir")
        summary = find(view, "save-heading")["facts"]["versions"]
        assert "Оригинал + ≤4K" in summary and "Mac · 2K" in summary
        view = await act(app, pilot, "source-kind", "choose", 3)
        assert "cloud-source-name" not in {field["key"] for field in view["fields"]}
        assert find(view, "cloud-source-picker") and all(f["key"] != "sources" for f in view["fields"])
        await act(app, pilot, "source-kind", "choose", 1)
        info = {"name": "Linux", "files": [{"name": "file.iso", "length": 42}, {"name": "readme", "length": 31}]}
        app.push_screen(TorrentPicker(info, str(tmp_path)))
        await pilot.pause(.2)
        assert find(app.view(), "tp-files")["rows"][0][0] == "✓"
        assert "tp-hint" not in {f["key"] for f in app.view()["fields"]}
        view = await act(app, pilot, "tp-files", "choose", 0)
        assert find(view, "tp-files")["rows"][0][0] == "—"
        view = await act(app, pilot, "tp-none")
        assert find(view, "tp-accept")["disabled"]
        await act(app, pilot, "tp-cancel")
        assert not Database().jobs()


async def test_menu_watch_preferences_and_help(app, monkeypatch):
    def sample(browser):
        entry = dict(Name="Nature.mp4", Path="Nature.mp4", IsDir=False, Size=5000,
                     Info={"width": 3840, "height": 2160, "duration": 120})
        browser.show_folder(dict(root="drive:", path="", entries=[entry], positions={}), browser.generation)

    async with app.run_test(size=(140, 45)) as pilot:
        view = await open_sample_library(app, pilot, monkeypatch, sample)
        assert "4K" in find(view, "watch-files")["rows"][0][0]
        row = find(view, "watch-files")["media"][0]
        assert row["name"] == "Nature" and "4K" in row["caption"] and "2:00" in row["caption"]
        view = await act(app, pilot, "watch-files", "choose", 0)
        assert view["modal"] == "WatchActions"
        for key in ("play-iina", "play-web", "download-video", "prepare-video"):
            assert find(view, key)
        await act(app, pilot, "watch-dismiss")
        await tab(app, pilot, "settings")
        prefs = await act(app, pilot, "prefs-picker", "choose", 1)
        assert find(prefs, "setting-parallelism")["facts"]["preference"]
        await act(app, pilot, "setting-parallelism", "edit", "3")
        await act(app, pilot, "save-settings")
        assert config()["parallelism"] == 3
        await tab(app, pilot, "help")
        view = await act(app, pilot, "help-search", "edit", "IINA")
        assert any(f["kind"] == "fold" for f in view["fields"])
        await act(app, pilot, "help-more")
        view = await act(app, pilot, "help-detailed")
        assert any(f["kind"] == "manual" and len(f["text"]) > 2000 for f in view["fields"])


async def test_video_inspection_exposes_compression_without_raw_formats(app, tmp_path):
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        app.results = [dict(group=0, kind="video", state="new", selected=True,
                            item=dict(title="Clip", webpage_url="https://example.invalid/clip"))]
        app.analysis_destination = str(tmp_path)
        app.fill_analysis()
        app.query_one("#selection").collapsed = False
        await pilot.pause()
        result = app.view()
        assert find(result, "formats")["kind"] == "versions-shortcut"
        assert not {"select-missing", "suggest-folder", "analysis-status"}.intersection(
            f["key"] for f in result["fields"])
        view = await act(app, pilot, "viewing-options", "check", True)
        assert find(view, "viewing-options")["on"]
        assert find(view, "variant-dest-original")["on"]


@pytest.mark.parametrize("prepare", [False, True])
def test_controller_private_stdio_quits_on_eof(tmp_path, monkeypatch, prepare):
    monkeypatch.setenv("HOME", str(tmp_path))
    save_config({"check_updates": False})
    db = Database()
    db.set_setting("language", "en")
    command = [sys.executable, "-m", "flow.menu_ui"]
    if prepare:
        command.append("--prepare")
    result = subprocess.run(command, text=True, capture_output=True,
                            timeout=24, env={**os.environ, "RCLONE_CONFIG": str(tmp_path / "empty")},
                            input=json.dumps({"seq": 1, "op": "visible", "value": True}) + "\n" +
                            json.dumps({"seq": 2, "op": "tab", "value": "new"}) + "\n")
    assert result.returncode == 0, result.stderr[-300:]
    view = json.loads(result.stdout.splitlines()[-1])
    assert view["seq"] == 2 and view["page"] == "new"
    assert "Download" in find(view, "enqueue")["text"].title()
    assert not db.jobs()


async def test_menu_theme_preview_discard_save_and_external_changes(app):
    from flow.appearance import PALETTES
    from flow.menubar import snapshot

    db = Database()
    async with app.run_test(size=(140, 45)) as pilot:
        settings = await tab(app, pilot, "settings")
        assert settings["theme"] == snapshot(db)["theme"]
        assert settings["theme"]["followsSystem"]
        for name, palette in PALETTES.items():
            preview = await act(app, pilot, "palette-" + name)
            assert find(settings, "palette-" + name)["palette"] == preview["theme"]
            assert preview["theme"] == dict(accentHex=palette.primary, foregroundHex=palette.foreground,
                                            backgroundHex=palette.background, surfaceHex=palette.surface,
                                            dark=palette.dark, followsSystem=name == "flow-dark")
            assert find(preview, "palette-" + name)["on"]
        assert snapshot(db)["theme"] == settings["theme"]  # preview does not save
        save_config({"theme": "flow-iris"})
        app.refresh_queue()
        assert app.view()["theme"] == preview["theme"]  # do not replace the preview
        restored = await act(app, pilot, "prefs-undo")
        assert restored["theme"] == snapshot(db)["theme"] and find(restored, "palette-flow-iris")["on"]
        await act(app, pilot, "palette-flow-fjord")
        saved = await act(app, pilot, "save-settings")
        assert config()["theme"] == "flow-fjord" and snapshot(db)["theme"] == saved["theme"]
        save_config({"theme": "flow-light"})
        app.save_settings()  # a concurrent save before refresh should not restore the old palette
        assert config()["theme"] == "flow-light"
        app.refresh_queue()
        assert app.view()["theme"] == snapshot(db)["theme"] and find(app.view(), "palette-flow-light")["on"]


@pytest.mark.parametrize("finish", [False, True])
async def test_menu_setup_steps_and_rejected_stale_step(app, monkeypatch, finish):
    from flow import setup_view
    original = config()
    monkeypatch.setattr(setup_view, "check_tools", lambda: dict.fromkeys(["brew", *setup_view.PACKAGES], "ok"))
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    async with app.run_test(size=(140, 45)) as pilot:
        async def step(index):
            # Wait for the requested page, not a fixed delay on a busy runner.
            async with asyncio.timeout(4):
                while True:
                    current = app.view()
                    if any(f["key"] == "setup-step" and f["index"] == index for f in current["fields"]):
                        return current
                    await pilot.pause(.02)

        await tab(app, pilot, "settings")
        assert app.apply(request(app.view(), "setup-open"))
        view = await step(0)
        assert view["modal"] == "QuickSetup"
        initial = request(view, "setup-next")
        assert app.apply(initial)
        assert not app.apply(initial)  # second press while the first event is still queued
        view = await step(1)
        assert not app.apply(initial)
        assert find(view, "setup-folder")
        back = request(view, "setup-back")
        assert app.apply(back) and not app.apply(back)
        view = await step(0)
        for target in (1, 2):
            assert app.apply(request(view, "setup-next"))
            view = await step(target)
        assert find(view, "setup-login")
        assert app.apply(request(view, "setup-next"))
        view = await step(3)
        assert find(view, "setup-result")
        hint = find(view, "setup-next-steps")["text"]
        assert "?" in hint and "F1" not in hint
        assert app.apply(request(view, "setup-next" if finish else "setup-cancel"))
        async with asyncio.timeout(4):
            while app.view()["modal"]:
                await pilot.pause(.02)
        assert Database().setting("setup_done", False) is finish
        assert config() == original
        assert any(f["key"] == "setup-open" for f in app.view()["fields"]) is not finish
        assert find(app.view(), "prefs-language")
        assert find(await tab(app, pilot, "help"), "help-setup")
    # An unrelated saved config would also suppress first run.
    with Database().connect() as conn:
        conn.execute("DELETE FROM settings WHERE key='config'")
    assert not setup_view.first_run()


async def test_drive_folder_spinner_order_and_source_identity(app, monkeypatch):
    ready = threading.Event()
    loaded = threading.Event()
    rows = [dict(Name=n, Path=n, IsDir=not n.endswith("mp4"), Size=100)
            for n in ["Season 12", "1.mp4", "season 2", "10.mp4", "2.mp4"]]

    def listing(_):
        ready.wait(6)
        loaded.set()
        return rows

    monkeypatch.setattr("flow.cloud_picker.listing", listing)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        await act(app, pilot, "source-kind", "choose", 3)
        waiting = await act(app, pilot, "cloud-source-picker")
        ready.set()
        assert waiting["loading"] == "folder"
        assert await asyncio.to_thread(loaded.wait, 2)
        await pilot.pause(.2)
        assert not app.view()["loading"]
        assert [item["Name"] for item in app.screen.entries] == ["season 2", "Season 12", "1.mp4", "2.mp4", "10.mp4"]
        view = await act(app, pilot, "directories", "choose", 3)
        assert find(view, "cloud-source-name")["text"] == "2.mp4"


async def test_directory_snapshot_waits_for_every_row_label():
    from textual.app import App
    from textual.widgets import Label, ListItem, ListView
    from flow.menu_ui import rows

    app = App()
    async with app.run_test():
        view = ListView()
        await app.screen.mount(view)
        first, second = ListItem(Label("first")), ListItem(Label("second"))
        await view.extend([first])
        mounting = view.extend([second])
        # The child is registered synchronously, its label is composed later.
        assert len(view.children) == 2 and not second.is_mounted
        assert rows(view) == []
        await mounting
        assert rows(view) == [(id(first), ["first"]), (id(second), ["second"])]


async def test_menu_choose_drive_item_and_add_to_local_queue(app, tmp_path, monkeypatch):
    from flow.cloud_picker import CloudSourcePicker

    sample = dict(Name="Demo.mp4", Path="Demo.mp4", Size=3000000, IsDir=False)
    monkeypatch.setattr("flow.cloud_picker.listing", lambda _: [sample])
    monkeypatch.setattr("flow.ui.remotes", lambda: ["gdrive:"])
    monkeypatch.setattr("flow.ui.choose_folder", lambda *_: str(tmp_path))
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        await act(app, pilot, "source-kind", "choose", 3)
        await act(app, pilot, "cloud-source-picker")
        async with asyncio.timeout(4):
            while not isinstance(app.screen, CloudSourcePicker) or not app.screen.is_mounted:
                await pilot.pause(.025)
        await wait_for_fields(app, pilot, lambda fields: fields.get("directories", {}).get("rows"))
        view = await act(app, pilot, "directories", "choose", 0)
        assert "Demo.mp4" in find(view, "cloud-source-name")["text"]
        assert find(view, "cloud-source-name")["style"] == "file"
        await act(app, pilot, "browse")
        await act(app, pilot, "destination-local")
        await pilot.pause(.2)
        await act(app, pilot, "enqueue")
        await pilot.pause(.35)
        assert app.view()["page"] == "queue"
        job, = Database().jobs()
        assert job["source"] == "gdrive:Demo.mp4" and job["kind"] == "cloud"
        assert job["dest"] == str(tmp_path)


def test_playback_hover_uses_local_time_instead_of_system_uptime(monkeypatch):
    from types import SimpleNamespace
    from flow import menu_ui
    from flow.history_view import clock

    monkeypatch.setattr(menu_ui, "time", SimpleNamespace(time=lambda: 900000000, monotonic=lambda: 100))
    graph = menu_ui.chart(SimpleNamespace(points=[(98, 1300000), (100, 2500000)]))
    assert [s["clock"] for s in graph["samples"]] == [clock(899999998), clock(900000000)]
    assert [s["value"] for s in graph["samples"]] == [1300000, 2500000]


async def test_menu_switches_player_without_stale_data_or_exposing_hidden_progress(app, monkeypatch):
    def sample(browser):
        entry = dict(Name="One.mp4", Path="One.mp4", IsDir=False, Size=10_000_000, Info={"duration": 100})
        browser.show_folder(dict(root="drive:", path="", entries=[entry], positions={"One.mp4": 25}), browser.generation)
        browser.show_totals(dict(state="ready", bytes=50_000_000), browser.generation)

    opens = []
    def reading(self, route, **params):
        assert route == "/api/playback-status" and params["path"] == "One.mp4"
        at = time.monotonic()
        width = 1920 if params.get("player") == "browser" else 3840
        return dict(player=dict(position=25, reserve=80, fresh=True, width=width, height=1080),
                    transfer=dict(speed=3_000_000, source="cloud", samples=[[at-2, 1_000_000], [at, 3_000_000]]))

    monkeypatch.setattr(WatchBrowser, "request", reading)
    monkeypatch.setattr(WatchBrowser, "open_video", lambda self, path, **kw: opens.append(kw["web"]))
    save_config({"watch_show_progress": False, "watch_root": "drive:"})
    async with app.run_test(size=(140, 45)) as pilot:
        view = await open_sample_library(app, pilot, monkeypatch, sample)
        assert find(view, "watch-status")["facts"]["size"] == "50 МБ"
        assert not find(view, "watch-files")["media"][0]["position"]
        view = await act(app, pilot, "watch-files", "choose", 0)
        assert not find(view, "watch-item")["media"][0]["position"]
        for key, quality in [("play-iina", "4K"), ("play-web", "Full HD")]:
            await act(app, pilot, key)
            for _ in range(30):
                status = find(app.view(), "playback-status")
                if status["facts"].get("quality") == quality:
                    break
                await pilot.pause(.05)
            assert status["facts"]["quality"] == quality
            assert status["facts"]["reserve"] == "1:20" and "time" not in status["facts"]
            assert status["samples"][-1]["value"] == 3_000_000
        assert opens == [False, True]
        app.screen.show_playback({"player": {"fresh": False}})
        assert not find(app.view(), "playback-status").get("samples")
        await act(app, pilot, "watch-dismiss")


async def test_torrent_picker_appends_only_after_confirmation(app, tmp_path, monkeypatch):
    files = [tmp_path / f"Example {i}.torrent" for i in range(3)]
    for path in files:
        path.write_bytes(b"dummy")
    paths = list(map(str, files))
    inspected = []

    def inspect(path, **kwargs):
        inspected.append(path)
        return len(inspected), dict(name=path.split("/")[-1], files=[dict(name="test", length=120)], totalSize=120)

    monkeypatch.setattr("flow.torrent.inspect", inspect)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        original = "https://example.invalid/demo"
        # Both edits can arrive before TextArea.Changed. Don't let delayed
        # URL inference switch the explicit choice back to Link.
        assert app.apply(request(app.view(), "sources", "edit", original))
        assert app.apply(request(app.view(), "source-kind", "choose", 1))
        await wait_for_fields(app, pilot, lambda fields: "native-file" in fields)
        for result in ([], paths[:2]):
            view = await act(app, pilot, "native-file")
            assert view["picker"]["kind"] == "torrent"
            assert app.apply(dict(op="picked", id=view["picker"]["id"], value=result))
            await pilot.pause(.1)
            assert find(app.view(), "sources")["value"] == ("\n".join(result) if result else original)
        assert app.apply(dict(op="drop", screen=app.view()["screen"], value=paths[1:]))
        await pilot.pause(.1)
        assert find(app.view(), "sources")["value"].splitlines() == paths
        assert find(app.view(), "source-kind")["index"] == 1
        assert not inspected and not Database().jobs()
        await act(app, pilot, "analyze")
        async with asyncio.timeout(5):
            while len(app.results) != 3:
                await pilot.pause(.04)
        assert inspected == paths
        assert len(find(app.view(), "analysis")["rows"]) == 3
        assert not Database().jobs()


async def test_menu_inspect_one_and_keep_unsubmitted_sources(app, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "start_worker", lambda: None)
    links = ["https://example.invalid/a.mp4", "https://example.invalid/b.mp4"]
    draft = "\n".join(links)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        view = await act(app, pilot, "sources", "edit", draft)
        assert not app.apply(request(view, "sources", "inspect-one", dict(index=0, draft="stale")))
        await act(app, pilot, "sources", "inspect-one", dict(index=1, draft=draft))
        async with asyncio.timeout(5):
            while not app.results:
                await pilot.pause(.04)
        assert [r["group"] for r in app.results] == links[1:]
        assert not Database().jobs()
        await act(app, pilot, "enqueue")
        async with asyncio.timeout(5):
            while app.view()["page"] != "queue":
                await pilot.pause(.04)
        assert [j["source"] for j in Database().jobs()] == links[1:]
        assert find(await tab(app, pilot, "new"), "sources")["value"] == links[0]


async def test_menu_draft_limits_and_youtube_advice(app, tmp_path, monkeypatch):
    from flow.safety import FlowError
    attempts = []

    def denied(url, **kw):
        attempts.append(url)
        raise FlowError("ERROR: [youtube] Sign in to confirm you’re not a bot https://example.invalid/secret")

    monkeypatch.setattr("flow.ui.analyze", denied)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        link = "https://youtu.be/example_123?si=private"
        await act(app, pilot, "sources", "edit", link)
        for too_much in ("я" * 17000, "\n".join([link] * 101)):
            view = await act(app, pilot, "sources", "edit", too_much)
            assert find(view, "sources")["value"] == link and view["warning"]
        await act(app, pilot, "analyze")
        async with asyncio.timeout(5):
            while app.preparing:
                await pilot.pause(.04)
        facts = find(app.view(), "analysis-status")["facts"]
        assert facts["action"] == "tools" and "YouTube" in facts["title"]
        assert facts["youtubeID"] == "example_123" and "private" not in str(facts)
        assert "cookies" in facts["steps"] and "secret" not in str(facts)
        assert attempts == [link]
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await pilot.pause(.2)
        view = await act(app, pilot, "setting-cookie_file", "cookies-picker")
        assert view["picker"]["kind"] == "cookies"
        example = str(tmp_path / "test-cookies.txt")
        assert app.apply(dict(op="picked", id=view["picker"]["id"], value=example))
        assert find(app.view(), "setting-cookie_file")["value"] == example
        assert config()["cookie_file"] != example  # Explicit Save is required.
        assert find(await tab(app, pilot, "new"), "sources")["value"] == link
        view = await act(app, pilot, "sources", "edit", "")
        assert all("steps" not in f.get("facts", {}) for f in view["fields"])
        app.notify("Connection reset by peer", severity="error")
        app.expiry = 0
        assert app.view()["problem"]["steps"]
        assert app.apply(dict(op="dismiss-error"))
        assert not app.view()["problem"]


async def test_permanent_hide_requires_confirmation_and_can_be_undone(app, monkeypatch, tmp_path):
    from flow import menubar

    monkeypatch.setattr(menubar, "CLOSED", tmp_path / "closed")
    shown = []
    monkeypatch.setattr(menubar, "start_if_enabled", lambda: shown.append(True))
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="system"))
        await pilot.pause(.2)
        key = "setting-menu_bar"
        await act(app, pilot, "setting-background", "check", True)
        for decision in ("no", "yes"):
            await act(app, pilot, key, "check", False)
            prompt = await act(app, pilot, "save-settings")
            assert prompt["modal"] == "Confirm" and "menubar on" in json.dumps(prompt)
            assert config()["menu_bar"] and not config()["background"]
            view = await act(app, pilot, decision)
            assert not view["modal"] and find(view, key)["on"] == (decision == "no")
            assert config()["menu_bar"] == (decision == "no")
            assert find(view, "setting-background")["on"]
        assert config()["background"] and not shown
        menubar.CLOSED.touch()
        await act(app, pilot, key, "check", True)
        await act(app, pilot, "save-settings")
        assert config()["menu_bar"] and shown == [True] and not menubar.CLOSED.exists()


async def test_safari_access_requires_explicit_save_and_can_be_revoked(app):
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await pilot.pause(.2)
        key = "setting-youtube_safari"
        assert not find(app.view(), key)["on"]
        assert "без входа" in find(app.view(), "youtube-note")["text"]
        assert not any(f["key"] in {"youtube-safari-note", "prefs-access"} for f in app.view()["fields"])
        await act(app, pilot, key, "check", True)
        assert "Safari" in find(app.view(), "youtube-safari-note")["text"]
        assert config()["youtube_safari"] is False
        await act(app, pilot, "save-settings")
        assert config()["youtube_safari"] is True
        await act(app, pilot, key, "check", False)
        assert not any(f["key"] == "prefs-access" for f in app.view()["fields"])
        await act(app, pilot, "save-settings")
        assert config()["youtube_safari"] is False


async def test_menu_retries_once_on_interrupted_metadata(app, monkeypatch):
    from flow.safety import FlowError
    attempts = []

    def flaky(url, **kw):
        attempts.append(url)
        if len(attempts) == 1:
            raise FlowError("Connection reset by peer")
        return dict(kind="direct", items=[dict(title="Test", webpage_url=url)])

    monkeypatch.setattr("flow.ui.analyze", flaky)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        url = "https://example.invalid/video.mp4"
        await act(app, pilot, "sources", "edit", url)
        await act(app, pilot, "analyze")
        async with asyncio.timeout(5):
            while not app.results:
                await pilot.pause(.05)
        assert attempts == [url, url] and not Database().jobs()


def test_menu_source_advice_redacts_secrets_and_classifies_retries(monkeypatch):
    from flow import i18n
    from flow.source_issues import explain, temporary_failure

    monkeypatch.setattr(i18n, "LANGUAGE", "en")
    assert "YouTube" in explain("[youtube] Sign in to confirm you're not a bot")["title"]
    assert not temporary_failure("Sign in to confirm you're not a bot. Connection reset")
    assert not temporary_failure("HTTP Error 429")
    assert temporary_failure("HTTP Error 503")
    assert "private123" not in explain("Failure https://example.invalid/private123 token=private123")["steps"]


async def test_menu_failed_job_has_recovery_advice(app, tmp_path, monkeypatch):
    from flow import youtube_profile
    calls = []
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(youtube_profile, "open_signin", lambda **kw: calls.append(kw))
    db = Database()
    job = db.add("video", "https://www.youtube.com/watch?v=example_123&list=private", "Sample", str(tmp_path), {})
    db.update(job, state="error", error="[youtube] Sign in to confirm you're not a bot")
    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "queue")
        app.refresh_queue()
        problem = find(app.view(), "jobs")["transfers"][0]["problem"]
        assert problem["action"] == "tools" and problem["youtubeID"] == "example_123"
        assert "private" not in str(problem)
        assert problem["chromeAction"] == "signin" and not calls
        current = app.view()
        challenge = dict(op="tab", value="settings", id="youtube-challenge:example_123",
                         screen=current["screen"], revision=current["revision"])
        assert not app.apply(challenge | {"revision": "stale"})
        assert not app.apply(challenge | {"id": "youtube-challenge:untrusted01"})
        assert not calls and app.apply(challenge)
        assert calls == [{"video_id": "example_123"}]
        assert not config()["youtube_chrome_flow"] and db.get(job)["state"] == "error"
        assert not app.apply(challenge)


async def test_chrome_recovery_from_add_then_switch_account(app, monkeypatch):
    from flow import youtube_profile
    from flow.safety import FlowError
    calls = []
    link = "https://youtu.be/example_123?si=private"

    def denied(*args, **kwargs):
        raise FlowError("ERROR: [youtube] Sign in to confirm your age")

    monkeypatch.setattr("flow.ui.analyze", denied)
    monkeypatch.setattr(youtube_profile, "chrome", lambda: None)
    monkeypatch.setattr(youtube_profile, "open_signin", lambda **kw: calls.append(kw))
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        await act(app, pilot, "sources", "edit", link)
        await act(app, pilot, "analyze")
        async with asyncio.timeout(5):
            while app.preparing:
                await pilot.pause(.04)
        current = app.view()
        assert find(current, "analysis-status")["facts"]["chromeAction"] == "install"
        request = dict(op="tab", value="settings", id="youtube-login:example_123",
                       screen=current["screen"], revision=current["revision"])
        assert not app.apply(request | {"id": "youtube-challenge:example_123"})
        assert not calls and app.apply(request)
        await pilot.pause()
        assert calls == [{}] and not find(app.view(), "setting-youtube_chrome_flow")["on"]
        assert "Установите Chrome" in find(app.view(), "prefs-error")["text"]
        assert not any(f["key"] == "youtube-account" for f in app.view()["fields"])
        monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
        await act(app, pilot, "youtube-login")
        assert not config()["youtube_chrome_flow"]
        await act(app, pilot, "save-settings")
        assert config()["youtube_chrome_flow"]
        view = await act(app, pilot, "youtube-account")
        assert calls == [{}, {}, {"change_account": True}]
        note = find(view, "youtube-session-note")["text"]
        assert "Выберите аккаунт Google" in note and "выйдите" not in note
        assert not find(view, "youtube-check")["disabled"]
        assert find(await tab(app, pilot, "new"), "sources")["value"] == link


def test_menu_verification_link_ignores_error_urls_and_foreign_hosts():
    from flow.source_issues import explain

    failure = "[youtube] Sign in to confirm you’re not a bot https://youtu.be/untrusted01"
    for url in ("https://youtu.be.invalid/example_123", "https://youtube.com@evil.invalid/watch?v=example_123",
                "https://[bad", "https://youtu.be/invalid", "https://youtube.com/watch?v=example%26bad", ""):
        assert "youtubeID" not in explain(failure, url)
    source = "https://m.youtube.com/shorts/example_123?si=private"
    assert explain(failure, source)["youtubeID"] == "example_123"
    assert "youtubeID" not in explain("Connection reset", source)


async def test_menu_verification_link_matches_failed_source_in_batch(app, monkeypatch):
    from flow.safety import FlowError

    def analyze(url, **kwargs):
        if url.endswith("example_123"):
            raise FlowError("[youtube] Sign in to confirm you’re not a bot")
        return {"kind": "video", "items": [{"webpage_url": url, "title": "First"}]}

    monkeypatch.setattr("flow.ui.analyze", analyze)
    monkeypatch.setattr("flow.ui.compare_or_wait", lambda *a, **kw: [])
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        await act(app, pilot, "sources", "edit", "https://youtu.be/first_12345\nhttps://youtu.be/example_123")
        await act(app, pilot, "analyze")
        async with asyncio.timeout(5):
            while app.preparing:
                await pilot.pause(.04)
        assert find(app.view(), "analysis-status")["facts"]["youtubeID"] == "example_123"
        assert not Database().jobs()


async def test_menu_sign_in_explicit_save_and_video_updates(app, monkeypatch):
    from flow import video_tools as vt, youtube_profile
    from flow.update_view import VideoUpdater
    calls = []
    item = vt.Program("deno", "1.0", "2.0", True)
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(youtube_profile, "open_signin", lambda: calls.append("login"))
    monkeypatch.setattr(vt, "inspect", lambda refresh=False: [item])
    monkeypatch.setattr(vt, "upgrade", lambda plan: calls.append(plan))
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await wait_for_fields(app, pilot, lambda fields: "setting-youtube_safari" in fields)
        await act(app, pilot, "setting-youtube_safari", "check", True)
        await wait_for_fields(app, pilot, lambda fields: "prefs-access" in fields)
        await act(app, pilot, "youtube-login")
        await wait_for_fields(app, pilot, lambda fields: "prefs-access" not in fields
                              and fields.get("setting-youtube_chrome_flow", {}).get("on"))
        assert not config()["youtube_chrome_flow"]
        assert not find(app.view(), "setting-youtube_safari")["on"]
        assert not any(f["key"] == "prefs-access" for f in app.view()["fields"])
        await act(app, pilot, "save-settings")
        assert config()["youtube_chrome_flow"] and not config()["youtube_safari"]
        assert app.apply(dict(op="tab", value="settings", id="updates"))
        await pilot.pause(.2)
        await act(app, pilot, "video-inspect")
        async with asyncio.timeout(4):
            while app.query_one(VideoUpdater).busy:
                await pilot.pause(.05)
        assert calls == ["login"]
        assert "2.0" in find(app.view(), "video-versions")["text"]
        await act(app, pilot, "video-upgrade")
        assert calls == ["login", [item]]


@pytest.mark.parametrize("select,finish", [(False, True), (True, False), (True, True)])
async def test_quick_setup_chrome_needs_both_consent_and_done(app, monkeypatch, select, finish):
    from flow import setup_view, youtube_profile
    calls = []
    save_config({"youtube_safari": True})
    monkeypatch.setattr(setup_view, "check_tools", lambda: dict.fromkeys(["brew", *setup_view.PACKAGES], "ok"))
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(youtube_profile, "open_signin", lambda: calls.append("login"))
    async with app.run_test(size=(140, 45)) as pilot:
        async def visible(key):
            # The fold state and its children arrive in separate UI frames.
            async with asyncio.timeout(5):
                while True:
                    view = app.view()
                    if any(field["key"] == key for field in view["fields"]):
                        return view
                    await pilot.pause(.03)

        await tab(app, pilot, "settings")
        initial = app.screen
        await act(app, pilot, "setup-open")
        await visible("setup-youtube")
        await act(app, pilot, "setup-youtube", "check", True)
        view = await visible("setup-youtube-login")
        assert not calls and not any(f["key"] == "setup-youtube-use" for f in view["fields"])
        await act(app, pilot, "setup-youtube-login")
        view = await visible("setup-youtube-use")
        assert calls == ["login"] and not find(view, "setup-youtube-use")["on"]
        assert "Safari" in find(view, "setup-youtube-use")["text"]
        if select:
            await act(app, pilot, "setup-youtube-use", "check", True)
        for step in range(1, 4):
            await act(app, pilot, "setup-next")
            async with asyncio.timeout(5):
                while app.screen.step != step:
                    await pilot.pause(.03)
        view = await visible("setup-result")
        assert ("Chrome" in find(view, "setup-result")["text"]) is select
        assert config()["youtube_safari"] and not config()["youtube_chrome_flow"]
        await act(app, pilot, "setup-next" if finish else "setup-cancel")
        async with asyncio.timeout(5):
            while app.screen is not initial:
                await pilot.pause(.03)
        assert config()["youtube_safari"] is not (select and finish)
        assert config()["youtube_chrome_flow"] is (select and finish)


async def test_menu_chrome_download_does_not_change_browser(app, monkeypatch):
    from flow import youtube_profile
    calls = []
    monkeypatch.setattr(youtube_profile, "chrome", lambda: None)
    monkeypatch.setattr(youtube_profile, "open_signin", lambda: calls.append("website"))
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await pilot.pause(.2)
        assert "Скачать Chrome" in find(app.view(), "youtube-login")["text"]
        await act(app, pilot, "setting-youtube_safari", "check", True)
        view = await act(app, pilot, "youtube-login")
        assert calls == ["website"]
        assert find(view, "setting-youtube_safari")["on"]
        assert not find(view, "setting-youtube_chrome_flow")["on"]
        assert "Установите Chrome" in find(view, "prefs-error")["text"]


async def test_youtube_check_requires_save_and_ignores_stale_result(app, monkeypatch):
    from flow import youtube_profile

    gate, entered = threading.Event(), threading.Event()
    calls = []

    def check(*, progress):
        calls.append(threading.get_ident())
        progress("queue")
        entered.set()
        gate.wait(5)
        return "YouTube доступен"

    monkeypatch.setattr(youtube_profile, "check_access", check)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await pilot.pause(.2)
        assert not calls and not find(app.view(), "youtube-check")["disabled"]
        assert "cookies" in find(app.view(), "youtube-check-note")["text"]
        view = await act(app, pilot, "setting-youtube_chrome_flow", "check", True)
        assert find(view, "youtube-check")["disabled"]
        assert "сохраните" in find(view, "youtube-check-result")["text"]
        view = await act(app, pilot, "save-settings")
        assert not calls and not find(view, "youtube-check")["disabled"]
        try:
            view = await act(app, pilot, "youtube-check")
            assert await asyncio.to_thread(entered.wait, 2)
            assert len(calls) == 1 and calls[0] != threading.get_ident()
            assert find(view, "youtube-check")["disabled"]
            assert "Проверяем" in find(view, "youtube-check-result")["text"]
            status = app.query_one("#youtube-check-result")
            assert status.check_state == "busy" and status.check_stage == "queue"
            assert find(app.view(), "youtube-check-result")["facts"] == {"checkState": "busy", "checkStage": "queue"}
            app.query_one("#youtube-check").press()
            await act(app, pilot, "setting-youtube_safari", "check", True)
            await act(app, pilot, "prefs-undo")
        finally:
            gate.set()
        async with asyncio.timeout(4):
            while find(app.view(), "youtube-check")["disabled"]:
                await pilot.pause(.03)
        assert len(calls) == 1 and "YouTube доступен" not in str(app.view())
        assert not status.check_state and not status.check_stage
        view = await act(app, pilot, "youtube-check")
        async with asyncio.timeout(4):
            while find(view, "youtube-check")["disabled"]:
                await pilot.pause(.03)
                view = app.view()
        assert len(calls) == 2 and find(view, "youtube-check-result")["text"] == "YouTube доступен"
        assert find(view, "youtube-check-result")["facts"]["checkState"] == "unconfirmed"


async def test_youtube_check_without_browser_reports_only_safe_errors(app, monkeypatch):
    from flow import youtube_profile
    from flow.safety import FlowError

    errors = [FlowError("Проверьте сеть. https://example.invalid/secret Cookie: secret"), OSError("secret")]

    def fail(*, progress):
        raise errors.pop(0)

    monkeypatch.setattr(youtube_profile, "check_access", fail)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await pilot.pause(.2)
        for expected in ("Проверьте сеть", "Не удалось проверить доступ"):
            await act(app, pilot, "youtube-check")
            async with asyncio.timeout(4):
                while find(app.view(), "youtube-check")["disabled"]:
                    await pilot.pause(.03)
            assert expected in find(app.view(), "youtube-check-result")["text"]
            assert app.query_one("#youtube-check-result").check_state == "error"
            assert "secret" not in str(app.view())
        assert not errors and not config()["youtube_safari"] and not config()["youtube_chrome_flow"]


async def test_size_failure_surfaces_in_menu_and_stays_out_of_media(app, tmp_path, monkeypatch):
    from flow.safety import FlowError

    def fail(*a, **kw):
        raise FlowError("signature extraction failed")

    monkeypatch.setattr("flow.ui.size_details", fail)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        item = dict(title="Clip", webpage_url="https://example.invalid/clip")
        app.results = [dict(group=0, kind="video", state="new", selected=True, item=item)]
        app.analysis_destination = str(tmp_path)
        app.fill_analysis()
        app.query_one("#selection").collapsed = False
        app.start_sizes()
        async with asyncio.timeout(4):
            while "_size" not in item:
                await pilot.pause(.05)
        assert "problem" not in item["_size"]
        assert find(app.view(), "analysis-status")["facts"]["action"] == "updates"


async def test_safari_permissions_menu_only_opens_explicit_actions(app, monkeypatch, tmp_path):
    from flow import mac_agent

    calls = []
    bundle = tmp_path / "Flow.app"
    monkeypatch.setattr(mac_agent, "installed_bundle", lambda **kw: bundle)
    monkeypatch.setattr(mac_agent, "reveal", calls.append)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        await pilot.pause(.2)
        await act(app, pilot, "setting-youtube_safari", "check", True)
        assert not find(app.view(), "prefs-access")["on"]
        await act(app, pilot, "prefs-access", "check", True)
        assert calls == []
        await act(app, pilot, "prefs-access-privacy")
        assert calls == [bundle]
        assert not config()["youtube_safari"]


@pytest.mark.asyncio
async def test_menu_update_action_downloads_once_and_exposes_progress(app, monkeypatch):
    from flow import updates
    from flow.db import Database
    from flow.installation import InstallError
    from threading import Event

    calls = []
    finish = Event()
    def apply(tag, report, *, image):
        calls.append((tag, image))
        report("Flow 9.0.0 · 42%")
        finish.wait(timeout=6)
        raise InstallError("Offline")

    monkeypatch.setattr(updates, "apply_release", apply)
    monkeypatch.setattr(updates, "frozen", lambda: True)
    updates.remember(Database(), "v9.0.0")
    async with app.run_test(size=(102, 44)) as pilot:
        await pilot.pause(.3)
        request = dict(op="tab", id="release", value="settings")
        assert app.apply(request)
        await pilot.pause(.5)
        try:
            assert not app.apply(request)
            assert calls == [("v9.0.0", True)]
            view = app.view()
            assert find(view, "install-heading")["text"] == "Устанавливаем обновление Flow 9.0.0"
            assert find(view, "install-progress")["progress"] == .42
            assert not {"install-no", "install-yes"}.intersection(f["key"] for f in view["fields"])
        finally:
            finish.set()
        await pilot.pause(.2)


async def test_menu_queue_clicks_stay_with_the_selected_job(app, tmp_path, monkeypatch):
    db = Database()
    monkeypatch.setattr(app, "start_worker", lambda: None)
    first, second, third = [db.add("video", "https://example.invalid/" + name, name, str(tmp_path), {})
                            for name in ("one", "two", "three")]
    db.update(first, state="downloading")
    db.update(second, state="paused")
    async with app.run_test(size=(140, 45)) as pilot:
        view = await tab(app, pilot, "queue")

        def choose(jid):
            view = app.view()
            rows = find(view, "jobs")["transfers"]
            index = next(i for i, row in enumerate(rows) if row["id"] == jid)
            assert app.apply(dict(request(view, "jobs", "choose", index), job=jid))
            assert app.selected_job()["id"] == jid

        stale = request(view, "pause")
        choose(second)
        assert not app.apply(stale)
        assert not app.apply(dict(request(app.view(), "resume"), job=first))
        assert app.apply(dict(request(app.view(), "resume"), job=second))
        choose(third)  # Same event loop tick, before a queued Button.Pressed could fire.
        await pilot.pause()
        assert db.get(second)["run_requested"] and not db.get(third)["run_requested"]
        assert db.get(first)["state"] == "downloading" and not db.job_control(first)
        choose(second)
        assert app.apply(dict(request(app.view(), "pause"), job=second))
        choose(first)
        assert db.get(second)["state"] == "paused" and not db.job_control(first)
        db.update(first, state="done", finished=time.time())
        db.update(third, state="downloading")
        app.refresh_queue()
        assert app.selected_job()["id"] == third
        choose(second)
        db.update(third, progress=.3)
        app.refresh_queue()
        assert app.selected_job()["id"] == second
        assert app.apply(dict(request(app.view(), "remove"), job=second))
        async with asyncio.timeout(4):
            while len(app.screen_stack) < 2 or not app.screen.is_mounted:
                await pilot.pause(.02)
        assert "two" in str(app.view()["fields"])
        await act(app, pilot, "yes")
        assert db.get(second)["state"] == "cancelled"
        assert db.get(first)["state"] == "done" and db.get(third)["state"] == "downloading"
        assert not db.job_control(third)


@pytest.mark.asyncio
async def test_settings_categories_keep_drafts_and_reject_late_save(app):
    from flow.settings_view import GROUPS

    original = config()
    async with app.run_test(size=(120, 45)) as pilot:
        look = await tab(app, pilot, "settings")
        assert find(look, "prefs-language")
        screens = set()
        for category in GROUPS:
            assert app.apply(dict(op="tab", value="settings", id=category))
            await pilot.pause(.04)
            view = app.view()
            assert find(view, "prefs-picker")["facts"]["section"] == category
            assert view["screen"] not in screens
            screens.add(view["screen"])
            if category != "look":
                assert not {"prefs-language", "setup-open"} & {f["key"] for f in view["fields"]}
            if category == "downloads":
                changed = await act(app, pilot, "setting-parallelism", "edit", "3")
                save = request(changed, "save-settings")
            if category == "video":
                assert not app.apply(save)
                assert not find(view, "prefs-undo")["disabled"]
                assert find(view, "setting-subtitles")["facts"]["preference"]
            if category == "space":
                assert find(view, "setting-min_free_gib")["value"] == "1,074"
                assert find(view, "setting-temp_limit_gib")["value"] == "2,147"
        assert config()["parallelism"] == original["parallelism"]
        await act(app, pilot, "save-settings")
        assert config()["parallelism"] == 3
        for key in ("min_free_gib", "temp_limit_gib"):
            assert config()[key] == original[key]


@pytest.mark.asyncio
async def test_recent_folder_is_one_picker_and_respects_local_only_source(app, tmp_path):
    local = str(tmp_path / "Film [2026]")
    cloud = "test-drive:Video"
    save_config(dict(favorites=[local, cloud], recent=[local]))
    async with app.run_test(size=(120, 45)) as pilot:
        view = await tab(app, pilot, "new")
        assert not any(f["key"] == "location-options" for f in view["fields"])
        picker = find(view, "favorite")
        assert picker["text"] == "Избранное и недавние папки"
        assert len(picker["options"]) == 2 and "Film [2026]" in picker["options"][0]
        await act(app, pilot, "favorite", "choose", 0)
        chosen = await wait_for_fields(app, pilot, lambda fields:
                                       "Film [2026]" in fields.get("destination-summary", {}).get("text", ""))
        assert app.query_one("#destination").value == local
        assert "Film [2026]" in find(chosen, "destination-summary")["text"]
        assert find(chosen, "favorite")["index"] == -1
        await act(app, pilot, "source-kind", "choose", 3)
        on_drive = await wait_for_fields(app, pilot, lambda fields:
                                         fields.get("favorite", {}).get("options") == picker["options"][:1])
        assert find(on_drive, "favorite")["options"] == picker["options"][:1]
        save_config(dict(favorites=[cloud], recent=[]))
        app.refresh_recent_destinations(local_only=True)
        assert not any(f["key"] == "favorite" for f in app.view()["fields"])


async def test_watch_sources_cache_search_and_file_actions(app, tmp_path, monkeypatch):
    from flow.watch_view import WatchDownload
    from flow.watch import watch_positions
    root = "test-drive:Media"
    save_config({"watch_root": root, "destination": str(tmp_path)})
    (tmp_path / "Local.mp4").write_bytes(b"test")
    monkeypatch.setattr("flow.watch_view.local_info", lambda root, entry: dict(duration=120))
    (tmp_path / "Hidden.mp4").symlink_to(tmp_path / "Local.mp4")
    custom = tmp_path / "Chosen"
    custom.mkdir()
    (custom / "Readme.txt").write_text("hello")
    folder = dict(Name="Season", Path="Season", IsDir=True, Size=0)
    archive = dict(Name="Notes.zip", Path="Notes.zip", IsDir=False, Size=15)
    def listing(path, count):
        return dict(root=root, path=path, positions={}, entries=[
            dict(archive, Name=f"{i}.zip", Path=f"{i}.zip") for i in range(count)])

    calls = []
    def drive(self, route, **params):
        if route == "/api/folder-size":
            return dict(state="ready", bytes=44)
        assert route == "/api/list"
        calls.append(params)
        return listing(params["path"], 11 if params["refresh"] == "1" else 10)

    def sample(browser):
        browser.show_folder(dict(root=root, path="", entries=[folder, archive], positions={}), browser.generation)

    monkeypatch.setattr(WatchBrowser, "request", drive)
    monkeypatch.setattr("flow.watch.start", lambda **kw: None)
    monkeypatch.setattr("flow.dialogs.choose_folder", lambda *a, **kw: str(custom))
    monkeypatch.setattr(app, "start_worker", lambda: None)
    async with app.run_test(size=(120, 45)) as pilot:
        first = await open_sample_library(app, pilot, monkeypatch, sample)
        browser = app.query_one(WatchBrowser)

        async def settle():
            async with asyncio.timeout(5):
                while browser.loading_folder:
                    await pilot.pause(.03)
            return app.view()

        assert find(first, "watch-search")
        await act(app, pilot, "watch-files", "choose", 0)
        small = await settle()
        assert browser.folder == "Season" and not any(f["key"] == "watch-search" for f in small["fields"])
        assert len(browser.entries) == 10
        await act(app, pilot, "watch-refresh")
        assert find(await settle(), "watch-search") and len(browser.entries) == 11
        assert calls[-1]["refresh"] == "1"
        await act(app, pilot, "watch-home")
        home = await settle()
        assert len(calls) == 2 and find(home, "watch-files")["media"][1]["kind"] == "file"
        assert not app.apply(request(first, "watch-files", "choose", 1))
        await act(app, pilot, "watch-refresh", "watch-source", "downloads")
        local = await settle()
        assert find(local, "watch-refresh")["facts"]["mode"] == "downloads"
        assert "Local.mp4" in [e["Name"] for e in browser.entries]
        assert "Hidden.mp4" not in [e["Name"] for e in browser.entries]
        index = next(i for i, row in enumerate(browser.shown) if row["Name"] == "Local.mp4")
        await act(app, pilot, "watch-files", "choose", index)
        async with asyncio.timeout(5):
            while find(app.view(), "watch-item")["media"][0]["duration"] != 120:
                await pilot.pause(.02)
        assert not any(f["key"] == "play-web" for f in app.view()["fields"])
        await act(app, pilot, "watch-dismiss")
        await act(app, pilot, "watch-refresh", "watch-source", "custom")
        assert find(await settle(), "watch-files")["media"][0]["name"] == "Readme.txt"
        dialog = await act(app, pilot, "watch-files", "choose", 0)
        assert find(dialog, "show-in-finder") and not any(f["key"] == "download-video" for f in dialog["fields"])
        await act(app, pilot, "watch-dismiss")
        watch_positions(root, "clip.mp4", 30)
        await act(app, pilot, "watch-refresh", "watch-source", "drive")
        await settle()
        assert browser.root == root == config()["watch_root"] and browser.positions == {"clip.mp4": 30}
        assert len(calls) == 2
        dialog = await act(app, pilot, "watch-files", "choose", 1)
        assert find(dialog, "download-video")
        assert {"play-iina", "play-web", "prepare-video"}.isdisjoint(f["key"] for f in dialog["fields"])
        await act(app, pilot, "download-video")
        async with asyncio.timeout(5):
            while not isinstance(app.screen, WatchDownload) or not app.screen.is_mounted:
                await pilot.pause(.03)
        await act(app, pilot, "download-confirm")
        job, = Database().jobs()
        assert job["source"] == root + "/Notes.zip" and job["dest"] == str(custom)
        assert not job["options"]["delete_original"] and not job["options"]["video_variants"]


async def test_watch_play_button_uses_selected_second_without_overwriting_resume(app, monkeypatch):
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit
    from flow.watch import watch_positions
    from flow.watch_view import WatchActions

    # The mock reports the same two readings on every poll. Keep its clock
    # fixed too: a slow runner can otherwise cross the 450 ms sampling interval
    # and append a third reading before we inspect the first frame. Leave the
    # event loop, UI timeouts and the real observation code running normally.
    instant = time.monotonic()
    monkeypatch.setattr("flow.watch_view.time", SimpleNamespace(monotonic=lambda: instant, sleep=time.sleep))
    root = "test-drive:Films"
    save_config({"watch_root": root})
    watch_positions(root, "Clip.mp4", 20)
    def sample(browser):
        entry = dict(Name="Clip.mp4", Path="Clip.mp4", IsDir=False, Size=1_000_000, Info={"duration": 120})
        browser.show_folder(dict(root=root, path="", entries=[entry], positions={"Clip.mp4": 20}), browser.generation)

    launches = []
    def mock_api(browser, route, **kw):
        if route == "/api/open-player":
            launches.append(kw["body"])
            return {}
        assert route == "/api/playback-status"
        return dict(player=dict(position=18, reserve=30, fresh=True, buffer_bytes=25000, stalls=2),
                    transfer=dict(speed=2, received=500_000, source="cloud", samples=[[1, 1], [2, 2]]))
    monkeypatch.setattr(WatchBrowser, "request", mock_api)
    monkeypatch.setattr("flow.watch.start", lambda **kw: None)
    monkeypatch.setattr("flow.watch_view.webbrowser.open",
                        lambda url, **kw: launches.append(parse_qs(urlsplit(url).query)))

    async def open_clip(pilot):
        # As in serve(), don't read a dialog while its controls are still
        # mounting. WatchActions restores the existing session in on_mount.
        assert app.apply(request(app.view(), "watch-files", "choose", 0))
        async with asyncio.timeout(5):
            while not isinstance(app.screen, WatchActions) or not app.screen.is_mounted:
                await pilot.pause(.02)
        return app.view()

    async with app.run_test(size=(120, 45)) as pilot:
        await open_sample_library(app, pilot, monkeypatch, sample)
        for player, at in (("play-iina", 0), ("play-web", 42)):
            view = await open_clip(pilot)
            item = find(view, "watch-item")["media"][0]
            assert item["duration"] == 120 and item["fraction"] == 20 / 120
            assert find(view, "watch-item")["facts"]["frameSource"] == "drive"
            for bad in (-1, 120, True, "10"):
                assert not app.apply(request(view, player, value=bad))
            await act(app, pilot, player, value=at)
            async with asyncio.timeout(5):
                while not app.screen.playback or len(launches) < (1 if at == 0 else 2):
                    await pilot.pause(.03)
            status = find(app.view(), "playback-status")
            assert status["buffered"] == .4 and status["progress"] == .15
            assert float(status["facts"]["duration"]) == 120
            assert status["facts"]["stalls"] == "2" and status["facts"]["received"].startswith("500")
            assert len(status["samples"]) == 2
            assert status["automatic"] and status["period"] == 0
            assert find(app.view(), "playback-status")["samples"] == status["samples"]
            for bad in (True, 600, 3600, -1, "0"):
                assert not app.apply(request(app.view(), "playback-status", "playback-plot", bad))
            view = await act(app, pilot, "playback-status", "playback-plot", 60)
            assert find(view, "playback-status")["period"] == 60
            await act(app, pilot, "watch-dismiss")
            # A second visit returns to the existing session. Once the player
            # has actually closed, the normal time chooser is available again.
            count = len(launches)
            view = await open_clip(pilot)
            assert find(view, "playback-status")["progress"] == .15
            assert find(view, "playback-status")["period"] == 60
            assert len(launches) == count
            browser = app.query_one(WatchBrowser)
            browser.receive_viewing(browser.viewing, dict(player=dict(state="inactive")))
            assert app.playing is None and not app.screen.monitoring
            await act(app, pilot, "watch-dismiss")
        assert launches[0]["start"] == 0 and launches[1]["start"] == ["42"]
        assert watch_positions(root) == {"Clip.mp4": 20}


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("during_mount", [False, True])
async def test_watch_resume_updates_immediately_behind_picker_and_hidden_panel(
        app, monkeypatch, tmp_path, local, during_mount):
    from flow.watch import watch_positions
    from flow.watch_view import Viewing, WatchActions

    root = str(tmp_path) if local else "test-drive:Films"
    rel = "Season/Clip.mp4"
    mode = "downloads" if local else "drive"
    if not local:
        save_config({"watch_root": root})

    def sample(browser):
        entry = dict(Name="Clip.mp4", Path="Clip.mp4", IsDir=False, Size=42, Info={})
        browser.show_folder(dict(root=root, path="Season", entries=[entry], positions={}), browser.generation, mode)

    # Drive and local player IPC report at different cadences. Feed the
    # controller directly, without granting it time for a periodic refresh.
    monkeypatch.setattr(WatchBrowser, "sample_viewing", lambda self: None)
    async with app.run_test(size=(140, 46)) as pilot:
        await open_sample_library(app, pilot, monkeypatch, sample)
        browser = app.query_one(WatchBrowser)
        session = browser.viewing = Viewing(root, browser.entries[0], local, False)
        watch_positions(root, rel, 30)
        browser.receive_viewing(session, dict(player=dict(fresh=True, position=30, duration=120)))
        row = find(app.view(), "watch-files")["media"][0]
        assert row["position"] == "0:30" and row["fraction"] == .25
        # A seek back to zero is a valid measurement. Stale samples cannot
        # restore an earlier playhead or replace the known duration.
        watch_positions(root, rel, 0)
        browser.receive_viewing(session, dict(player=dict(fresh=True, position=0)))
        browser.receive_viewing(session, dict(player=dict(fresh=False, position=60, duration=240)))
        row = find(app.view(), "watch-files")["media"][0]
        assert not row["position"] and row["fraction"] is None and row["duration"] == 120
        if during_mount:
            # push_screen immediately joins the stack, before the first
            # await gives the new screen a chance to mount its controls.
            assert browser.return_to_viewing(session.key)
            assert not app.screen.is_mounted
        else:
            assert app.apply(request(app.view(), "watch-files", "choose", 0))
            async with asyncio.timeout(5):
                while not isinstance(app.screen, WatchActions) or not app.screen.is_mounted:
                    await pilot.pause(.02)
        picker = app.screen
        assert app.screen.monitoring
        assert app.apply(dict(op="visible", value=False))
        watch_positions(root, rel, 60)
        browser.receive_viewing(session, dict(player=dict(fresh=True, position=60, paused=True)))
        assert browser.positions[rel] == 60
        # The final persisted seek can land after the most recent playback
        # snapshot. The very first visible frame must use the saved position.
        watch_positions(root, rel, 90)
        browser.receive_viewing(session, dict(player=dict(state="inactive")))
        assert app.apply(dict(op="visible", value=True))
        async with asyncio.timeout(5):
            while not picker.is_mounted:
                await pilot.pause(.02)
        assert app.screen is picker and picker.session is None
        item = find(app.view(), "watch-item")["media"][0]
        assert not app.screen.monitoring and item["fraction"] == .75 and item["position"] == "1:30"
        view = await act(app, pilot, "watch-dismiss")
        assert find(view, "watch-files")["media"][0] == item
        assert app.apply(dict(op="visible", value=False))
        watch_positions(root, rel, 15)
        assert app.apply(dict(op="visible", value=True))
        assert find(app.view(), "watch-files")["media"][0]["position"] == "0:15"


async def test_old_watch_service_requires_consent_only_for_timeline(app, monkeypatch):
    operations = []

    def sample(browser):
        movie = dict(Name="Film.mp4", Path="Film.mp4", Size=200, IsDir=False, Info={"duration": 180})
        browser.show_folder(dict(root="test-drive:", path="", entries=[movie], positions={}, player="IINA"),
                            browser.generation)

    def api(self, route, **kwargs):
        if route == "/api/open-player":
            operations.append(kwargs["body"]["start"])
        return {}

    monkeypatch.setattr(WatchBrowser, "request", api)
    monkeypatch.setattr("flow.services.stop_service", lambda name: operations.append(name) or True)
    monkeypatch.setattr("flow.watch.start", lambda **kw: operations.append("start"))
    async with app.run_test(size=(120, 45)) as pilot:
        await open_sample_library(app, pilot, monkeypatch, sample)
        await act(app, pilot, "watch-files", "choose", 0)
        for key in ("no", "yes"):
            view = await act(app, pilot, "play-iina", value=22)
            assert view["modal"] == "Confirm" and not operations
            await act(app, pilot, key)
        async with asyncio.timeout(4):
            while len(operations) < 3:
                await pilot.pause(.03)
        assert operations == ["watch", "start", 22]
        assert not app.query_one(WatchBrowser).legacy_server


async def test_return_to_local_viewing_from_another_root_or_tab_and_pause_when_hidden(app, monkeypatch, tmp_path):
    from flow.watch_view import Viewing
    from flow.menu_ui import viewing_indicator

    class SamplePlayer:
        closed = threading.Event()
        paused = False

        def playback_snapshot(self, root, rel):
            assert root == str(tmp_path) and rel == "Clip.mp4"
            return dict(fresh=True, position=15, duration=90, state="playing", paused=self.paused,
                        input_speed=0, sampled=time.monotonic(), dropped=4, decoder_dropped=1)

        def close(self):
            pass

    def sample(browser):
        entry = dict(Name="Clip.mp4", Path="Clip.mp4", IsDir=False, Size=5000, Info={"duration": 120})
        browser.show_folder(dict(root="drive:", path="", entries=[entry], positions={}), browser.generation)

    async with app.run_test(size=(140, 46)) as pilot:
        await open_sample_library(app, pilot, monkeypatch, sample)
        browser = app.query_one(WatchBrowser)
        browser.local_player = SamplePlayer()
        entry = dict(browser.entries[0], Info={"duration": 90})
        session = browser.viewing = Viewing(str(tmp_path), entry, True, False)
        browser.sample_viewing()
        async with asyncio.timeout(4):
            while not app.playing:
                await pilot.pause(.04)
        assert not app.playing["paused"] and app.playing["values"]["position"] == "0:15"
        assert "position" not in viewing_indicator(session, False)["values"]
        assert str(tmp_path) not in json.dumps(app.playing)
        # Same relative path on Drive must not attach to a file on this Mac.
        view = await act(app, pilot, "watch-files", "choose", 0)
        assert not app.screen.monitoring
        await act(app, pilot, "watch-dismiss")
        await tab(app, pilot, "history")
        assert app.apply(dict(op="visible", value=False))
        browser.local_player.paused = True
        async with asyncio.timeout(4):
            while not app.playing["paused"]:
                await pilot.pause(.05)
        assert app.apply(dict(op="visible", value=True))
        assert not app.apply(dict(op="return-viewing", value="old"))
        assert app.apply(dict(op="return-viewing", value=session.key))
        await pilot.pause(.25)
        view = app.view()
        assert find(view, "playback-status")["facts"]["dropped"] == "4"
        assert find(view, "watch-item")["facts"]["frameSource"] == "local"
        assert find(view, "playback-status")["facts"]["status"] == "Пауза"
        assert find(view, "playback-status")["paused"]
        assert not {f["key"] for f in view["fields"]} & {"play-web", "download-video", "show-in-finder"}
        assert not app.apply(dict(op="return-viewing", value=session.key))
        await act(app, pilot, "watch-dismiss")
        assert app.view()["page"] == "history"
        assert app.apply(dict(op="return-viewing", value=session.key))
        await pilot.pause(.25)
        assert not app.apply(dict(op="tab", value="settings", id="look", screen="stale"))
        assert app.apply(dict(op="tab", value="settings", id="look", screen=app.view()["screen"]))
        await pilot.pause(.25)
        assert app.view()["page"] == "settings" and not app.view()["modal"]
        browser.receive_viewing(session, dict(player=dict(state="inactive")))
        assert app.playing is None
        assert not app.apply(dict(op="return-viewing", value=session.key))
        await tab(app, pilot, "library")
        preview = await act(app, pilot, "watch-files", "choose", 0)
        assert not app.screen.monitoring
        assert app.apply(dict(op="tab", value="settings", id="downloads", screen=preview["screen"]))
        await pilot.pause(.2)
        assert find(app.view(), "prefs-picker")["facts"]["section"] == "downloads"


@pytest.mark.asyncio
async def test_update_can_be_postponed_during_protected_stage(app, monkeypatch, tmp_path):
    from flow import handoff, updates

    def apply(tag, report, *, image):
        with handoff.switch_window(tmp_path, "9.0.0", report):
            pytest.fail("Switched during a protected transfer")

    monkeypatch.setattr(updates, "apply_release", apply)
    monkeypatch.setattr(updates, "frozen", lambda: True)
    updates.remember(Database(), "v9.0.0")
    with handoff.QueueLease(tmp_path, threading.Event()) as worker:
        assert worker.ready()
        async with app.run_test(size=(102, 44)) as pilot:
            await pilot.pause(.3)
            assert app.apply(dict(op="tab", id="release", value="settings"))
            try:
                for _ in range(65):
                    await pilot.pause(.08)
                    if getattr(app.screen, "waiting", False):
                        break
                view = app.view()
                assert find(view, "install-progress").get("progress") is None
                assert find(view, "install-no")["text"] == "Позже"
                await act(app, pilot, "install-no")
                await pilot.pause(.3)
                assert not handoff.pending(tmp_path)
                assert app.view()["modal"] != "InstallDialog"
            finally:
                if hasattr(app.screen, "postponed"):
                    app.screen.postponed.set()


async def test_skip_menu_preview_and_exclusions(app, tmp_path, monkeypatch):
    from flow import skip, skip_view
    source = "https://youtu.be/ABCdef_0123"
    monkeypatch.setattr(skip, "fetch", lambda _: [dict(category="sponsor", actionType="skip", segment=[2, 5])])
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert not any(f["key"] == "skip-options" for f in app.view()["fields"])
        view = await act(app, pilot, "sources", "edit", source)
        assert find(view, "skip-options")["facts"]["mode"] == "Умный пропуск"
        await act(app, pilot, "skip-options", "check", True)
        view = await act(app, pilot, "skip-mode", "choose", 0)
        assert find(view, "skip-options")["facts"]["mode"] == "Оригинал"
        await act(app, pilot, "skip-mode", "choose", 1)
        view = await act(app, pilot, "skip-categories", "check", True)
        assert find(view, "skip-sponsor")["on"] and not find(view, "skip-selfpromo")["on"]
        app.results = [dict(group=0, kind="video", state="new", selected=True,
                            item=dict(title="Clip", webpage_url=source, duration=80))]
        app.analysis_destination = str(tmp_path)
        app.fill_analysis()
        app.query_one("#selection").collapsed = False
        await pilot.pause()
        await act(app, pilot, "skip-inspection", "check", True)
        await pilot.pause(.45)
        assert find(app.view(), "skip-summary")["rows"][0][3] == "0:03"
        await act(app, pilot, "skip-exclude", "choose", 0)
        panel = app.query_one(skip_view.Options)
        assert panel.options(source)["skip_excluded"] and not panel.options(source+"x").get("skip_excluded")
        assert find(app.view(), "skip-summary")["rows"][0][-1] == "off"
        await act(app, pilot, "skip-exclude", "choose", 0)
        # The same option is selected twice. Wait for the Select.Changed
        # handler to run even when the controller is under load.
        async with asyncio.timeout(4):
            while panel.options(source)["skip_excluded"]:
                await pilot.pause(.02)
        assert not panel.options(source)["skip_excluded"]
        assert find(app.view(), "skip-summary")["rows"][0][-1] != "off"
        await tab(app, pilot, "settings")
        assert app.apply(dict(op="tab", value="settings", id="skip"))
        await pilot.pause(.18)
        assert find(app.view(), "install-skip")


async def test_skip_history_original_only_requests_marks_on_expansion(app, tmp_path, monkeypatch):
    from flow import skip
    calls = []
    monkeypatch.setattr(skip, "fetch", lambda video: calls.append(video) or [
        dict(category="sponsor", actionType="skip", segment=[1, 3])])
    db = Database()
    jid = db.add("video", "https://youtu.be/ABCdef_0123", "Clip", str(tmp_path), {}, {"duration": 12})
    db.update(jid, state="done", finished=time.time())
    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "history")
        view = await act(app, pilot, "history-details")
        assert not calls and not find(view, "skip-detail")["on"]
        await act(app, pilot, "skip-detail", "check", True)
        await pilot.pause(.25)
        assert calls == ["ABCdef_0123"]
        assert find(app.view(), "skip-report")["facts"]["duration"] == "12.0"
        await act(app, pilot, "skip-detail", "check", False)
        await act(app, pilot, "close")


async def test_torrent_settings_apply_only_after_consent_and_check_only_on_request(app, monkeypatch):
    from flow import torrent
    from flow.safety import FlowError

    applied, checked = [], []
    monkeypatch.setattr(torrent, "apply_peer_mapping", applied.append)

    def check():
        checked.append(True)
        if len(checked) > 1:
            raise FlowError("offline")
        return "reachable"

    monkeypatch.setattr(torrent, "check_peer_port", check)
    async with app.run_test(size=(128, 45)) as pilot:
        await pilot.pause()
        assert app.apply(dict(op="tab", value="settings", id="torrents"))
        await pilot.pause()
        view = app.view()
        assert find(view, "prefs-picker")["facts"]["section"] == "torrents"
        key = "setting-torrent_port_mapping"
        rate = "setting-torrent_upload_kbps"
        assert not find(view, key)["on"]
        assert "IP" in find(view, "peer-port-notice")["text"]
        select = find(view, rate)
        assert select["options"][select["index"]] == "Без ограничений"
        await act(app, pilot, rate, "choose", select["options"].index("64 КБ/с"))
        for decision in ("no", "yes"):
            await act(app, pilot, key, "check", True)
            await act(app, pilot, "peer-port-check")
            assert not checked and not applied
            prompt = await act(app, pilot, "save-settings")
            assert prompt["modal"] == "Confirm" and "роутере" in json.dumps(prompt, ensure_ascii=False)
            assert config()["torrent_upload_kbps"] == 0 and not config()["torrent_port_mapping"]
            view = await act(app, pilot, decision)
            assert find(view, key)["on"] == (decision == "yes")
        assert applied == [True] and not checked
        assert config()["torrent_upload_kbps"] == 64 and config()["torrent_port_mapping"]
        for expected in ("reachable", "offline"):
            view = await act(app, pilot, "peer-port-check")
            assert find(view, "peer-port-result")["text"] == expected
            assert not find(view, "peer-port-check")["disabled"]
        await act(app, pilot, key, "check", False)
        await act(app, pilot, rate, "choose", 0)
        await act(app, pilot, "save-settings")
        assert applied == [True, False] and len(checked) == 2
        assert not config()["torrent_port_mapping"] and config()["torrent_upload_kbps"] == 0


@pytest.mark.parametrize("mode", ["drive", "downloads", "custom", "shared"])
async def test_watch_reopen_last_nested_folder_in_new_controller(app, tmp_path, monkeypatch, mode):
    from flow.watch_library import last_location, save_location
    from flow.watch_view import WatchBrowser
    home = tmp_path / 'test media'
    (home / 'season').mkdir(parents=True)
    (home / 'season' / 'sample.zip').touch()
    cloud = "demo:Library"
    shared = "flowshare-" + "a" * 32 + ":"
    save_config(dict(destination=str(home), watch_root=cloud))
    root = dict(drive=cloud, shared=shared).get(mode, str(home))
    calls = []

    def request_page(self, route, **params):
        calls.append((route, params))
        if route == "/health":
            return dict(shared=True)
        if route == "/api/folder-size":
            return dict(state="ready", bytes=9)
        assert route == "/api/list"
        assert params.get("share") == ("a" * 32 if mode == "shared" else None)
        return dict(root=root, path=params["path"], shared=mode == "shared", title="Folder", breadcrumb="Season 1",
                    entries=[dict(Name="sample.zip", Path="sample.zip", IsDir=False, Size=9)], positions={})

    monkeypatch.setattr("flow.dialogs.choose_folder", lambda *a, **kw: pytest.fail("unexpected prompt"))
    monkeypatch.setattr("flow.watch.start", lambda **kw: None)
    monkeypatch.setattr(WatchBrowser, "request", request_page)
    save_location(mode, root, "season")
    for current in (app, Workspace()):
        async with current.run_test(size=(120, 45)) as pilot:
            await tab(current, pilot, "library")
            browser = current.query_one(WatchBrowser)
            async with asyncio.timeout(6):
                while not browser.loaded:
                    await pilot.pause(.03)
            assert [e["Name"] for e in browser.entries] == ["sample.zip"]
            assert (browser.source_mode, browser.root, browser.folder) == (mode, root, "season")
            if mode == "shared":
                facts = find(current.view(), "watch-refresh")["facts"]
                assert facts["root"] == "Folder" and facts["folder"] == "Season 1"
                assert not any(f["key"] == "watch-tools" for f in current.view()["fields"])
            await tab(current, pilot, "new")
            await tab(current, pilot, "library")
            assert last_location() == (mode, root, "season")
    assert not calls if mode in ("downloads", "custom") else len([x for x in calls if x[0] == "/api/list"]) == 2


async def test_watch_link_restricted_file_and_private_retry(app, monkeypatch):
    from flow.safety import FlowError
    from flow.watch_library import last_location
    root = "flowshare-" + "b" * 32 + ":"
    url = "https://drive.google.com/open?id=item&resourcekey=private-example"
    visited = []

    def open_link(value, remote):
        assert remote == "demo:"
        if value != url:
            raise FlowError("No access")
        return root

    def request_page(self, route, **params):
        if route == "/health":
            return dict(shared=True)
        if route == "/api/folder-size":
            return dict(state="ready", bytes=0)
        assert route == "/api/list"
        if "share" not in params:
            return dict(root="demo:Library", path="", positions={}, entries=[])
        assert params["share"] == "b" * 32
        return dict(root=root, path="", shared=True, title="Preview.mp4", breadcrumb="", positions={},
                    entries=[dict(Path="key.mp4", Name="Preview.mp4", IsDir=False, Size=300,
                                  CanDownload=False, Unavailable="Only in Drive")])

    save_config(dict(watch_root="demo:Library"))
    monkeypatch.setattr("flow.drive_links.open_link", open_link)
    monkeypatch.setattr("flow.drive_links.is_file", lambda _: True)
    monkeypatch.setattr("flow.drive_links.web_url", lambda path: url if path == root + "key.mp4" else None)
    monkeypatch.setattr("flow.watch.start", lambda **kw: None)
    monkeypatch.setattr("flow.watch_view.webbrowser.open", lambda address, **kwargs: visited.append(address))
    monkeypatch.setattr(WatchBrowser, "request", request_page)
    async with app.run_test(size=(120, 45)) as pilot:
        await tab(app, pilot, "library")
        async with asyncio.timeout(4):
            while not app.query_one(WatchBrowser).loaded:
                await pilot.pause(.03)
        link = await act(app, pilot, "watch-refresh", "watch-source", "shared")
        assert link["modal"] == "WatchLink"
        assert not app.apply(request(link, "watch-link", "edit", url))
        assert not app.apply(request(link, "watch-link-open", "watch-link-open", ["invalid"]))
        assert not app.apply(request(link, "watch-link-open", "watch-link-open", "x" * 8193))
        await act(app, pilot, "watch-link-open", "watch-link-open", "bad-link")
        async with asyncio.timeout(4):
            while not any(f["key"] == "watch-link-error" for f in app.view()["fields"]):
                await pilot.pause(.03)
        assert last_location() == ("drive", "demo:Library", "")
        await act(app, pilot, "watch-link-open", "watch-link-open", url)
        async with asyncio.timeout(4):
            while app.view()["modal"] != "WatchActions" or not app.screen.is_mounted:
                await pilot.pause(.03)
        view = app.view()
        assert find(view, "watch-restriction")["text"] == "Only in Drive"
        assert not any(f["key"] in {"play-web", "play-iina", "download-video", "prepare-video"} for f in view["fields"])
        assert not visited and last_location() == ("shared", root, "")
        assert "private-example" not in json.dumps(view) + json.dumps(Database().setting("watch_location"))
        await act(app, pilot, "watch-drive-open")
        assert visited == [url]
        assert config()["watch_root"] == "demo:Library"


async def test_watch_link_terminal_restores_deleted_child_and_opens_file(app, tmp_path, monkeypatch):
    from flow.ui import FlowApp
    from flow.watch_library import last_location, save_location
    from textual.widgets import TabbedContent, Select, Input
    root = "flowshare-" + "c" * 32 + ":"
    save_location("custom", str(tmp_path), "deleted")
    monkeypatch.setattr("flow.menubar.start_if_enabled", lambda: None)
    monkeypatch.setattr("flow.watch.start", lambda **kw: None)
    monkeypatch.setattr("flow.drive_links.open_link", lambda *a: root)
    monkeypatch.setattr("flow.drive_links.is_file", lambda _: True)
    monkeypatch.setattr(WatchBrowser, "request", lambda *a, **kw: dict(
        root=root, path="", positions={}, title="Report.zip", shared=True,
        entries=[dict(Name="Report.zip", Path="key.zip", IsDir=False, Size=9)]))
    terminal = FlowApp()
    async with terminal.run_test(size=(120, 45)) as pilot:
        terminal.query_one(TabbedContent).active = "library"
        async with asyncio.timeout(6):
            while not terminal.query_one(WatchBrowser).loaded:
                await pilot.pause(.03)
        assert last_location() == ("custom", str(tmp_path), "")
        terminal.query_one("#watch-source-picker", Select).value = "shared"
        async with asyncio.timeout(6):
            while not terminal.screen.query("#watch-link") or not terminal.screen.query_one("#watch-link").has_focus:
                await pilot.pause(.03)
        terminal.screen.query_one("#watch-link", Input).value = "https://drive.google.com/open?id=item"
        await pilot.press("enter")
        async with asyncio.timeout(6):
            while type(terminal.screen).__name__ != "WatchActions" or not terminal.screen.is_mounted:
                await pilot.pause(.03)
        assert terminal.screen.query_one("#download-video")
        assert last_location() == ("shared", root, "")


async def test_watch_link_old_server_decline_keeps_previous_library(app, tmp_path, monkeypatch):
    from flow.watch_library import save_location, last_location
    root = "flowshare-" + "d" * 32 + ":"
    save_location("custom", str(tmp_path), "")
    monkeypatch.setattr("flow.watch.start", lambda **kw: None)
    monkeypatch.setattr("flow.drive_links.open_link", lambda *args: root)
    calls = []

    def legacy(self, route, **params):
        calls.append(route)
        return {"app": "flow-watch"}

    monkeypatch.setattr(WatchBrowser, "request", legacy)
    monkeypatch.setattr("flow.services.stop_service", lambda name: pytest.fail("unexpected restart"))
    async with app.run_test(size=(120, 45)) as pilot:
        await tab(app, pilot, "library")
        async with asyncio.timeout(4):
            while not app.query_one(WatchBrowser).loaded:
                await pilot.pause(.03)
        await act(app, pilot, "watch-refresh", "watch-source", "shared")
        await act(app, pilot, "watch-link-open", "watch-link-open", "https://drive.google.com/open?id=one")
        async with asyncio.timeout(4):
            while app.view()["modal"] != "Confirm" or not app.screen.is_mounted:
                await pilot.pause(.03)
        await act(app, pilot, "no")
        assert calls == ["/health"]
        assert last_location() == ("custom", str(tmp_path), "")
        assert app.query_one(WatchBrowser).source_mode == "custom"


def test_watch_rejects_invalid_saved_locations_and_follows_changed_downloads(tmp_path):
    from flow.watch_library import last_location, save_location
    db = Database()
    default = ("drive", config()["watch_root"], "")
    for mode, root, path in [("shared", "https://drive.google.com", ""), ("custom", str(tmp_path), "../bad"),
                             ("shared", "flowshare-invalid:", ""), ("drive", "old:", "sub"), ("bad", 1, {})]:
        save_location(mode, root, path)
        assert last_location() == default
    with db.connect() as c:
        c.execute("UPDATE settings SET value='{' WHERE key='watch_location'")
    assert last_location() == default
    save_location("downloads", "/changed", "folder")
    save_config(dict(destination=str(tmp_path)))
    assert last_location() == ("downloads", str(tmp_path), "")
