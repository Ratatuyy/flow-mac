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
