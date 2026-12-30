"""Loopback only. All CDN requests use synthetic data and an in-memory transport."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import re
import threading

import httpx
import pytest

from flow import youtube_stream as ys
from flow.safety import FlowError


def track(key="video", size=0):
    return dict(url="https://r1.example.googlevideo.com/videoplayback?test-only=" + key,
                format_id="18" if key == "video" else "251", ext="mp4" if key == "video" else "webm",
                headers={"User-Agent": "test", "Cookie": "ignored", "Authorization": "ignored",
                         "Referer": "https://example.invalid/private"}, size=size)


def serve(req, data):
    first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", req.headers["Range"]).groups())
    last = min(len(data) - 1, last)
    assert not {"cookie", "authorization"} & set(req.headers)
    assert req.headers["user-agent"] == "test"
    return httpx.Response(206, headers={"Content-Range": f"bytes {first}-{last}/{len(data)}"},
                          content=data[first:last + 1])


@contextmanager
def relay(monkeypatch, cdn, tracks=None, refresh=None, cache_mb=8):
    with httpx.Client(trust_env=False, timeout=4) as client:
        monkeypatch.setattr(ys.httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(cdn))
        stream = ys.Stream(tracks or {"video": track()}, refresh, cache_mb=cache_mb)
        try:
            yield client, stream
        finally:
            stream.close()


def test_unknown_size_head_seeks_and_lru(monkeypatch):
    data = bytes(range(251)) * 9000
    requests = []

    def cdn(req):
        requests.append(req.headers["range"])
        return serve(req, data)

    with relay(monkeypatch, cdn, cache_mb=1) as (client, stream):
        address = stream.urls["video"]
        assert address.startswith("http://127.0.0.1:") and "test-only" not in address
        assert client.head(address).headers["content-length"] == str(len(data))
        assert stream.snapshot()["size"] == len(data)
        result = client.get(address, headers={"range": "bytes=40-100"})
        assert result.status_code == 206 and result.content == data[40:101]
        assert result.headers["content-range"] == f"bytes 40-100/{len(data)}"
        assert requests == [f"bytes=0-{ys._PAGE - 1}"]
        assert client.get(address).content == data
        assert stream.snapshot()["received"] == len(data)
        assert stream.snapshot()["delivered"] == len(data) + 61
        assert 0 < stream.snapshot()["cached"] <= 1024**2
        assert client.get(address, headers={"range": "bytes=-177"}).content == data[-177:]
        assert stream.snapshot()["received"] == len(data)
        assert client.get(address, headers={"range": "bytes=0-3"}).content == data[:4]
        assert stream.snapshot()["received"] > len(data)
        stream.clear_cache()
        assert stream.snapshot()["cached"] == 0
        stream.close()
        assert not stream.urls
        with pytest.raises(httpx.ConnectError):
            client.get(address)


def test_rejects_bad_hosts_tokens_and_ranges(monkeypatch):
    attempts = []
    with relay(monkeypatch, attempts.append, {"video": track(size=17)}) as (client, stream):
        address = stream.urls["video"]
        assert client.get(address.split("/video.")[0] + "/audio.m4a").status_code == 404
        assert client.get(address, headers={"host": "unsafe.invalid"}).status_code == 403
        assert client.get(address, headers={"origin": "https://unsafe.invalid"}).status_code == 403
        for header in ("bytes=-", "bytes=-0", "bytes=4-3", "bytes=17-", "bytes=3-5,9-11", "bytes=1-"+"9"*99):
            response = client.get(address, headers={"range": header})
            assert response.status_code == 416 and response.headers["content-range"] == "bytes */17"
        assert not attempts


@pytest.mark.parametrize("url", ["https://googlevideo.com.invalid", "https://evil@googlevideo.com",
                                 "https://googlevideo.com:8080", "https://localhost", "http://googlevideo.com",
                                 "https://googlevideo.com\\@evil.invalid"])
def test_untrusted_sources_and_redirects_never_requested(monkeypatch, url):
    with pytest.raises(FlowError):
        ys.Stream({"video": track() | {"url": url}}, None)
    requests = []

    def redirect(req):
        requests.append(req)
        return httpx.Response(302, headers={"Location": url})

    with relay(monkeypatch, redirect) as (client, stream):
        assert client.get(stream.urls["video"]).status_code == 502
        assert len(requests) == 1


def test_subtitles_and_audio_are_independent(monkeypatch):
    data = b"WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nCaption\n"
    tracks = dict(video=track(), audio=track("audio"),
                  sub=dict(ext="vtt", format_id="ru", url="https://www.youtube.com/api/timedtext?test"))
    calls = []

    def cdn(req):
        calls.append(req.url.host)
        if req.url.host == "www.youtube.com":
            assert "range" not in req.headers
            return httpx.Response(200, content=data)
        return serve(req, b"audio" if req.url.params["test-only"] == "audio" else b"video")

    with relay(monkeypatch, cdn, tracks) as (client, stream):
        assert client.get(stream.urls["audio"]).content == b"audio"
        assert client.get(stream.urls["video"]).content == b"video"
        assert client.get(stream.urls["sub"]).content == data
        assert client.get(stream.urls["sub"], headers={"range": "bytes=5-"}).content == data[5:]
        assert stream.snapshot()["size"] == 10 and len(calls) == 3


def test_one_refresh_for_concurrent_tracks_and_no_url_leaks(monkeypatch, caplog):
    tracks = dict(video=track(), audio=track("audio"))
    renewed = []
    barrier = threading.Barrier(2)

    def refresh():
        renewed.append(True)
        return {k: t | {"url": t["url"] + "-fresh"} for k, t in tracks.items()}

    def cdn(req):
        if not req.url.params["test-only"].endswith("-fresh"):
            barrier.wait(timeout=1)
            return httpx.Response(403)
        return serve(req, b"new")

    with relay(monkeypatch, cdn, tracks, refresh) as (client, stream), ThreadPoolExecutor(2) as pool:
        stream.prepare_playback()
        assert [r.content for r in pool.map(client.get, stream.urls.values())] == [b"new", b"new"]
        assert renewed == [True] and "test-only" not in caplog.text and "test-only" not in str(stream.snapshot())


def test_playback_checks_audio_before_publishing_and_redacts_failed_urls(monkeypatch, caplog):
    tracks = dict(video=track(size=5), audio=track("audio", 5),
                  sub=dict(ext="vtt", format_id="fr", url="https://www.youtube.com/api/timedtext?test-only"))
    calls = []

    def cdn(req):
        calls.append(req.url.params["test-only"])
        return serve(req, b"video") if req.url.params["test-only"] == "video" else httpx.Response(403)

    with relay(monkeypatch, cdn, tracks) as (_, stream):
        with pytest.raises(FlowError, match="YouTube") as failure:
            stream.prepare_playback()
        assert "test-only" not in str(failure.value) + caplog.text
        assert calls.count("audio") == 1 and set(calls) <= {"video", "audio"}
        assert stream.snapshot()["delivered"] == 0


def test_playback_deadline_does_not_wait_for_a_blocked_cdn(monkeypatch):
    release = threading.Event()

    def stalled(req):
        release.wait(2)
        return serve(req, b"late")

    with relay(monkeypatch, stalled) as (_, stream):
        try:
            with pytest.raises(FlowError, match="YouTube"):
                stream.prepare_playback(timeout=.05)
        finally:
            release.set()


def test_playback_does_not_publish_a_portal_as_video(monkeypatch):
    def portal(req):
        return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"},
                              content=b"<html>not a video</html>")

    with relay(monkeypatch, portal) as (_, stream):
        with pytest.raises(FlowError, match="YouTube"):
            stream.prepare_playback()
        assert stream.snapshot()["cached"] == 0


def test_playback_with_no_disk_room_serves_cached_headers_and_data(monkeypatch):
    from types import SimpleNamespace
    from flow import youtube_buffer as yb
    monkeypatch.setattr(yb.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    calls = []

    def cdn(req):
        calls.append(req.headers["Range"])
        return serve(req, b"play")

    with relay(monkeypatch, cdn, {"video": track(), "audio": track("audio")}) as (client, stream):
        stream.configure("example_123", yb.BufferPolicy(keep=True), full=True)
        stream.prepare_playback()
        assert stream._disk is None
        for url in stream.urls.values():
            assert client.head(url).headers["content-length"] == "4"
            result = client.get(url, headers={"Range": "bytes=0-"})
            assert result.status_code == 206 and result.content == b"play"
        assert len(calls) == 2


def test_renewal_rejects_mismatched_format(monkeypatch):
    changed = dict(video=track() | {"format_id": "375"})
    with relay(monkeypatch, lambda req: httpx.Response(403), refresh=lambda: changed) as (client, stream):
        assert client.get(stream.urls["video"]).status_code == 502
        assert stream.snapshot()["cached"] == 0


def test_second_consumer_joins_active_read_and_resumes_truncated_ranges(monkeypatch):
    data = bytes(range(239)) * 2600
    attempts = []
    started, release = threading.Event(), threading.Event()

    def cdn(req):
        attempts.append(req.headers["range"])
        if len(attempts) == 1:
            started.set()
            assert release.wait(timeout=1)
            return httpx.Response(206, headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}",
                                                "Content-Length": str(len(data))}, content=data[:ys._PAGE])
        return serve(req, data)

    with relay(monkeypatch, cdn, {"video": track(size=len(data))}) as (client, stream), ThreadPoolExecutor(2) as pool:
        first = pool.submit(client.get, stream.urls["video"])
        assert started.wait(timeout=1)
        second = pool.submit(client.get, stream.urls["video"])
        assert stream.snapshot()["cached"] == 0
        release.set()
        assert first.result().content == second.result().content == data
        assert attempts == [f"bytes=0-{len(data)-1}", f"bytes={ys._PAGE}-{len(data)-1}"]
        assert stream.snapshot()["received"] == len(data)


@pytest.mark.parametrize("first,last,total", [(1, 3, 4), (0, 3, 9), (0, 8, 9)])
def test_inconsistent_bytes_never_enter_cache(monkeypatch, first, last, total):
    def cdn(req):
        return httpx.Response(206, headers={"Content-Range": f"bytes {first}-{last}/{total}"}, content=b"bad!")

    with relay(monkeypatch, cdn, {"video": track(size=4)}) as (client, stream):
        assert client.get(stream.urls["video"]).status_code == 502
        assert not stream.snapshot()["cached"]
