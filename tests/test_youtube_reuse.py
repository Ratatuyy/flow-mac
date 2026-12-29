"""Private queue handoff with synthetic loopback media only."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace

import httpx
import pytest

from flow import config, engines, youtube_reuse as reuse
from flow.safety import WaitSpace
from flow.youtube_stream import Stream


VIDEO = "example_123"
SOURCE = "https://youtu.be/" + VIDEO


def selected(size):
    return {"video": dict(format_id="18", size=size, ext="mp4",
                          url="https://test.googlevideo.com/videoplayback?sample")}


def options(share):
    return dict(format_id="18", metadata=False, container="mkv", youtube_duration=2,
                youtube_ticket=share.ticket)


@pytest.fixture
def home(monkeypatch):
    # Keep the synthetic address short enough for Darwin's 104-byte socket name.
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        monkeypatch.setattr(config, "HOME", Path(folder))
        yield Path(folder)


@pytest.fixture
def handoff(home):
    stream = SimpleNamespace(urls={"video": "http://127.0.0.1:12345/" + "a" * 32 + "/video.mp4"})
    with closing(reuse.Share(stream, VIDEO, selected(43))) as share:
        assert share.ticket
        yield share


def test_share_is_optional_bounded_and_session_only(handoff, home, tmp_path, monkeypatch):
    chosen = options(handoff)
    assert reuse._lookup(SOURCE, chosen)[0][2] == 43
    assert not reuse._lookup(SOURCE, chosen | dict(format_id="251"))
    assert not reuse._lookup(SOURCE, chosen | dict(youtube_ticket="../../ignored"))
    assert not reuse._lookup(SOURCE[:-1] + "4", chosen)
    assert all(p.is_socket() and p.stat().st_mode & 0o077 == 0 for p in home.iterdir())
    handoff.close()
    assert not reuse._lookup(SOURCE, chosen) and not list(home.iterdir())
    stub = SimpleNamespace(urls={})
    assert not reuse.Share(stub, VIDEO, selected(0)).ticket
    path = tmp_path / ("x"*105)
    path.mkdir(mode=0o700)
    monkeypatch.setattr(config, "HOME", path)
    assert not reuse.Share(stub, VIDEO, selected(39)).ticket


def test_inactive_ticket_and_unsupported_options_keep_the_normal_engine(handoff, tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "_download_video", lambda *args: "normal")
    monkeypatch.setattr(reuse, "_copy", lambda *args: pytest.fail("unexpected relay"))
    def download(opts):
        return engines.video(SOURCE, tmp_path, opts, lambda: None, lambda *args: None)
    chosen = options(handoff)
    for change in (dict(metadata=True), dict(container="mp4"), dict(subtitles="en"), dict(audio_only=True),
                   dict(thumbnail=True), dict(rate_limit="4M"), dict(format_id="137+251"), dict(youtube_duration=0)):
        assert download(chosen | change) == "normal"
    handoff.close()
    assert download(chosen) == "normal"


def test_reserve_failure_never_falls_back_or_touches_existing_files(handoff, tmp_path, monkeypatch):
    def refuse(size):
        assert size == 43
        raise WaitSpace
    monkeypatch.setattr(engines, "_download_video", lambda *args: pytest.fail("should wait"))
    with pytest.raises(WaitSpace):
        engines.video(SOURCE, tmp_path, options(handoff) | {"before_mux": refuse}, lambda: None, lambda *args: None)
    assert not list(tmp_path.iterdir())
    (tmp_path / "media.mkv").write_bytes(b"previous")
    assert not reuse.reuse(SOURCE, tmp_path, options(handoff), lambda: None, lambda *args: None)
    assert (tmp_path / "media.mkv").read_bytes() == b"previous"


def test_disappearing_relay_does_not_publish_partial_data(handoff, tmp_path, monkeypatch):
    def unavailable(items, folder, guard, progress):
        (folder / "video.mp4").write_bytes(b"truncated")
        raise httpx.ReadError("URL hidden")
    monkeypatch.setattr(reuse, "_copy", unavailable)
    monkeypatch.setattr(engines, "_download_video", lambda *args: "retry")
    assert engines.video(SOURCE, tmp_path, options(handoff), lambda: None, lambda *args: None) == "retry"
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg tools unavailable")
@pytest.mark.parametrize("separate", [False, True])
def test_cached_copy_decodes_without_a_second_provider_read(home, tmp_path, monkeypatch, separate):
    stage = tmp_path / "staging"
    stage.mkdir()
    def generate(*args):
        path = tmp_path / args[-1]
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "color=blue:size=64x48:rate=12:duration=2", "-f", "lavfi", "-i",
                        "sine=frequency=500:duration=2", "-c:v", "mpeg4", "-c:a", "aac", *args[:-1], path],
                       check=True, timeout=20)
        return path.read_bytes()
    sample = {"video": generate(*(["-an"] if separate else []), "test.mp4")}
    tracks = selected(len(sample["video"]))
    if separate:
        sample["audio"] = generate("-vn", "test.m4a")
        tracks["audio"] = dict(format_id="140", size=len(sample["audio"]), ext="m4a",
                               url="https://test.googlevideo.com/videoplayback?audio")
    calls = []
    def cdn(req):
        data = sample["audio" if req.url.query == b"audio" else "video"]
        calls.append(True)
        return httpx.Response(200, content=data)
    monkeypatch.setattr(engines, "_download_video", lambda *args: pytest.fail("unexpected second download"))
    with closing(Stream(tracks, None)) as stream, closing(reuse.Share(stream, VIDEO, tracks)) as share:
        stream._pool.close()
        stream._pool = httpx.MockTransport(cdn)
        with httpx.Client(trust_env=False) as client:
            for key, url in stream.urls.items():
                assert client.get(url).content == sample[key]
        events, reserved = [], []
        opts = options(share) | dict(before_mux=reserved.append)
        if separate:
            opts["format_id"] = "18+140"
        result = engines.video(SOURCE, stage, opts, lambda: None, lambda *args, **kw: events.append(args))
        assert len(calls) == len(sample)
        assert stream.snapshot()["received"] == sum(map(len, sample.values()))
        assert reserved == [sum(map(len, sample.values()))]*2
        assert events[-1][-1] == "processing"
        assert json.loads((stage / "output.json").read_text()) == {"name": result.name}
        assert set(stage.iterdir()) == {result, stage / "output.json"}
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", result,
                        "-map", "0:a", "-map", "0:v", "-f", "null", "-"], check=True, timeout=20)
