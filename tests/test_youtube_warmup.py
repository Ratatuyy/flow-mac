"""In-memory CDN and real local range requests. No player or account needed."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest

from flow import youtube_warmup as yw


def track(name="video", size=0):
    return {"url": "https://example.googlevideo.com/" + name, "size": size,
            "format_id": name, "ext": "m4a" if name == "audio" else "mp4"}


def serve(request, data):
    start, end = map(int, request.headers["Range"].removeprefix("bytes=").split("-"))
    end = min(end, len(data) - 1)
    return httpx.Response(206, headers={"Content-Range": f"bytes {start}-{end}/{len(data)}"},
                          content=data[start:end + 1])


def wait_for(test):
    deadline = time.monotonic() + 3
    while not test():
        assert time.monotonic() < deadline
        time.sleep(.005)


@pytest.fixture
def draft(monkeypatch):
    with httpx.Client(trust_env=False, timeout=4) as client:
        warm = yw.Warmup()
        monkeypatch.setattr(yw, "_DEBOUNCE", .02)
        try:
            yield warm, client
        finally:
            warm.cancel()


def test_warmup_parallel_bounded_no_subtitle_or_listener_then_cached_player_reads(draft, monkeypatch):
    warm, client = draft
    data = {"video": bytes(range(251)) * 4000, "audio": b"a" * 700001}
    tracks = {"video": track(), "audio": track("audio", len(data["audio"]))}
    calls = []
    both = threading.Barrier(2, timeout=2)

    def cdn(request):
        name = request.url.path[1:]
        calls.append((name, request.headers["Range"]))
        if request.headers["Range"].startswith("bytes=0-"):
            both.wait()
        return serve(request, data[name])

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(cdn))
    warm.prepare(tracks | {"sub": {"url": "https://www.youtube.com/api/timedtext",
                                   "format_id": "sub", "ext": "vtt"}})
    wait_for(lambda: warm.cached_bytes() == 512 * 1024)
    assert warm.total_size() == len(data["audio"]) + len(data["video"])
    assert not warm._stream.urls and warm._stream._server is None
    assert warm._stream.snapshot()["delivered"] == 0
    warm.prepare(tracks)
    with closing(warm.take(tracks, None)) as stream:
        warm.cancel()  # Leaving the editor must not cancel playback.
        assert warm.cached_bytes() == 0
        stream.prepare_playback()
        for name in tracks:
            assert int(client.head(stream.urls[name]).headers["content-length"]) == len(data[name])
            response = client.get(stream.urls[name], headers={"Range": "bytes=0-262143"})
            assert response.content == data[name][:262144]
        assert sorted(calls) == [("audio", "bytes=0-262143"), ("video", "bytes=0-262143")]
        assert stream.snapshot()["received"] == 512 * 1024
        wait_for(lambda: stream.snapshot()["delivered"] == 512 * 1024)
        # IINA also opens an unbounded range. Continue at the exact next byte.
        playback = client.get(stream.urls["video"], headers={"Range": "bytes=0-"})
        assert playback.content == data["video"]
        assert calls[-1] == ("video", f"bytes=262144-{len(data['video']) - 1}")
        tail = client.get(stream.urls["video"], headers={"Range": "bytes=-100"})
        assert tail.content == data["video"][-100:]
        assert len(calls) == 3


@pytest.mark.parametrize("failed", [False, True])
def test_pending_read_joined_by_playback_and_retried_normally_only_on_miss(draft, monkeypatch, failed):
    warm, client = draft
    tracks = {"video": track()}
    entered, release = threading.Event(), threading.Event()
    calls = []

    def cdn(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
            if failed:
                return httpx.Response(403)
        return serve(request, b"tiny")

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(cdn))
    warm.prepare(tracks)
    assert entered.wait(3)
    with closing(warm.take(tracks, None)) as stream, ThreadPoolExecutor(1) as pool:
        # Observe the local player joining this exact in-flight read.
        waiting = stream._pending["video", 0]
        result = waiting.result
        joined = threading.Event()

        def join():
            joined.set()
            return result()

        monkeypatch.setattr(waiting, "result", join)
        future = pool.submit(client.get, stream.urls["video"])
        try:
            assert joined.wait(2)
        finally:
            release.set()
        assert future.result().content == b"tiny"
        assert calls == ["/video"] * (2 if failed else 1)
        assert stream.snapshot()["received"] == 4


def test_change_draft_before_timer_then_never_serve_stale_bytes(draft, monkeypatch):
    warm, client = draft
    calls = []

    def cdn(request):
        calls.append(request.url.path)
        return serve(request, request.url.path.encode())

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(cdn))
    warm.prepare({"video": track("discard")})
    warm.prepare({"video": track("old")})
    wait_for(lambda: warm.cached_bytes() == 4)
    fresh = track("new") | {"format_id": "old"}
    with closing(warm.take({"video": fresh}, None)) as stream:
        assert not stream.snapshot()["cached"]
        assert client.get(stream.urls["video"]).content == b"/new"
    assert calls == ["/old", "/new"]


def test_expiry_invalid_source_and_cancellation_drop_draft(draft, monkeypatch):
    warm, _ = draft
    calls = []

    def cdn(request):
        calls.append(request.url.path)
        return serve(request, b"tiny")

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(cdn))
    monkeypatch.setattr(yw, "_EXPIRE", .1)
    warm.prepare({"video": track("cancelled")})
    warm.cancel()
    assert not warm._tracks
    warm.prepare({"video": track() | {"url": "https://other.invalid/"}})
    assert not warm._tracks
    warm.prepare({"video": track("stale")})
    wait_for(lambda: warm.cached_bytes() == 4)
    pending = warm._stream
    assert pending._closed.wait(3)
    assert not warm.cached_bytes() and not warm._tracks
    assert calls == ["/stale"]


def test_cancel_while_fetching_cannot_repopulate_or_start_a_server(draft, monkeypatch):
    warm, _ = draft
    started, release, done = threading.Event(), threading.Event(), threading.Event()

    def cdn(request):
        started.set()
        assert release.wait(3)
        done.set()
        return serve(request, b"discarded")

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(cdn))
    warm.prepare({"video": track()})
    try:
        assert started.wait(3)
        with warm._lock:
            standby = warm._stream
        warm.cancel()
        assert standby._closed.is_set()
    finally:
        release.set()
    assert done.wait(3)
    assert not standby._pending and not standby.urls
    assert not standby.snapshot()["cached"] and not warm.cached_bytes()
