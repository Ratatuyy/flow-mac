"""Only private fixtures. Never consult the user's Drive, cache, service or database."""
import fcntl
import json
import os
import threading
from types import SimpleNamespace

import pytest

from flow import cache_storage as cache, drive_upload, strip_cache, strip_prepare, watch_cache


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for module in (cache, watch_cache):
        monkeypatch.setattr(module, "HOME", tmp_path)
    monkeypatch.setattr(strip_cache, "_ROOT", tmp_path / "preview-strips")
    monkeypatch.setattr(strip_prepare, "_ACTIVITY", tmp_path / ".watch-active")
    monkeypatch.setattr(cache, "config", lambda: {"watch_root": "drive:"})
    monkeypatch.setattr(drive_upload, "remote_config", lambda _: pytest.fail("Unexpected Drive access"))
    return tmp_path


def strip(letter="a"):
    key = letter * 64
    data = strip_cache.Strip(10, [(1, b"\xff\xd8frame\xff\xd9")], True)
    assert strip_cache.save(key, bytes(32), data, 1, strip_cache.generation())
    return strip_cache._path(key)


def browser(home):
    batch = home / "watch-browser" / ("b" * 32) / "0"
    batch.mkdir(parents=True)
    (batch / "index.m3u8").write_text("#EXTM3U\n")
    target = batch / "segment-000000.ts"
    target.write_bytes(b"\x47" + bytes(187))
    return target


def prepared(home, *, ready=True, key="a"):
    manager = watch_cache.WatchCache()
    folder = manager.folder(key * 64)
    target = folder / "video"
    target.write_bytes(b"synthetic-movie")
    size = target.stat().st_size
    state = dict(info={"ID": "synthetic", "Size": size}, size=size, md5="a"*32,
                 ready=ready, mtime_ns=target.stat().st_mtime_ns)
    manager.save(folder, state)
    return target


def amount(path):
    return path.stat().st_blocks * 512


def test_partial_preparation_is_counted_but_never_cleared(home):
    movie = prepared(home, ready=False)
    state = movie.parent / "state.json"
    snapshot = cache.scan()
    assert snapshot.preparing == snapshot.sizes["protected"] == amount(movie) + amount(state)
    assert snapshot.preparing > 0 and not snapshot.sizes["offline"]
    assert cache.clear(snapshot, {"offline", "protected"})[1] == 0
    assert movie.exists() and state.exists()


def test_inventory_is_local_and_scoped_then_clear_one_category(home):
    assert cache.scan().total == 0 and not list(home.iterdir())
    thumb = strip()
    generation = strip_cache.generation()
    video = prepared(home)
    segment = browser(home)
    for name in ("staging", "credentials", "queue", "transmission", "backups"):
        other = home / name
        other.mkdir()
        (other / "video").write_bytes(b"private")
    snapshot = cache.scan()
    assert not snapshot.incomplete and "synthetic" not in repr(snapshot)
    assert snapshot.sizes == {
        "strips": amount(thumb), "browser": amount(segment) + amount(segment.parent / "index.m3u8"),
        "offline": amount(video) + amount(video.parent / "state.json"), "protected": 0,
    }
    fresh, removed = cache.clear(snapshot, {"strips", "protected", "../staging"})
    assert removed == snapshot.sizes["strips"] > 0
    assert not fresh.incomplete and fresh.total + removed == snapshot.total
    assert not thumb.exists() and strip_cache.generation() != generation
    assert video.exists() and segment.exists() and (home / "staging/video").read_bytes() == b"private"
    created = strip("c")
    fresh, removed = cache.clear(snapshot, {"browser"})
    assert removed == snapshot.sizes["browser"] and not segment.exists()
    assert fresh.sizes["strips"] and created.exists() and video.exists()


def test_paused_in_use_unknown_and_modified_files_not_offered(home):
    partial = prepared(home, ready=False)
    damaged = prepared(home, key="b")
    damaged.write_bytes(b"changed")
    unusual = prepared(home, key="c")
    (unusual.parent / "extra").write_bytes(b"keep me")
    bad = prepared(home, key="d")
    (bad.parent / "state.json").write_text("broken")
    thumb = strip()
    thumb.write_bytes(b"unrelated")
    segment = browser(home)
    (segment.parent / "index.m3u8").unlink()
    snapshot = cache.scan()
    assert snapshot.total > 0 and snapshot.total == snapshot.sizes["protected"]
    assert not cache.clear(snapshot, set(snapshot.sizes))[1]
    assert all(p.exists() for p in (partial, damaged, unusual, bad, thumb, segment))


def test_disallows_substitution_hardlinks_new_entries_and_tainted_cache_roots(home):
    thumb = strip()
    hard = strip("b")
    os.link(hard, home / "other")
    segment = browser(home)
    before = cache.scan()
    assert before.sizes["protected"] >= amount(hard)
    actual_batch = segment.parent.rename(home / "moved")
    segment.parent.symlink_to(actual_batch, target_is_directory=True)
    thumb.rename(home / "original")
    thumb.symlink_to(home / "original")
    fresh = strip("c")
    after, removed = cache.clear(before, {"strips", "browser"})
    assert not removed and after.incomplete
    assert (home / "original").exists() and fresh.exists() and hard.exists()
    assert (actual_batch / segment.name).exists()
    real = strip_cache._ROOT.rename(home / "real")
    strip_cache._ROOT.symlink_to(real, target_is_directory=True)
    assert cache.scan().sizes["strips"] == 0
    assert not cache.clear(after, {"strips"})[1]
    assert (real / fresh.name).exists()


def test_markers_and_changed_files_dont_masquerade_as_confirmed_data(home):
    thumb = strip()
    snapshot = cache.scan()
    marker = thumb.parent / "cleared"
    victim = home / "private"
    victim.write_bytes(b"data")
    stamp = victim.stat().st_mtime_ns
    os.link(victim, marker)
    assert not cache.clear(snapshot, {"strips"})[1]
    assert thumb.exists() and victim.stat().st_mtime_ns == stamp
    marker.unlink()
    thumb.write_bytes(b"changed")
    assert not cache.clear(snapshot, {"strips"})[1]
    assert thumb.read_bytes() == b"changed"


def test_busy_reader_heartbeat_and_browser_service_hold_deletion(home, monkeypatch):
    movie, segment = prepared(home), browser(home)
    snapshot = cache.scan()
    monkeypatch.setattr(cache, "_verified", lambda units: units)
    with (home / "watch.lock").open("w") as service, watch_cache.using_prepared():
        fcntl.flock(service, fcntl.LOCK_EX)
        guarded = cache.scan()
        assert guarded.total == guarded.sizes["protected"] > 0
        assert not cache.clear(snapshot, {"offline", "browser"})[1]
    assert movie.exists() and segment.exists()
    strip_prepare._ACTIVITY.touch()
    assert not cache.scan().sizes["offline"] and not cache.clear(snapshot, {"offline"})[1]
    strip_prepare._ACTIVITY.unlink()
    with movie.open("rb") as reader:
        fcntl.flock(reader, fcntl.LOCK_SH)
        assert not cache.clear(snapshot, {"offline"})[1]
    assert movie.exists() and segment.exists()


@pytest.mark.parametrize("change", [{}, {"id": "other"}, {"trashed": True}, {"md5Checksum": "b"*32},
                                    {"size": "1"}, {"capabilities": {"canDownload": False}}])
def test_drive_original_rechecked_and_only_identical_downloadable_copy_released(home, monkeypatch, change):
    target = prepared(home)
    size = target.stat().st_size
    snapshot = cache.scan()
    requests = []
    def request(method, url, *, timeout, params):
        requests.append(url)
        assert method == "GET" and timeout <= 3 and "canDownload" in params["fields"]
        data = dict(id="synthetic", size=str(size), md5Checksum="a"*32, trashed=False, capabilities={"canDownload": True})
        return SimpleNamespace(status_code=200, json=lambda: {**data, **change})
    monkeypatch.setattr(drive_upload, "remote_config", lambda _: {})
    assert not cache.clear(snapshot, {"offline"})[1] and target.is_file()
    monkeypatch.setattr(drive_upload, "remote_config", lambda _: {"configured": True})
    monkeypatch.setattr(drive_upload, "Drive", lambda *args: SimpleNamespace(request=request, close=lambda: None))
    fresh, removed = cache.clear(snapshot, {"offline"})
    assert requests == ["https://www.googleapis.com/drive/v3/files/synthetic"]
    assert target.exists() == bool(change)
    assert removed == (0 if change else snapshot.total)
    assert fresh.total + removed == snapshot.total


def test_offline_timeout_never_removes_later(home, monkeypatch):
    target = prepared(home)
    gate = threading.Event()
    monkeypatch.setattr(cache, "_DRIVE_SECONDS", .05)
    monkeypatch.setattr(drive_upload, "remote_config", lambda root: gate.wait(1) and None)
    assert not cache.clear(cache.scan(), {"offline"})[1]
    gate.set()
    assert target.is_file()
    state = target.parent / "state.json"
    data = json.loads(state.read_text())
    data["info"]["ID"] = "../other"
    state.write_text(json.dumps(data))
    assert cache.scan().sizes["offline"] == 0


def test_reader_never_waits_for_cache_lock_or_follows_invalid_directory(home):
    with watch_cache.using_prepared() as available:
        assert not available
    root = home / "watch-cache"
    link = home / "not-a-cache"
    link.mkdir()
    root.symlink_to(link, target_is_directory=True)
    manager = watch_cache.WatchCache()
    with watch_cache.using_prepared() as available:
        assert not available and manager.ready("drive:file", {"Size": 1}) is None
    root.unlink()
    root.mkdir()
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with watch_cache.using_prepared() as available:
            assert not available
    finally:
        os.close(fd)
    with watch_cache.using_prepared() as available:
        assert available


def test_sparse_incomplete_video_and_invalid_browser_batch_are_protected(home):
    video = prepared(home, ready=False)
    with video.open("rb+") as file:
        file.truncate(10 * 1024**3)
    segment = browser(home)
    (segment.parent / "segment-000999.ts").write_bytes(b"\x47" + bytes(187))
    report = cache.scan()
    assert report.sizes["protected"] == report.total < video.stat().st_size
    assert not cache.clear(report, {"offline", "browser"})[1]
    assert segment.is_file() and video.is_file()


def test_previous_clear_shortcut_protects_unrecognized_and_busy_data(home):
    thumb = strip()
    busy = strip("b")
    other = strip_cache._path("c" * 64)
    other.write_bytes(b"not a strip")
    with busy.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        strip_cache.clear()
    assert not thumb.exists() and busy.exists() and other.read_bytes() == b"not a strip"


def test_partial_removal_reports_deleted_bytes(home, monkeypatch):
    target = prepared(home)
    expected = amount(target)
    monkeypatch.setattr(cache, "_verified", lambda units: units)
    unlink = os.unlink

    def fail_metadata(name, **kwargs):
        if name == "state.json":
            raise PermissionError()
        return unlink(name, **kwargs)

    monkeypatch.setattr(cache.os, "unlink", fail_metadata)
    after, removed = cache.clear(cache.scan(), {"offline"})
    assert not target.exists() and after.incomplete and removed == expected


def test_explicit_playback_range_retries_transient_inventory_lock(home, monkeypatch):
    prepared(home)
    flock = fcntl.flock
    calls = []

    def transient(fd, flags):
        calls.append(flags)
        if len(calls) == 1:
            raise BlockingIOError()
        return flock(fd, flags)

    monkeypatch.setattr(fcntl, "flock", transient)
    with watch_cache.using_prepared(playback=True) as available:
        assert available and len(calls) == 2
