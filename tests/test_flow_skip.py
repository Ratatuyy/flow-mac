import json
import shutil
import subprocess
import sys

import pytest

from flow import skip, skip_media

VIDEO = "ABCdef_0123"
MARKS = [{"segment": [1, 2], "actionType": "skip", "category": "sponsor"},
         {"segment": [1.5, 3], "actionType": "skip", "category": "selfpromo"},
         {"segment": [4, 4], "actionType": "poi", "category": "poi_highlight"}]


def test_smart_skip_defaults_preserve_saved_choices_and_legacy_jobs(tmp_path):
    from flow.config import config, save_config
    from flow.db import Database
    from flow.worker import Executor

    db = Database()
    source = "https://youtu.be/" + VIDEO
    item = dict(webpage_url=source)
    old_job = db.add("video", source, "Clip", str(tmp_path), {}, item)
    db.set_setting("config", {})
    cfg = config()
    assert skip.mode_for(item, cfg) == "smart" and skip.selected(cfg) == ["sponsor"]
    assert skip.mode_for(item, dict(cfg, audio_only=True)) == "original"
    assert skip.mode_for(dict(webpage_url="https://example.org/clip.mp4"), cfg) == "original"
    assert Executor(db.get(old_job)).options["skip_mode"] == "original"
    for mode in ("original", "cut"):
        save_config({"skip_mode": mode, "skip_intro": True})
        assert config()["skip_mode"] == mode and config()["skip_intro"]
    db.set_setting("config", {"skip_sponsor": False})
    assert config()["skip_mode"] == "original"


@pytest.mark.parametrize(("args", "expected"), [([], "smart"), (["--skip-mode", "original"], "original")])
def test_enqueue_youtube_skip_defaults(monkeypatch, tmp_path, args, expected):
    from flow import cli
    from flow.db import Database

    source = "https://youtu.be/" + VIDEO
    item = dict(webpage_url=source, id=VIDEO, title="Clip")
    monkeypatch.setattr("flow.catalog.analyze", lambda _: dict(kind="video", items=[item]))
    monkeypatch.setattr("flow.catalog.compare_or_wait", lambda *a, **kw: [dict(item=item, state="new")])
    cli.enqueue([source], cli.parser().parse_args(["--dest", str(tmp_path), *args]))
    opts = Database().jobs()[0]["options"]
    assert opts["skip_mode"] == expected and skip.selected(opts) == ["sponsor"]


def test_sponsor_validation():
    raw = MARKS + [None, {}, {"segment": []}, dict(MARKS[0], videoDuration=13)]
    raw += [dict(MARKS[0], segment=v) for v in [[-1, 2], [0, 10], [0, 0], [2, 1], [float("nan"), 3], ["1", 2]]]
    info = skip.report(VIDEO, 6, skip.DEFAULTS, raw)
    assert info["spans"] == [[1, 2, "sponsor"]] and info["highlight"] == 4
    opts = dict(skip_selfpromo=True, skip_mode="smart")
    assert skip.report(VIDEO, 6, opts, raw)["total"] == 2
    opts["skip_excluded"] = [skip.key(info["segments"][0])]
    assert skip.report(VIDEO, 6, opts, raw)["total"] == 1.5
    assert not skip.report(VIDEO, 6, opts, None)["available"]


@pytest.mark.parametrize("mode", ["smart", "cut"])
@pytest.mark.parametrize("ext", ["mp4", "mkv"])
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg")
def test_media(tmp_path, mode, ext):
    path = tmp_path / ("source."+ext)
    srt = tmp_path / "sub.srt"
    srt.write_text("1\n00:00:01,500 --> 00:00:02,000\nhidden\n\n2\n00:00:04,000 --> 00:00:05,000\nshown\n\n")
    args = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=6",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=6", "-i", str(srt),
            "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2", "-c:a", "aac",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=rus", "-metadata:s:s:0", "language=fra",
            "-c:v", "libx264", "-c:s", "mov_text" if ext == "mp4" else "srt", str(path)]
    subprocess.run(args, check=True)
    original = path.read_bytes()
    data = skip.report(VIDEO, 6, dict(skip_mode=mode, skip_selfpromo=True), MARKS)
    result = skip_media.render(path, skip_media.probe(path), data, tmp_path/"work", lambda: None, lambda _: None,
                               [{"start_time": 0, "title": "A"}, {"start_time": 3.2, "title": "B"}])
    assert path.read_bytes() == original
    info = skip_media.probe(result)
    assert info["chapters"][-1]["tags"]["title"] == "B"
    assert skip_media.tracks(info, "subtitle")[0]["tags"]["language"] == "fra"
    comment = skip_media.contents(info)["comment"]
    text = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(result), "-map", "0:s", "-f", "srt", "-"], text=True)
    if mode == "smart":
        assert json.loads(comment.splitlines()[0].removeprefix(skip.PREFIX))["segments"] == data["segments"]
        assert "hidden" in text and "[Flow Skip]" in str(info["chapters"])
    else:
        assert skip.PREFIX not in comment and "hidden" not in text and "shown" in text
        assert "00:00:02," in text
        assert float(info["format"]["duration"]) == pytest.approx(4, abs=.12)
    if sys.platform == "darwin":
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(result), "-map", "0:a", "-map", "0:v",
                        "-f", "null", "-"], check=True)


def test_package_and_optional_offer(tmp_path, monkeypatch):
    import zipfile
    from flow import skip_install as install
    monkeypatch.setattr(install, "HOME", tmp_path)
    monkeypatch.setattr(install.sys, "platform", "darwin")
    monkeypatch.setattr("flow.services.owns_services", lambda: True)
    monkeypatch.setattr("flow.player_sync.iina_cli", lambda: tmp_path/"IINA.app/Contents/MacOS/iina-cli")
    monkeypatch.setattr(install, "installed", lambda _: None)
    calls = []
    monkeypatch.setattr(install.subprocess, "run", lambda args, **kwargs: calls.append(args))
    install.offer()
    install.offer()
    assert len(calls) == 1 and calls[0][2] == str(tmp_path/"IINA.app")
    with zipfile.ZipFile(calls[0][-1]) as archive:
        assert set(archive.namelist()) == set(install.FILES)
        data = json.loads(archive.read("Info.json"))
        assert data["allowedDomains"] == ["sponsor.ajay.app"]
        assert "file-system" not in data["permissions"]
        assert data["preferenceDefaults"]["fillStyle"] == "wash"
        assert data["preferenceDefaults"]["lead"] == 5
        assert data["preferenceDefaults"]["motion"] == "glide"
        assert data["preferenceDefaults"]["matchExit"] is True
        assert data["preferenceDefaults"]["after"] == 4
        assert data["preferenceDefaults"]["assembly"] == "blend"
        preferences = archive.read("pref.html")
        assert b'data-option="lead"' in preferences and b'data-option="assembly"' in preferences
        for key in (b"blend", b"stream", b"wave", b"all", b"3", b"4", b"5", b"6", b"7"):
            assert b'<option value="' + key + b'"' in preferences
        assert b'data-option="motion"' in preferences and b'data-pref-key="matchExit"' in preferences
        for style in (b"soft", b"glide", b"balanced", b"inertia", b"classic", b"erosion", b"air", b"wash"):
            assert b'<option value="' + style + b'"' in preferences
        assert b"Telegram Messenger LLP" in archive.read("Dictator.LICENSE")
        for script in ("grains.js", "lettering.js"):
            assert script.encode() in archive.read("overlay.html") and archive.read(script)
    monkeypatch.setattr(install, "installed", lambda _: data["version"])
    install.offer(manual=True)
    assert len(calls) == 1


def test_worker_and_history(monkeypatch, tmp_path):
    from flow.config import config
    from flow.db import Database
    from flow.worker import perform
    from flow.catalog import compare_or_wait
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("requires FFmpeg")
    source = "https://youtu.be/" + VIDEO
    db = Database()
    item = dict(id=VIDEO, title="Clip", duration=6, webpage_url=source)
    calls = []

    def local_video(_, stage, opts, guard, progress):
        path = stage/"silent.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=160x90:d=6",
                        "-c:v", "libx264", str(path)], check=True)
        return path

    monkeypatch.setattr("flow.engines.video", local_video)
    monkeypatch.setattr(skip, "fetch", lambda _: calls.append(1) or MARKS)
    for mode in ["original", "smart", "cut"]:
        opts = dict(config(), skip_mode=mode, movie_folders=False)
        assert compare_or_wait([item], str(tmp_path), options=opts)[0]["state"] == "missing"
        jid = db.add("video", source, item["title"], str(tmp_path), opts, item)
        perform(db.get(jid))
        saved = db.get(jid)
        assert saved["state"] == "done", saved["error"]
        if mode != "original":
            assert saved["meta"]["flow_skip"]["applied"]
        assert compare_or_wait([item], str(tmp_path), options=opts)[0]["state"] == "present"
    assert len(calls) == 2
    assert len(list(tmp_path.glob("*.mp4"))) == 3


def test_lookup_is_private_bounded_and_handles_offline(monkeypatch):
    from contextlib import contextmanager
    import httpx

    body = [{"videoID": "other", "segments": MARKS},
            {"videoID": VIDEO, "segments": [dict(MARKS[0], UUID="ignored", votes=99)]}]
    status = 200

    @contextmanager
    def response(method, url, **kwargs):
        assert method == "GET" and url == skip.API + skip.prefix(VIDEO)
        assert VIDEO not in str(kwargs) and not kwargs["trust_env"] and kwargs["timeout"] <= 5
        yield httpx.Response(status, request=httpx.Request(method, url), json=body)

    monkeypatch.setattr(httpx, "stream", response)
    assert skip.fetch(VIDEO) == [dict(MARKS[0], videoDuration=0)]
    status = 404
    assert skip.fetch(VIDEO) == []
    status = 503
    assert skip.fetch(VIDEO) is None


def test_completed_output_reused_on_delivery_retry(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from flow.variants import fingerprint
    src = tmp_path / "video.mkv"
    src.write_bytes(b"original")
    out = tmp_path / "flow-skip/result.mkv"
    out.parent.mkdir()
    out.write_bytes(b"checked")
    info = dict(id=VIDEO, applied=True, source=fingerprint(src), result=fingerprint(out))
    job = dict(source="https://youtu.be/"+VIDEO, meta={"flow_skip": info})
    worker = SimpleNamespace(stage=tmp_path, job=job, options=dict(skip_mode="smart"), guard=lambda: None)
    monkeypatch.setattr(skip, "fetch", lambda _: pytest.fail("Unexpected network request"))
    assert skip_media.prepare(worker, src, skip.begin(worker), None) == out
    assert src.read_bytes() == b"original"


def test_unavailable_never_cuts_or_discards_original(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from flow.safety import Interrupted
    src = tmp_path/"file.mkv"
    src.write_bytes(b"untouched")
    monkeypatch.setattr(skip_media, "probe", lambda _: {"format": {"duration": "8"}})
    db = SimpleNamespace(update_meta=lambda *a, **kw: None)
    ex = SimpleNamespace(job={"id":"test","meta":{}}, db=db, stage=tmp_path, options={"skip_mode":"cut"}, guard=lambda: None)
    assert skip_media.prepare(ex, src, (VIDEO, None), None) == src
    ex.guard = lambda: (_ for _ in ()).throw(Interrupted())
    with pytest.raises(Interrupted):
        skip_media.prepare(ex, src, (VIDEO, MARKS), None)
    assert src.read_bytes() == b"untouched"
