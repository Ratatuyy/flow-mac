import http.server
import threading
import httpx
import pytest
from flow.watch import Handler, token
from flow.config import save_config


@pytest.fixture(autouse=True)
def clear_watch_cache():
    from flow.watch import METADATA, STREAM_ERRORS

    METADATA.values.clear()
    STREAM_ERRORS.values.clear()


def test_quota_before_first_byte_returns_clear_error(tmp_path, monkeypatch):
    shim = tmp_path / "rclone-failure"
    shim.write_text(
        "#!/usr/bin/env python3\nimport sys\nsys.stderr.write('googleapi: Error 403: Quota exceeded rateLimitExceeded')\nsys.exit(1)\n"
    )
    shim.chmod(0o700)
    monkeypatch.setattr("flow.watch.stat_file", lambda p: {"Size": 100, "IsDir": False})
    monkeypatch.setattr("flow.watch.tool", lambda name: str(shim))
    save_config({"watch_root": "gdrive:test"})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    params = {"token": token(), "path": "video.mp4"}
    try:
        response = httpx.get(base + "/media", params=params, headers={"Range": "bytes=0-9"}, trust_env=False)
        assert response.status_code == 503
        assert response.json()["code"] == "rate_limit"
        assert "Google Drive" in response.json()["error"]
        problem = httpx.get(base + "/api/media-error", params=params, trust_env=False).json()["problem"]
        assert problem["code"] == "rate_limit"
    finally:
        server.shutdown()
        server.server_close()


def test_listing_metadata_reused_without_extra_stat(monkeypatch):
    from flow.watch import folder_entries, METADATA

    files = [{"Name": "video.mp4", "Path": "video.mp4", "Size": 100, "IsDir": False}]
    calls = []
    monkeypatch.setattr("flow.watch.listing", lambda path, **kw: calls.append(path) or files)
    assert folder_entries("gdrive:Folder") == files
    assert folder_entries("gdrive:Folder") == files
    assert calls == ["gdrive:Folder"]
    assert METADATA.get(("stat", "gdrive:Folder/video.mp4"), lambda: pytest.fail("Unexpected request"))["Size"] == 100


def test_cloud_rate_limit_is_not_storage_full():
    from flow.cloud_errors import cloud_problem

    assert cloud_problem("rateLimitExceeded")["code"] == "rate_limit"
    assert cloud_problem("storageQuotaExceeded")["code"] == "storage_full"
    assert cloud_problem("invalid_grant")["code"] == "authorization"


def test_watch_range_auth_and_path_traversal(tmp_path, monkeypatch):
    p = tmp_path / "video.mp4"
    p.write_bytes(bytes(range(256)) * 40000)
    monkeypatch.setattr("flow.watch.stat_file", lambda path: {"Size": p.stat().st_size, "IsDir": False})
    monkeypatch.setattr("flow.watch.tool", lambda name: "/bin/cat")
    # Use a tiny executable shim to honour rclone cat's offset/count without contacting a cloud.
    shim = tmp_path / "rclone-test"
    shim.write_text(
        "#!/usr/bin/env python3\nimport sys\np="
        + repr(str(p))
        + '\na=sys.argv\no=int(a[a.index("--offset")+1]);n=int(a[a.index("--count")+1])\nsys.stdout.buffer.write(open(p,"rb").read()[o:o+n])\n'
    )
    shim.chmod(0o700)
    monkeypatch.setattr("flow.watch.tool", lambda name: str(shim))
    save_config({"watch_root": "gdrive:test"})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert httpx.get(base + "/health", trust_env=False).status_code == 403
        r = httpx.get(
            base + "/media",
            params={"token": token(), "path": "video.mp4"},
            headers={"Range": "bytes=10-99"},
            trust_env=False,
        )
        assert r.status_code == 206 and r.content == p.read_bytes()[10:100]
        assert r.headers["Content-Range"] == f"bytes 10-99/{p.stat().st_size}"
        r = httpx.get(
            base + "/media",
            params={"token": token(), "path": "video.mp4"},
            headers={"Range": "bytes=123-8388730"},
            trust_env=False,
            timeout=20,
        )
        assert r.status_code == 206 and r.content == p.read_bytes()[123:8388731]
        r = httpx.get(base + "/media", params={"token": token(), "path": "../outside"}, trust_env=False)
        assert r.status_code == 502
        r = httpx.get(
            base + "/media",
            params={"token": token(), "path": "video.mp4"},
            headers={"Range": "bytes=99999999-"},
            trust_env=False,
        )
        assert r.status_code == 416
        r = httpx.get(base + "/health", params={"token": token()}, headers={"Host": "evil.example"}, trust_env=False)
        assert r.status_code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_positions_are_atomic_and_scoped_to_library():
    from flow.watch import watch_positions
    from flow.db import Database
    from concurrent.futures import ThreadPoolExecutor

    Database().set_setting("watch_positions", {"episode.mp4": 42})
    assert watch_positions("gdrive:A") == {"episode.mp4": 42}
    assert watch_positions("gdrive:B") == {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda n: watch_positions("gdrive:B", f"{n}.mp4", n), range(12)))
    assert len(watch_positions("gdrive:B")) == 12
    assert watch_positions("gdrive:A")["episode.mp4"] == 42


def test_original_browser_mode_preserves_source_metadata_auth_and_pipe(monkeypatch):
    import sys
    from flow.watch import WatchServer
    metadata = {'duration': 600, 'width': 3840, 'height': 1600, 'codec': 'hevc', 'audio_only': False}
    monkeypatch.setattr('flow.browser_stream.probe', lambda url: dict(metadata))
    monkeypatch.setattr('flow.browser_stream.original_command',
                        lambda url, start: [sys.executable, '-c', "import os;os.write(1,b'owned mp4 bytes')", 'hvc1'])
    server = WatchServer(('127.0.0.1', 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    params = {'token': token(), 'path': 'owned.mkv'}
    try:
        response = httpx.post(base+'/api/browser-start', params=params,
                              json={'path': 'owned.mkv', 'quality': 'original'}, trust_env=False)
        assert response.json() == {'mode': 'original', **metadata}
        assert httpx.get(base+'/browser-original', trust_env=False).status_code == 403
        response = httpx.get(base+'/browser-original', params=params, trust_env=False)
        assert response.status_code == 200 and response.content == b'owned mp4 bytes'
        assert response.headers['Content-Type'] == 'video/mp4'
        assert not server.active_streams
        assert httpx.head(base+'/browser-original', params=params, trust_env=False).content == b''
        assert httpx.get(base+'/browser-original', params={**params, 'start': 'nan'}, trust_env=False).status_code == 502
        metadata['codec'] = 'unsupported'
        response = httpx.post(base+'/api/browser-start', params=params,
                              json={'path': 'other.mkv', 'quality': 'original'}, trust_env=False)
        assert response.status_code == 400  # Never silently downscale.
        metadata['audio_only'] = True
        response = httpx.post(base+'/api/browser-start', params=params,
                              json={'path': 'owned.mp3', 'quality': 'original'}, trust_env=False)
        assert response.json() == {'mode': 'direct'}
    finally:
        server.shutdown();server.server_close()


def test_explicit_refresh_bypasses_listing_cache(monkeypatch):
    from flow.watch import folder_entries

    calls = []
    monkeypatch.setattr("flow.watch.listing", lambda *a, **kw: calls.append(1) or [])
    folder_entries("gdrive:own")
    folder_entries("gdrive:own")
    folder_entries("gdrive:own", refresh=True)
    assert len(calls) == 2


def test_open_player_requires_local_origin_and_uses_literal_args(monkeypatch):
    import subprocess

    calls = []
    monkeypatch.setattr("flow.watch.external_player", lambda: "IINA")
    monkeypatch.setattr(
        "flow.watch.subprocess.run", lambda args, **kw: calls.append(args) or subprocess.CompletedProcess(args, 0)
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        params = {"token": token()}
        body = {"path": "one $(untrusted).mp4"}
        assert (
            httpx.post(
                base + "/api/open-player",
                params=params,
                json=body,
                headers={"Origin": "https://evil.example"},
                trust_env=False,
            ).status_code
            == 403
        )
        assert calls == []
        assert (
            httpx.post(base + "/api/open-player", params=params, json=body, trust_env=False).json()["opened"] == "IINA"
        )
        from urllib.parse import parse_qs, urlsplit
        assert calls[0][:3] == ["/usr/bin/open", "-a", "IINA"]
        options = parse_qs(urlsplit(calls[0][-1]).query)
        assert options['mpv_cache-pause-wait'] == ['30']
        assert options['mpv_demuxer-max-bytes'] == [str(512*1024**2)]
        assert "%24%28untrusted%29" in options['url'][0]
        assert (
            httpx.post(
                base + "/api/open-player", params=params, json={"path": "../outside"}, trust_env=False
            ).status_code
            == 400
        )
    finally:
        server.shutdown()
        server.server_close()


def test_browser_stream_routes_auth_playlist_stop_and_invalid_segment(tmp_path, monkeypatch):
    from flow.watch import WatchServer
    from flow import browser_stream

    monkeypatch.setattr(browser_stream, "ROOT", tmp_path / "owned-cache")
    monkeypatch.setattr(browser_stream, "probe", lambda url: {"duration": 13.25, "height": 1080, "audio_only": False})
    server = WatchServer(("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    params = {"token": token()}
    try:
        assert httpx.get(base + "/hls.min.js", trust_env=False).status_code == 403
        assert httpx.get(base + "/hls.min.js", params=params, trust_env=False).status_code == 200
        r = httpx.post(base + "/api/browser-start", params=params, json={"path": "own.mkv"}, trust_env=False)
        assert r.status_code == 200
        sid = r.json()["session"]
        playlist = httpx.get(base + "/browser-playlist", params={**params, "session": sid}, trust_env=False)
        assert "#EXTINF:1.250000" in playlist.text
        assert "#EXT-X-ENDLIST" in playlist.text
        invalid = httpx.get(base + "/browser-segment", params={**params, "session": sid, "number": -1}, trust_env=False)
        assert invalid.status_code != 200
        r = httpx.post(
            base + "/api/browser-stop",
            params=params,
            json={"session": sid},
            headers={"Origin": "https://evil.example"},
            trust_env=False,
        )
        assert r.status_code == 403 and sid in server.browser.sessions
        r = httpx.post(base + "/api/browser-stop", params=params, json={"session": sid}, trust_env=False)
        assert r.status_code == 200 and not server.browser.sessions
        assert not list((tmp_path / "owned-cache").iterdir())
    finally:
        server.shutdown()
        server.server_close()


def test_native_drive_http_range_stream_uses_exact_bytes_and_closes_client(monkeypatch):
    from flow.watch import WatchServer
    from flow.drive_stream import DriveRanges
    from flow import drive_stream
    payload = bytes(range(251)) * 9000
    closed, calls = threading.Event(), []
    class Drive:
        def __init__(self, *args):
            self.token = 'synthetic'
            def respond(request):
                calls.append(request.headers['Range'])
                first, last = map(int, request.headers['Range'].removeprefix('bytes=').split('-'))
                return httpx.Response(206, headers={'Content-Range': f'bytes {first}-{last}/{len(payload)}'},
                                      content=payload[first:last+1])
            self.client = httpx.Client(transport=httpx.MockTransport(respond))
        def close(self):
            self.client.close()
            closed.set()
    monkeypatch.setattr(drive_stream, 'Drive', Drive)
    monkeypatch.setattr(drive_stream, 'drive_ranges', lambda path, info: DriveRanges(path, info, {}))
    monkeypatch.setattr('flow.watch.stat_file', lambda path: {'Size': len(payload), 'ID': 'synthetic', 'IsDir': False})
    save_config({'watch_root': 'cloud:'})
    server = WatchServer(('127.0.0.1', 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with httpx.Client(trust_env=False) as client:
            response = client.get(f'http://127.0.0.1:{server.server_port}/media',
                                  params={'path': 'own.mp4', 'token': token()},
                                  headers={'Range': 'bytes=123-2000000'})
            assert response.status_code == 206 and response.content == payload[123:2000001]
            assert sorted(calls) == sorted(['bytes=123-1048698', 'bytes=1048699-2000000'])
            # The last socket write can wake the client before the handler
            # records delivery. It closes the source after updating counters.
            assert closed.wait(timeout=5), "Drive stream did not close"
            stats = server.playback.snapshot('cloud:own.mp4')
            assert stats['received'] == len(response.content)
            assert stats['delivered'] == len(response.content)
    finally:
        server.shutdown();server.server_close()


def test_verified_prepared_ranges_need_no_cloud_even_after_metadata_expiry(tmp_path, monkeypatch):
    from flow.watch import WatchServer, METADATA
    from flow.watch_cache import WatchCache, identity
    from types import SimpleNamespace
    import hashlib
    payload = b'original-4k-packets' * 50
    info = {'Size': len(payload), 'ID': 'synthetic', 'ModTime': 'one'}
    path = 'cloud:Films/own.mp4'
    cache = WatchCache(tmp_path / 'prepared', reserve=0)
    class Source:
        url = 'https://www.googleapis.com/drive/v3/files/synthetic'
        drive = SimpleNamespace(request=lambda *a, **kw: httpx.Response(200,
                json={'size': str(len(payload)), 'md5Checksum': hashlib.md5(payload).hexdigest()},
                request=httpx.Request('GET', 'https://www.googleapis.com')))
        def iter_range(self, start, length, stop):
            yield payload[start:start + length]
        def close(self):
            pass
    cache.prepare(path, info, Source)
    for job in cache.jobs.values():
        job['thread'].join(5)
    key = identity(path, info)
    assert cache.snapshot(path, key)
    assert cache.snapshot('cloud:Films/another.mp4', key) is None
    save_config({'watch_root': 'cloud:'})
    server = WatchServer(('127.0.0.1', 0))
    server.prepared = cache
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr('flow.watch.stat_file', lambda *a: pytest.fail('Cloud unavailable'))
    params = {'token': token(), 'path': 'Films/own.mp4', 'prepared': key}
    base = f'http://127.0.0.1:{server.server_port}'
    METADATA.values.clear()
    try:
        with httpx.Client(trust_env=False) as client:
            for range_header, expected in [('bytes=123-456', payload[123:457]),
                                           ('bytes=-17', payload[-17:]),
                                           ('bytes=0-', payload)]:
                response = client.get(base + '/media', params=params, headers={'Range': range_header})
                assert response.status_code == 206 and response.content == expected
            response = client.head(base + '/media', params=params)
            assert response.status_code == 200 and int(response.headers['Content-Length']) == len(payload)
            response = client.get(base + '/media', params=params, headers={'Range': 'bytes=99999-'})
            assert response.status_code == 416
            stats = server.playback.snapshot(path)
            assert stats['source'] == 'local' and stats['received'] == 0
            assert stats['delivered'] == 334 + 17 + len(payload)
    finally:
        server.shutdown();server.server_close()
