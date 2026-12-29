"""Only synthetic footage. No interactive player, live Drive or real Watch home."""
import asyncio
import json
import shutil
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flow import drive_stream, watch, watch_frames
from flow.config import save_config
from flow.watch_library import local_entries


@pytest.fixture(params=["mkv", "mp4"])
def clip(tmp_path, request):
    if not (ffmpeg := shutil.which("ffmpeg")):
        pytest.skip("ffmpeg is optional on CI")
    path = tmp_path / ("Frames." + request.param)
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=12:d=3",
                    "-c:v", "mpeg4", "-threads", "1", str(path)], check=True, timeout=15)
    row, = local_entries(str(tmp_path), "")
    return path, dict(row, rel=row["Name"], Info={"duration": 3})


@pytest.mark.asyncio
async def test_sample_local_time_and_reject_replacements(clip, tmp_path):
    path, row = clip
    extract = watch_frames.extract
    first = await extract(str(tmp_path), row, True, 0)
    later = await extract(str(tmp_path), row, True, 1.2)
    assert first.startswith(b"\xff\xd8") and later.startswith(b"\xff\xd8") and first != later
    assert not await extract(str(tmp_path), dict(row, mtime=0), True, 1)
    path.rename(tmp_path / "elsewhere")
    path.symlink_to(tmp_path / "elsewhere")
    from flow.safety import FlowError
    with pytest.raises(FlowError):
        await extract(str(tmp_path), row, True, 1)


@pytest.mark.asyncio
async def test_cloud_decoder_seeks_without_playback_or_paths_in_url(clip, monkeypatch, tmp_path):
    path, row = clip
    root = "cloud:Videos"
    data = path.read_bytes()
    reads = []

    class Source:
        def iter_range(self, start, count, stop):
            reads.append((start, count))
            yield data[start:start+count]

        def close(self):
            pass

    monkeypatch.setattr(watch, "media_info", lambda _: row)
    monkeypatch.setattr(drive_stream, "drive_ranges", lambda *_: Source())
    monkeypatch.setattr("flow.browser_stream.ROOT", tmp_path / "browser")
    server = watch.WatchServer(("127.0.0.1", 0))
    save_config({"watch_root": root, "watch_port": server.server_port})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        before = server.playback.snapshot(root + "/" + row["rel"])
        url = await watch_frames._url(root, row)
        assert watch.token() not in url and row["rel"] not in url and root not in url
        assert await watch_frames.extract(root, row, False, 1.2) == await watch_frames.extract(
            str(tmp_path), row, True, 1.2)
        assert reads and sum(size for _, size in reads) <= 12 * 1024**2
        assert server.playback.snapshot(root + "/" + row["rel"]) == before
        assert await watch_frames._url("other:", row) is None
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_private_pipe_is_independent_and_cancels_stale_hovers(monkeypatch):
    from flow.menu_ui import serve
    from flow.watch_view import WatchActions

    screen = Mock(spec=WatchActions, is_mounted=True, session=None, playback=None,
                  browser=SimpleNamespace(root="/only-this-root", local=True),
                  entry=dict(IsDir=False, Name="clip.mp4", Info={"duration": 120}))
    sent, started, stopped = [], asyncio.Event(), asyncio.Event()

    async def extract(root, entry, local, seconds):
        assert root == "/only-this-root" and entry is screen.entry and local
        if seconds == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        assert seconds == 2
        return b"frame"

    monkeypatch.setattr(watch_frames, "extract", extract)
    app = SimpleNamespace(is_running=True, visible_panel=True, screen=screen, screen_stack=[screen],
                          picker=None, handle=lambda _: "1", apply=lambda req: True, view=lambda: {},
                          pick_event=threading.Event(), exit=lambda: None)
    requests = asyncio.StreamReader()
    server = asyncio.create_task(serve(app, requests, sent.append))

    def hover(key, seconds, *, page="1"):
        requests.feed_data((json.dumps(dict(op="watch-frame", screen=page, id=key, value=seconds,
                                             path="ignored")) + "\n").encode())

    try:
        async with asyncio.timeout(4):
            requests.feed_data(b'{"seq":42}\n')
            hover("a", 1)
            await started.wait()
            hover("b", 2)
            await stopped.wait()
            hover("a", None)
            hover("bad", True)
            hover("late", 2, page="old")
            hover("outside", 129)
            while len(sent) < 5:
                await asyncio.sleep(.01)
            assert sent[0] == {"seq": 42}
            assert {msg["thumbnail"]: msg["jpeg"] for msg in sent[1:]} == {
                "b": "ZnJhbWU=", "bad": "", "late": "", "outside": ""}
    finally:
        requests.feed_eof()
        await server
