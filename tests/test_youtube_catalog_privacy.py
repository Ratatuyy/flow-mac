"""Synthetic extractor responses only. Never use a live account or a browser."""
import json

from flow import audio, catalog, youtube_profile
from flow.config import save_config
from flow.db import Database
from flow.safety import FlowError


def test_youtube_probe_retains_facts_not_streams_in_catalog_and_queue(tmp_path, monkeypatch):
    save_config({"youtube_chrome_flow": True})
    monkeypatch.setattr(youtube_profile, "profile", lambda: tmp_path / "test-profile")
    monkeypatch.setattr(catalog, "tool", lambda name: name)
    source = "https://youtu.be/example_123?si=PRIVATE#PRIVATE"
    page = "https://www.youtube.com/watch?v=example_123"
    url = "https://video.googlevideo.com/videoplayback?sig=PRIVATE"
    video = dict(format_id="137", width=1920, height=1080, vcodec="avc1", acodec="none", filesize=9000, url=url)
    sound = dict(format_id="140", vcodec="none", acodec="aac", language="ru", filesize=1000, url=url)
    caption = {"url": "https://www.youtube.com/api/timedtext?sig=PRIVATE"}
    data = dict(id="example_123", title="Pilot", series="Demo", season_number=2, episode_number=1,
                duration=42, filesize_approx=10000, extractor_key="Youtube", webpage_url=url,
                url=url, cookies="PRIVATE", http_headers={"Authorization": "PRIVATE"},
                formats=[video, sound], requested_formats=[video, sound], requested_downloads=[video],
                subtitles={"ru": [caption]}, automatic_captions={"en": [caption]},
                thumbnails=[caption], unknown_future_field={"session": "PRIVATE"})

    def extract(args, **kwargs):
        if "--cookies-from-browser" not in args:
            raise FlowError("ERROR: [youtube] Sign in to confirm your age")
        return data

    monkeypatch.setattr(catalog, "json_run", extract)
    result = catalog.analyze(source, preview={"preferred_audio": "ru"})
    item, = result["items"]
    assert item["webpage_url"] == page and item["extractor_key"] == "Youtube"
    assert item["filesize_approx"] == 10000 and item["duration"] == 42
    assert catalog.output_name(item, {}) == "Demo - S02E01"
    assert audio.selection_for({source: ["format:140"]}, item["webpage_url"]) == ["format:140"]
    assert result["preview"]["picture"] == (1920, 1080)
    assert result["preview"]["bytes"] == 10000 and result["preview"]["single_audio_at"] > 0
    db = Database()
    db.add("video", item["webpage_url"], item["title"], str(tmp_path), {}, dict(item, _size=result["preview"]))
    record, = db.playlists()
    assert record["source"] == page and json.loads(record["items"]) == [item]
    assert "PRIVATE" not in json.dumps([result, record, db.jobs()])


def test_untrusted_fields_cannot_replace_a_youtube_summary(monkeypatch):
    monkeypatch.setattr(catalog, "tool", lambda name: name)
    payload = {"account": "PRIVATE"}
    monkeypatch.setattr(catalog, "json_run", lambda *a, **kw: dict(
        id="example_123", title=payload, playlist_title=payload, playlist_index=payload,
        extractor_key=payload, duration=payload, series="Demo https://example.invalid/?sig=PRIVATE",
        formats=[{"filesize": 1000}], filesize=1000,
    ))
    result = catalog.analyze("http://youtu.be/example_123", preview={})
    assert result["items"][0]["webpage_url"].startswith("http://")
    assert result["preview"]["duration"] is None
    assert "PRIVATE" not in json.dumps([result, Database().playlists()])
