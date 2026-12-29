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


def test_probe_windows_are_bounded_and_recheck_identity(monkeypatch):
    monkeypatch.setattr(watch_frames, "INDEX_LIMIT", 32)
    index = watch_frames.FrameIndex()
    first = ("id", "mtime", "account", "session")
    index.extend(first, 0, b"a" * 48, 100)
    index.extend(first, 48, b"b" * 20, 100)
    index.extend(first, 68, b"c" * 16, 100)
    index.extend(first, 80, b"c" * 4 + b"d" * 16, 100)
    assert index.read(first, 0, 100) == b"a" * 32
    assert not index.read(first, 48, 15)
    assert index.read(first, 68, 32) == b"c" * 16 + b"d" * 16
    for field in range(4):
        changed = first[:field] + ("changed",) + first[field+1:]
        assert not index.read(changed, 0, 1) and not index.read(changed, 68, 32)
    index.extend(("new",), 0, b"x", 100)
    assert not index.read(first, 0, 1) and not index.read(("new",), 68, 20)


def test_large_mp4_sample_table_is_bounded_even_with_invalid_atoms():
    prefix = b"\x00\x00\x00\x10ftypisom0001\x00\x00\x00\x08free"
    assert watch_frames.mp4_header(prefix + b"\x00\x61\x00\x00moov") == len(prefix) + 0x610000
    for suffix in [b"", b"\x00\x00\x00\x00moov", b"\xff\xff\xff\xffmoov", b"\x00\x61\x00\x00mdat"]:
        assert not watch_frames.mp4_header(prefix + suffix)


def test_probes_share_only_the_same_movie_index_and_never_invalidate_an_exact_seek():
    pool = watch_frames.FramePool()
    try:
        def issue(lane, movie="film.mkv"):
            lease = watch_frames.FrameLease("drive:", movie, 400000000, "one", lane)
            pool.issue(lease)
            return lease

        still, a, b = [issue(i) for i in range(3)]
        assert still.index is not None and still.index is a.index is b.index
        assert a.take(6 * 1024**2) == 6 * 1024**2  # already cached table
        assert a.take(4 * 1024**2, network=True) == 3 * 1024**2
        assert not a.take(1, network=True)
        replacement = issue(1)
        assert not pool.lookup(a.key) and pool.lookup(replacement.key)
        assert pool.lookup(still.key) and pool.lookup(b.key)
        current = issue(0, "other.mkv")
        assert not pool.lookup(still.key) and not pool.active(b)
        assert current.index is not still.index
        current.deadline = 0
        pool.expire()
        assert not pool.lanes and issue(0, "other.mkv").index is not current.index
    finally:
        pool.client.close()


@pytest.mark.asyncio
async def test_drive_motion_and_still_decode_with_isolated_range_budget(clip, monkeypatch, tmp_path):
    path, row = clip
    row.update(ID="video", ModTime="1")
    root, data, reads = "drive:", path.read_bytes(), []

    class Source:
        drive = SimpleNamespace(account="one", token="private-test-token")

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
        assert await watch_frames.extract(root, row, False, 1.2)
        assert reads
        reads.clear()
        assert (await watch_frames.extract(root, row, False, 1.6, lane=1)).startswith(b"\xff\xd8")
        assert not reads
        assert await watch_frames.extract(root, row, False, 2) == await watch_frames.extract(
            str(tmp_path), row, True, 2)
        assert not reads
        Source.drive.token = "other-test-account"
        assert await watch_frames.extract(root, row, False, 1.5) and reads
        assert not await watch_frames._url(root, row, 3)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_drive_probes_do_not_cancel_or_relabel_still(monkeypatch):
    from flow.watch_view import WatchActions

    sent, started, release = [], [], [asyncio.Event() for _ in range(3)]

    async def extract(root, entry, local, seconds, *, lane=0):
        started.append((lane, seconds))
        await release[lane].wait()
        return bytes([lane + 1])

    monkeypatch.setattr(watch_frames, "extract", extract)
    screen = Mock(spec=WatchActions, is_mounted=True, session=None, playback=None,
                  browser=SimpleNamespace(root="drive:", local=False),
                  entry=dict(IsDir=False, Name="clip.mp4", Info={"duration": 120}))
    app = SimpleNamespace(visible_panel=True, screen=screen, screen_stack=[screen],
                          picker=None, handle=lambda _: "here")
    frames = watch_frames.FrameRequests(app, sent.append)

    async def ask(key, lane, value):
        await frames.submit(dict(screen="here", id=key, lane=lane, value=value))
        await asyncio.sleep(0)

    try:
        await ask("still", 0, 10)
        await ask("probe", 1, 15)
        await ask("next", 2, 20)
        await ask("replacement", 1, 25)
        await ask("probe", 1, None)
        assert started == [(0, 10), (1, 15), (2, 20), (1, 25)]
        for lane in [2, 0, 1]:
            release[lane].set()
            await asyncio.sleep(0)
        assert [event["thumbnail"] for event in sent] == ["next", "still", "replacement"]
        screen.browser.local = True
        await ask("invalid", 1, 15)
        assert sent[-1] == dict(thumbnail="invalid", jpeg="")
    finally:
        await frames.stop()
