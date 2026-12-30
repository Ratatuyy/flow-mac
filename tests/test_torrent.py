import json
from pathlib import Path
import pytest
from flow.config import HOME, config
from flow.db import Database
from flow.safety import FlowError, Interrupted
from flow.worker import Executor, perform


class FakeTransmission:
    def __init__(self):
        self.directory = HOME / "staging" / "metadata-fixture"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.selected = [0, 1]
        self.calls = []
        self.started = False
        self.running = False
        self.files = [
            {"name": "series/one.mp4", "length": 3, "bytesCompleted": 0},
            {"name": "series/two.mp4", "length": 3, "bytesCompleted": 0},
        ]

    def ensure(self):
        return {}

    def info(self, tid, *, with_peers=False):
        return {
            "hashString": tid,
            "name": "series",
            "downloadDir": str(self.directory),
            "files": self.files,
            "metadataPercentComplete": 1,
            "percentDone": 1 if self.started else 0,
            "rateDownload": 0,
            "status": 4 if self.running else 0,
            "eta": 0,
            "errorString": "",
        }

    def pause(self, tid):
        self.calls.append("pause")
        self.running = False

    def start(self, tid, *, guard):
        guard()
        self.calls.append("start")
        self.started = True
        self.running = True
        for i in self.selected:
            p = self.directory / self.files[i]["name"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"own")

    def select(self, tid, indices):
        self.selected = indices

    def call(self, method, args=None):
        self.calls.append(method)
        if method == "torrent-set-location":
            self.directory = Path(args["location"])
        if method == "torrent-get":
            return {
                "torrents": [
                    {"hashString": "fixture", "status": 6, "isFinished": False, "rateUpload": 123, "errorString": ""}
                ]
            }
        return {}


@pytest.fixture
def transmission(monkeypatch):
    tr = FakeTransmission()
    monkeypatch.setattr("flow.torrent.Transmission", lambda: tr)
    monkeypatch.setattr("flow.storage.stat_file", lambda path: {"IsDir": True})
    # Quota responses are synthetic; no installed cloud CLI is needed to build args.
    monkeypatch.setattr("flow.config.tool", lambda name: "rclone-test-double")
    monkeypatch.setattr("flow.process.json_run", lambda *a, **kw: {"free": 10**12})
    return tr


def add(dest, policy="cleanup"):
    db = Database()
    jid = db.add(
        "torrent",
        "own.torrent",
        "own series",
        str(dest),
        {**config(), "torrent_files": [1], "torrent_policy": policy},
        {"torrent_id": "fixture"},
    )
    return db, jid


def test_cloud_torrent_only_selected_file_then_cleanup(transmission, monkeypatch):
    copied = []
    monkeypatch.setattr(
        "flow.worker.transfer",
        lambda path, dest, *a, **kw: copied.append((path.read_bytes(), dest)) or {"sha256": "verified"},
    )
    db, jid = add("gdrive:owned")
    perform(db.claim())
    assert db.get(jid)["state"] == "done", db.get(jid)["error"]
    assert copied == [(b"own", "gdrive:owned/series/two.mp4")]
    assert not (Path(config()["temp_dir"]) / jid).exists()
    assert "torrent-remove" in transmission.calls


@pytest.mark.parametrize("suffix,free", [("", 2), (".part", 2), (".part", 1)])
def test_resumed_cloud_torrent_reserves_physical_bytes_but_counts_preallocation_once(
        transmission, monkeypatch, suffix, free):
    from types import SimpleNamespace
    from flow import safety
    from flow.config import GIB

    db, jid = add("gdrive:owned")
    cfg = config()
    directory = Path(cfg["temp_dir"]) / jid / "torrent"
    transmission.directory = directory
    db.update_meta(jid, torrent_directory=str(directory), torrent_exclusive=True)
    item = transmission.files[1]
    item["bytesCompleted"] = 1
    pending = directory / (item["name"] + suffix)
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"a\0\0")  # Only one of the three bytes has arrived.
    monkeypatch.setattr(safety, "workspace_bytes", lambda stage: cfg["temp_limit_gib"] * GIB)
    monkeypatch.setattr(safety.shutil, "disk_usage", lambda _: SimpleNamespace(free=cfg["min_free_gib"] * GIB + free))
    monkeypatch.setattr("flow.worker.transfer", lambda *args, **kw: {"sha256": "verified"})
    perform(db.claim_next())
    job = db.get(jid)
    if free == 2:
        assert job["state"] == "done" and transmission.started, job["error"]
    else:
        assert job["state"] == "waiting_space" and not transmission.started
        assert "workspace_limit" not in job["meta"] and pending.read_bytes() == b"a\0\0"


def test_torrent_preallocation_ignores_ambiguity_and_rejects_links(tmp_path):
    from flow.worker import torrent_workspace_growth

    directory = tmp_path / "torrent"
    directory.mkdir()
    wanted = [{"name": "video", "length": 10, "bytesCompleted": 3}]
    part = directory / "video.part"
    part.write_bytes(b"x" * 7)
    assert torrent_workspace_growth(directory, wanted) == 3
    (directory / "video").write_bytes(b"x" * 10)
    assert torrent_workspace_growth(directory, wanted) == 7
    outside = tmp_path / "outside"
    outside.write_bytes(b"x" * 10)
    (directory / "alias").symlink_to(outside)
    (directory / "linked.part").hardlink_to(outside)
    (directory / "escape").symlink_to(tmp_path, target_is_directory=True)
    for path in ("alias", "linked", "escape/outside", "../outside", str(outside)):
        with pytest.raises(FlowError):
            torrent_workspace_growth(directory, [dict(wanted[0], name=path)])


def test_failed_cloud_torrent_keeps_payload_and_pauses(transmission, monkeypatch):
    def fail(*a, **kw):
        raise ConnectionError("network unavailable")

    monkeypatch.setattr("flow.worker.transfer", fail)
    db, jid = add("gdrive:owned")
    perform(db.claim())
    assert db.get(jid)["state"] == "waiting_network"
    assert (Path(config()["temp_dir"]) / jid / "torrent/series/two.mp4").read_bytes() == b"own"
    assert transmission.calls[-1] == "pause"
    assert "torrent-remove" not in transmission.calls


def legacy_executor(dest):
    db = Database()
    jid = db.add(
        "direct", "https://example.test/fixture.mp4", "own series", str(dest),
        {**config(), "torrent_files": [1], "torrent_policy": "seed"},
        {"torrent_id": "fixture"},
    )
    with db.connect() as c:
        c.execute("UPDATE jobs SET kind='torrent' WHERE id=?", (jid,))
    return Executor(db.get(jid))


def test_legacy_seed_policy_stops_after_download(transmission, tmp_path):
    executor = legacy_executor(tmp_path)
    executor.torrent()
    assert (tmp_path / "series/two.mp4").read_bytes() == b"own"
    assert transmission.calls.count("start") == 1
    assert not transmission.running
    assert transmission.calls.index("pause", transmission.calls.index("start")) < transmission.calls.index("torrent-remove")


def test_worker_saves_only_live_readings_then_final_totals(transmission, tmp_path, monkeypatch):
    db, jid = add(tmp_path, "keep")
    info = transmission.info
    seen = []

    def observe(tid, *, with_peers=False):
        result = info(tid)
        if with_peers:
            seen.append(db.get(jid))
            if len(seen) == 1:
                return dict(result, percentDone=.5, rateDownload=50, rateUpload=10, uploadedEver=2,
                            peers=[dict(progress=1, rateToClient=50, address="192.0.2.1")])
        if transmission.started and not transmission.running:
            result.update(downloadedEver=3, uploadedEver=4)
        return result

    monkeypatch.setattr(transmission, "info", observe)
    perform(db.claim())
    assert len(seen) == 2
    live = seen[-1]["meta"]["torrent_stats"]
    assert live["at"] == seen[-1]["progress_at"] and live["up"] == 10
    assert "192.0.2.1" not in str(seen[-1])
    job = db.get(jid)
    assert job["state"] == "done" and job["meta"]["torrent_uploaded_bytes"] == 4
    stats = job["meta"]["torrent_stats"]
    assert stats["peaks"]["seeds"] == 1 and stats["downloaded"] == 3
    assert "sources" not in stats and "up" not in stats


def test_drive_transfer_only_after_transmission_stops(transmission, monkeypatch):
    executor = legacy_executor("gdrive:owned")
    sent = []

    def deliver(path, target, meta):
        assert not transmission.running
        sent.append((path.read_bytes(), target))

    monkeypatch.setattr(executor, "deliver", deliver)
    executor.torrent()
    assert sent == [(b"own", "gdrive:owned/series/two.mp4")]
    assert transmission.calls.count("start") == 1


def test_existing_destination_file_is_not_overwritten(transmission, tmp_path):
    p = tmp_path / "series/two.mp4"
    p.parent.mkdir()
    p.write_bytes(b"precious")
    db, jid = add(tmp_path, "keep")
    perform(db.claim())
    assert db.get(jid)["state"] == "error"
    assert p.read_bytes() == b"precious"
    assert "start" not in transmission.calls


def test_duplicate_inspection_does_not_stop_existing_torrent(monkeypatch, tmp_path):
    from flow.torrent import inspect

    tr = FakeTransmission()
    tr.directory = tmp_path
    tr.add = lambda *a, **kw: ("fixture", False)
    monkeypatch.setattr("flow.torrent.Transmission", lambda: tr)
    inspect("magnet:?xt=urn:btih:existing")
    assert tr.calls == []


def test_empty_or_invalid_file_selection_is_rejected(monkeypatch):
    from flow.torrent import Transmission

    tr = Transmission()
    monkeypatch.setattr(tr, "info", lambda tid: {"files": [{"name": "own", "length": 1}]})
    for indices in ([], [-1], [1]):
        with pytest.raises(FlowError):
            tr.select("fixture", indices)


@pytest.mark.parametrize("current,mode,expected", [
    (["utp", "tcp"], "tcp_first", True),
    (["tcp", "utp"], "tcp_first", False),
    (["tcp"], "tcp_first", False),
    (["utp"], "tcp_first", False),
    (None, "tcp_first", False),
    (["utp", "tcp"], "native", False),
])
def test_transport_preference_preserves_limits_protocols_and_older_engines(monkeypatch, current, mode, expected):
    from flow.torrent import Transmission

    monkeypatch.setattr("flow.torrent.config", lambda: {**config(), "torrent_transport": mode})
    tr = Transmission()
    session = {"config-dir": str(HOME / "transmission"), "speed-limit-down-enabled": False, "peer-limit-global": 200}
    if current is not None:
        session["preferred_transports"] = current
    calls = []

    def call(method, args=None):
        calls.append((method, args))
        return session if method == "session-get" else {}

    monkeypatch.setattr(tr, "call", call)
    result = tr.ensure()
    assert result["speed-limit-down-enabled"] is False
    assert result["peer-limit-global"] == 200
    assert calls[0] == ("session-get", None)
    assert calls[1:] == ([("session-set", {"preferred_transports": ["tcp", "utp"]})] if expected else [])
    assert result.get("preferred_transports") == (["tcp", "utp"] if expected else current)


def test_optional_transport_tuning_failure_does_not_break_torrent(monkeypatch):
    from flow.torrent import Transmission

    tr = Transmission()
    session = {"config-dir": str(HOME / "transmission"), "preferred_transports": ["utp", "tcp"]}

    def call(method, args=None):
        if method == "session-get":
            return session
        raise FlowError("Unsupported tuning")

    monkeypatch.setattr(tr, "call", call)
    assert tr.ensure() == session

def test_multifile_upload_progress_is_cumulative(transmission, monkeypatch):
    from flow.config import config
    from flow.db import Database
    from flow.worker import perform

    db = Database()
    jid = db.add("torrent", "own.torrent", "owned", "gdrive:owned",
                 {**config(), "torrent_files": [0, 1], "torrent_policy": "cleanup"},
                 {"torrent_id": "fixture"})
    observed = []

    def transfer(path, dest, guard, progress, *args, on_verify, **kwargs):
        before = db.get(jid)
        progress(json.dumps({"stats": {"bytes": 1, "totalBytes": 3, "speed": 10}}))
        during = db.get(jid)
        observed.append((before["bytes_done"], during["bytes_done"], during["bytes_total"]))
        on_verify()
        return {"sha256": "verified"}

    monkeypatch.setattr("flow.worker.transfer", transfer)
    perform(db.claim())
    assert db.get(jid)["state"] == "done", db.get(jid)["error"]
    assert observed == [(0, 1, 6), (3, 4, 6)]
    assert db.get(jid)["bytes_done"] == db.get(jid)["bytes_total"] == 6


@pytest.mark.parametrize("user_pause", [False, True])
def test_stopped_engine_never_restarts_inline(transmission, tmp_path, monkeypatch, user_pause):
    executor = legacy_executor(tmp_path)
    jid = executor.job["id"]
    info = transmission.info

    def paused_info(tid, *, with_peers=False):
        value = info(tid, with_peers=with_peers)
        if transmission.started:
            value.update(status=0, percentDone=0)
            if user_pause:
                executor.db.control(jid, "pause")
        return value

    monkeypatch.setattr(transmission, "info", paused_info)
    with pytest.raises(Interrupted if user_pause else FlowError):
        executor.torrent()
    assert transmission.calls.count("start") == 1
    assert (tmp_path / "series/two.mp4").read_bytes() == b"own"


@pytest.mark.parametrize("limits_match", [True, False])
@pytest.mark.parametrize("metadata_only", [False, True])
@pytest.mark.parametrize("limit", [0, 1, 64])
def test_start_requires_confirmed_speed_settings(monkeypatch, limits_match, metadata_only, limit):
    from flow.config import save_config
    from flow.torrent import Transmission

    if limit:
        save_config({"torrent_upload_kbps": limit})
    expected = 1 if metadata_only else limit
    calls = []
    applied = {}

    def call(method, args):
        calls.append(method)
        if method in ("session-set", "torrent-set"):
            applied[method] = args
        if method == "session-get":
            return applied["session-set"]
        if method == "torrent-get":
            return {"torrents": [{**applied["torrent-set"], "uploadLimited": bool(expected) == limits_match}]}

    tr = Transmission()
    monkeypatch.setattr(tr, "call", call)
    if limits_match:
        tr.start("fixture", metadata_only=metadata_only)
        assert calls[-1] == "torrent-start"
        assert applied["session-set"]["speed-limit-up-enabled"] is False
        assert applied["torrent-set"]["uploadLimited"] == bool(expected)
        assert applied["torrent-set"].get("uploadLimit", 0) == expected
        assert applied["torrent-set"]["seedRatioMode"] == 1
        assert applied["torrent-set"]["seedRatioLimit"] == 0
        assert applied["session-set"]["speed-limit-down-enabled"] is False
        assert applied["torrent-set"]["downloadLimited"] is metadata_only
        assert applied["torrent-set"].get("downloadLimit") == (16 if metadata_only else None)
    else:
        with pytest.raises(FlowError, match="не подтвердил"):
            tr.start("fixture", metadata_only=metadata_only)
        assert "torrent-start" not in calls


def test_remove_stops_torrent_and_only_removes_its_partial(transmission, monkeypatch, tmp_path):
    from flow.removal import drain
    db, jid = add(tmp_path)
    existing = tmp_path / 'other.mp4'
    existing.write_bytes(b'keep')
    partial = tmp_path / 'series' / 'two.mp4.part'
    tr = transmission
    original_call = tr.call
    def start(tid, *, guard):
        guard()
        partial.parent.mkdir(exist_ok=True)
        partial.write_bytes(b'ow')
        tr.running = True
        db.control(jid, 'remove')
        raise Interrupted('stop')

    def call(method, args=None):
        if method == 'torrent-get':
            return {'torrents': [tr.info('fixture')]}
        if method == 'torrent-remove':
            assert not tr.running and args == {'ids': ['fixture'], 'delete-local-data': False}
        return original_call(method, args)

    monkeypatch.setattr(tr, 'start', start)
    monkeypatch.setattr(tr, 'call', call)
    perform(db.claim_next())
    assert db.get(jid)['state'] == 'cancelled' and not tr.running
    assert partial.exists()
    drain(db, set())
    assert 'torrent-remove' in tr.calls and existing.read_bytes() == b'keep' and not partial.exists()


@pytest.mark.parametrize("pause_first", [False, True])
def test_delete_waits_for_flush_and_cleans_unfinished_multifile_payload(transmission, tmp_path, monkeypatch, pause_first):
    from flow.removal import drain

    tr = transmission
    db = Database()
    jid = db.add('torrent', 'owned.torrent', 'fixture', str(tmp_path), {**config(), 'torrent_files': [0, 1]},
                 {'torrent_id': 'fixture'})
    existing = tmp_path / 'keep'
    existing.mkdir()
    (existing / 'original').write_bytes(b'keep')
    nested = tmp_path / 'series'
    complete, partial = nested / 'one.mp4', nested / 'two.mp4.part'
    original_info, original_call = tr.info, tr.call
    polls = []

    def start(tid, *, guard):
        guard()
        nested.mkdir()
        complete.write_bytes(b'own')
        tr.files[0]['bytesCompleted'] = 3
        tr.files[1]['bytesCompleted'] = 1
        tr.running = True
        db.control(jid, 'pause' if pause_first else 'remove')
        raise Interrupted('stop')

    def info(tid, **kwargs):
        result = original_info(tid)
        if complete.exists() and not tr.running:
            polls.append(True)
            if len(polls) <= 2:
                result['status'] = 4
            if len(polls) == 3:
                partial.write_bytes(b'x\x00\x00')  # last writer flush, preallocated file
        return result

    def call(method, args=None):
        if method == 'torrent-get':
            return {'torrents': [info('fixture')]}
        if method == 'torrent-remove':
            assert len(polls) >= 3 and not args['delete-local-data']
        return original_call(method, args)

    monkeypatch.setattr(tr, 'start', start)
    monkeypatch.setattr(tr, 'info', info)
    monkeypatch.setattr(tr, 'call', call)
    perform(db.claim_next())
    assert complete.exists() and partial.stat().st_size == 3
    if pause_first:
        drain(db, set())
        assert partial.exists() and db.get(jid)['state'] == 'paused'
        complete.write_bytes(b'replacement')
        db.control(jid, 'remove')
    drain(db, set())
    assert not partial.exists() and not (HOME / "staging" / jid).exists()
    assert (existing / 'original').read_bytes() == b'keep'
    if pause_first:
        assert complete.read_bytes() == b'replacement' and db.get(jid)['error']
    else:
        assert not nested.exists() and not db.get(jid)['error']


@pytest.mark.parametrize("code", [1, 2])
def test_tracker_warning_never_stops_an_active_transfer(transmission, tmp_path, monkeypatch, code):
    db, jid = add(tmp_path)
    info = transmission.info
    progress = iter([1, 3])

    def observe(tid, *, with_peers=False):
        result = info(tid)
        if with_peers:
            done = next(progress)
            if done == 3:
                assert db.get(jid)["bytes_done"] == 1
            result.pop("files")
            result.update(error=code, errorString="private tracker message", percentDone=done / 3,
                          sizeWhenDone=3, leftUntilDone=3 - done)
        return result

    monkeypatch.setattr(transmission, "info", observe)
    perform(db.claim_next())
    job = db.get(jid)
    assert job["state"] == "done" and job["bytes_done"] == job["bytes_total"] == 3
    assert "private tracker" not in str(job)
    assert transmission.calls.count("start") == 1


@pytest.mark.parametrize("error, state", [("No space left on device", "waiting_space"), ("Permission denied", "error")])
def test_local_failure_still_protects_payload(transmission, tmp_path, monkeypatch, error, state):
    db, jid = add(tmp_path)
    info = transmission.info

    def observe(tid, *, with_peers=False):
        result = info(tid)
        return dict(result, error=3, errorString=error, status=0, percentDone=.5) if with_peers else result

    monkeypatch.setattr(transmission, "info", observe)
    perform(db.claim_next())
    assert db.get(jid)["state"] == state
    assert not transmission.running
    assert (tmp_path / "series/two.mp4").read_bytes() == b"own"


def test_lost_progress_reply_does_not_stop_download(transmission, tmp_path, monkeypatch):
    from flow.torrent import TransmissionUnavailable

    db, jid = add(tmp_path)
    info = transmission.info
    polls = []

    def observe(tid, *, with_peers=False):
        if with_peers:
            polls.append(tid)
            if len(polls) == 1:
                raise TransmissionUnavailable("offline")
            assert transmission.calls[-1] == "start"
        return info(tid)

    monkeypatch.setattr(transmission, "info", observe)
    perform(db.claim_next())
    assert db.get(jid)["state"] == "done" and len(polls) == 2
    assert transmission.calls.count("start") == 1


@pytest.mark.parametrize("action", [None, "pause", "cancel"])
def test_service_loss_respects_queue_controls(transmission, tmp_path, monkeypatch, action):
    import time
    from flow.torrent import TransmissionUnavailable

    db, jid = add(tmp_path)
    info = transmission.info

    def offline(tid, *, with_peers=False):
        if with_peers:
            raise TransmissionUnavailable("offline")
        return info(tid)

    monkeypatch.setattr(transmission, "info", offline)
    perform(db.claim_next())
    job = db.get(jid)
    assert job["state"] == "waiting_network" and 0 < job["next_try"] - time.time() <= 1
    assert db.claim_next() is None
    if action:
        db.control(jid, action)
    db.update(jid, next_try=0)
    monkeypatch.setattr(transmission, "info", info)
    if action:
        assert db.claim_next() is None
        assert db.get(jid)["state"] == ("paused" if action == "pause" else "cancelled")
    else:
        perform(db.claim_next())
        assert db.get(jid)["state"] == "done"
    assert transmission.calls.count("start") == 1


def test_stopped_transfer_retries_only_while_making_progress(transmission, tmp_path, monkeypatch):
    db, jid = add(tmp_path)
    db.update(jid, options={**db.get(jid)["options"], "retries": 1})
    info = transmission.info
    completed = iter([1, 2, 2])

    def stopped(tid, *, with_peers=False):
        result = info(tid)
        if with_peers:
            transmission.running = False
            transmission.files[1]["bytesCompleted"] = next(completed)
        done = transmission.files[1]["bytesCompleted"]
        return dict(result, status=0, percentDone=done / 3)

    monkeypatch.setattr(transmission, "info", stopped)
    for state in ("waiting_network", "waiting_network", "error"):
        db.update(jid, next_try=0)
        perform(db.claim_next())
        assert db.get(jid)["state"] == state
    assert db.claim_next() is None and transmission.calls.count("start") == 3


def test_service_connection_and_pause_during_limit_check(monkeypatch):
    import httpx
    from flow.torrent import Transmission, TransmissionUnavailable

    tr = Transmission()
    def lost(*args, **kwargs):
        raise httpx.ReadTimeout("local timeout")
    monkeypatch.setattr(httpx, "post", lost)
    with pytest.raises(TransmissionUnavailable):
        tr.call("session-get")

    calls, applied = [], {}
    def rpc(method, args):
        calls.append(method)
        if method in ("session-set", "torrent-set"):
            applied[method] = args
        if method == "session-get":
            return applied["session-set"]
        if method == "torrent-get":
            return {"torrents": [applied["torrent-set"]]}
    def pause():
        raise Interrupted("pause")
    monkeypatch.setattr(tr, "call", rpc)
    with pytest.raises(Interrupted):
        tr.start("fixture", guard=pause)
    assert "torrent-start" not in calls


def test_update_resumes_same_torrent_and_selection(transmission, monkeypatch, tmp_path):
    import threading
    from flow import handoff

    db, jid = add(tmp_path)
    requested = threading.Event()
    monkeypatch.setattr(handoff, "_requested", requested)
    original = transmission.info

    def info(tid, *, with_peers=False):
        result = original(tid, with_peers=with_peers)
        if requested.is_set() and transmission.started:
            result["percentDone"] = 1 / 3
            result["files"][1]["bytesCompleted"] = 1
        return result

    monkeypatch.setattr(transmission, "info", info)
    requested.set()
    perform(db.claim_next())
    pending = db.get(jid)
    assert pending["state"] == "queued", pending["error"]
    assert pending["meta"]["torrent_id"] == "fixture"
    assert pending["bytes_done"] == 1 and pending["bytes_total"] == 3
    assert "torrent-remove" not in transmission.calls and not transmission.running
    requested.clear()
    transmission.started = False
    perform(db.claim_next())
    assert db.get(jid)["state"] == "done", db.get(jid)["error"]
    assert transmission.selected == [1]
    assert transmission.calls.count("start") == 2
    assert transmission.calls.count("torrent-remove") == 1


@pytest.mark.parametrize("phase", ["ensure", "pause"])
def test_disconnect_while_setting_up_does_not_send_location(transmission, tmp_path, monkeypatch, phase):
    from flow.safety import WaitDisk

    target = tmp_path / "target"
    db, jid = add(target, "keep")
    disconnected = False

    def check(path, identity=None):
        if disconnected and path == str(target):
            raise WaitDisk("detached")

    def unplug(*args):
        nonlocal disconnected
        disconnected = True

    monkeypatch.setattr("flow.worker.require_volume", check)
    monkeypatch.setattr(transmission, phase, unplug)
    perform(db.claim_next())
    assert db.get(jid)["state"] == "waiting_disk"
    assert "torrent-set-location" not in transmission.calls
    assert not transmission.started
    if phase == "ensure":
        assert not target.exists()


@pytest.mark.parametrize("interruption", [False, True])
def test_only_recheck_lost_progress_on_owned_torrent(transmission, tmp_path, monkeypatch, interruption):
    db, jid = add(tmp_path, "keep")
    db.update_meta(jid, torrent_directory=str(tmp_path), incomplete_torrent_inventory=True)
    db.update(jid, bytes_done=2, bytes_total=3)
    transmission.directory = tmp_path
    observed = []

    def recheck(tid, guard):
        observed.append(db.get(jid)["state"])
        if interruption and len(observed) == 1:
            db.control(jid, "pause")
        guard()
        transmission.files[1]["bytesCompleted"] = 2

    start = transmission.start

    def download(tid, *, guard):
        assert db.get(jid)["bytes_done"] == 2
        start(tid, guard=guard)

    monkeypatch.setattr(transmission, "recheck", recheck, raising=False)
    monkeypatch.setattr(transmission, "start", download)
    perform(db.claim_next())
    if interruption:
        assert db.get(jid)["state"] == "paused"
        assert not transmission.started
        db.control(jid, "resume")
        perform(db.claim_next())
    assert observed == ["verifying"] * (2 if interruption else 1)
    assert db.get(jid)["state"] == "done"
    assert "torrent_recheck_pending" not in db.get(jid)["meta"]
    assert not transmission.running


def test_recheck_waits_for_hashing_and_never_starts_transfer(monkeypatch):
    from flow.torrent import Transmission

    tr = Transmission()
    statuses = iter([1, 2, 0])
    calls = []

    def rpc(method, args):
        calls.append(method)
        if method == "torrent-get":
            assert "files" not in args["fields"]
            return {"torrents": [{"status": next(statuses), "error": 0}]}

    monkeypatch.setattr(tr, "call", rpc)
    monkeypatch.setattr("flow.torrent.time.sleep", lambda _: None)
    tr.recheck("fixture", lambda: None)
    assert calls == ["torrent-verify", "torrent-get", "torrent-get", "torrent-get"]
