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
        offset = 10 if len(calls) == 1 else 15
        return httpx.Response(206, headers={'Content-Range': f'bytes {offset}-19/100'},
                              content=b'01234' if len(calls) == 1 else b'56789')
    source = reader(monkeypatch, handler)
    try:
        assert source.read(10, 10, threading.Event()) == b'0123456789'
        assert calls == ['bytes=10-19', 'bytes=15-19']
    finally:
        source.close()


def test_visual_counter_is_exact_and_its_failure_does_not_break_playback(monkeypatch):
    payload = b'x' * 150000
    source = reader(monkeypatch, lambda request: httpx.Response(206,
        headers={'Content-Range': f'bytes 0-{len(payload)-1}/{len(payload)}'}, content=payload), size=len(payload))
    counts = []
    source.on_bytes = counts.append
    try:
        assert source.read(0, len(payload), threading.Event()) == payload
        assert sum(counts) == len(payload)
        source.on_bytes = lambda amount: (_ for _ in ()).throw(RuntimeError('Optional statistics failed'))
        assert source.read(0, len(payload), threading.Event()) == payload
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



def test_range_recovers_more_than_three_network_failures_and_transient_403(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request.headers['Range'])
        if len(calls) <= 4:
            raise httpx.ReadTimeout('synthetic private request')
        if len(calls) == 5:
            return httpx.Response(403, json={'error': {'errors': [{'reason': 'userRateLimitExceeded'}]}})
        return httpx.Response(206, headers={'Content-Range': 'bytes 10-19/100'}, content=b'0123456789')
    class NoDelay:
        def is_set(self): return False
        def wait(self, seconds): return False
    source = reader(monkeypatch, handler)
    try:
        assert source.read(10, 10, NoDelay()) == b'0123456789'
        assert len(calls) == 6
    finally:
        source.close()


def test_quota_denial_does_not_retry_or_expose_google_body(monkeypatch):
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(403, json={'error': {'errors': [{'reason': 'downloadQuotaExceeded'}],
                                                  'message': 'private example'}})
    source = reader(monkeypatch, handler)
    try:
        with pytest.raises(FlowError, match='квоту') as error:
            source.read(10, 10, threading.Event())
        assert 'private example' not in str(error.value) and len(calls) == 1
    finally:
        source.close()


def test_interrupted_range_continues_after_last_verified_byte(monkeypatch):
    data = bytes(range(251)) * 400
    calls = []
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield data[:65536]
            raise httpx.ReadError('synthetic interruption')
    def handler(request):
        calls.append(request.headers['Range'])
        start = 0 if len(calls) == 1 else 65536
        kwargs = {'stream': Interrupted()} if len(calls) == 1 else {'content': data[start:]}
        return httpx.Response(206, headers={'Content-Range': f'bytes {start}-{len(data)-1}/{len(data)}'}, **kwargs)
    source = reader(monkeypatch, handler, len(data))
    try:
        assert source.read(0, len(data), threading.Event()) == data
        assert calls == [f'bytes=0-{len(data)-1}', f'bytes=65536-{len(data)-1}']
    finally:
        source.close()


def test_large_stream_uses_bounded_continuous_windows(monkeypatch):
    monkeypatch.setattr(d, 'WINDOW', 10)
    data = bytes(range(25))
    calls = []
    def handler(request):
        value = request.headers['Range'];calls.append(value)
        start, end = map(int, value.removeprefix('bytes=').split('-'))
        return httpx.Response(206, headers={'Content-Range': f'bytes {start}-{end}/25'}, content=data[start:end+1])
    source = reader(monkeypatch, handler, 25)
    try:
        assert b''.join(source.iter_range(0, 25, threading.Event())) == data
        assert calls == ['bytes=0-9', 'bytes=10-19', 'bytes=20-24']
    finally:
        source.close()


def test_media_ranges_retire_connections_without_changing_bytes(monkeypatch):
    """A real HTTP/1.1 pool must not pin subsequent ranges to a slow connection."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    payload = bytes(range(251)) * 1000
    peers = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_GET(self):
            peers.append(self.client_address)
            start, end = map(int, self.headers['Range'].removeprefix('bytes=').split('-'))
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
            self.send_header('Content-Length', str(end - start + 1))
            self.end_headers()
            self.wfile.write(payload[start:end + 1])

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    source = reader(monkeypatch, lambda r: None, len(payload))
    source.drive.client.close()
    source.drive.client = httpx.Client(trust_env=False)
    source.url = f'http://127.0.0.1:{server.server_port}/owned'
    try:
        stop = threading.Event()
        assert source.read(0, 125500, stop) + source.read(125500, 125500, stop) == payload
        assert len(peers) == 2 and peers[0] != peers[1]
    finally:
        source.close()
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize('always_slow', [False, True])
def test_slow_range_resumes_exact_bytes_with_bounded_reconnects(monkeypatch, always_slow):
    from types import SimpleNamespace
    now = [0.0]
    monkeypatch.setattr(d, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    payload = bytes(range(256)) * 4096
    calls, counts = [], []

    class Body(httpx.SyncByteStream):
        def __init__(self, start, slow):
            self.start, self.slow = start, slow

        def __iter__(self):
            for i in range(self.start, len(payload), 65536):
                now[0] += 5 if self.slow else .01
                yield payload[i:i + 65536]

    def handler(request):
        start = int(request.headers['Range'].split('=')[1].split('-')[0])
        calls.append(start)
        return httpx.Response(206, headers={'Content-Range': f'bytes {start}-{len(payload)-1}/{len(payload)}'},
                              stream=Body(start, always_slow or len(calls) == 1))

    source = reader(monkeypatch, handler, len(payload))
    source.on_bytes = counts.append
    try:
        assert source.read(0, len(payload), threading.Event()) == payload
        assert calls == ([0, 65536, 131072] if always_slow else [0, 65536])
        assert sum(counts) == len(payload)  # No discarded or duplicated partial bytes.
    finally:
        source.close()


def test_consumer_backpressure_never_counts_as_a_slow_cloud_read(monkeypatch):
    from types import SimpleNamespace
    now = [0.0]
    monkeypatch.setattr(d, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    payload = b'x' * 1024**2
    calls = []

    def handler(request):
        calls.append(request.headers['Range'])
        return httpx.Response(206, headers={'Content-Range': f'bytes 0-{len(payload)-1}/{len(payload)}'}, content=payload)

    source = reader(monkeypatch, handler, len(payload))
    blocks = []
    try:
        for block in source.iter_range(0, len(payload), threading.Event()):
            blocks.append(block)
            now[0] += 100  # Paused player / slow disk, with no cloud wait.
        assert b''.join(blocks) == payload and len(calls) == 1
    finally:
        source.close()
