"""Preview and queue synthetic sources. No browser, network or live worker."""
import asyncio
import json
import threading

import pytest

from flow import catalog
from flow.config import save_config
from flow.db import Database
from flow.safety import FlowError
from flow.source_issues import youtube_video_id
from flow.ui import FlowApp


def link(i):
    video = f"demo{i:07d}"
    if i == 0:
        return f"https://www.youtube.com/watch?v={video}"
    if i % 2:
        return f"https://youtu.be/{video}?list=RDexample"
    return f"https://www.youtube.com/watch?v={video}&list=RDexample&start_radio=1&pp=test"


@pytest.fixture
def single_video(monkeypatch, tmp_path):
    save_config({"destination": str(tmp_path), "skip_mode": "smart"})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    monkeypatch.setattr(catalog, "tool", lambda name: name)
    probes, scans, reviews = [], [], []
    files = []

    def read(args, **kwargs):
        probes.append(args)
        video = dict(format_id="137", width=1920, height=1080, vcodec="avc1", acodec="none",
                     filesize=560_000_000, url="https://video.googlevideo.com/?sig=SECRET")
        audio = dict(format_id="140", vcodec="none", acodec="aac", language="ru", filesize=3_000_000)
        return dict(id="demo0000000", title="Sample", duration=100, formats=[video, audio],
                    requested_formats=[video, audio])

    monkeypatch.setattr(catalog, "json_run", read)
    monkeypatch.setattr(catalog, "listing", lambda path, **kw: scans.append(path) or files)
    app = FlowApp([link(0)])
    fill = app.fill_analysis
    monkeypatch.setattr(app, "fill_analysis", lambda *a: reviews.append(1) or fill(*a))
    monkeypatch.setattr(app, "load_sizes", lambda *a: pytest.fail("unexpected second size request"))
    return app, probes, scans, reviews, files


async def prepared(app, pilot):
    async with asyncio.timeout(8):
        while app.preparing:
            await pilot.pause(.03)
    await pilot.pause()


async def wait_until(pilot, ready):
    async with asyncio.timeout(6):
        while not ready():
            await pilot.pause(.03)


@pytest.mark.parametrize("details", [False, True])
async def test_paste_shares_inflight_video_without_writes_or_review(single_video, monkeypatch, details):
    app, probes, scans, reviews, _ = single_video
    entered, release = threading.Event(), threading.Event()
    read = catalog.json_run

    def block(args, **kwargs):
        entered.set()
        release.wait(7)
        return read(args, **kwargs)

    monkeypatch.setattr(catalog, "json_run", block)
    db = Database()
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.query_one("#sources").text = "https://youtu.be/demo0000000?si=SECRET"
        try:
            await wait_until(pilot, entered.is_set)
            draft = app.add_preview
            assert draft and not app.preparing and not app.results and not app.query_one("#selection").display
            assert not scans and not reviews and not db.playlists() and not db.jobs()
            if details:
                app.analyze_sources()
            else:
                app.start_download()
            app.cancel_add_preview()  # Hiding an already confirmed operation is safe.
            assert app.preparing and not draft.cancel.is_set()
        finally:
            release.set()
        await prepared(app, pilot)
        assert len(scans) == len(probes) == len(db.playlists()) == 1
        assert probes[0][-1] == link(0) and "--no-mark-watched" in probes[0] and "--skip-download" in probes[0]
        assert "SECRET" not in json.dumps([draft.result, db.playlists(), db.jobs()])
        assert len(reviews) == int(details)
        if details:
            assert not db.jobs()
            app.start_download()
        job, = db.jobs()
        assert job["bytes_total"] == 563_000_000 and job["options"]["skip_mode"] == "smart"


async def test_paste_only_for_single_secure_link_and_live_folder_check(single_video):
    app, probes, scans, reviews, files = single_video
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause(.28)
        for text in ("https://youtube.com/playlist?list=demo", link(0).replace("https:", "http:"),
                     link(0) + "&v=demo0000001", link(0) + "\n" + link(1), "https://example.invalid/"):
            app.query_one("#sources").text = text
            await pilot.pause()
            assert not app.add_preview and not probes
        app.query_one("#sources").text = link(0)
        await wait_until(pilot, lambda: app.add_preview and app.add_preview.ready.is_set())
        assert not Database().playlists() and not Database().jobs() and not scans
        name = "Sample [demo0000000] · Flow Skip.mkv"
        files.append(dict(Path=name, Name=name, IsDir=False, Size=384_000_000))
        app.start_download()
        await prepared(app, pilot)
        assert len(probes) == len(scans) == len(reviews) == 1
        assert app.results[0]["state"] == "present" and not app.results[0]["selected"]
        assert not Database().jobs()


async def test_paste_cancels_draft_and_revalidates_quality_and_account(single_video, monkeypatch):
    app, probes, scans, _, _ = single_video
    save_config({"youtube_chrome_flow": True})
    monkeypatch.setattr(catalog, "video_request", lambda source, cfg, fetch: fetch([]))
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.query_one("#sources").text = link(0) + "&t=2"
        await wait_until(pilot, lambda: app.add_preview and app.add_preview.ready.is_set())
        draft = app.add_preview
        app.query_one("#quality").value = "720"
        await wait_until(pilot, lambda: app.add_preview is not draft and app.add_preview.ready.is_set())
        assert draft.cancel.is_set() and len(probes) == 2 and probes[1] != probes[0]
        draft = app.add_preview
        Database().set_setting("youtube_login_generation", "new")
        app.start_download()
        await prepared(app, pilot)
        assert draft.cancel.is_set() and len(probes) == 3 and len(scans) == 1
        job, = Database().jobs()
        assert job["options"]["quality"] == "720"


@pytest.mark.parametrize("explicit", [False, True])
async def test_cancel_pasted_request_before_and_after_confirmation(single_video, monkeypatch, explicit):
    app, _, scans, _, _ = single_video
    entered, stopped = threading.Event(), threading.Event()

    def block(args, *, cancel, **kw):
        entered.set()
        for _ in range(100):
            if cancel():
                stopped.set()
                break
            stopped.wait(.05)
        raise FlowError("cancelled")

    monkeypatch.setattr(catalog, "json_run", block)
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.query_one("#sources").text = link(0) + "&t=2"
        await wait_until(pilot, entered.is_set)
        if explicit:
            app.start_download()
            app.cancel_preparation()
        else:
            app.query_one("#sources").text = ""
        await wait_until(pilot, stopped.is_set)
        assert not app.preparing and not app.add_preview and not app.results and not scans
        assert not Database().playlists() and not Database().jobs()


@pytest.mark.parametrize("details,manual", [(False, False), (True, False), (False, True)])
async def test_single_video_one_probe_never_discards_track_or_skip_choices(single_video, details, manual):
    app, probes, scans, reviews, _ = single_video
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        if manual:
            app.audio_selections[link(0)] = ["format:140"]
        if details:
            app.analyze_sources()
            await prepared(app, pilot)
            assert not Database().jobs() and reviews == [1]
        app.start_download()
        await prepared(app, pilot)
        job, = Database().jobs()
        assert len(scans) == len(probes) == 1
        assert len(reviews) == int(details)
        assert job["bytes_total"] == 563_000_000 and "SECRET" not in json.dumps(job)
        assert job["options"]["skip_mode"] == "smart"
        if manual:
            assert job["options"]["audio_tracks"] == ["format:140"]
            assert "single_audio_at" not in job["options"]
        else:
            assert job["options"]["single_audio_at"] > 0


async def test_existing_video_needs_explicit_selection_for_another_quality(single_video, tmp_path):
    app, probes, scans, reviews, files = single_video
    name = "Sample [demo0000000] · Flow Skip.mkv"
    files.append(dict(Path=name, Name=name, IsDir=False, Size=384_000_000))
    db = Database()
    old = db.add("video", link(0), "Sample", str(tmp_path), {"quality": "720"})
    db.update(old, state="done")
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.query_one("#quality").value = "1080"
        await pilot.pause()
        app.start_download()
        await prepared(app, pilot)
        assert reviews == [1] and len(db.jobs()) == 1
        assert app.results[0]["state"] == "present" and not app.results[0]["selected"]
        app.toggle_selected()
        app.start_download()
        new, = [job for job in db.jobs() if job["id"] != old]
        assert new["options"]["quality"] == "1080" and new["bytes_total"] == 563_000_000
        assert db.get(old)["state"] == "done" and len(probes) == len(scans) == 1


async def test_duplicate_start_selects_the_existing_paused_job_without_resuming_it(single_video, tmp_path, monkeypatch):
    app, _, _, reviews, _ = single_video
    db = Database()
    db.add("video", link(1), "Other video", str(tmp_path), {})
    job = db.add("video", link(0), "Sample", str(tmp_path), {})
    db.update(job, state="paused")
    selected = []
    monkeypatch.setattr(app, "show_queue", selected.append)
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.start_download()
        await prepared(app, pilot)
        assert selected == [job] and not reviews
        assert db.get(job)["state"] == "paused" and len(db.jobs()) == 2


@pytest.mark.parametrize("found", [False, True])
async def test_download_continues_after_rechecking_only_an_unchanged_missing_choice(single_video, found):
    app, probes, scans, _, files = single_video
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.query_one("#destination").value += "/"
        await pilot.pause()
        app.analyze_sources()
        await prepared(app, pilot)
        if found:
            name = "Sample [demo0000000] · Flow Skip.mkv"
            files.append(dict(Path=name, Name=name, IsDir=False, Size=384_000_000))
        box = app.query_one("#movie-folders")
        box.value = not box.value
        app.start_download()
        await prepared(app, pilot)
        assert len(scans) == 2 and len(probes) == 1
        if found:
            assert app.results[0]["state"] == "present" and not Database().jobs()
        else:
            job, = Database().jobs()
            assert job["options"]["movie_folders"] == box.value


def test_explicit_playlist_keeps_entries(monkeypatch):
    monkeypatch.setattr(catalog, "tool", lambda name: name)
    source = "https://www.youtube.com/playlist?list=PLexample"

    def read(args, **kwargs):
        assert args[-1] == source and "--flat-playlist" in args and "--no-playlist" not in args
        return {"id": "PLexample", "title": "Demo", "entries": [
            {"id": youtube_video_id(link(i)), "webpage_url": link(i)} for i in range(2)]}

    monkeypatch.setattr(catalog, "json_run", read)
    result = catalog.analyze(source)
    assert result["is_playlist"] and len(result["items"]) == 2


def test_compare_reads_aliases_once_for_a_complete_scan(monkeypatch):
    calls = []
    files = [dict(Name=f"clip-{i}.mkv", Path=f"clip-{i}.mkv", IsDir=False, Size=2) for i in range(100)]
    history = [dict(dest="old:" + f["Path"], source_id=str(i), size=2, hashes="{}")
               for i, f in enumerate(files)]
    monkeypatch.setattr(catalog, "listing", lambda *a, **kw: files)
    monkeypatch.setattr(Database, "media", lambda self: history)
    monkeypatch.setattr(Database, "setting", lambda self, key, default: calls.append(key) or {"old": "current"})
    row, = catalog.compare([dict(id="27", title="Renamed")], "current:")
    assert row["state"] == "present" and row["file"]["Name"] == "clip-27.mkv"
    assert calls == ["storage_aliases"]


@pytest.mark.parametrize("reply", [
    {"id": "demo0000001", "entries": [{"webpage_url": link(2)}] * 16000},
    {"id": "demo0000002", "webpage_url": link(2)},
])
def test_unexpected_results_never_reach_catalog(monkeypatch, reply):
    monkeypatch.setattr(catalog, "tool", lambda name: name)
    monkeypatch.setattr(catalog, "json_run", lambda *a, **kw: reply)
    with pytest.raises(FlowError, match="YouTube"):
        catalog.analyze(link(1))
    assert not Database().playlists() and not Database().jobs()


async def test_batch_one_probe_per_link_in_input_order(monkeypatch, tmp_path):
    save_config({"destination": str(tmp_path)})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    monkeypatch.setattr(catalog, "tool", lambda name: name)
    scans, probes, second_reads = [], [], []
    monkeypatch.setattr(catalog, "listing", lambda path, **kw: scans.append(path) or [])
    monkeypatch.setattr("flow.ui.size_details", lambda *a, **kw: second_reads.append(1))
    sources = [link(i) for i in range(25)]
    second = threading.Event()

    def read(args, **kwargs):
        assert "--skip-download" in args and "--no-playlist" in args
        assert "list=" not in args[-1] and "--format" in args
        video = youtube_video_id(args[-1])
        if video == "demo0000000":
            assert second.wait(5)
        else:
            second.set()
        probes.append(video)
        fmt = {"format_id": "1", "height": 720, "vcodec": "avc1", "acodec": "aac", "filesize": 9000}
        return {"id": video, "webpage_url": args[-1], "title": video, "formats": [fmt], **fmt}

    monkeypatch.setattr(catalog, "json_run", read)
    app = FlowApp(sources)
    async with app.run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        app.analyze_sources(autostart=True)
        async with asyncio.timeout(10):
            while app.preparing:
                await pilot.pause(.05)
        await pilot.pause(.15)
        assert len(probes) == len(app.results) == 25
        assert scans == [str(tmp_path)] and not second_reads
        assert not Database().jobs()
        assert [r["group"] for r in app.results] == sources
        assert all(r["item"]["_size"]["bytes"] == 9000 for r in app.results)
        app.enqueue_confirmed()
        jobs = Database().jobs()
        assert len(jobs) == 25
        assert [youtube_video_id(job["source"]) for job in jobs] == list(map(youtube_video_id, sources))
        assert all("list=" not in job["source"] and job["dest"] == str(tmp_path) for job in jobs)
        assert all("preview" not in json.loads(p["items"])[0] for p in Database().playlists())
