import httpx
import pytest
from textual.widgets import Select, Static, TextArea

from flow import preview
from flow.db import Database
from flow.safety import FlowError, Interrupted
from flow.ui import FlowApp


def test_http_no_body_when_range_ignored_and_real_total_when_partial(monkeypatch, source_server):
    assert preview.http_info(source_server, lambda: False)["bytes"] == 12000
    calls = []

    class Unread(httpx.SyncByteStream):
        def __iter__(self):
            raise AssertionError("Preview must not read the body")

    def respond(request):
        calls.append(request.method)
        if request.method == "HEAD":
            return httpx.Response(405)
        assert request.headers["Range"] == "bytes=0-0"
        if request.url.path == "/partial":
            return httpx.Response(206, headers={"Content-Length": "1", "Content-Range": "bytes 0-0/8732"},
                                  stream=Unread())
        return httpx.Response(200, headers={"Content-Length": "9999"}, stream=Unread())

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    assert preview.http_info("https://example.org/partial", lambda: False)["bytes"] == 8732
    assert preview.http_info("https://example.org/full", lambda: False)["bytes"] == 9999
    assert calls == ["HEAD", "GET", "HEAD", "GET"]


def test_local_video_keeps_size_if_probe_fails(tmp_path, monkeypatch):
    movie = tmp_path / "clip.mp4"
    movie.write_bytes(b"clip")
    monkeypatch.setattr(preview, "tool", lambda n: n)
    monkeypatch.setattr(preview, "json_run", lambda *a, **kw: {
        "format": {"duration": "62.4"},
        "streams": [{"codec_type": "video", "width": 3840, "height": 2160, "codec_name": "hevc"},
                    {"codec_type": "audio"}, {"codec_type": "audio"}]})
    info = preview.local_info(movie, lambda: False)
    label = preview.describe(movie.name, info)
    assert "1 мин 2 с" in label and "4K" in label and "HEVC" in label and info["audio"] == 2

    def fail(*args, **kw):
        raise FlowError("cannot probe")

    monkeypatch.setattr(preview, "json_run", fail)
    assert preview.local_info(movie, lambda: False)["bytes"] == 4
    assert not Database().jobs()


def test_local_folders_exclude_symlinks_and_finder_sidecars(tmp_path):
    sub = tmp_path / "nested"
    sub.mkdir()
    (sub / "a").write_bytes(b"12345")
    (tmp_path / "b").write_bytes(b"123")
    (tmp_path / "._b").write_bytes(b"\x00\x05\x16\x07abc")
    (tmp_path / "sym").symlink_to(sub / "a")
    assert preview.local_info(tmp_path, lambda: False) == {"bytes": 8, "known": True, "count": 2}
    with pytest.raises(Interrupted):
        preview.local_info(tmp_path, lambda: True)


@pytest.mark.parametrize("size", [(64, 22), (110, 38)])
async def test_local_cloud_and_video_previews_never_start_jobs(tmp_path, monkeypatch, size):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(preview, "folder_size", lambda source, **kw: {"count": 5, "bytes": 12000000, "unknown": 2})
    monkeypatch.setattr("flow.ui.analyze", lambda source, **kw: {
        "kind": "video", "items": [{"title": "Clip", "webpage_url": source, "id": "1"}]})
    monkeypatch.setattr("flow.ui.compare_or_wait", lambda items, *a, **kw: [
        {"item": items[0], "selected": True, "file": None, "state": "missing"}])
    monkeypatch.setattr("flow.ui.size_details", lambda *a, **kw: {
        "bytes": 15000000, "approximate": True, "resolution": (7680, 4320),
        "picture": (3840, 2160), "duration": 125})
    path = tmp_path / "example.txt"
    path.write_bytes(b"abc")
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one("#sources", TextArea).load_text(str(path))
        await pilot.pause(.2)
        assert await pilot.click("#analyze")
        await pilot.pause(.25)
        assert "3.0 Б" in str(app.query_one("#size-summary", Static).content)
        assert "TXT" in str(app.query_one("#row-summary", Static).content)
        assert len(app.screen_stack) == 1
        app.query_one("#source-kind", Select).value = "cloud"
        await pilot.pause()
        app.cloud_source_chosen(("drive:Clips", {"Name": "Clips", "IsDir": True}))
        await pilot.press("f5")
        await pilot.pause(.25)
        label = str(app.screen.query_one("#preview-info", Static).content)
        assert "≥ 12.0 МБ" in label and "Без размера    2" in label
        assert await pilot.click("#preview-close")
        await pilot.pause()
        app.query_one("#sources", TextArea).load_text("https://example.org/watch")
        await pilot.pause(.25)
        assert await pilot.click("#analyze")
        await pilot.pause(.5)
        assert "8K" in str(app.query_one("#size-summary", Static).content)
        assert "4K" in str(app.query_one("#row-summary", Static).content)
        assert "2 мин 5 с" in str(app.query_one("#row-summary", Static).content)
        assert not Database().jobs()
