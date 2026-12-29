"""Synthetic media and in-process fake Drive reads only."""
import http.client
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from flow import strip_cloud as cloud

PATH = "drive:clips/private.mp4"


class FakeDrive:
    def __init__(self, data):
        self.data = data
        self.drive = SimpleNamespace(client=object())
        self.closed = threading.Event()
        self.requests = []

    def iter_range(self, start, length, stop):
        self.requests.append((start, length))
        for pos in range(start, start + length, 65536):
            if stop.is_set():
                return
            yield self.data[pos:min(start + length, pos + 65536)]

    def close(self):
        self.closed.set()

    def info(self):
        return {"ID": "synthetic", "ModTime": "now", "Size": len(self.data)}


@pytest.fixture
def source(tmp_path, monkeypatch):
    if not (ffmpeg := shutil.which("ffmpeg")) or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg is optional")
    movie = tmp_path / "test.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=8:d=10",
                    "-threads", "1", "-c:v", "mpeg4", "-g", "12", "-bf", "0", str(movie)], check=True)
    drive = FakeDrive(movie.read_bytes())
    monkeypatch.setattr(cloud, "drive_ranges", lambda path, info: drive)
    return drive


def test_small_stream_and_resume(source):
    frames = list(cloud.iter_frames(PATH, source.info(), lambda: False))
    assert source.closed.wait(1)
    assert [at for _, at, _ in frames] == [i / 4 for i in range(40)]
    assert all(seconds == 10 and jpeg.startswith(b"\xff\xd8") for seconds, _, jpeg in frames)
    assert all(len(jpeg) < 128 * 1024 for _, _, jpeg in frames)
    assert source.requests.count((0, cloud.HEADER_SIZE)) == 1
    assert list(cloud.iter_frames(PATH, source.info(), lambda: False, start=3.501)) == frames[15:]


def test_sparse_keyframes_and_cancellation(source, monkeypatch):
    monkeypatch.setattr(cloud, "_SEQUENTIAL_LIMIT", 1)
    frames = list(cloud.iter_frames(PATH, source.info(), lambda: False))
    # Seek targets are even seconds but the source only has a keyframe
    # every 1.5 seconds. Report the frame actually decoded.
    assert [at for _, at, _ in frames] == [0, 1.5, 3, 6, 7.5]
    assert source.requests.count((0, cloud.HEADER_SIZE)) == 1
    stop = threading.Event()
    partial = cloud.iter_frames(PATH, source.info(), stop.is_set, start=2.1)
    assert next(partial) == frames[2]
    stop.set()
    assert not list(partial)


def test_shared_denied_empty_local_or_cancelled_never_open(monkeypatch):
    def unexpected(*args):
        pytest.fail("unapproved Drive request")
    monkeypatch.setattr(cloud, "_Relay", unexpected)
    info = FakeDrive(b"body").info()
    for path in ["/tmp/movie.mp4", "flowshare-" + "a" * 32 + ":test.mp4", "drive:a/../b", "https://x/y"]:
        assert not list(cloud.iter_frames(path, info, lambda: False))
    for fields in [dict(CanDownload=False), dict(Size=0), dict(ID=""), dict(ModTime=""),
                   dict(IsDir=True), dict(Unavailable="denied")]:
        assert not list(cloud.iter_frames(PATH, info | fields, lambda: False))
    assert not list(cloud.iter_frames(PATH, info, lambda: True))


def test_relay_only_accepts_current_capability(monkeypatch):
    source = FakeDrive(b"1234567")
    monkeypatch.setattr(cloud, "drive_ranges", lambda *args: source)
    with cloud._Relay(PATH, source.info()) as relay:
        relay.lease = cloud.FrameLease(PATH, "", 7, "synthetic")

        def fetch(path, **headers):
            client = http.client.HTTPConnection(relay.host, timeout=2)
            try:
                client.request("GET", path, headers=headers)
                response = client.getresponse()
                return response.status, response.read()
            finally:
                client.close()

        url = "/" + relay.lease.key
        assert fetch("/media")[0] == 404
        assert fetch(url + "?path=elsewhere")[0] == 404
        assert fetch(url, Host="example.invalid")[0] == 404
        assert fetch(url, Range="bytes=7-")[0] == 416
        assert not source.requests
        assert fetch(url, Range="bytes=2-4") == (206, b"345")
        relay.lease = None
        assert fetch(url)[0] == 404
    assert source.closed.wait(1)


def test_interruption_is_retryable_and_silent_drive_does_not_block(source, monkeypatch):
    def fail(*args):
        raise OSError("network offline")

    monkeypatch.setattr(source, "iter_range", fail)
    with pytest.raises(ConnectionError):
        list(cloud.iter_frames(PATH, source.info(), lambda: False))

    release = threading.Event()
    pending = threading.Event()

    def delayed(*args):
        pending.set()
        release.wait(5)
        return ()

    monkeypatch.setattr(source, "iter_range", delayed)
    start = time.monotonic()
    try:
        assert not list(cloud.iter_frames(PATH, source.info(), pending.is_set))
        assert pending.is_set()
        assert time.monotonic() - start < 2
    finally:
        release.set()


def test_high_bitrate_probes_cover_tail_within_total_budget(monkeypatch):
    calls = []
    info = dict(Size=5000 * cloud._MIB, ID="synthetic", ModTime="now", Info={"duration": 3600})

    def costly(relay, stop, at, step, sequential):
        assert not sequential
        assert relay.remaining >= 2 * cloud._MIB
        relay.remaining -= 2 * cloud._MIB
        calls.append(at)
        yield at, b"test"

    monkeypatch.setattr(cloud, "_frames", costly)
    frames = list(cloud.iter_frames(PATH, info, lambda: False))
    assert len(frames) == len(calls) <= 96
    assert calls[0] == 0 and calls[-1] > 3500

    def unsupported(*args):
        calls.append(0)
        yield from ()

    calls.clear()
    monkeypatch.setattr(cloud, "_frames", unsupported)
    assert not list(cloud.iter_frames(PATH, info, lambda: False))
    assert len(calls) == 3
