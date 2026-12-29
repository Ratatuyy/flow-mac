"""The shared library is read-only. Only the mock Google transport sees its key."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from flow import browser_stream, cloud_download, drive_links, drive_stream, watch
from flow.config import config, save_config
from flow.db import Database
from flow.drive_upload import Drive
from flow.safety import FlowError
from flow.watch_cache import WatchCache, identity
from flow.worker import perform


@pytest.fixture
def library(monkeypatch, tmp_path):
    monkeypatch.setattr(drive_links, "HOME", tmp_path)
    monkeypatch.setattr(browser_stream, "ROOT", tmp_path / "browser")
    monkeypatch.setattr("flow.power.active_transfer", nullcontext)
    save_config({"watch_root": "ordinary:Films"})
    payload = bytes(range(251)) * 2000
    key = "synthetic-key"
    settings = {"token": json.dumps({"access_token": "owned-token"})}
    monkeypatch.setattr(drive_links, "remote_config", lambda remote: settings if remote == "ordinary:" else None)
    folder = dict(id="folderID", name="Collection", mimeType="application/vnd.google-apps.folder")
    movie = dict(id="movieID", name="Clip.mp4", mimeType="video/mp4", resourceKey=key,
                 parents=[folder["id"]], size=str(len(payload)), md5Checksum=hashlib.md5(payload).hexdigest(),
                 capabilities={"canDownload": True})
    ranges = []

    def transport(req):
        assert req.headers["Authorization"] == "Bearer owned-token"
        assert req.url.params["supportsAllDrives"] == "true"
        assert key not in str(req.url)
        if req.url.path.endswith("/folderID"):
            return httpx.Response(200, json=folder)
        if req.url.path.endswith("/files"):
            return httpx.Response(200, json={"files": [movie]})
        assert req.url.path.endswith("/movieID")
        assert req.headers["X-Goog-Drive-Resource-Keys"] == "movieID/" + key
        if req.url.params.get("alt") != "media":
            return httpx.Response(200, json=movie)
        start, end = map(int, req.headers["Range"].removeprefix("bytes=").split("-"))
        ranges.append((start, end))
        return httpx.Response(206, headers={"Content-Range": f"bytes {start}-{end}/{len(payload)}"},
                              content=payload[start:end+1])

    class MockDrive(Drive):
        def __init__(self, remote, settings):
            assert remote == "ordinary:"
            super().__init__(remote, settings)
            self.client.close()
            self.client = httpx.Client(transport=httpx.MockTransport(transport))

    monkeypatch.setattr(drive_links, "Drive", MockDrive)
    monkeypatch.setattr(drive_stream, "Drive", MockDrive)
    root = drive_links.open_link("https://drive.google.com/drive/folders/folderID", "ordinary:")
    entry, = drive_links.list_folder(root)
    return SimpleNamespace(root=root, share=root[len("flowshare-"):-1], entry=entry, movie=movie, key=key,
                           path=root + entry["Path"], payload=payload, ranges=ranges)


@pytest.fixture
def watching(library, tmp_path):
    server = watch.WatchServer(("127.0.0.1", 0))
    server.prepared = WatchCache(tmp_path / "prepared", reserve=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False,
                          params={"token": watch.token()}) as client:
            yield server, client
    finally:
        server.shutdown()
        server.server_close()


def test_frame_key_bound_to_video_budget_and_live_access(watching, library):
    server, client = watching
    data = {"root": library.root, "path": library.entry["Path"],
            "id": library.entry["ID"], "size": library.entry["Size"]}
    params = {"share": library.share}

    def issue():
        return client.post("/api/frame", params=params, json=data).json()["key"]

    def read(key):
        return client.get("/frame-media", params={"key": key, "path": "ignored.mp4"},
                          headers={"Range": "bytes=4-11"})

    assert client.post("/api/frame", params={**params, "token": "bad"}, json=data).status_code == 403
    assert client.post("/api/frame", json=data).status_code == 400
    old = issue()
    assert client.post("/api/frame-sample", params=params, json=dict(data, lane=1)).status_code == 400
    assert server.frames.lanes[0].index is None
    current = issue()
    assert read(old).status_code == 403
    assert read(current).content == library.payload[4:12]
    frame = server.frames.lanes[0]
    assert frame.remaining == 12 * 1024**2 - 8
    frame.remaining = 0
    assert read(current).status_code == 403
    current = issue()
    frame = server.frames.lanes[0]
    header = client.get("/frame-media", params={"key": current}, headers={"Range": "bytes=0-127"})
    assert header.content == library.payload[:128]
    assert read(current).content == library.payload[4:12]
    assert library.ranges == [(4, 11), (0, 127)]  # seek within the same header
    assert frame.remaining == 12 * 1024**2 - 136
    library.movie["capabilities"]["canDownload"] = False
    assert not read(current).is_success
    assert library.ranges == [(4, 11), (0, 127)]
    frame.deadline = 0
    server.service_actions()
    assert not frame.header
    assert read(current).status_code == 403


def test_share_scopes_api_player_browser_and_history(watching, library, monkeypatch):
    server, client = watching
    shared = {"share": library.share}
    rel = library.entry["Path"]
    assert client.get("/health").json()["shared"]
    for share in ("", "unknown", "0" * 32, ["0" * 32, library.share], "ordinary:"):
        assert client.get("/api/list", params={"share": share}).status_code in (400, 404)
    assert client.get("/api/list", params={**shared, "token": "wrong"}).status_code == 403
    listing = client.get("/api/list", params=shared)
    data = listing.json()
    assert data["root"] == library.root and data["shared"] and data["title"] == "Collection"
    assert data["entries"][0]["Name"] == "Clip.mp4"
    assert library.key not in listing.text and "owned-token" not in listing.text
    assert client.get("/api/folder-size", params=shared).status_code == 400
    assert client.post("/api/position", params=shared, json={"path": rel, "position": 12}).is_success
    assert client.get("/api/positions", params={**shared, "path": rel}).json() == {
        "positions": {rel: 12.0}, "show_progress": config()["watch_show_progress"], "name": "Clip.mp4"}
    assert client.get("/api/positions").json()["positions"] == {}
    assert config()["watch_root"] == "ordinary:Films"
    opened = []
    monkeypatch.setattr(watch, "external_player", lambda: "IINA")
    monkeypatch.setattr(server.player_sync, "open", lambda *args: opened.append(args))
    assert client.post("/api/open-player", params=shared, json={"path": rel}).is_success
    root, path, url, start = opened[0]
    assert (root, path, start) == (library.root, rel, 12)
    assert library.key not in url and parse_qs(urlsplit(url).query)["share"] == [library.share]
    probes = []
    monkeypatch.setattr(browser_stream, "probe", lambda url: probes.append(url) or {"duration": 13, "codec": "h264"})
    assert client.get("/api/info", params={**shared, "path": rel}).json()["info"]["duration"] == 13
    assert parse_qs(urlsplit(probes[0]).query)["share"] == [library.share]
    sid = client.post("/api/browser-start", params=shared, json={"path": rel}).json()["session"]
    playlist = client.get("/browser-playlist", params={**shared, "session": sid}).text
    segments = [line for line in playlist.splitlines() if line.startswith("/browser-segment?")]
    assert len(segments) == 3
    assert all(parse_qs(urlsplit(segment).query)["share"] == [library.share] for segment in segments)
    assert not client.get("/browser-playlist", params={"session": sid}).is_success
    assert not client.post("/api/browser-stop", json={"session": sid}).is_success
    assert client.post("/api/browser-stop", params=shared, json={"session": sid}).is_success


def test_shared_ranges_and_prepared_bytes_require_current_access(watching, library):
    server, client = watching
    params = {"share": library.share, "path": library.entry["Path"]}
    response = client.get("/media", params=params, headers={"Range": "bytes=9-2000"})
    assert response.status_code == 206 and response.content == library.payload[9:2001]
    assert library.ranges == [(9, 2000)]
    assert library.key not in str(response.headers)
    assert client.post("/api/prepare", params={"share": library.share}, json={"path": params["path"]}).is_success
    key = identity(library.path, library.entry)
    server.prepared.jobs[key]["thread"].join(5)
    assert server.prepared.snapshot(library.path, key)
    params["prepared"] = key
    assert client.get("/media", params=params).content == library.payload
    library.movie["capabilities"]["canDownload"] = False
    blocked = client.get("/media", params=params)
    assert not blocked.is_success and library.key not in blocked.text
    assert not client.post("/api/browser-start", params={"share": library.share},
                           json={"path": params["path"]}).is_success


def test_shared_download_verified_and_rechecked_at_queue_start(library, tmp_path):
    db = Database()
    job, created = cloud_download.enqueue(db, library.path, library.entry, str(tmp_path))
    assert created and library.key not in str(db.get(job))
    perform(db.claim())
    result = db.get(job)
    assert result["state"] == "done", result["error"]
    assert (tmp_path / library.movie["name"]).read_bytes() == library.payload
    assert library.key not in str(result) and "owned-token" not in str(result)
    library.movie["capabilities"]["canDownload"] = False
    with pytest.raises(FlowError):
        cloud_download.checked_file(library.path, library.entry)
    with pytest.raises(FlowError):
        cloud_download.enqueue(db, library.path, drive_links.stat_file(library.path), str(tmp_path))


def test_direct_link_preserves_readable_titles_for_iina_browser_and_queue(watching, library, monkeypatch, tmp_path):
    from flow import player_sync

    server, client = watching
    library.movie["name"] = "Спектакль / #1 + 2 & 3?.mp4"
    display = "Спектакль _ #1 + 2 & 3_.mp4"
    root = drive_links.open_link("https://drive.google.com/file/d/movieID/view?resourcekey=" + library.key,
                                 "ordinary:")
    scope = {"share": root[len("flowshare-"):-1]}
    listing = client.get("/api/list", params=scope).json()
    entry, = listing["entries"]
    rel = entry["Path"]
    assert entry["Name"] == listing["title"] == display
    assert client.get("/api/positions", params={**scope, "path": rel}).json()["name"] == display

    commands = []
    monkeypatch.setattr(watch, "external_player", lambda: "IINA")
    monkeypatch.setattr(player_sync, "iina_cli", lambda: "owned")
    manager = server.player_sync
    monkeypatch.setattr(manager, "sock", object())
    monkeypatch.setattr(manager, "thread", object())
    monkeypatch.setattr(manager, "sample", lambda: None)
    monkeypatch.setattr(manager, "request", lambda cmd: commands.append(cmd))
    monkeypatch.setattr(manager, "focus", lambda: None)
    assert client.post("/api/open-player", params=scope, json={"path": rel}).is_success
    options = next(cmd[-1] for cmd in commands if cmd[0] == "loadfile")
    assert options["force-media-title"] == display
    assert library.key not in str(commands)
    manager.sock = manager.thread = None

    db = Database()
    job, _ = cloud_download.enqueue(db, root + rel, entry, str(tmp_path))
    assert db.get(job)["title"] == display
    perform(db.claim())
    assert (tmp_path / display).read_bytes() == library.payload


def test_browser_request_helper_preserves_share_for_every_endpoint():
    source = (Path(__file__).parents[1] / "flow/watch.js").read_text()
    script = ("const location = {search:process.argv[1]};\n" + source[:source.index("function size(")] + """
    const assert = require('node:assert/strict');
    const expected = new URLSearchParams(location.search);
    for (const route of ['/media','/api/positions','/browser-original','/browser-playlist','/api/browser-start']) {
      const query = new URL(endpoint(route, {path:'clip + 1.mp4'}), 'http://localhost').searchParams;
      assert.equal(query.get('share'), expected.get('share'));
      assert.equal(query.get('token'), expected.get('token'));
      assert.equal(query.get('path'), 'clip + 1.mp4');
      assert.equal(query.has('resourcekey'), false);
    }
    """)
    for query in ("?token=test", "?token=test&share=" + "a" * 32 + "&resourcekey=ignored"):
        subprocess.run(["node", "-e", script, query], check=True, timeout=10)
