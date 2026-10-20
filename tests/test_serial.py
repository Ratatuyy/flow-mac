import time
from pathlib import Path

import pytest

from flow.config import config
from flow.db import Database
from flow.safety import FlowError, WaitSpace
from flow.worker import perform


@pytest.mark.parametrize("state", ["waiting_network", "waiting_space", "waiting_disk", "error", "paused"])
def test_serial_barrier_survives_wait_or_error(tmp_path, state):
    db = Database()
    first = db.add("direct", "https://example.org/1.bin", "first", str(tmp_path), config())
    second = db.add("direct", "https://example.org/2.bin", "second", str(tmp_path), config())
    db.update(first, state=state, next_try=time.time() + 60)
    assert db.claim_next() is None
    assert db.get(second)["attempts"] == 0
    db.control(first, "cancel")
    assert db.claim_next()["id"] == second


def test_serial_active_and_retry_order(tmp_path):
    db = Database()
    ids = [db.add("direct", f"https://example.org/{i}.bin", str(i), str(tmp_path), config()) for i in range(3)]
    assert db.claim_next()["id"] == ids[0]
    assert db.claim_next() is None
    db.update(ids[0], state="waiting_network", next_try=time.time() - 1)
    assert db.claim_next()["id"] == ids[0]
    db.update(ids[0], state="done")
    # The executor may still be removing its staging directory.
    assert db.claim_next(allow_serial=False) is None
    assert db.claim_next()["id"] == ids[1]


def test_fast_is_bounded_and_cannot_overlap_serial(tmp_path):
    db = Database()
    ids = [db.add("direct", f"https://example.org/{i}", str(i), str(tmp_path), {**config(), "mode": "fast"})
           for i in range(3)]
    serial = db.add("direct", "https://example.org/serial", "serial", str(tmp_path), config())
    assert db.claim_next(2)["id"] == ids[0]
    assert db.claim_next(2)["id"] == ids[1]
    assert db.claim_next(2) is None
    db.update(ids[0], state="done")
    assert db.claim_next(2)["id"] == ids[2]
    assert db.claim_next(2) is None
    for jid in ids:
        db.update(jid, state="done")
    assert db.claim_next(2)["id"] == serial


def test_verified_serial_files_are_cleaned_before_next(tmp_path, source_server):
    db = Database()
    ids = []
    for i in range(3):
        folder = tmp_path / str(i)
        folder.mkdir()
        ids.append(db.add("direct", source_server, str(i), str(folder), config()))
    stage = Path(config()["temp_dir"])
    for i, jid in enumerate(ids):
        job = db.claim_next()
        assert job["id"] == jid
        assert not stage.exists() or not any(stage.iterdir())
        perform(job)
        assert db.get(jid)["state"] == "done"
        assert (tmp_path / str(i) / "file.bin").read_bytes() == b"Flow payload" * 1000
        assert not (stage / jid).exists()


def test_upload_retry_reuses_download_and_releases_full_staging(tmp_path, source_server, monkeypatch):
    import flow.engines as engines
    import flow.storage as storage
    import flow.worker as worker

    db = Database()
    dest = tmp_path / "out"
    dest.mkdir()
    original_transfer = storage.transfer
    original_direct = engines.direct
    downloads = []

    def direct(*args):
        result = original_direct(*args)
        downloads.append((result, result.stat().st_mtime_ns))
        return result

    monkeypatch.setattr(engines, "direct", direct)
    monkeypatch.setattr(worker, "transfer", lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("network")))
    first = db.add("direct", source_server, "first", str(dest), config())
    second = db.add("direct", source_server, "second", str(dest), config())
    perform(db.claim_next())
    staged = Path(config()["temp_dir"]) / first / "file.bin"
    assert staged.is_file() and db.get(first)["state"] == "waiting_network"
    assert db.claim_next() is None
    assert db.get(second)["attempts"] == 0

    # No download-space budget remains, but draining the ready file must work.
    monkeypatch.setattr(worker, "space_guard", lambda *a, **kw: (_ for _ in ()).throw(WaitSpace("full")))
    monkeypatch.setattr(worker, "transfer", original_transfer)
    db.control(first, "resume")
    perform(db.claim_next())
    assert db.get(first)["state"] == "done", db.get(first)["error"]
    assert downloads[0] == downloads[1]  # Same completed file, not a new download.
    assert not staged.exists()
    assert db.claim_next()["id"] == second


def test_existing_file_verification_outage_remains_retryable(tmp_path, monkeypatch):
    import flow.storage as storage

    source = tmp_path / "file"
    source.write_bytes(b"unchanged")
    monkeypatch.setattr(storage, "stat_file", lambda p: {"IsDir": False, "Size": source.stat().st_size})
    monkeypatch.setattr(storage, "verify", lambda *a: (_ for _ in ()).throw(FlowError("rateLimitExceeded")))
    with pytest.raises(FlowError, match="rateLimitExceeded"):
        storage.transfer(source, "gdrive-flow:file", lambda: None)
    assert source.read_bytes() == b"unchanged"


def test_cloud_alias_retains_history_integrity_matching(monkeypatch):
    import flow.catalog as catalog

    db = Database()
    item = {"id": "episode-id", "title": "Episode", "extractor_key": "Rutube"}
    db.record(item, "gdrive:Series/S01E01.mkv", 9, {"md5": "expected"})
    db.set_setting("storage_aliases", {"gdrive": "gdrive-flow"})
    monkeypatch.setattr(catalog, "listing", lambda *a, **kw: [
        {"IsDir": False, "Name": "S01E01.mkv", "Path": "S01E01.mkv", "Size": 9, "Hashes": {"md5": "damaged"}}
    ])
    assert catalog.compare([item], "gdrive-flow:Series")[0]["state"] == "corrupt"
    assert db.media()[0]["dest"] == "gdrive:Series/S01E01.mkv"


def test_verification_failure_keeps_staged_file_and_next_job_waiting(tmp_path, source_server, monkeypatch):
    import flow.storage as storage

    original = storage.verify

    def corrupt(*args, **kwargs):
        raise storage.VerificationError("checksum mismatch")

    monkeypatch.setattr(storage, "verify", corrupt)
    db = Database()
    dest = tmp_path / "destination"
    dest.mkdir()
    jid = db.add("direct", source_server, "first", str(dest), config())
    later = db.add("direct", source_server, "later", str(dest), config())
    perform(db.claim_next())
    assert db.get(jid)["state"] == "error"
    assert (Path(config()["temp_dir"]) / jid / "file.bin").exists()
    assert db.claim_next() is None
    assert db.get(later)["attempts"] == 0
    monkeypatch.setattr(storage, "verify", original)


def test_new_cloud_folder_is_empty_but_auth_error_is_not(monkeypatch):
    import flow.storage as storage

    # The process is mocked below; resolving a real executable would leak host state.
    monkeypatch.setattr(storage, "tool", lambda name: "rclone-test-double")
    monkeypatch.setattr(storage, "json_run", lambda *a, **kw: (_ for _ in ()).throw(FlowError("directory not found")))
    assert storage.listing("gdrive-flow:New folder") == []
    monkeypatch.setattr(storage, "json_run", lambda *a, **kw: (_ for _ in ()).throw(FlowError("invalid_grant")))
    with pytest.raises(FlowError, match="invalid_grant"):
        storage.listing("gdrive-flow:New folder")
