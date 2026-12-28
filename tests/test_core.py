import concurrent.futures
from pathlib import Path
import pytest
from flow.config import HOME, config, save_config
from flow.db import Database
from flow.safety import (
    FlowError,
    WaitDisk,
    WaitSpace,
    filename,
    safe_relative,
    safe_staging,
    space_guard,
    volume_identity,
    hashes,
    Lock,
)
from flow.storage import transfer, verify, remove_original
from flow.catalog import classify, compare, episode, output_name


def test_path_defenses():
    for value in ("../secret", "/etc/passwd", "a/../b", "a\\b", "a\x00b"):
        with pytest.raises(FlowError):
            safe_relative(value)
    for p in (Path.home(), Path("/tmp"), HOME, HOME / "CloudStorage/x"):
        with pytest.raises(FlowError):
            safe_staging(p)
    assert "/" not in filename("a/b; $(touch nope)")
    with pytest.raises(WaitDisk):
        volume_identity("/Volumes/Flow-absent-9421/result")


def test_classify_episode_and_no_invention(tmp_path):
    assert classify("https://example.org/video.mp4?token=secret") == "direct"
    assert classify("https://rutube.ru/plst/345272/") == "video"
    assert classify("magnet:?xt=urn:btih:123") == "torrent"
    assert episode({"title": "Менталист - S04E12"}) == {"series": "Менталист", "season": 4, "episode": 12}
    assert episode({"title": "Случайное видео"}) == {}
    assert output_name({"title": "Пример", "id": "abc"}, {}) == "Пример [abc]"
    with pytest.raises(FlowError):
        classify("file:///etc/passwd")


def test_queue_atomic_claim():
    db = Database()
    ids = {db.add("direct", "https://example.org/x", "x", "gdrive:", {}) for _ in range(20)}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        claimed = list(pool.map(lambda _: Database().claim(), range(20)))
    assert {j["id"] for j in claimed} == ids
    assert len(claimed) == len({j["id"] for j in claimed})
    db.control(claimed[0]["id"], "pause")
    assert db.get(claimed[0]["id"])["control"] == "pause"


def test_local_transfer_no_overwrite_and_move(tmp_path):
    src = tmp_path / "source"
    src.write_bytes(b"Flow verified file")
    dst = tmp_path / "target"
    transfer(src, str(dst), lambda: None)
    assert dst.read_bytes() == src.read_bytes()
    transfer(src, str(dst), lambda: None)
    dst.write_bytes(b"different")
    with pytest.raises(FlowError):
        transfer(src, str(dst), lambda: None)
    assert src.exists() and dst.read_bytes() == b"different"
    with pytest.raises(FlowError):
        verify(src, str(dst))
    s = src.stat()
    snapshot = (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    expected = hashes(src)
    src.write_bytes(b"changed")
    with pytest.raises(FlowError):
        remove_original(src, expected, snapshot)
    assert src.exists()


def test_disk_reserve_and_singleton():
    with pytest.raises(WaitSpace):
        space_guard(HOME / "staging", 10**8, 2)
    with Lock(HOME / "test.lock"):
        with pytest.raises(FlowError):
            with Lock(HOME / "test.lock"):
                pass


def test_catalog_actual_files_override_history(tmp_path):
    db = Database()
    p = tmp_path / "Film [id1].mp4"
    p.write_bytes(b"video")
    meta = {"id": "id1", "title": "Film", "webpage_url": "https://example.org/1"}
    db.record(meta, str(p), 5, hashes(p))
    assert compare([meta], str(tmp_path))[0]["state"] == "present"
    p.write_bytes(b"bad")
    assert compare([meta], str(tmp_path))[0]["state"] == "corrupt"
    p.unlink()
    assert compare([meta], str(tmp_path))[0]["state"] == "missing"
    (tmp_path / "Film.mp4").write_bytes(b"video")
    row = compare([meta], str(tmp_path))[0]
    assert row["state"] == "uncertain" and not row["selected"]


def test_settings_survive_and_validation():
    save_config({"quality": "1080"})
    assert config()["quality"] == "1080"
    with pytest.raises(ValueError):
        save_config({"parallelism": 99})
    assert config()["parallelism"] == 2


def test_cookie_original_never_modified(tmp_path):
    from flow.process import cookie_options

    p = tmp_path / "cookies.txt"
    p.write_text("# Netscape HTTP Cookie File\n")
    original = p.read_bytes()
    with cookie_options(str(p)) as args:
        copy = Path(args[1])
        assert copy != p
        copy.write_text("tool changed jar")
        assert p.read_bytes() == original
    assert not copy.exists() and p.read_bytes() == original


def test_external_fallback_no_overwrite_and_interrupted_copy(tmp_path):
    import json

    from flow.storage import publish_exclusive_copy
    from flow.safety import Interrupted

    partial = tmp_path / "own.part"
    target = tmp_path / "result"
    partial.write_bytes(b"own payload")
    target.write_bytes(b"precious existing")
    with pytest.raises(FlowError):
        publish_exclusive_copy(partial, target, lambda: None)
    assert target.read_bytes() == b"precious existing"
    target.unlink()

    def stop():
        raise Interrupted("test")

    with pytest.raises(Interrupted):
        publish_exclusive_copy(partial, target, stop)
    assert partial.read_bytes() == b"own payload" and not target.exists()
    events = []
    publish_exclusive_copy(partial, target, lambda: None, progress=lambda line: events.append(json.loads(line)["stats"]),
                           on_verify=lambda: events.append("verify"))
    assert target.read_bytes() == b"own payload" and not partial.exists()
    assert events[0]["bytes"] == events[0]["totalBytes"] == len(b"own payload")
    assert events[1:] == ["verify"]


def test_external_copy_accepts_inode_assigned_to_its_open_file(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from flow.storage import publish_exclusive_copy

    partial = tmp_path / "own.part"
    target = tmp_path / "result"
    partial.write_bytes(b"own payload")
    fstat = os.fstat

    def provisional_inode(fd):
        current = fstat(fd)
        if current.st_size == 0:
            return SimpleNamespace(st_dev=current.st_dev, st_ino=-1, st_size=0)
        return current

    monkeypatch.setattr(os, "fstat", provisional_inode)
    publish_exclusive_copy(partial, target, lambda: None)
    assert target.read_bytes() == b"own payload" and not partial.exists()


def test_folder_copy_to_drive_keeps_root_empty_dirs_and_total_progress(tmp_path, monkeypatch):
    import json
    from flow import worker
    from flow.config import config
    from flow.db import Database
    from flow.safety import hashes

    source = tmp_path / 'Collection'
    (source / 'Season').mkdir(parents=True)
    (source / 'Empty').mkdir()
    (source / 'Movie (2024).mkv').write_bytes(b'original film')
    (source / 'Season' / 'Episode.txt').write_bytes(b'original episode')
    (source / 'Alias').symlink_to(source / 'Season', target_is_directory=True)
    dest = 'drive:Film'
    opts = {**config(), 'preserve_source_folder': True, 'movie_folders': True}
    db = Database()
    jid = db.add('upload', str(source), source.name, dest, opts)
    ex = worker.Executor(db.get(jid))
    made, transfers = [], []
    monkeypatch.setattr('flow.storage.mkdir', made.append)
    monkeypatch.setattr('flow.variants.probe', lambda path: {})
    monkeypatch.setattr('flow.watch_catalog.remember', lambda *args: None)

    def transfer(path, target, guard, progress, *args, **kwargs):
        guard()
        size = path.stat().st_size
        initial = db.get(jid)
        transfers.append((target, path.read_bytes(), initial['bytes_done'], initial['bytes_total']))
        progress(json.dumps({'stats': {'bytes': size, 'totalBytes': size, 'speed': 100}}))
        return hashes(path)

    monkeypatch.setattr(worker, 'transfer', transfer)
    ex.local_upload()
    assert made == ['drive:Film/Collection', 'drive:Film/Collection/Empty']
    assert transfers == [
        ('drive:Film/Collection/Movie (2024)/Movie (2024).mkv', b'original film', 0, 29),
        ('drive:Film/Collection/Season/Episode.txt', b'original episode', 13, 29),
    ]
    assert db.get(jid)['output'] == 'drive:Film/Collection'
    assert db.get(jid)['bytes_done'] == 29
    assert (source / 'Movie (2024).mkv').read_bytes() == b'original film'


@pytest.mark.parametrize('preserve', [False, True])
def test_upload_skips_appledouble_and_copies_original_without_video_probe(tmp_path, monkeypatch, preserve):
    import threading
    from flow.db import Database
    from flow.queue_sizes import QueueSizes
    from flow.worker import perform

    source = tmp_path / 'Collection'
    source.mkdir()
    movie = source / 'Movie.mkv'
    movie.write_bytes(b'original')
    sidecar = source / '._Movie.mkv'
    sidecar.write_bytes(b'\x00\x05\x16\x07\x00\x02\x00\x00')
    hidden = source / '._notes.txt'
    hidden.write_bytes(b'keep this actual file')
    target = tmp_path / 'destination'
    target.mkdir()

    def unexpected_probe(path):
        pytest.fail(f'original-only copy attempted video analysis of {path}')

    monkeypatch.setattr('flow.variant_jobs.probe', unexpected_probe)
    db = Database()
    jid = db.add('upload', str(source), source.name, str(target), {
        'preserve_source_folder': preserve, 'split_variants': True,
        'video_variants': {'original': ['destination'], 'fhd': []},
    })
    with QueueSizes(db, threading.Event()) as measurements:
        assert measurements.resolve(db.get(jid))['bytes'] == movie.stat().st_size + hidden.stat().st_size
    perform(db.claim_next())
    assert db.get(jid)['state'] == 'done', db.get(jid)['error']
    result = target / source.name if preserve else target
    assert (result / movie.name).read_bytes() == movie.read_bytes()
    assert (result / hidden.name).read_bytes() == hidden.read_bytes()
    assert not (result / sidecar.name).exists()
    assert sidecar.exists()


def test_volume_uuid_prevents_reused_device_number_and_survives_remount(monkeypatch):
    from flow import safety

    requested = {'mount': '/Volumes/Test', 'device': 1, 'uuid': 'first'}
    live = dict(requested, device=2)
    monkeypatch.setattr(safety, 'volume_identity', lambda path: live)
    safety.require_volume('/Volumes/Test/target', requested)
    with pytest.raises(safety.WaitDisk):
        safety.require_volume('/Volumes/Test/target', {'mount': '/Volumes/Test', 'device': 1})
    live.update(device=1, uuid='second')
    with pytest.raises(safety.WaitDisk):
        safety.require_volume('/Volumes/Test/target', requested)
    live.pop('uuid')
    with pytest.raises(safety.WaitDisk):
        safety.require_volume('/Volumes/Test/target', requested)
    safety.require_volume('/Volumes/Test/target', {'mount': '/Volumes/Test', 'device': 1})
