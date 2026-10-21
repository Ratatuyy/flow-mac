import json
from pathlib import Path
import pytest
from flow.config import HOME, config
from flow.db import Database
from flow.safety import FlowError
from flow.worker import perform, maintain_seeding


class FakeTransmission:
    def __init__(self):
        self.directory = HOME / "staging" / "metadata-fixture"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.selected = [0, 1]
        self.calls = []
        self.started = False
        self.files = [
            {"name": "series/one.mp4", "length": 3, "bytesCompleted": 0},
            {"name": "series/two.mp4", "length": 3, "bytesCompleted": 0},
        ]

    def ensure(self):
        return {}

    def info(self, tid):
        return {
            "hashString": tid,
            "name": "series",
            "downloadDir": str(self.directory),
            "files": self.files,
            "metadataPercentComplete": 1,
            "percentDone": 1 if self.started else 0,
            "rateDownload": 0,
            "eta": 0,
            "errorString": "",
        }

    def pause(self, tid):
        self.calls.append("pause")

    def start(self, tid):
        self.calls.append("start")
        self.started = True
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


def test_seeding_does_not_hold_next_download(transmission, tmp_path):
    db, jid = add(tmp_path, "seed")
    second = db.add("direct", "http://example.test/a", "next", str(tmp_path), config())
    perform(db.claim_next())
    assert db.get(jid)["state"] == "seeding"
    assert db.claim_next()["id"] == second
    maintain_seeding(db)
    assert db.get(jid)["speed"] == 123
    db.control(jid, "pause")
    maintain_seeding(db)
    assert db.get(jid)["state"] == "paused"
    assert (tmp_path / "series/two.mp4").read_bytes() == b"own"
    db.update(second, state="done")
    third = db.add("direct", "http://example.test/third", "third", str(tmp_path), config())
    assert db.claim_next()["id"] == third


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
    session = {"speed-limit-down-enabled": False, "peer-limit-global": 200}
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
    session = {"preferred_transports": ["utp", "tcp"]}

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


@pytest.mark.parametrize("scenario", ["recover", "user_pause", "keeps_stopping"])
def test_stopped_engine_recovers_without_overriding_user_pause(transmission, tmp_path, monkeypatch, scenario):
    starts = []
    start, info = transmission.start, transmission.info
    db, jid = add(tmp_path, "keep")

    def counted_start(tid):
        starts.append(tid)
        start(tid)

    def late_paused_info(tid):
        value = info(tid)
        if starts and (len(starts) == 1 or scenario == "keeps_stopping"):
            value.update(status=0, percentDone=0)
            if scenario == "user_pause":
                db.control(jid, "pause")
        return value

    monkeypatch.setattr(transmission, "start", counted_start)
    monkeypatch.setattr(transmission, "info", late_paused_info)
    monkeypatch.setattr("flow.worker.time.sleep", lambda seconds: None)
    perform(db.claim())
    result = db.get(jid)
    if scenario == "recover":
        assert len(starts) == 2 and result["state"] == "done"
    elif scenario == "user_pause":
        assert len(starts) == 1 and result["state"] == "paused"
    else:
        assert len(starts) == 4 and result["state"] == "error"
        assert "Данные сохранены" in result["error"]
    assert (tmp_path / "series/two.mp4").read_bytes() == b"own"
