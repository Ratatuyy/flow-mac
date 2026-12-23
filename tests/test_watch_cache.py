import contextlib
import hashlib
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from flow import watch_cache as c
from flow.safety import FlowError


@pytest.fixture(autouse=True)
def small_chunks(monkeypatch):
    monkeypatch.setattr(c, 'CHUNK', 16)
    monkeypatch.setattr('flow.power.active_transfer', contextlib.nullcontext)


class Source:
    def __init__(self, data, reads, *, gate=None, checksum=None):
        self.data, self.reads, self.gate = data, reads, gate
        self.closed = False
        self.url = 'https://www.googleapis.com/drive/v3/files/synthetic'
        self.drive = SimpleNamespace(request=lambda *a, **kw: httpx.Response(200,
                json={'size': str(len(data)), 'md5Checksum': checksum or hashlib.md5(data).hexdigest()},
                request=httpx.Request('GET', self.url)))

    def iter_range(self, start, length, stop):
        self.reads.append((start, length))
        if self.gate and start >= 16:
            while not self.gate.wait(.01):
                if stop.is_set():
                    raise FlowError('Подготовка приостановлена')
        if stop.is_set():
            raise FlowError('Подготовка приостановлена')
        yield self.data[start:start + length]

    def close(self):
        self.closed = True


def wait(cache):
    for job in list(cache.jobs.values()):
        job['thread'].join(5)
        assert not job['thread'].is_alive()


def test_cache_status_available_during_checkpoint(tmp_path, monkeypatch):
    cache = c.WatchCache(tmp_path / "cache", reserve=0, limit=4096)
    data = b"sample" * 100
    info = {"ID": "example", "Size": len(data)}
    path = "cloud:sample"
    blocked, proceed = threading.Event(), threading.Event()
    normal = cache.save

    def save(folder, state):
        if state["done"] and not blocked.is_set():
            blocked.set()
            assert proceed.wait(5)
        normal(folder, state)

    monkeypatch.setattr(cache, "save", save)
    cache.prepare(path, info, lambda: Source(data, []))
    try:
        assert blocked.wait(5)
        assert cache.lock.acquire(timeout=1)
        try:
            assert cache.status(path, info)["received"] >= 16
        finally:
            cache.lock.release()
    finally:
        proceed.set()
        wait(cache)
    assert cache.ready(path, info).read_bytes() == data
    cache.close()


def test_verified_copy_is_reused_and_modified_copy_is_rejected(tmp_path):
    data, reads = b'synthetic-movie-payload' * 5, []
    info = {'Size': len(data), 'ID': 'movie', 'ModTime': 'version-1'}
    cache = c.WatchCache(tmp_path / 'cache', reserve=0, limit=1000)
    sources = []
    def source():
        value = Source(data, reads)
        sources.append(value)
        return value
    cache.prepare('cloud:movie.mp4', info, source)
    wait(cache)
    target = cache.ready('cloud:movie.mp4', info)
    assert target.read_bytes() == data
    assert cache.status('cloud:movie.mp4', info)['state'] == 'ready'
    cache.prepare('cloud:movie.mp4', info, source)
    assert len(sources) == 1 and sources[0].closed
    restarted = c.WatchCache(cache.root, reserve=0, limit=1000)
    assert restarted.ready('cloud:movie.mp4', info) == target
    assert restarted.ready('cloud:movie.mp4', {**info, 'ModTime': 'version-2'}) is None
    target.write_bytes(b'bad')
    assert restarted.ready('cloud:movie.mp4', info) is None
    cache.close()


def test_cancel_and_restart_keep_only_durably_completed_chunks(tmp_path):
    data, reads, gate = bytes(range(100)), [], threading.Event()
    info = {'Size': len(data), 'ID': 'movie'}
    cache = c.WatchCache(tmp_path / 'cache', reserve=0, limit=1000, workers=1)
    source = lambda: Source(data, reads, gate=gate)
    cache.prepare('cloud:movie', info, source)
    deadline = time.monotonic() + 3
    while len(reads) < 2 and time.monotonic() < deadline:
        time.sleep(.01)
    cache.cancel('cloud:movie', info)
    wait(cache)
    assert cache.status('cloud:movie', info)['state'] == 'paused'
    cache.close()
    gate.set()
    restarted = c.WatchCache(cache.root, reserve=0, limit=1000, workers=1)
    assert restarted.status('cloud:movie', info)['received'] == 16
    restarted.prepare('cloud:movie', info, source)
    wait(restarted)
    assert reads.count((0, 16)) == 1
    assert restarted.ready('cloud:movie', info).read_bytes() == data
    restarted.close()


def test_checksum_mismatch_never_exposes_corrupt_file_and_retry_redownloads(tmp_path):
    data, reads = b'correct-media', []
    info = {'Size': len(data)}
    cache = c.WatchCache(tmp_path / 'cache', reserve=0, limit=1000)
    cache.prepare('cloud:movie', info, lambda: Source(data, reads, checksum='0' * 32))
    wait(cache)
    assert cache.status('cloud:movie', info)['state'] == 'error'
    assert cache.ready('cloud:movie', info) is None
    cache.prepare('cloud:movie', info, lambda: Source(data, reads))
    wait(cache)
    assert cache.ready('cloud:movie', info).read_bytes() == data
    assert len(reads) == 2
    cache.close()


def test_lru_eviction_respects_current_movie_and_free_space(tmp_path, monkeypatch):
    cache = c.WatchCache(tmp_path / 'cache', reserve=0, limit=40)
    info = {'Size': 20}
    for name in ('first', 'second'):
        cache.prepare('cloud:' + name, info, lambda: Source(b'x' * 20, []))
        wait(cache)
    cache.pinned = c.identity('cloud:first', info)
    cache.prepare('cloud:third', info, lambda: Source(b'y' * 20, []))
    wait(cache)
    assert cache.ready('cloud:first', info)
    assert cache.ready('cloud:second', info) is None
    assert cache.ready('cloud:third', info)
    monkeypatch.setattr(c.shutil, 'disk_usage', lambda root: SimpleNamespace(free=0))
    with pytest.raises(FlowError, match='места'):
        cache.prepare('cloud:fourth', info, lambda: Source(b'z' * 20, []))
    cache.close()


def test_oversized_file_and_symlink_are_rejected_before_network(tmp_path):
    cache = c.WatchCache(tmp_path / 'cache', reserve=0, limit=40)
    with pytest.raises(FlowError, match='лимита'):
        cache.prepare('cloud:movie', {'Size': 100}, lambda: pytest.fail('Network request'))
    linked = tmp_path / 'linked'
    linked.symlink_to(cache.root, target_is_directory=True)
    with pytest.raises(FlowError, match='Небезопасная'):
        c.WatchCache(linked).ready('cloud:movie', {'Size': 100})


def test_removal_during_thread_start_does_not_leave_permanent_preparing(tmp_path, monkeypatch):
    import errno

    cache = c.WatchCache(tmp_path / 'cache', reserve=0, download=True)
    info = {'Size': 20}
    original = cache.folder
    def gone(key):
        if threading.current_thread() is not threading.main_thread():
            raise OSError(errno.ENXIO, 'gone')
        return original(key)

    monkeypatch.setattr(cache, 'folder', gone)
    cache.prepare('cloud:file', info, lambda: pytest.fail('Unexpected network request'))
    wait(cache)
    status = cache.status('cloud:file', info)
    assert status['state'] == 'error' and status['error_errno'] == errno.ENXIO


def test_incomplete_chunk_is_not_recorded_and_retry_reads_only_missing_bytes(tmp_path):
    cache = c.WatchCache(tmp_path / 'cache', reserve=0, workers=1)
    data, reads = b'ab' * 16, []
    info = {'Size': len(data)}

    class ShortSource(Source):
        def iter_range(self, start, length, stop):
            yield from super().iter_range(start, length - (1 if start else 0), stop)

    cache.prepare('cloud:file', info, lambda: ShortSource(data, reads))
    wait(cache)
    status = cache.status('cloud:file', info)
    assert status['state'] == 'error' and status['retryable']
    cache.prepare('cloud:file', info, lambda: Source(data, reads))
    wait(cache)
    assert reads == [(0, 16), (16, 15), (16, 16)]
    assert cache.ready('cloud:file', info).read_bytes() == data
