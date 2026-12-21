import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from flow import engines
from flow.safety import FlowError
from flow.worker import transient_network_error


def test_resume_reads_multiple_real_http_responses_to_the_end(tmp_path):
    data = b'abcdefghijkl'
    (tmp_path / 'test.bin.part').write_bytes(data[:3])
    (tmp_path / 'resume.json').write_text(json.dumps({'etag': '"v1"'}))
    requests, totals = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.headers.get('Range'), self.headers.get('If-Range')))
            first = int(self.headers['Range'][6:-1])
            self.send_response(206)
            self.send_header('ETag', '"v1"')
            self.send_header('Content-Range', f'bytes {first}-{first+2}/{len(data)}')
            self.send_header('Content-Length', '3')
            self.end_headers()
            self.wfile.write(data[first:first+3])

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            target = engines.direct(f'http://127.0.0.1:{server.server_port}/test.bin', tmp_path, {},
                                    lambda: None, lambda *a, **kw: totals.append(kw['total']))
        finally:
            server.shutdown()
            thread.join(3)
    assert target.read_bytes() == data
    assert totals == [12, 12, 12]
    assert requests == [(f'bytes={start}-', '"v1"') for start in (3, 6, 9)]


def fake_http(monkeypatch, response):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: response))
    monkeypatch.setattr(engines.httpx, 'Client', lambda **kw: client)


@pytest.mark.parametrize('value,etag', [
    ('bytes 0-2/6', '"v1"'), ('bytes 3-4/6', '"v1"'), ('bytes 3-5/5', '"v1"'),
    ('bytes 3-5/*', '"v1"'), ('bytes 3-5/9', '"v1"'), ('bytes 3-5/6', '"v2"')
])
def test_reject_malformed_ranges_and_replaced_versions_before_append(tmp_path, monkeypatch, value, etag):
    part = tmp_path / 'item.part'
    part.write_bytes(b'abc')
    (tmp_path / 'resume.json').write_text(json.dumps({'etag': '"v1"', 'total': 6}))
    fake_http(monkeypatch, httpx.Response(206, headers={'ETag': etag, 'Content-Range': value}, content=b'def'))
    with pytest.raises(FlowError):
        engines.direct('https://example.test/item', tmp_path, {}, lambda: None, lambda *a, **kw: None)
    assert part.read_bytes() == b'abc'
    assert not (tmp_path / 'direct-ready').exists()


@pytest.mark.parametrize('name', ['item', 'direct-ready', 'resume.json', 'resume.tmp'])
def test_full_response_replaces_prefix_without_control_file_collision(tmp_path, monkeypatch, name):
    (tmp_path / (name + '.part')).write_bytes(b'abc')
    (tmp_path / 'resume.json').write_text(json.dumps({'etag': '"v1"'}))
    fake_http(monkeypatch, httpx.Response(200, headers={'ETag': '"v2"'}, content=b'new data'))
    target = engines.direct('https://example.test/' + name, tmp_path, {}, lambda: None, lambda *a, **kw: None)
    assert target.read_bytes() == b'new data'


@pytest.mark.parametrize('code,retry', [(403, False), (404, False), (429, True), (503, True)])
def test_permanent_http_errors_do_not_hold_queue_for_repeated_requests(code, retry):
    response = httpx.Response(code, request=httpx.Request('GET', 'https://example.test/item'))
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    assert transient_network_error(exc.value, str(exc.value)) is retry


def test_network_drop_restarts_at_actual_prefix(tmp_path):
    data = bytes(range(256)) * 3072
    offsets = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            resume = self.headers.get('Range')
            first = int(resume[6:-1]) if resume else 0
            offsets.append(first)
            self.send_response(206 if resume else 200)
            if resume:
                self.send_header('Content-Range', f'bytes {first}-{len(data)-1}/{len(data)}')
            self.send_header('Content-Length', str(len(data) - first))
            self.send_header('ETag', '"v1"')
            self.end_headers()
            self.wfile.write(data[first:] if resume else data[:360000])

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def run():
                return engines.direct(f'http://127.0.0.1:{server.server_port}/item', tmp_path, {},
                                      lambda: None, lambda *a, **kw: None)
            with pytest.raises(httpx.TransportError):
                run()
            prefix = (tmp_path / 'item.part').stat().st_size
            assert 0 < prefix < len(data)
            assert not (tmp_path / 'item').exists()
            assert run().read_bytes() == data
            assert offsets == [0, prefix]
        finally:
            server.shutdown()
            thread.join(3)


def test_stream_mode_never_publishes_partial_range(monkeypatch):
    import io
    from contextlib import nullcontext
    from types import SimpleNamespace

    response = httpx.Response(206, headers={'Content-Range': 'bytes 0-2/8'}, content=b'abc',
                              request=httpx.Request('GET', 'https://example.test/item'))
    child = SimpleNamespace(stdin=io.BytesIO(), stderr=io.BytesIO())
    monkeypatch.setattr(engines, 'tool', lambda name: name)
    monkeypatch.setattr(engines, 'stat_file', lambda dest: None)
    monkeypatch.setattr(engines.subprocess, 'Popen', lambda *a, **kw: child)
    monkeypatch.setattr(engines.httpx, 'stream', lambda *a, **kw: nullcontext(response))
    monkeypatch.setattr(engines, 'terminate', lambda p: None)
    monkeypatch.setattr(engines, 'run', lambda *a, **kw: pytest.fail('Published partial data'))
    with pytest.raises(FlowError, match='надёжный режим'):
        engines.stream_direct('https://example.test/item', 'drive:target', lambda: None, lambda *a, **kw: None)
    assert not child.stdin.getvalue()
