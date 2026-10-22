import threading

import httpx
import pytest

from flow import drive_stream as d
from flow.safety import FlowError


def reader(monkeypatch, handler, size=100):
    class Drive:
        def __init__(self, *args):
            self.token = 'synthetic-old'
            self.client = httpx.Client(transport=httpx.MockTransport(handler))
        def refresh(self):
            self.token = 'synthetic-new'
        def close(self):
            self.client.close()
    monkeypatch.setattr(d, 'Drive', Drive)
    return d.DriveRanges('gdrive:owned', {'ID': 'owned-id', 'Size': size}, {})


def test_drive_ranges_exact_offset_retries_and_never_returns_partial(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request.headers['Range'])
        return httpx.Response(206, headers={'Content-Range': 'bytes 10-19/100'},
                              content=b'0123456789' if len(calls) > 1 else b'short')
    source = reader(monkeypatch, handler)
    try:
        assert source.read(10, 10, threading.Event()) == b'0123456789'
        assert calls == ['bytes=10-19'] * 2
    finally:
        source.close()


@pytest.mark.parametrize('status,header', [(200, None), (206, 'bytes 0-9/100'), (206, 'bytes 10-19/101')])
def test_wrong_range_is_rejected_before_reading_response_body(monkeypatch, status, header):
    class Unreadable(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail('Must not consume a whole movie when Range is ignored')
    source = reader(monkeypatch, lambda req: httpx.Response(status, headers={'Content-Range': header} if header else {}, stream=Unreadable()))
    try:
        with pytest.raises(FlowError, match='диапазон'):
            source.read(10, 10, threading.Event())
    finally:
        source.close()


def test_refresh_keeps_same_range_and_cancellation_starts_no_request(monkeypatch):
    calls = []
    def handler(request):
        calls.append((request.headers['Range'], request.headers['Authorization']))
        if len(calls) == 1:
            return httpx.Response(401)
        return httpx.Response(206, headers={'Content-Range': 'bytes 10-19/100'}, content=b'x'*10)
    source = reader(monkeypatch, handler)
    try:
        assert source.read(10, 10, threading.Event()) == b'x'*10
        assert calls == [('bytes=10-19', 'Bearer synthetic-old'), ('bytes=10-19', 'Bearer synthetic-new')]
        stop = threading.Event();stop.set()
        with pytest.raises(FlowError, match='завершён'):
            source.read(20, 10, stop)
        assert len(calls) == 2
    finally:
        source.close()


def test_native_parallel_reader_keeps_source_bytes_and_offsets():
    from flow.streaming import ParallelCloudStream
    data = bytes(range(251)) * 1000
    calls = []
    def fetch(offset, length, stop):
        calls.append((offset, length))
        assert not stop.is_set()
        return data[offset:offset+length]
    stream = ParallelCloudStream(None, len(data), fetch=fetch, chunk=16000, workers=4, prefill=32000)
    assert b''.join(stream) == data
    assert sum(n for _, n in calls) == len(data)
    assert stream.stop.is_set()


def test_lookahead_keeps_fetching_beyond_a_slow_first_range():
    from flow.streaming import ParallelCloudStream
    far_started = threading.Event()
    def fetch(offset, length, stop):
        if offset >= 8 * 1024:
            far_started.set()
        if offset == 0:
            assert far_started.wait(2), 'Other workers must not idle behind a slow first range'
        return bytes([offset // 1024]) * length
    stream = ParallelCloudStream(None, 16*1024, fetch=fetch, chunk=1024, workers=3, lookahead=12)
    assert b''.join(stream) == b''.join(bytes([n])*1024 for n in range(16))
    assert far_started.is_set()


def test_original_browser_command_never_encodes_or_scales_video(monkeypatch):
    monkeypatch.setattr("flow.browser_stream.tool", lambda name: name)
    from flow.browser_stream import original_command
    args = original_command('http://127.0.0.1/owned', 125)
    assert args[args.index('-c:v')+1] == 'copy'
    assert args[args.index('-ss')+1] == '125'
    assert '-vf' not in args and '-r' not in args and '-b:v' not in args
    assert args[-1] == 'pipe:1'


def test_remux_pipe_is_exact_and_cancelled_without_disk_movie():
    import sys
    from flow.remux import RemuxStream
    stream = RemuxStream([sys.executable, '-c', "import os;os.write(1,b'owned bytes'*10000)"])
    assert b''.join(stream) == b'owned bytes'*10000
    assert stream.process.poll() == 0
    stream = RemuxStream([sys.executable, '-c', "import os\nwhile True:os.write(1,b'x'*65536)"])
    iterator = iter(stream)
    assert next(iterator)
    iterator.close()
    assert stream.stop.is_set() and stream.process.poll() is not None


def test_remux_failure_is_not_reported_as_success():
    import sys
    from flow.remux import RemuxStream
    with pytest.raises(FlowError, match='упаковать'):
        b''.join(RemuxStream([sys.executable, '-c', 'raise SystemExit(2)']))
