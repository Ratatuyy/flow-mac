"""Offline checks for the public poster fetcher. Never contact YouTube here."""

import logging
from types import SimpleNamespace

import httpx
import pytest

from flow import youtube_cover as cover

VIDEO = "example_123"


def header(width=320, height=180):
    # Enough of a synthetic JPEG header for the size guard, including APP0.
    return (b"\xff\xd8\xff\xe0\x00\x04xx\xff\xc0\x00\x0b\x08" + height.to_bytes(2, "big")
            + width.to_bytes(2, "big") + b"\x01\x01\x11\x00\xff\xd9")


def jpeg(data, **headers):
    return httpx.Response(200, headers={"content-type": "image/jpeg", **headers}, stream=httpx.ByteStream(data))


@pytest.fixture
def network(monkeypatch):
    cover._load.cache_clear()
    requests, responses = [], []

    def handle(pool, request):
        requests.append(request)
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    yield requests, responses
    cover._load.cache_clear()


@pytest.mark.parametrize("invalid", [None, "", "https://youtu.be/" + VIDEO, "../a/../../", "x" * 12, "Ю" * 11,
                                     "x" * 10 + "\n", VIDEO + "?t=99", "bad/file-id"])
def test_strict_id_only(invalid, network):
    assert cover.fetch(invalid) is None
    assert not network[0]


def test_public_poster_only_and_bounded_cache(network, caplog, monkeypatch):
    now = [60]
    monkeypatch.setattr(cover, "time", SimpleNamespace(monotonic=lambda: now[0]))
    requests, responses = network
    responses.extend([jpeg(header()), jpeg(header(480, 360))])
    with caplog.at_level(logging.INFO, logger="httpx"):
        assert cover.fetch(VIDEO) == cover.fetch(VIDEO) == header()
        assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == f"https://i.ytimg.com/vi/{VIDEO}/mqdefault.jpg"
    assert all(h not in request.headers for h in ("cookie", "authorization", "referer"))
    assert request.extensions["timeout"]["connect"] <= 5
    assert VIDEO not in caplog.text
    now[0] += 610
    assert cover.fetch(VIDEO) == header(480, 360)
    for index in range(10):
        responses.append(jpeg(header()))
        assert cover.fetch(f"{index:011}") == header()
    assert cover._load.cache_info().currsize == 8


@pytest.mark.parametrize("unavailable", [httpx.Response(404), jpeg(header(120, 90)), jpeg(header(65000, 65000)),
                                         jpeg(b"\xff\xd8\xff\xe0\xff\xff\xff\xd9"), jpeg(b"")])
def test_fallback_skips_placeholder_or_invalid_image(network, unavailable):
    requests, responses = network
    responses.extend([unavailable, jpeg(header(480, 360))])
    assert cover.fetch(VIDEO) == header(480, 360)
    assert str(requests[-1].url) == f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://example.invalid/"}), httpx.Response(500),
    httpx.ReadTimeout("slow"), jpeg(header(), **{"content-encoding": "gzip"}),
    jpeg(header(), **{"content-type": "text/html"}), jpeg(header(), **{"content-length": "999999"}),
    jpeg(header(), **{"content-length": "invalid"}), jpeg(b"x" * (96 * 1024 + 1)),
])
def test_failures_do_not_follow_redirects_or_prevent_retry(network, response):
    requests, responses = network
    responses.extend((response, jpeg(header())))
    assert cover.fetch(VIDEO) is None
    assert len(requests) == 1
    assert cover.fetch(VIDEO) == header()
    assert len(requests) == 2


def test_total_deadline(network, monkeypatch):
    times = iter([0, 0, 0, 9])
    monkeypatch.setattr(cover, "time", SimpleNamespace(monotonic=lambda: next(times)))
    network[1].append(jpeg(header()))
    assert cover.fetch(VIDEO) is None
