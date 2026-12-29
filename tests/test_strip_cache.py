"""Hybrid previews use synthetic data and an isolated private cache only."""
import asyncio
import base64
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flow import strip_cache as cache, strip_prepare as build, watch_frames
from flow.config import save_config
from flow.watch_view import WatchActions


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "_ROOT", tmp_path / "preview-strips")
    monkeypatch.setattr(build, "_ACTIVITY", tmp_path / ".indicator")
    monkeypatch.setattr(build, "_last", -10.0)
    monkeypatch.setattr(build, "tool", lambda name: name)


def jpeg(value):
    return b"\xff\xd8" + bytes([value]) * 100 + b"\xff\xd9"


def sample():
    return cache.Strip(1, [(0, jpeg(1)), (.5, jpeg(2))], True)


def test_private_atomic_lru_and_late_write_after_clear(tmp_path):
    generation = cache.generation()
    keys = ["a"*64, "b"*64, "c"*64]
    owner = cache.scope("/fixture")
    strip = cache.Strip(5, [(i, b"\xff\xd8" + bytes(116000) + b"\xff\xd9") for i in range(4)], True)
    for i, key in enumerate(keys[:2]):
        assert cache.save(key, owner, strip, 1, generation)
        path = cache._path(key)
        assert path.stat().st_mode & 0o077 == 0
        os.utime(path, (10+i, 10+i))
    assert cache.read(keys[0], owner) == strip
    assert cache.save(keys[2], owner, strip, 1, generation)
    assert not cache.available(keys[1]) and cache.available(keys[0])
    assert 900000 < cache.usage() <= 1024**2
    unrelated = tmp_path / "do-not-delete"
    unrelated.write_text("original")
    cache._path(keys[1]).symlink_to(unrelated)
    assert cache.read(keys[1], owner) is None
    cache.clear()
    assert cache.usage() == 0 and unrelated.read_text() == "original"
    assert not cache.save(keys[0], owner, strip, 1, generation)


def test_corruption_fails_closed_and_replacement_works():
    key, owner = "b"*64, bytes(32)
    assert cache.save(key, owner, sample(), 1, 0)
    assert cache.read(key, bytes([8])*32) is None
    path = cache._path(key)
    original = path.read_bytes()
    for damaged in [original[:-1], b"", original + b"extra", original[:-8] + b"damage" + original[-2:]]:
        path.write_bytes(damaged)
        assert cache.read(key, owner) is None
    assert cache.save(key, owner, sample(), 1, 0)
    assert cache.read(key, owner).nearest(.42) == jpeg(2)
    assert cache.read(key, owner).nearest(4) == b""


def test_do_not_follow_root_symlink(tmp_path):
    dest = tmp_path / "external"
    dest.mkdir()
    cache._ROOT.symlink_to(dest)
    assert not cache.available("a"*64)
    with pytest.raises(ValueError):
        cache.clear()
    assert not list(dest.iterdir())


def test_partial_resume_preserves_pts_and_handles_replaced_local(tmp_path, monkeypatch):
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"synthetic")
    path = str(movie)
    owner = cache.scope(path)
    key = cache.fingerprint(path, build._local(path))
    starts = []
    pause = False

    def frames(media, seconds, stop, start):
        nonlocal pause
        starts.append(start)
        if not start:
            yield 0, jpeg(1)
            pause = True
        elif start > 0:
            yield .5, jpeg(2)

    monkeypatch.setattr(build.strip_decode, "duration", lambda *args: 1)
    monkeypatch.setattr(build.strip_decode, "iter_frames", frames)
    assert not build.prepare(path, lambda: pause)
    assert not cache.read(key, owner).complete
    pause = False
    assert build.prepare(path, lambda: pause)
    assert cache.read(key, owner) == sample()
    from flow.watch_library import local_entries
    assert next(row for row in local_entries(str(tmp_path), "") if row["Name"] == movie.name)["Info"]["duration"] == 1
    assert build.prepare(path, lambda: pause) and starts == [0, .001]
    movie.write_bytes(b"changed")
    assert cache.fingerprint(path, build._local(path)) != key
    assert not watch_frames._load_strip(str(tmp_path), dict(rel=movie.name, Size=9, mtime=1), True, key)


def test_dont_publish_if_file_replaced_or_cache_cleared(tmp_path, monkeypatch):
    file = tmp_path / "movie.mkv"
    file.write_bytes(b"before")

    def replace(*args):
        yield 0, jpeg(1)
        file.write_bytes(b"after")

    def purge(*args):
        yield 0, jpeg(1)
        cache.clear()

    for target in (replace, purge):
        monkeypatch.setattr(build.strip_decode, "duration", lambda *args: 1)
        monkeypatch.setattr(build.strip_decode, "iter_frames", target)
        assert build.prepare(str(file), lambda: False)
        assert not cache.usage()


def test_drive_only_selected_parent_no_shared_media_or_account_reuse(monkeypatch):
    info = dict(ID="file", Size=900, ModTime="v1", Hashes={"md5": "a"})
    path = "drive:folder/example.mkv"
    remote = dict(token=json.dumps({"refresh_token": "private"}))
    monkeypatch.setattr("flow.drive_upload.remote_config", lambda p: remote)
    monkeypatch.setattr(build, "stat_file", lambda p, cancel: info.copy())
    runs = []

    def cloud(p, entry, stop, start):
        runs.append(p)
        yield 1, 0, jpeg(1)
        yield 1, .5, jpeg(2)

    monkeypatch.setattr("flow.strip_cloud.iter_frames", cloud)
    assert build.prepare(path, lambda: False)
    assert not runs
    save_config({"strip_folders": ["drive:folder"]})
    assert build.prepare("flowshare-" + "a"*32 + ":folder/example.mkv", lambda: False)
    assert build.prepare("drive:folder/nested/example.mkv", lambda: False)
    assert not runs
    assert build.prepare(path, lambda: False)
    assert runs == [path]
    key = cache.fingerprint(path, info)
    assert cache.read(key, cache.scope(path)) == sample()
    assert b"private" not in cache._path(key).read_bytes()
    assert not cache.fingerprint(path, dict(info, CanDownload=False))
    assert not cache.available(cache.fingerprint(path, dict(info, ModTime="v2")))
    remote.update(token=json.dumps({"refresh_token": "different"}))
    assert not cache.read(key, cache.scope(path))


@pytest.mark.asyncio
async def test_only_current_sheet_can_read_prepared_strip(tmp_path, monkeypatch):
    media = tmp_path / "sample.mp4"
    media.write_bytes(b"video")
    entry = dict(build._local(str(media)), rel=media.name, IsDir=False, Name=media.name, Info={"duration": 1})
    root = str(tmp_path)
    key = watch_frames.strip_key(root, entry)
    cache.save(key, cache.scope(root), sample(), 1, 0)
    screen = Mock(spec=WatchActions, is_mounted=True, session=None, playback=None,
                  browser=SimpleNamespace(root=root, local=True), entry=entry)
    app = SimpleNamespace(visible_panel=True, screen=screen, screen_stack=[screen], picker=None,
                          handle=lambda _: "sheet")
    assert watch_frames.strip_available(screen)
    sent = []
    frames = watch_frames.FrameRequests(app, sent.append)
    monkeypatch.setattr(watch_frames, "extract", lambda *a, **kw: pytest.fail("Unexpected live read"))

    async def request(name, t=.4):
        await frames.submit(dict(id=name, screen="sheet", lane=3, value=t))
        if frames.tasks:
            await asyncio.gather(*(task for _, task in frames.tasks.values()))
        return base64.b64decode(sent[-1]["jpeg"])

    assert not build.watching()
    assert await request("first") == jpeg(2) and build.watching()
    assert await request("second", .1) == jpeg(1)
    cache.clear()
    assert not await request("gone")
    await frames.stop()
    assert frames.strip is None
    screen.browser = SimpleNamespace(root="flowshare-" + "0"*32 + ":", local=False)
    assert not await request("shared")


def test_unavailable_decoder_keeps_job_pending(tmp_path, monkeypatch):
    def missing(_):
        raise RuntimeError("decoder missing")

    movie = tmp_path / "film.mov"
    movie.write_bytes(b"video")
    monkeypatch.setattr(build, "tool", missing)
    assert not build.prepare(str(movie), lambda: False)
    assert cache.usage() == 0


def test_upload_must_match_current_drive_content(tmp_path):
    movie = tmp_path / "original.mov"
    movie.write_bytes(b"test")
    entry = dict(Size=4, ModTime="now", ID="video", Hashes={"md5": "current"})
    assert build._source("drive:copy.mov", entry, (str(movie), "older")) is None
    assert build._source("drive:copy.mov", entry, (str(movie), "current")) == movie
