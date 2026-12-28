import hashlib
import json
import stat

import httpx
import pytest

from flow import drive_upload as module
from flow.safety import FlowError, Interrupted, hashes


class Server:
    def __init__(self):
        self.data = bytearray()
        self.size = 0
        self.created = 0
        self.ranges = []
        self.expired = self.lost_final = self.reject_auth = False
        self.uri = module.API + "/upload/drive/v3/files?upload_id=private-session"

    def metadata(self):
        return {"id": "owned-id", "size": str(self.size), "md5Checksum": hashlib.md5(self.data).hexdigest()}

    def __call__(self, request):
        path = request.url.path
        if path.endswith("generateIds"):
            return httpx.Response(200, json={"ids": ["owned-id"]})
        if request.method == "POST":
            self.created += 1
            self.upload_metadata = json.loads(request.read())
            self.upload_type = request.headers["x-upload-content-type"]
            self.size = int(request.headers["x-upload-content-length"])
            return httpx.Response(200, headers={"Location": self.uri})
        if request.method == "GET":
            return httpx.Response(200, json=self.metadata()) if len(self.data) == self.size and not self.expired else httpx.Response(404)
        content_range = request.headers["content-range"]
        self.ranges.append(content_range)
        if self.expired:
            return httpx.Response(404)
        if content_range.startswith("bytes */"):
            if len(self.data) == self.size:
                return httpx.Response(404) if self.lost_final else httpx.Response(200, json=self.metadata())
            return httpx.Response(308, headers={"Range": f"bytes=0-{len(self.data)-1}"} if self.data else {})
        if self.reject_auth:
            self.reject_auth = False
            return httpx.Response(401)
        start = int(content_range.split()[1].split("-")[0])
        assert start == len(self.data), "must resume after the server's confirmed position"
        self.data.extend(request.read())
        if len(self.data) == self.size:
            if self.lost_final:
                raise httpx.ReadError("lost reply with private-session", request=request)
            return httpx.Response(200, json=self.metadata())
        return httpx.Response(308, headers={"Range": f"bytes=0-{len(self.data)-1}"})


@pytest.fixture
def server(monkeypatch):
    server = Server()
    monkeypatch.setattr(module, "CHUNK", 256 * 1024)
    real_drive = module.Drive

    class SyntheticDrive(real_drive):
        refreshes = 0

        def __init__(self, *args, http2=False):
            assert http2, 'Only the resumable uploader opts into HTTP/2'
            self.remote = "gdrive:"
            self.account = "owned-account"
            self.token = "owned-token"
            self.client = httpx.Client(transport=httpx.MockTransport(server))

        def refresh(self):
            type(self).refreshes += 1
            self.token = "renewed-token"

    monkeypatch.setattr(module, "Drive", SyntheticDrive)
    server.drive = SyntheticDrive
    return server


def payload(tmp_path, size=600000):
    p = tmp_path / "owned.bin"
    p.write_bytes(bytes(range(251)) * (size // 251) + b"x" * (size % 251))
    return p, hashes(p)


def test_upload_transport_is_opt_in_and_does_not_change_range_reader(monkeypatch):
    from flow.drive_stream import DriveRanges
    clients = []

    class Client:
        def __init__(self, **kwargs):
            self.http2 = kwargs['http2']
            clients.append(self)

        def close(self):
            pass

    monkeypatch.setattr(module.httpx, 'Client', Client)
    settings = {'token': json.dumps({'access_token': 'owned-token'})}
    read = DriveRanges('gdrive:owned', {'ID': 'owned-id', 'Size': 100}, settings)
    send = module.Drive('gdrive:owned', settings, http2=True)
    try:
        assert not read.drive.client.http2
        assert send.client.http2 and len(clients) == 2
        assert read.drive.client is not send.client
    finally:
        read.close()
        send.close()


def test_resume_uses_server_position_in_new_client_and_private_durable_state(tmp_path, server):
    p, expected = payload(tmp_path)
    dest = "gdrive:owned.bin"
    events = []

    def pause(line):
        event = json.loads(line)
        if event.get("stats", {}).get("bytes", 0) >= module.CHUNK:
            raise Interrupted("pause after confirmed chunk")

    with pytest.raises(Interrupted):
        module.upload(p, dest, expected, {}, lambda: None, pause)
    key = module.session_key(p, dest, expected)
    state = json.loads(module.session_file(key).read_text())
    assert state["ack"] == module.CHUNK and len(server.data) == module.CHUNK
    assert stat.S_IMODE(module.session_file(key).stat().st_mode) == 0o600
    module.upload(p, dest, expected, {}, lambda: None, lambda line: events.append(json.loads(line)))
    assert server.created == 1 and bytes(server.data) == p.read_bytes()
    assert events[0]["upload_resumed_bytes"] == module.CHUNK
    assert events[-1]["stats"]["bytes"] == p.stat().st_size


def test_lost_completion_response_never_creates_a_duplicate(tmp_path, server):
    p, expected = payload(tmp_path)
    server.lost_final = True
    with pytest.raises(ConnectionError) as error:
        module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None)
    assert "private-session" not in str(error.value)
    module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None)
    assert server.created == 1 and bytes(server.data) == p.read_bytes()


def test_expiry_requires_confirmation_without_silent_reset(tmp_path, server):
    p, expected = payload(tmp_path)

    def pause(line):
        if json.loads(line)["stats"]["bytes"]:
            raise Interrupted("pause")

    with pytest.raises(Interrupted):
        module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None, pause)
    server.expired = True
    events = []
    with pytest.raises(FlowError, match="истекла"):
        module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None, lambda line: events.append(json.loads(line)))
    assert events[-1]["upload_restart_key"]
    assert server.created == 1 and len(server.data) == module.CHUNK
    assert p.exists()


def test_token_refresh_replays_same_chunk(tmp_path, server):
    p, expected = payload(tmp_path)
    server.reject_auth = True
    module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None)
    assert server.drive.refreshes == 1
    assert bytes(server.data) == p.read_bytes()


def test_untrusted_session_location_cannot_receive_bearer_token(tmp_path, server):
    p, expected = payload(tmp_path)
    server.uri = "https://example.test/upload/drive/v3/files"
    with pytest.raises(FlowError, match="безопасный адрес"):
        module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None)
    assert not server.data


def test_same_path_with_changed_source_does_not_reuse_session(tmp_path, server):
    p, expected = payload(tmp_path)
    key = module.session_key(p, "gdrive:owned.bin", expected)
    p.write_bytes(b"changed source")
    assert module.session_key(p, "gdrive:owned.bin", hashes(p)) != key


def test_zero_byte_file(tmp_path, server):
    p, expected = payload(tmp_path, 0)
    module.upload(p, "gdrive:empty.bin", expected, {}, lambda: None)
    assert server.created == 1 and not server.data


def test_nested_folder_uses_parent_listing_id_when_stat_is_virtual(tmp_path, server, monkeypatch):
    from flow import storage
    p, expected = payload(tmp_path)
    monkeypatch.setattr(storage, "stat_file", lambda dest: {"IsDir": True})
    monkeypatch.setattr(storage, "listing", lambda dest: [{"IsDir": True, "Name": "Owned", "ID": "owned-folder"}])
    module.upload(p, "gdrive:Owned/owned.bin", expected, {}, lambda: None)
    assert bytes(server.data) == p.read_bytes()


def test_failed_final_verification_retains_session_and_original(tmp_path, server, monkeypatch):
    from flow import storage
    p, expected = payload(tmp_path)
    dest = "gdrive:owned.bin"
    monkeypatch.setattr(module, "remote_config", lambda dest: {"type": "drive"})
    monkeypatch.setattr(storage, "stat_file", lambda dest: None)
    monkeypatch.setattr(storage, "verify", lambda *a: (_ for _ in ()).throw(ConnectionError("verification offline")))
    with pytest.raises(ConnectionError):
        storage.transfer(p, dest, lambda: None)
    key = module.session_key(p, dest, expected)
    assert module.session_file(key).exists() and p.exists()
    monkeypatch.setattr(storage, "verify", lambda *a: expected)
    storage.transfer(p, dest, lambda: None)
    assert server.created == 1 and not module.session_file(key).exists() and p.exists()


def test_local_copy_resumes_verified_partial_without_resetting_progress(tmp_path, monkeypatch):
    # Exercise the streaming fallback used across volumes and without APFS clones.
    monkeypatch.setattr('flow.storage.clone_local', lambda *args: False)
    from flow.storage import transfer
    p, expected = payload(tmp_path, 3 * 1024**2)
    dest = tmp_path / "copy.bin"

    def pause(line):
        if json.loads(line)["stats"]["bytes"] >= 1024**2:
            raise Interrupted("pause")

    with pytest.raises(Interrupted):
        transfer(p, str(dest), lambda: None, pause)
    events = []
    transfer(p, str(dest), lambda: None, lambda line: events.append(json.loads(line)))
    assert events[0]["stats"]["bytes"] == 1024**2
    assert hashes(dest) == expected and p.exists()


def test_capability_urls_are_not_written_to_httpx_info_logs(caplog):
    import logging
    # Worker startup sets httpx to WARNING. Exercise the filter at INFO
    # regardless of which worker tests ran first, then restore that level.
    caplog.set_level(logging.INFO, logger="httpx")
    logger = logging.getLogger("httpx")
    logger.info("HTTP Request: PUT %s", module.API + "/upload/drive/v3/files?upload_id=secret-capability")
    logger.info("Ordinary diagnostic")
    assert "secret-capability" not in caplog.text and "Ordinary diagnostic" in caplog.text


def test_video_upload_keeps_video_mime_type_for_drive_playback(tmp_path, server):
    p, expected = payload(tmp_path)
    module.upload(p, "gdrive:owned.mp4", expected, {}, lambda: None)
    assert server.upload_metadata["mimeType"] == server.upload_type == "video/mp4"


def test_inflight_heartbeat_keeps_speed_fresh_without_claiming_unconfirmed_bytes(tmp_path, server, monkeypatch):
    import itertools
    ticks = itertools.count()
    monkeypatch.setattr(module, "monotonic", lambda: next(ticks))
    p, expected = payload(tmp_path)
    events = []
    module.upload(p, "gdrive:owned.bin", expected, {}, lambda: None, lambda line: events.append(json.loads(line)))
    assert any(e["stats"]["bytes"] == 0 and e["stats"]["speed"] > 0 for e in events)
    assert events[-1]["stats"]["bytes"] == p.stat().st_size


def test_upload_speed_measures_intervals_across_blocks_and_response_waits(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(module, 'monotonic', lambda: now[0])
    meter = module._UploadSpeed()
    meter.pending += 2_000_000
    now[0] += 1
    assert meter.read() == 2_000_000
    # Immediate acknowledgement retains the sample instead of a session average.
    now[0] += .1
    assert meter.read() == 2_000_000
    meter.pending += 500_000
    now[0] = 102
    assert meter.read() == 500_000
    # Waiting for Google's response is elapsed time, not a new chunk clock.
    meter.pending += 250_000
    now[0] = 104
    assert meter.read() == 125_000
    now[0] = 105
    assert meter.read() == 0


def test_restored_server_bytes_do_not_become_upload_speed(tmp_path, server, monkeypatch):
    p, expected = payload(tmp_path)
    def pause(line):
        if json.loads(line)['stats']['bytes']:
            raise Interrupted('pause')
    with pytest.raises(Interrupted):
        module.upload(p, 'gdrive:owned.bin', expected, {}, lambda: None, pause)
    monkeypatch.setattr(module, 'monotonic', lambda: 100.0)
    events = []
    module.upload(p, 'gdrive:owned.bin', expected, {}, lambda: None,
                  lambda line: events.append(json.loads(line)))
    assert events[0]['stats']['bytes'] == module.CHUNK
    assert events[0]['stats']['speed'] == 0


def test_nested_zero_length_file_can_verify_completion(tmp_path, server, monkeypatch):
    from flow import storage
    p, expected = payload(tmp_path, 0)
    monkeypatch.setattr(storage, 'stat_file', lambda dest: {'IsDir': True})
    monkeypatch.setattr(storage, 'listing', lambda dest: [{'IsDir': True, 'Name': 'Owned', 'ID': 'owned-folder'}])
    module.upload(p, 'gdrive:Owned/empty.bin', expected, {}, lambda: None)
    assert server.created == 1


def test_resume_trusts_server_if_last_ack_was_not_saved(tmp_path, server):
    p, expected = payload(tmp_path)
    def pause(line):
        if json.loads(line).get('stats', {}).get('bytes', 0) >= module.CHUNK:
            raise Interrupted('pause')
    with pytest.raises(Interrupted):
        module.upload(p, 'gdrive:owned.bin', expected, {}, lambda: None, pause)
    # Google accepted another full block, but its reply never reached the app.
    server.data.extend(p.read_bytes()[module.CHUNK:2 * module.CHUNK])
    events = []
    module.upload(p, 'gdrive:owned.bin', expected, {}, lambda: None,
                  lambda line: events.append(json.loads(line)))
    assert events[0]['upload_resumed_bytes'] == 2 * module.CHUNK
    assert server.created == 1 and bytes(server.data) == p.read_bytes()


def test_delete_clears_private_upload_checkpoint_without_touching_source(tmp_path, server, monkeypatch):
    from flow import storage
    from flow.db import Database
    from flow.removal import drain

    source, expected = payload(tmp_path)
    dest = "gdrive:owned.bin"
    db = Database()
    jid = db.add("upload", str(source), "fixture", "gdrive:", {})
    monkeypatch.setattr(storage, "stat_file", lambda dest: None)
    monkeypatch.setattr(module, "remote_config", lambda dest: {"type": "drive"})

    def stop(line):
        if json.loads(line).get("stats", {}).get("bytes", 0) >= module.CHUNK:
            raise Interrupted("pause after confirmed chunk")

    with pytest.raises(Interrupted):
        storage.transfer(source, dest, lambda: None, stop, owner=jid)
    checkpoint = module.session_file(module.session_key(source, dest, expected))
    assert checkpoint.exists()
    db.control(jid, "remove")
    drain(db, set())
    assert not checkpoint.exists() and hashes(source) == expected
