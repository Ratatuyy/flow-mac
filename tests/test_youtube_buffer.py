"""Synthetic media, private temp directories and mocked upstream requests only."""
from contextlib import contextmanager
import os
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from flow import cache_storage, youtube_buffer as yb, youtube_stream as relay
from flow.db import Database
from flow.youtube_session import stream_options


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(yb, "HOME", tmp_path)
    monkeypatch.setattr(cache_storage, "HOME", tmp_path)
    monkeypatch.setattr(yb, "config", lambda: {"min_free_gib": 1})
    monkeypatch.setattr(yb.shutil, "disk_usage", lambda path: SimpleNamespace(free=5 * yb.GIB))
    return tmp_path


TRACK = dict(ext="mp4", size=16 * yb.MIB, format_id="137",
             url="https://media.example.googlevideo.com/test?lmt=123&token=private-secret")


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(.01)


@contextmanager
def opened(monkeypatch, policy, *, full=False, cdn=None, av=False, video="fake1234567"):
    def serve(req):
        start, end = map(int, req.headers["Range"].removeprefix("bytes=").split("-"))
        assert "x-flow-export" not in req.headers
        if cdn:
            cdn(start, end)
        return httpx.Response(206, headers={"Content-Range": f"bytes {start}-{end}/{TRACK['size']}"},
                              content=bytes([start // yb.PAGE % 256]) * (end - start + 1))

    monkeypatch.setattr(relay.httpx, "HTTPTransport", lambda **kwargs: httpx.MockTransport(serve))
    tracks = {"video": TRACK}
    if av:
        tracks["audio"] = TRACK | {"format_id": "140", "ext": "m4a"}
    stream = relay.Stream(tracks, None, cache_mb=1, standby=True)
    stream.configure(video, policy, full=full)
    try:
        yield stream
    finally:
        stream.close()


def test_policy_bounds_and_per_player_options():
    db = Database()
    db.set_setting("youtube_buffer_settings", {"minimum": 30, "maximum": 15, "keep": True, "disk_mb": 0})
    config = yb.BufferPolicy.load("custom")
    assert config.minimum == config.maximum == 15 and not config.keep
    assert yb.BufferPolicy.load("auto").minimum == yb.BufferPolicy.load("short").minimum == 3
    assert yb.BufferPolicy.load("long").maximum == 300
    assert yb.BufferPolicy.load("auto").maximum == 90
    assert yb.BufferPolicy.from_settings("custom", dict(minimum=-1, maximum=999999, disk_mb=-5, keep=1,
                                                       adaptive="yes", priority=[])) == yb.BufferPolicy()
    options = stream_options("test", "custom", config)
    assert options["cache-secs"] == options["demuxer-readahead-secs"] == "15"
    assert options["cache-pause-wait"] == "15" and options["cache-on-disk"] == "no"


def test_default_disk_buffer_is_anonymous_bounded_and_freed_at_close(home):
    disk = yb.DiskBuffer.open(yb.BufferPolicy(disk_mb=3), "first")
    assert disk and not list((home / "watch-browser").iterdir())
    try:
        for i in range(disk.slots + 3):
            disk.submit("video", yb.PAGE * i, b"x" * yb.PAGE, TRACK)
            disk.writes.join()
        assert disk.read("video", 0) is None
        assert disk.read("video", yb.PAGE * disk.slots) == b"x" * yb.PAGE
        assert disk.cached == disk.capacity and os.fstat(disk.fd).st_size <= 3 * yb.MIB
    finally:
        disk.close()
    assert not disk.thread.is_alive() and not list((home / "watch-browser").iterdir())


def test_saved_pages_require_live_validation_correct_revision_and_checksum(home):
    policy = yb.BufferPolicy(keep=True, disk_mb=4)
    path = home / "watch-browser" / yb.CACHE_NAME
    disk = yb.DiskBuffer.open(policy, "video-secret")
    disk.submit("video", 0, b"head", TRACK)
    disk.submit("video", yb.PAGE, b"verified-page", TRACK)
    disk.submit("sub", 0, b"private-subtitle", TRACK)
    disk.close()
    raw = path.read_bytes()
    for secret in (b"video-secret", b"private-secret", b"googlevideo", b"private-subtitle"):
        assert secret not in raw
    assert path.stat().st_mode & 0o077 == 0
    before = cache_storage.scan()
    assert before.sizes["browser"] > 0
    disk = yb.DiskBuffer.open(policy, "video-secret")
    try:
        assert not disk.read("video", yb.PAGE)
        disk.submit("video", 0, b"head", TRACK)
        disk.writes.join()
        assert disk.read("video", yb.PAGE) == b"verified-page"
        assert cache_storage.scan().sizes["protected"] > 0
        assert not cache_storage.clear(before, {"browser"})[1]
        os.pwrite(disk.fd, b"!", yb._DATA + yb.PAGE)
        assert disk.read("video", yb.PAGE) is None
    finally:
        disk.close()
    disk = yb.DiskBuffer.open(policy, "video-secret")
    disk.submit("video", yb.PAGE, b"other", TRACK | {"url": TRACK["url"].replace("123", "567")})
    assert disk.read("video", 0) is None
    disk.close()
    assert not cache_storage.clear(before, {"browser"})[1]
    fresh = cache_storage.scan()
    assert cache_storage.clear(fresh, {"browser"})[1] and not path.exists()


def test_unknown_files_links_and_reserve_are_untouched(home, monkeypatch):
    policy = yb.BufferPolicy(keep=True, disk_mb=4)
    folder = home / "watch-browser"
    folder.mkdir(mode=0o700)
    original = home / "personal"
    original.write_bytes(b"private")
    path = folder / yb.CACHE_NAME
    path.symlink_to(original)
    assert not yb.DiskBuffer.open(policy, "video")
    path.unlink()
    path.write_bytes(b"unknown")
    path.chmod(0o600)
    assert not yb.DiskBuffer.open(policy, "video")
    assert not cache_storage.clear(cache_storage.scan(), {"browser"})[1]
    assert path.read_bytes() == b"unknown" and original.read_bytes() == b"private"
    disk = yb.DiskBuffer.open(yb.BufferPolicy(), "video")
    monkeypatch.setattr(yb.shutil, "disk_usage", lambda path: SimpleNamespace(free=yb.GIB))
    disk.submit("video", 0, b"data", TRACK)
    disk.writes.join()
    assert not disk.cached and disk.full
    disk.close()
    assert not yb.DiskBuffer.open(yb.BufferPolicy(), "video")


def test_maximum_interleaves_audio_and_video_with_a_hard_ceiling(monkeypatch):
    with opened(monkeypatch, yb.BufferPolicy(disk_mb=4), full=True, av=True) as stream:
        stream.observe(dict(fresh=True, state="playing", paused=False, reserve=30))
        wait_for(lambda: not stream.snapshot()["preparing_all"])
        stream._disk.writes.join()
        assert stream._disk.contains("video", 0) and stream._disk.contains("audio", 0)
        assert 0 < stream.snapshot()["disk_cached"] <= 4 * yb.MIB
        stream.retire()
        assert not stream.snapshot()["cached"] and not stream.snapshot()["disk_cached"]


def test_unstable_connection_nudges_one_window_ahead_then_returns_to_normal(monkeypatch):
    calls = []
    with opened(monkeypatch, yb.BufferPolicy(disk_mb=0), cdn=lambda a, b: calls.append((a, b))) as stream:
        sample = dict(state="playing", paused=False, fresh=True, reserve=30)
        stream.observe(sample)
        assert not stream.snapshot()["accelerated"]
        stream.observe(sample | {"reserve": 2})
        assert stream.snapshot()["accelerated"]
        next(stream._pages("video", 0, TRACK["size"]))
        wait_for(lambda: len(calls) == 2)
        assert calls == [(0, 2 * yb.PAGE - 1), (2 * yb.PAGE, 4 * yb.PAGE - 1)]
        stream.observe(sample | {"paused": True, "reserve": 0})
        assert not stream.snapshot()["accelerated"]
        stream.observe(sample | {"buffering": True})
        assert stream.snapshot()["accelerated"]
        stream.observe(sample)
        assert not stream.snapshot()["accelerated"]
        assert not stream._priority
    with opened(monkeypatch, yb.BufferPolicy(adaptive=False, priority=False, disk_mb=0)) as stream:
        stream.observe(sample | {"buffering": True})
        assert not stream.snapshot()["accelerated"] and not stream._priority


@pytest.mark.parametrize("keep", [False, True])
def test_new_session_does_not_wait_for_old_movie_or_use_its_bytes(monkeypatch, keep):
    policy = yb.BufferPolicy(disk_mb=4, keep=keep)
    with opened(monkeypatch, policy, video="first") as old:
        old._page("video", 0, yb.PAGE)
        old._disk.writes.join()
        previous = old._disk
        assert previous.cached
        with opened(monkeypatch, policy, video="second") as new:
            if keep:
                assert not new._disk  # Hand-off is asynchronous.
            else:
                assert new._disk is not previous
            assert not new.snapshot()["disk_cached"]
            assert new._page("video", yb.PAGE, 2 * yb.PAGE) == b"\x01" * yb.PAGE
            old.retire()
            wait_for(lambda: new._disk and new._disk.current and not previous.thread.is_alive())
            assert not new._disk.contains("video", 0) and new._disk.contains("video", yb.PAGE)
            assert not old.snapshot()["cached"] and not old.snapshot()["disk_cached"]


def test_slow_disk_cannot_block_status_or_cleanup_and_has_bounded_backlog(monkeypatch):
    blocked, released = threading.Event(), threading.Event()
    with opened(monkeypatch, yb.BufferPolicy(disk_mb=4)) as stream:
        disk = stream._disk
        def hold(*args):
            blocked.set()
            released.wait(5)

        monkeypatch.setattr(disk, "_store", hold)
        try:
            disk.submit("video", 0, bytes(yb.PAGE), TRACK)
            assert blocked.wait(2)
            for i in range(1, 100):
                disk.submit("video", i * yb.PAGE, bytes(yb.PAGE), TRACK)
            assert disk.writes.qsize() == 16
            assert stream.snapshot()["disk_cached"] == 0
            done = threading.Event()
            threading.Thread(target=lambda: (stream.retire(), done.set()), daemon=True).start()
            assert done.wait(1)
        finally:
            released.set()
        wait_for(lambda: not disk.thread.is_alive())


def test_optional_media_priority_on_macos_sockets(monkeypatch):
    calls = []
    monkeypatch.setattr(relay.sys, "platform", "darwin")
    class Connection:
        def get_extra_info(self, tag):
            assert tag == "socket"
            return self

        def setsockopt(self, level, option, mode):
            calls.append(mode)

    response = relay.httpx.Response(200, extensions={"network_stream": Connection()})
    relay._media_priority(response, True)
    relay._media_priority(response, False)
    relay._media_priority(relay.httpx.Response(200), True)
    assert calls == [6, 0]


def test_youtube_monitor_reports_disk_fallback_and_actual_seek_gap(monkeypatch):
    import json
    from flow import menu_ui
    monkeypatch.setattr(menu_ui, "chart", lambda graph: {})
    monkeypatch.setattr(menu_ui.i18n, "LANGUAGE", "ru")
    transfer = dict(disk_limit=0, target=15, source="youtube")
    player = dict(fresh=True, state="playing", position=95, duration=125, reserve=15,
                  ranges=[[0, 16], [95, 111]])
    screen = SimpleNamespace(entry=dict(youtube=True), web=False, browser=SimpleNamespace(show_progress=True),
                             playback=dict(transfer=transfer, player=player))
    facts = menu_ui.playback_field(screen, None)["facts"]
    assert facts["diskCache"] == "Только в памяти"
    assert json.loads(facts["ranges"]) == [[0, 16/125], [95/125, 111/125]]
    transfer.update(disk_full=True)
    assert menu_ui.playback_field(screen, None)["facts"]["diskCache"] == "Запись на паузе"
