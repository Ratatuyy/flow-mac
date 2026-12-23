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
