"""Exercise the YouTube playback and queue boundary without IINA or an account."""

import errno
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from flow import youtube_history as history
from flow import youtube_reuse
from flow import youtube_session as session
from flow.db import Database
from flow.safety import FlowError

VIDEO = "example_123"
RELAY = "http://127.0.0.1:12345/" + "a" * 32


@pytest.fixture
def tracks():
    return {
        "video": {"format_id": "137", "ext": "mp4", "size": 70, "url": "https://test.googlevideo.com/secret-v"},
        "audio": {"format_id": "140", "ext": "m4a", "size": 30, "url": "https://test.googlevideo.com/secret-a"},
    }


@pytest.fixture
def media(tracks, monkeypatch):
    monkeypatch.setattr(session, "planned_volume", lambda folder: None)
    return SimpleNamespace(video_id=VIDEO, title="Test video", duration=100, select=lambda *args: tracks)


def test_only_elapsed_playing_time_counts_for_deferred_download():
    delay = session.PlaybackDelay(session.DownloadPlan("folder", (0, "", ""), "cut", 3))
    def sample(second, position, **flags):
        return delay.due(dict(sampled=second, position=position, fresh=True, state="playing") | flags)
    assert not sample(1, 5)
    assert not sample(2, 6)
    assert not sample(3, 7, paused=True)
    assert not sample(4, 7)
    assert not sample(5, 7)
    assert not sample(6, 100)
    assert not sample(7, 101, buffering=True)
    assert not sample(8, 102, fresh=False)
    assert not sample(9, 103)
    assert not sample(19, 113)
    assert delay.remaining == 2
    assert not sample(20, 114)
    assert sample(21, 115)
    assert session.PlaybackDelay(session.DownloadPlan("folder", (0, "", ""), "original")).due({})


def test_download_mode_is_independent_from_playback_and_estimates_are_display_only(media, tracks, tmp_path):
    from flow.menu_ui import media_info
    tracks["video"].update(size=0, estimate=1000, width=1920, height=1080)
    item = session.entry(media, tracks)
    caption = media_info(SimpleNamespace(positions={}, show_progress=True), item, inline=True)["caption"]
    assert caption.startswith("≈ ") and "Full HD" in caption and "MP4" in caption
    assert item["Size"] == 0
    jid, created = session.enqueue(media, tracks, str(tmp_path), True, mode="cut")
    assert created
    options = Database().get(jid)["options"]
    assert options["skip_mode"] == "cut" and options["expected_bytes"] == 0


def test_enqueue_preserves_selected_audio_and_caption_without_private_urls(media, tracks, tmp_path):
    tracks["sub"] = {"format_id": "auto:en", "ext": "vtt", "size": 5, "url": "https://www.youtube.com/secret-s"}
    jid, created = session.enqueue(media, tracks, str(tmp_path), True)
    assert created
    assert session.enqueue(media, tracks, str(tmp_path), True) == (jid, False)
    job = Database().get(jid)
    assert job["source"] == history.link(VIDEO)
    assert "secret" not in json.dumps(job)
    options = job["options"]
    assert options["format_id"] == "137+140"
    assert options["subtitles"] == "en" and options["youtube_auto_sub"]
    assert options["skip_mode"] == "smart" and options["skip_sponsor"]
    assert options["expected_bytes"] == options["youtube_duration"] == 100
    assert not options["thumbnail"] and not options["metadata"]
    assert not history.recent()


def test_unknown_size_and_untrusted_format(media, tracks, tmp_path):
    tracks["audio"]["size"] = 0
    assert session.entry(media, tracks)["Size"] == 0
    tracks["audio"]["format_id"] = "251/bestaudio"
    with pytest.raises(FlowError):
        session.enqueue(media, tracks, str(tmp_path), False)
    assert not Database().jobs()


class FakeStream:
    def __init__(self, tracks, refresh, *, cache_mb):
        self.urls = {k: f"{RELAY}/{k}.{t['ext']}" for k, t in tracks.items()}
        self.refresh, self.cache_mb, self.closed = refresh, cache_mb, False

    def configure(self, video, policy, *, full):
        self.policy = policy

    def prepare_playback(self):
        self.prepared = True

    def observe(self, metrics):
        self.observed = metrics

    def retire(self):
        self.retired = True

    def snapshot(self):
        return {"cached": 75}

    def close(self):
        self.closed = True


class FakeIINA:
    def __init__(self, streaming):
        assert streaming
        self.commands = []
        self.stopped = []

    def open(self, root, rel, url, position, *, stream_options, start_stream):
        assert (root, rel) == (history.ROOT, VIDEO)
        self.url, self.position, self.options = url, position, stream_options
        start_stream(self)

    def request(self, cmd):
        self.commands.append(cmd)
        if cmd == ["get_property", "path"]:
            return self.url
        if cmd == ["get_property", "track-list"]:
            return [{"type": kind, "selected": True} for kind in ("video", "audio", "sub")]

    def playback_snapshot(self, root, rel):
        return {"position": self.position}

    def stop_stream(self, url):
        self.stopped.append(url)


@pytest.fixture
def playback(monkeypatch, media):
    monkeypatch.setattr(session, "Stream", FakeStream)
    monkeypatch.setattr(session, "PlayerSync", FakeIINA)
    monkeypatch.setattr(
        session.skip,
        "fetch",
        lambda video: [{"segment": [0, 4], "category": "sponsor", "actionType": "skip", "videoDuration": 100}],
    )
    return session.Session(media, (1080, "format:140", ""), "short", True)


def test_session_opens_paused_attaches_tracks_marks_then_resumes(playback, tracks, monkeypatch):
    tracks["sub"] = {"format_id": "en", "ext": "vtt", "size": 5}
    calls = []
    monkeypatch.setattr(session, "resolve", lambda url, cancel: calls.append((url, cancel())) or playback.media)
    assert playback.open(12) is playback
    assert playback.stream.prepared
    assert playback.stream.refresh() == tracks
    assert calls == [(history.link(VIDEO), False)]
    assert playback.stream.cache_mb == session.BUFFERS["short"][2]
    assert playback.snapshot() == {"player": {"position": 12}, "transfer": {"cached": 75}}
    player = playback.player
    assert player.options["cache-secs"] == str(session.BUFFERS["short"][0])
    assert player.options["pause"] == "yes" and player.options["ytdl"] == "no"
    assert ["audio-add", RELAY + "/audio.m4a", "select"] in player.commands
    assert ["sub-add", RELAY + "/sub.vtt", "select"] in player.commands
    assert player.commands[-2:] == [["seek", 12, "absolute+exact"], ["set_property", "pause", False]]
    payload = next(c[2] for c in player.commands if c[:2] == ["set_property", "user-data/flow-skip"])
    assert RELAY not in payload and "a" * 32 not in payload
    prefix, comment = json.loads(payload)
    assert prefix == "/" + "a" * 8
    marks = json.loads(comment.removeprefix(session.skip.PREFIX))
    assert marks["id"] == VIDEO and marks["segments"] == [[0, 4, "sponsor"]]
    assert not history.recent()
    playback.close()
    playback.close()
    assert player.stopped == [RELAY + "/video.mp4"] and playback.stream.closed


@pytest.mark.parametrize("when", ["before", "during"])
def test_refresh_refuses_to_switch_profile(playback, monkeypatch, when):
    monkeypatch.setattr(history, "youtube_browser", lambda _: "chrome")
    playback.login = history.binding(playback.source)
    calls = []

    def resolve(url, cancel):
        calls.append(url)
        assert not cancel()
        history.new_login()
        assert cancel()
        return playback.media

    monkeypatch.setattr(session, "resolve", resolve)
    if when == "before":
        history.new_login()
    with pytest.raises(FlowError, match="YouTube"):
        playback.refresh()
    assert calls == ([] if when == "before" else [playback.source])
    assert playback.refresh_problem["youtubeID"] == VIDEO


@pytest.mark.parametrize("error", [FlowError("CDN rejected"), OSError(errno.ENOSPC, "private path")])
def test_failed_handoff_never_opens_iina_or_leaks_local_paths(playback, monkeypatch, error):
    def fail(self):
        raise error
    monkeypatch.setattr(FakeStream, "prepare_playback", fail)
    monkeypatch.setattr(FakeIINA, "open", lambda *a, **kw: pytest.fail("IINA must not start"))
    with pytest.raises(FlowError) as failure:
        playback.open(0)
    assert "private path" not in str(failure.value)
    assert playback.closed.is_set() and playback.stream.closed and not playback._lease


def test_audio_waits_for_the_demuxer_not_just_a_path(playback, monkeypatch):
    request = FakeIINA.request
    states = iter([None, [], [{"type": "video", "selected": True}]])
    ready = []

    def delayed(player, cmd):
        if cmd == ["get_property", "track-list"] and not ready:
            value = next(states)
            if value is None:
                raise FlowError("property unavailable")
            if value:
                ready.append(True)
            return value
        if cmd[0] == "audio-add":
            assert ready
        return request(player, cmd)

    monkeypatch.setattr(FakeIINA, "request", delayed)
    playback.open(0)
    assert ready and playback.player.commands[-1] == ["set_property", "pause", False]
    playback.close()


def test_explicitly_silent_source_can_play_without_waiting_for_missing_sound(playback, tracks, monkeypatch):
    tracks.pop("audio")
    tracks["video"]["silent"] = True
    request = FakeIINA.request

    def silent(player, cmd):
        if cmd == ["get_property", "track-list"]:
            return [{"type": "video", "selected": True}]
        return request(player, cmd)

    monkeypatch.setattr(FakeIINA, "request", silent)
    playback.open(0)
    assert playback.player.commands[-1] == ["set_property", "pause", False]
    with pytest.raises(FlowError, match="IINA"):
        session._wait_for_tracks(playback.player.request, playback.player.url, playback.closed, {"video", "audio"}, timeout=0)
    playback.close()


def test_session_shares_ticket_only_and_keeps_queue_after_close(playback, tmp_path, monkeypatch):
    shares = []
    closed = []
    ticket = "b" * 32

    def share(stream, video, tracks):
        shares.append((stream, video, tracks))
        return SimpleNamespace(ticket=ticket, close=lambda: closed.append(ticket))

    monkeypatch.setattr(youtube_reuse, "Share", share)
    playback.open(-1)
    assert playback.start_at == 0
    jid, created = playback.save(str(tmp_path))
    assert created and playback.saved_job == jid
    assert playback.save(str(tmp_path)) == (jid, False)
    assert shares == [(playback.stream, VIDEO, playback.tracks)]
    playback.close()
    assert closed == [ticket]
    job = Database().get(jid)
    assert job["options"]["youtube_ticket"] == ticket
    assert RELAY not in json.dumps(job) and "secret" not in json.dumps(job)


def test_session_aborts_if_player_switches_before_attachment(playback, monkeypatch):
    monkeypatch.setattr(FakeIINA, "request", lambda self, cmd: self.commands.append(cmd) or "other.mp4")
    with pytest.raises(FlowError):
        playback.open(0)
    assert playback.player.commands == [["get_property", "path"]]
    assert playback.closed.is_set() and playback.stream.closed


def test_missing_skip_data_does_not_prevent_playback(playback, monkeypatch):
    monkeypatch.setattr(session.skip, "fetch", lambda video: None)
    playback.open(1000)
    assert playback.notice and 99 < playback.start_at < 100
    assert playback.player.commands[-1] == ["set_property", "pause", False]
    playback.close()


def test_never_unpause_another_movie_during_sponsor_lookup(playback, monkeypatch):
    original = FakeIINA.request

    def changed_file(player, cmd):
        response = original(player, cmd)
        if cmd == ["get_property", "track-list"]:
            player.url = "different.mp4"
        return response

    monkeypatch.setattr(FakeIINA, "request", changed_file)
    with pytest.raises(FlowError):
        playback.open(30)
    assert not any(cmd[0] == "seek" or cmd[:2] == ["set_property", "user-data/flow-skip"]
                   or cmd == ["set_property", "pause", False] for cmd in playback.player.commands)


def test_duplicate_detection_preserves_different_track_choices(media, tracks, tmp_path):
    assert session.enqueue(media, tracks, str(tmp_path), False)[1]
    assert session.enqueue(media, tracks, str(tmp_path), True)[1]
    tracks["sub"] = {"format_id": "auto:en"}
    assert session.enqueue(media, tracks, str(tmp_path), True)[1]
    tracks["sub"] = {"format_id": "en"}
    assert session.enqueue(media, tracks, str(tmp_path), True)[1]
    assert not session.enqueue(media, tracks, str(tmp_path), True)[1]


@pytest.mark.parametrize("suffix, expected", [
    ("?t=2m5s", 125), ("?t=45", 45), ("#t=17s", 17), ("?start=0", 0),
    ("?t=180", None), ("?t=-1", None), ("?t=1h", None), ("?t=wrong", None),
])
def test_start_time_on_a_single_link(suffix, expected):
    from flow.youtube_view import timestamp
    assert timestamp("https://youtu.be/" + VIDEO + suffix, 180) == expected


@pytest.mark.parametrize("browser", ["", "chrome", "safari"])
def test_history_only_reports_observed_completion_once(monkeypatch, browser):
    clock = [100]
    calls = []
    # Never silently reuse a preference from another playback or account.
    Database().set_setting("youtube_mark_browser", "chrome")
    monkeypatch.setattr(history, "youtube_browser", lambda url: "chrome")
    monkeypatch.setattr(history, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(history, "mark_watched", lambda *args: calls.append(args) or True)
    monkeypatch.setattr(
        history, "threading", SimpleNamespace(Thread=lambda target, **kwargs: SimpleNamespace(start=target))
    )
    observed = history.Observation(VIDEO, "Test", browser=browser)

    def position(pos, delta=1):
        clock[0] += delta
        observed(history.ROOT, VIDEO, pos, 100)

    position(float("nan"))
    position(None)
    position(0)
    position(88)
    position(0)
    assert not history.recent()
    # Replaying the same short section many times does not grant a full view.
    for _ in range(8):
        for i in range(0, 13, 4):
            position(i)
    assert history.resume(VIDEO, 100) == 12
    position(98)
    assert history.resume(VIDEO, 100) == 12 and not calls
    position(99)
    position(100)
    assert not calls
    assert history.resume(VIDEO, 100) == 0 and history.recent()[0]["completed"]
    position(0)
    position(1)
    position(1.235, .235)
    assert history.resume(VIDEO, 100) == 1.235
    assert not history.recent()[0]["completed"]
    for p in range(4, 101, 4):
        position(p)
    position(96)
    position(99)
    assert calls == ([(VIDEO, browser, observed.login)] if browser == "chrome" else [])


def test_history_retains_only_recent_valid_positions():
    row = {"id": VIDEO, "title": "Test", "duration": 100, "at": 12.8}
    Database().set_setting(history.KEY, [None, dict(row, at=101), dict(row, id="../../"), row])
    assert history.recent() == [row]
    assert history.link(VIDEO, 12.8).endswith(VIDEO + "&t=12s")
    with pytest.raises(ValueError):
        history.link(VIDEO + "&anything")
    Database().set_setting(history.KEY, [dict(row, id=f"{i:011d}") for i in range(60)])
    history._save(row)
    assert len(history.recent()) == history.LIMIT
    assert history.recent()[0] == row


def test_downloaded_video_tracks_only_local_progress(monkeypatch):
    clock = [100]
    monkeypatch.setattr(history, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(history, "youtube_browser", lambda url: "chrome")
    monkeypatch.setattr(history, "mark_watched", lambda *args: pytest.fail("unexpected external activity"))
    monkeypatch.setattr(
        history, "threading", SimpleNamespace(Thread=lambda target, **kwargs: SimpleNamespace(start=target))
    )
    observed = history.Observation(VIDEO, "Test", browser="chrome")
    for pos in range(5):
        clock[0] += 1
        observed("local", "test.mkv", pos, 4)
    assert history.recent()[0]["completed"]
    assert not observed.reported


def test_history_respects_browser_consent_and_errors(monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stderr=b"WARNING: Unable to mark watched")

    monkeypatch.setattr(history, "subprocess", SimpleNamespace(run=run, DEVNULL=None, PIPE=-1))
    monkeypatch.setattr(history, "tool", lambda name: name)
    monkeypatch.setattr(history, "yt_dlp_env", lambda cmd: {})
    monkeypatch.setattr(history, "youtube_browser", lambda url: "chrome")
    monkeypatch.setattr(history, "cookie_options", lambda **kwargs: nullcontext(["--cookies-from-browser", "chrome"]))
    assert not history.mark_watched(VIDEO, "")
    assert not history.mark_watched(VIDEO, "safari")
    assert not calls
    assert not history.mark_watched(VIDEO, "chrome")
    assert len(calls) == 1 and calls[0][-1] == history.link(VIDEO)
    assert "--mark-watched" in calls[0] and "--simulate" in calls[0]
    monkeypatch.setattr(history, "youtube_browser", lambda url: None)
    assert not history.mark_watched(VIDEO, "chrome")
    assert len(calls) == 1


def test_local_history_uses_only_verified_uncut_downloads(tmp_path):
    file = tmp_path / "test.mkv"
    file.write_bytes(b"video")
    assert not history.local_video(file)
    meta = {"id": VIDEO, "title": "Test", "webpage_url": history.link(VIDEO)}
    Database().record(meta, str(file), 5, {})
    assert history.local_video(file) == (VIDEO, "Test")
    alias = tmp_path / "alias.mkv"
    alias.symlink_to(file)
    assert not history.local_video(alias)
    Database().record(dict(meta, flow_skip_mode="cut"), str(file), 5, {})
    assert not history.local_video(file)
    Database().record(meta, str(file), 5, {})
    file.write_bytes(b"replacement")
    assert not history.local_video(file)


def test_history_keeps_older_positions_and_deletes_every_page():
    for i in range(73):
        history._save(dict(id=f"{i:011d}", title="Example", at=21, duration=100))
    assert history.resume("00000000000", 100) == 21
    assert history.recent(6, 72)[0]["id"] == "00000000000"
    history.clear()
    assert history.recent() == [] and history.resume("00000000000", 100) == 0


def test_verified_download_login_and_no_replay_on_account_switch(monkeypatch):
    calls = []
    monkeypatch.setattr(history, "youtube_browser", lambda _: "chrome")
    monkeypatch.setattr(history, "mark_watched", lambda *args: calls.append(args) or True)
    monkeypatch.setattr(history, "threading", SimpleNamespace(
        Thread=lambda target, **kwargs: SimpleNamespace(start=target)))
    stamp = history.binding(history.link(VIDEO))
    tracked = history.Observation(VIDEO, "Test", downloaded=stamp)
    old_stream = history.Observation(VIDEO, "Test", browser="chrome")
    for i in range(41):
        tracked("local", "movie", i / 10, 4)
    assert calls == [(VIDEO, "chrome", stamp)]
    history.new_login()
    old_file = history.Observation(VIDEO, "Test", downloaded=stamp)
    for i in range(41):
        old_stream(history.ROOT, VIDEO, i / 10, 4)
        old_file("local", "movie", i / 10, 4)
    assert calls == [(VIDEO, "chrome", stamp)]
    assert history.recent()[0]["completed"]


def test_export_never_attributes_an_old_stream_to_new_login(media, tracks, tmp_path, monkeypatch):
    monkeypatch.setattr(history, "youtube_browser", lambda _: "chrome")
    source = history.link(media.video_id)
    stamp = history.binding(source)
    history.new_login()
    jid, _ = session.enqueue(media, tracks, str(tmp_path), True, ticket="example", login=stamp)
    meta = Database().get(jid)["meta"]
    assert meta["flow_youtube_login"] == stamp != history.binding(source)
