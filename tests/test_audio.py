import pytest

from flow.audio import catalog, choose, format_selector, preferred
from flow.safety import FlowError


def test_track_catalog_groups_bitrates_and_keeps_distinct_hls_tracks():
    rows = catalog({'formats': [
        {'vcodec': 'none', 'format_id': 'ru-low', 'acodec': 'aac', 'language': 'ru', 'format_note': 'low'},
        {'vcodec': 'none', 'format_id': 'ru-high', 'acodec': 'aac', 'language': 'ru', 'format_note': 'high'},
        {'vcodec': 'none', 'format_id': 'ru-commentary', 'acodec': None, 'language': 'ru', 'format_note': 'Комментарий'},
        {'vcodec': 'none', 'format_id': 'en', 'acodec': None, 'language': 'en'},
        {'vcodec': 'h264', 'format_id': 'de', 'acodec': 'aac', 'language': 'de'},
    ]})
    assert {row['id'] for row in rows} == {'format:ru-high', 'format:ru-commentary', 'format:en', 'format:de'}
    # Manual selections preserve the requested order, across separate and combined formats.
    assert [row['language'] for row in choose(rows, preferred(''), ['format:de', 'format:en'])] == ['de', 'en']
    assert [row['language'] for row in choose(rows, preferred(''))] == ['ru', 'en']
    with pytest.raises(FlowError):
        choose(rows, preferred(''), ['format:removed'])
    with pytest.raises(FlowError):
        format_selector('3]/all')


def test_embedded_tracks_are_available_even_without_extractor_audio_formats(monkeypatch):
    monkeypatch.setattr('flow.audio.streams', lambda *a, **kw: [
        {'index': 1, 'tags': {'language': 'eng'}},
        {'index': 2, 'tags': {'language': 'rus'}},
        {'index': 3, 'tags': {'title': 'Commentary'}},
    ])
    formats = [{'format_id': 'hls-720', 'url': 'https://example.test/a.m3u8', 'vcodec': 'avc',
                'acodec': 'aac', 'height': 720}]
    rows = catalog({'formats': formats}, probe_embedded=True)
    assert rows[2]['label'] == 'Commentary'
    assert [row['index'] for row in choose(rows, preferred(''))] == [1, 0]


async def test_audio_picker_saves_choices_for_canonical_video(monkeypatch):
    from textual.widgets import Button, Checkbox, TextArea
    from flow.ui import AudioPicker, FlowApp

    formats = [{'format_id': code, 'vcodec': 'none', 'acodec': 'aac', 'language': code}
               for code in ('de', 'en', 'ru')]
    canonical = 'https://example.test/video'
    monkeypatch.setattr('flow.ui.video_details', lambda source: {
        'title': 'Three tracks', 'webpage_url': canonical, 'formats': formats,
    })
    app = FlowApp()
    raw = 'https://example.test/short'
    async with app.run_test(size=(100, 36)) as pilot:
        app.query_one('#sources', TextArea).load_text(raw)
        await pilot.pause()
        app.query_one('#choose-audio-tracks', Button).press()
        await pilot.pause(.2)
        assert isinstance(app.screen, AudioPicker)
        assert [c.value for c in app.screen.query(Checkbox)] == [True, True, False]
        app.screen.query_one('#audio-track-2', Checkbox).value = True
        app.screen.query_one('#audio-apply', Button).press()
        await pilot.pause()
        assert app.audio_selections[canonical] == app.audio_selections[raw] == ['format:ru', 'format:en', 'format:de']


def test_youtube_dash_and_hls_renditions_of_same_language_are_listed_once():
    rows = catalog({"extractor_key": "Youtube", "formats": [
        {"vcodec": "none", "format_id": "hls-1", "protocol": "m3u8_native", "language": "en-US",
         "format_note": "American English - original"},
        {"vcodec": "none", "format_id": "251-1", "protocol": "https", "language": "en-US",
         "format_note": "English (US) original, medium"},
        {"vcodec": "none", "format_id": "hls-2", "protocol": "m3u8_native", "language": "en-GB",
         "format_note": "British English"},
    ]})
    assert {row["id"] for row in rows} == {"format:251-1", "format:hls-2"}


def test_best_picture_can_keep_audio_from_a_lower_combined_format(tmp_path, monkeypatch):
    from flow import engines

    picture = {"format_id": "16k", "height": 8640, "vcodec": "av1", "acodec": "none"}
    donor = {"format_id": "4k", "height": 2160, "vcodec": "hevc", "acodec": "aac"}
    monkeypatch.setattr("flow.catalog.video_details", lambda *a, **kw: {**picture, "formats": [donor, picture]})
    monkeypatch.setattr("flow.audio.streams", lambda *a, **kw: [{"index": 0}])
    formats = []

    def download(source, stage, options, guard, progress):
        formats.append(options["format_id"])
        stage.mkdir()
        result = stage / "media.mkv"
        result.write_bytes(b"fixture")
        return result

    def mux(stage, media, inputs, tracks, container, guard, progress):
        assert media.parent.name == "picture"
        assert len(inputs) == 1 and tracks == [("1:a:0", None)]
        return media

    monkeypatch.setattr(engines, "_download_media_part", download)
    monkeypatch.setattr("flow.audio.mux", mux)
    engines.video("https://example.test/video", tmp_path, {"quality": "best"}, lambda: None, lambda *a: None)
    assert formats == ["bv*", format_selector("4k")]


def test_manual_choice_carries_across_youtube_urls():
    from flow.audio import selection_for
    choices = {"https://youtu.be/ABCDEFGHIJK?si=x": ["format:ru"]}
    assert selection_for(choices, "https://www.youtube.com/watch?v=ABCDEFGHIJK") == ["format:ru"]
    assert selection_for(choices, "https://www.youtube.com/watch?v=ABCDEFGHIJX") is None


def test_video_parts_do_not_emit_premature_completion(monkeypatch, tmp_path):
    from flow import engines
    seen = []

    def download(source, stage, options, guard, progress):
        for fraction in (.3, 1, .99, 1):
            progress(fraction, 0, 0, "downloading")
        progress(1, 0, 0, "processing")
        return stage / "movie"

    monkeypatch.setattr(engines, "_video", download)
    engines.video("", tmp_path, {}, None, lambda v, s, e, state: seen.append((v, state)))
    assert [v for v, _ in seen] == [.3, .999, .999, .999, 1]
    assert seen[-1] == (1, "processing")


def test_bad_audio_cannot_be_published(tmp_path, monkeypatch):
    from flow import audio
    commands = []

    def run(cmd, guard, **kwargs):
        commands.append(cmd)
        if len(commands) == 2:
            raise FlowError("decode failed")
    monkeypatch.setattr(audio, "tool", str)
    monkeypatch.setattr("flow.process.monitored", run)
    monkeypatch.setattr(audio, "streams", lambda _: [{}])
    with pytest.raises(FlowError, match="звук"):
        audio.mux(tmp_path, "video", ["ru"], [("1:a:0", None)], "mkv", lambda: None, lambda *a: None)
    assert "1:a:0" in commands[0] and "0:a" in commands[1]
    assert not (tmp_path / "media-audio.mkv").exists()


def test_intermediate_does_not_remux_or_pick_an_aborted_copy(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from flow import engines

    picture = tmp_path / "picture"
    picture.mkdir()
    source = picture / "media.mp4"
    source.write_bytes(b"source")
    (picture / "media.mkv").write_bytes(b"aborted copy")
    (picture / "result.txt").write_text(str(source) + "\n")
    commands = []
    monkeypatch.setattr(engines, "video_request", lambda _, options, fetch: fetch([]))
    monkeypatch.setattr(engines, "monitored", lambda cmd, *args: commands.append(cmd))
    monkeypatch.setattr(engines, "tool", lambda name: name)
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    assert engines._download_media_part("https://example.org/clip", picture, {}, lambda: None, print) == source
    assert "--remux-video" not in commands[0]


def test_space_error_accounts_for_output_and_reserve():
    from flow.safety import space_message

    reason = space_message(10_900_000_000, 8_000_000_000, 4_805_551_736)
    assert "2.0" in reason and "10.9" in reason and "8.0" in reason
