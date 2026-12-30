"""Only synthetic yt-dlp results, fake credentials and generated storyboard tiles."""
import json
import logging
import shutil
import subprocess
import threading

import pytest

from flow import youtube_media as yt
from flow.config import save_config
from flow.safety import FlowError, Interrupted

VIDEO = "example_123"
SOURCE = f"https://www.youtube.com/watch?v={VIDEO}"
CDN = "https://rr1---sn-example.googlevideo.com/videoplayback?sig=dummy"
SUB = "https://www.youtube.com/api/timedtext?lang=en&sig=dummy"


def video(height=720, key="136", **kw):
    return dict(height=height, fps=30, acodec="none", vcodec="avc1", format_id=key, ext="mp4", url=CDN) | kw


def audio(key="140", lang="en", **kw):
    return dict(acodec="mp4a", vcodec="none", format_id=key, language=lang, ext="m4a", url=CDN) | kw


def info(*formats, **kw):
    return dict(id=VIDEO, title="A video", duration=13.5, formats=list(formats)) | kw


@pytest.mark.parametrize("link", ["not a link", "https://youtube.com/playlist?list=xyz",
                                  SOURCE.replace("https:", "http:"), SOURCE + "&v=another_123",
                                  SOURCE + "\n" + SOURCE, "https://youtu.be.evil.invalid/example_123",
                                  "https://youtube.com@untrusted.invalid/watch?v=example_123"])
def test_only_one_real_youtube_host(monkeypatch, link):
    monkeypatch.setattr(yt, "tool", lambda *_: pytest.fail("Invalid link shared with yt-dlp"))
    with pytest.raises(FlowError):
        yt.resolve(link)


def test_single_extraction_and_av_selections(monkeypatch):
    commands = []
    data = info(video(), video(1080, "137", filesize=1234), video(2160, "bad", has_drm=True),
                video(2160, "m3u8", protocol="m3u8_native"),
                audio("139", format_note="low"), audio(format_note="high"),
                audio("251", "ru", format_note="medium", filesize_approx=999, cookies="SECRET"),
                cookies="SECRET", http_headers={"Cookie": "SECRET", "Authorization": "SECRET",
                                                "User-Agent": "Browser", "Host": "SECRET"},
                subtitles={"en": [{"ext": "vtt", "url": SUB}],
                           "ru": [{"ext": "vtt", "url": "https://evil.invalid/caption"}]},
                automatic_captions={"de": [{"ext": "vtt", "url": SUB + "&tlang=de"}],
                                    "en": [{"ext": "vtt", "url": SUB}]})

    def run(args, **kwargs):
        commands.append(args)
        return json.dumps(data)

    monkeypatch.setattr(yt, "tool", lambda name: name)
    monkeypatch.setattr(yt, "run", run)
    media = yt.resolve("https://youtu.be/example_123?list=xyz&si=sensitive")
    assert media.video_id == VIDEO and media.title == "A video" and media.duration == 13.5
    assert media.heights == [1080, 720]
    assert {choice for choice, _ in media.audio} == {"format:140", "format:251"}
    assert [choice for choice, _ in media.subtitles] == ["en", "auto:en"]
    assert media.select()["video"]["size"] == 1234
    selected = media.select(720, "format:251", "en")
    assert selected["video"]["format_id"] == "136"
    assert selected["audio"]["format_id"] == "251" and not selected["audio"]["size"]
    assert selected["audio"]["estimate"] == 999
    assert selected["video"]["headers"] == {"User-Agent": "Browser"}
    assert selected["sub"]["url"] == SUB
    assert "SECRET" not in str(vars(media)) and "SECRET" not in str(selected)
    selected["video"]["headers"].clear()
    assert media.select(720)["video"]["headers"]["User-Agent"] == "Browser"
    for params in ({"height": 2160}, {"audio": "format:0"}, {"subtitle": "ru"}):
        with pytest.raises(FlowError):
            media.select(**params)
    assert len(commands) == 1
    args = commands[0]
    assert args[-2:] == ["--", SOURCE] and "sensitive" not in str(args)
    assert {"--ignore-config", "--no-plugin-dirs", "--no-playlist", "--skip-download", "--no-mark-watched"} <= set(args)
    assert "--cookies-from-browser" not in args


def test_authorization_only_after_youtube_challenge(monkeypatch, tmp_path):
    save_config({"youtube_chrome_flow": True})
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise FlowError("ERROR: [youtube] Sign in to confirm your age")
        return json.dumps(info(video(), audio()))

    monkeypatch.setattr("flow.youtube_profile.profile", lambda: tmp_path / "Fake")
    monkeypatch.setattr(yt, "tool", lambda name: name)
    monkeypatch.setattr(yt, "run", run)
    assert yt.resolve(SOURCE).heights == [720]
    assert len(calls) == 2 and "--cookies-from-browser" not in calls[0]
    assert calls[1][calls[1].index("--cookies-from-browser") + 1] == "chrome:" + str(tmp_path / "Fake")
    assert calls[1].count("--use-extractors") == 1 and "--cookies" not in calls[1]


@pytest.mark.parametrize("error", ["private_path/SECRET " + CDN, "ERROR: [youtube] Sign in to watch " + CDN])
def test_diagnostics_never_expose_signed_urls(monkeypatch, error):
    def denied(*args, **kwargs):
        raise FlowError(error)
    monkeypatch.setattr(yt, "tool", lambda name: name)
    monkeypatch.setattr(yt, "run", denied)
    with pytest.raises(FlowError) as exc:
        yt.resolve(SOURCE)
    assert "SECRET" not in str(exc.value) and "dummy" not in str(exc.value)
    assert "YouTube" in str(exc.value)
    if "Sign in" in error:
        assert exc.value.problem["recovery"] == "signin"
        assert "dummy" not in str(exc.value.problem)


def test_cancel_remains_cancel(monkeypatch):
    def canceled(*args, **kwargs):
        assert kwargs["cancel"]()
        raise Interrupted()
    monkeypatch.setattr(yt, "tool", lambda name: name)
    monkeypatch.setattr(yt, "run", canceled)
    with pytest.raises(Interrupted):
        yt.resolve(SOURCE, cancel=lambda: True)


@pytest.mark.parametrize("changes", [{"is_live": True}, {"live_status": "is_upcoming"}, {"duration": 0},
                                     {"id": "another_123"}, {"entries": []}, {"has_drm": True},
                                     {"extractor_key": "Generic"}])
def test_cannot_open_wrong_movie_or_unsupported_source(changes):
    with pytest.raises(FlowError):
        yt.Media(info(video(), **changes), VIDEO)


@pytest.mark.parametrize("url", ["http://googlevideo.com/file", "https://googlevideo.com.evil.invalid/file",
                                 "https://a.googlevideo.com@evil.invalid/file", "file:///tmp/movie",
                                 "https://rr.googlevideo.com:8080/file", "http://127.0.0.1:8080/"])
def test_cannot_handoff_untrusted_media(url):
    with pytest.raises(FlowError):
        yt.Media(info(video(url=url)), VIDEO)


def test_progressive_audio_is_not_lost_to_a_silent_format():
    media = yt.Media(info(video(1080), video(360, "18", acodec="aac")), VIDEO)
    assert media.heights == [360] and not media.audio
    assert list(media.select()) == ["video"] and media.select()["video"]["format_id"] == "18"
    assert not media.select()["video"].get("silent")
    assert yt.Media(info(video()), VIDEO).select()["video"]["silent"] is True
    assert not yt.Media(info(video(), audio()), VIDEO).select()["video"].get("silent")


def storyboard(pages=4):
    return dict(width=24, height=16, columns=2, rows=2, fps=1, protocol="mhtml",
                fragments=[{"url": f"https://i.ytimg.com/sb/example/{idx}.jpg"} for idx in range(pages)])


def test_sheet_cache_is_local_bounded_and_does_not_request_video(monkeypatch):
    calls = []

    def fake_sheet(url, cols, rows):
        calls.append(url)
        return [f"{len(calls)}:{idx}".encode() for idx in range(cols * rows)]
    monkeypatch.setattr(yt, "_fetch_board", fake_sheet)
    media = yt.Media(info(video(), storyboard(), duration=14), VIDEO)
    assert media.frame(0) == b"1:0" and media.frame(3.25) == b"1:3" and len(calls) == 1
    assert media.frame(4) == b"2:0" and media.frame(11.4) == b"3:3" and media.frame(14) == b"4:1"
    assert media.frame(0) == b"5:0" and len(calls) == 5
    assert media.frame(-1) is None and media.frame(15) is None
    bad = storyboard()
    bad["fragments"][0]["url"] = "https://evil.invalid/invalid"
    assert yt.Media(info(video(), bad), VIDEO).frame(1) is None and len(calls) == 5


def test_preload_hour_near_resume_then_all_sheets_in_ram(monkeypatch):
    board = storyboard(29) | dict(columns=5, rows=5, fps=.2)
    media = yt.Media(info(video(), board, duration=3600), VIDEO)
    calls = []

    def request(self, req):
        assert req.url.host == "i.ytimg.com" and "cookie" not in req.headers
        page = int(req.url.path.rsplit("/", 1)[1].split(".")[0])
        calls.append(page)
        return yt.httpx.Response(200, stream=yt.httpx.ByteStream(b"\xff\xd8" + bytes([page])))

    monkeypatch.setattr(yt.httpx.HTTPTransport, "handle_request", request)
    monkeypatch.setattr(yt, "_decode", lambda data, fmt, filters, count:
                        tuple(bytes([data[-1], tile]) for tile in range(count)))
    media.preload_frames(1800, lambda: False)
    assert calls[:5] == [14, 15, 13, 16, 12] and sorted(calls) == list(range(29))
    assert media.frame(3600) == bytes([28, 19]) and media.frame(0) == bytes([0, 0])
    media.preload_frames(100, lambda: False)
    assert len(calls) == 29


def test_preload_only_verified_sheets_never_short_video(monkeypatch):
    monkeypatch.setattr(yt, "_read", lambda *a, **kw: pytest.fail("Attempted background video read"))
    fake = storyboard(1)
    fake["fragments"][0]["url"] = "https://i.ytimg.com@other.invalid/test.jpg"
    for fmt in [None, fake]:
        media = yt.Media(info(video(240, filesize=5000), fmt, duration=14), VIDEO)
        media.preload_frames(0, lambda: False)
    media = yt.Media(info(video(), storyboard()), VIDEO)
    media.preload_frames(0, lambda: True)
    for at in [True, -1, 20, float("nan")]:
        media.preload_frames(at, lambda: False)


def test_slow_preload_does_not_block_hover_or_publish_after_cancel(monkeypatch):
    media = yt.Media(info(video(), storyboard(), duration=16), VIDEO)
    pending, proceed, cancel = threading.Event(), threading.Event(), threading.Event()

    def fetch(url, cols, rows, **kwargs):
        if url.endswith("/0.jpg"):
            pending.set()
            assert proceed.wait(4)
            return (b"old",)
        return (b"new",)

    monkeypatch.setattr(yt, "_fetch_board", fetch)
    thread = threading.Thread(target=media.preload_frames, args=(0, cancel.is_set))
    thread.start()
    try:
        assert pending.wait(2)
        assert media.frame(9) == b"new"
        cancel.set()
    finally:
        proceed.set()
        thread.join(3)
    assert not thread.is_alive() and list(media._board.cache) == [2] and not media._board.pending


def test_preload_budgets_and_hover_after_background_error(monkeypatch):
    media = yt.Media(info(video(), storyboard(), duration=16), VIDEO)
    board = media._board
    limits = []

    def request(self, req):
        limits.append(req.url.path)
        return yt.httpx.Response(200, stream=yt.httpx.ByteStream(b"\xff\xd8image"))

    monkeypatch.setattr(yt.httpx.HTTPTransport, "handle_request", request)
    monkeypatch.setattr(yt, "_decode", lambda *args: (b"frame",))
    board.MAX_NETWORK = 6
    media.preload_frames(0, lambda: False)
    assert not board.cache and media.frame(0) == b"frame"
    board.MAX_NETWORK = 14
    media.preload_frames(0, lambda: False)
    assert list(board.cache) == [0, 1, 2] and len(limits) == 4
    board.MAX_CACHE = 15
    media.preload_frames(0, lambda: False)
    assert list(board.cache) == [0, 1, 2]
    assert media.frame(13) == b"frame" and list(board.cache) == [1, 2, 3]
    assert board.cached_bytes == 15


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required for synthetic tiles")
@pytest.mark.parametrize("codec", ["mjpeg", "libwebp"])
def test_real_storyboard_decoder(monkeypatch, codec):
    convert = codec == "libwebp" and b"libwebp " not in subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"])
    if convert and not shutil.which("cwebp"):
        pytest.skip("No WebP encoder")
    image = subprocess.check_output(["ffmpeg", "-v", "quiet", "-f", "lavfi", "-i", "testsrc=size=48x32",
                                     "-frames:v", "1", "-vcodec", "mjpeg" if convert else codec,
                                     "-threads", "1", "-f", "image2pipe", "-"])
    if convert:
        image = subprocess.check_output(["cwebp", "-quiet", "-o", "-", "--", "-"], input=image)
    calls = []

    def synthetic(self, request):
        calls.append(str(request.url))
        return yt.httpx.Response(200, stream=yt.httpx.ByteStream(image))

    monkeypatch.setattr(yt.httpx.HTTPTransport, "handle_request", synthetic)
    media = yt.Media(info(video(), storyboard(1), duration=4), VIDEO)
    frames = [media.frame(i) for i in range(4)]
    assert len(calls) == 1 and len(set(frames)) == 4
    assert all(f and f.startswith(b"\xff\xd8") and f.endswith(b"\xff\xd9") for f in frames)


def test_short_preview_is_bounded_on_demand_and_not_retried_on_every_hover(monkeypatch):
    calls = []
    monkeypatch.setattr(yt, "_read", lambda url, **kw: calls.append(kw) or b"")
    for fmt, duration in [(video(240), 14), (video(240, filesize=3 * 1024**2), 14),
                          (video(240, filesize=5000), 121), (video(720, filesize=5000), 14),
                          (video(240, acodec="aac", filesize=5000), 14)]:
        assert yt.Media(info(fmt, duration=duration), VIDEO).frame(0) is None
    media = yt.Media(info(video(240, filesize=5000), duration=14), VIDEO)
    assert not calls
    assert media.frame(0) is None and media.frame(10) is None
    assert calls == [{"expected": 5000, "headers": {}}]


def test_tiny_preview_requires_the_exact_expected_range(monkeypatch):
    def response(self, request):
        assert request.method == "GET" and str(request.url) == CDN and request.headers["Range"] == "bytes=0-3"
        return yt.httpx.Response(206, headers={"content-range": content_range}, stream=yt.httpx.ByteStream(b"test"))
    monkeypatch.setattr(yt.httpx.HTTPTransport, "handle_request", response)
    for content_range in ("bytes 0-3/8", "bytes 1-4/5", ""):
        assert not yt._read(CDN, expected=4), content_range
    content_range = "bytes 0-3/4"
    assert yt._read(CDN, expected=4) == b"test"


def test_preview_never_logs_signed_urls_or_follows_redirects(monkeypatch, caplog):
    calls = []

    def response(self, request):
        calls.append(str(request.url))
        return yt.httpx.Response(302, headers={"Location": "https://example.invalid/"})

    monkeypatch.setattr(yt.httpx.HTTPTransport, "handle_request", response)
    with caplog.at_level(logging.INFO, logger="httpx"):
        assert not yt._read(CDN, expected=4)
        assert not yt._read("https://i.ytimg.com/sb/test.jpg?sig=dummy")
    assert len(calls) == 2
    assert "sig=dummy" not in caplog.text
