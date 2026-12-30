import json
from pathlib import Path

import pytest

from flow import catalog, skip, storage, worker
from flow.config import config
from flow.db import Database
from flow.variants import fingerprint


def ready_video(tmp_path, monkeypatch, **options):
    """Re-open a job from a previous build, after muxing and before publication."""
    db = Database()
    video = "ABCdef_0123"
    source = "https://youtu.be/" + video
    title = "Video"
    cfg = dict(config(), naming="{title}", skip_mode="smart", skip_sponsor=True, strip_auto=False)
    cfg.update(options)
    jid = db.add("video", source, title, str(tmp_path), cfg, dict(id=video, title=title, webpage_url=source))
    stage = Path(cfg["temp_dir"]) / jid
    stage.mkdir(parents=True)
    raw = stage / "clip.mkv"
    raw.write_bytes(b"raw")
    (stage / "output.json").write_text(json.dumps({"name": raw.name}))
    saved = stage / "flow-skip" / "result.mkv"
    saved.parent.mkdir()
    saved.write_bytes(b"new version")
    db.update_meta(jid, flow_skip=dict(applied=True, id=video, source=fingerprint(raw), result=fingerprint(saved)))
    db.update(jid, state="error", bytes_total=saved.stat().st_size, bytes_done=0, error="occupied")
    db.control(jid, "resume")
    monkeypatch.setattr(skip, "fetch", lambda *_: pytest.fail("repeated segment lookup"))
    monkeypatch.setattr(catalog, "video_details", lambda *a, **kw: pytest.fail("repeated video lookup"))
    monkeypatch.setattr("flow.variants.probe", lambda *_: {})
    return db, jid, stage


@pytest.mark.parametrize("old", [b"old", b"old version", b"new version"])
def test_ready_smart_video_keeps_both_editions_without_restarting(tmp_path, monkeypatch, old):
    db, jid, stage = ready_video(tmp_path, monkeypatch)
    target = tmp_path / "Video · Flow Skip.mkv"
    target.write_bytes(old)
    numbered = tmp_path / "Video (2) · Flow Skip.mkv"
    final = target if old == b"new version" else numbered
    progress = []
    update = Database.update

    def record(self, key, **values):
        if values.get("state") == "processing":
            progress.append(values["progress"])
        return update(self, key, **values)

    monkeypatch.setattr(Database, "update", record)
    worker.Executor(db.claim()).execute()
    job = db.get(jid)
    assert job["state"] == "done" and job["output"] == db.media()[0]["dest"] == str(final)
    assert progress and all(value == 1 for value in progress)
    assert target.read_bytes() == old and final.read_bytes() == b"new version"
    assert numbered.exists() == (final == numbered)
    assert not stage.exists()


def test_publication_race_and_resume_reuse_verified_sibling(tmp_path, monkeypatch):
    db, jid, _ = ready_video(tmp_path, monkeypatch)
    first = tmp_path / "Video · Flow Skip.mkv"
    blocked = tmp_path / "Video (2) · Flow Skip.mkv"
    blocked.symlink_to(tmp_path / "missing")
    third = tmp_path / "Video (3) · Flow Skip.mkv"
    real = storage.publish_local

    def race(partial, target, *args, **kwargs):
        if target == first:
            first.write_bytes(b"someone else")
        return real(partial, target, *args, **kwargs)

    monkeypatch.setattr(storage, "publish_local", race)
    worker.Executor(db.claim()).execute()
    assert first.read_bytes() == b"someone else" and blocked.is_symlink()
    assert third.read_bytes() == b"new version" and db.get(jid)["output"] == str(third)
    _, retry, _ = ready_video(tmp_path, monkeypatch)
    worker.Executor(db.claim()).execute()
    assert db.get(retry)["output"] == str(third) and len(list(tmp_path.iterdir())) == 3


def test_explicit_name_keeps_strict_no_overwrite(tmp_path, monkeypatch):
    db, _, stage = ready_video(tmp_path, monkeypatch, name="Fixed")
    target = tmp_path / "Fixed · Flow Skip.mkv"
    target.write_bytes(b"old")
    with pytest.raises(storage.DestinationOccupied):
        worker.Executor(db.claim()).execute()
    assert target.read_bytes() == b"old" and stage.is_dir()
    assert list(tmp_path.iterdir()) == [target]


def test_completed_output_drains_full_staging_without_network(tmp_path, monkeypatch):
    db, jid, _ = ready_video(tmp_path, monkeypatch, naming="Я" * 140 + " [{id}]")
    monkeypatch.setattr(worker.engines, "video", lambda *a: pytest.fail("restarted downloader"))
    monkeypatch.setattr(worker, "space_guard", lambda *a: pytest.fail("no new staging writes"))
    worker.Executor(db.claim()).execute()
    result = Path(db.get(jid)["output"])
    assert len(result.name.encode()) <= 255
    assert result.name.endswith("[ABCdef_0123] · Flow Skip.mkv")
    assert result.read_bytes() == b"new version"


def test_staging_marker_cannot_reference_external_files(tmp_path):
    marker = tmp_path / "output.json"
    (tmp_path / "link").symlink_to(tmp_path.parent)
    for name in ["../other", "/outside", "link", "output.json"]:
        marker.write_text(json.dumps({"name": name}))
        with pytest.raises(worker.FlowError):
            worker.engines.ready_video(tmp_path)
