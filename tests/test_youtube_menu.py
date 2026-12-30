"""Native YouTube protocol with synthetic tracks, frames and player observations."""
import asyncio
import base64
import json
import threading
from types import SimpleNamespace

import pytest

from flow import youtube_view
from flow.config import save_config
from flow.db import Database
from flow.menu_ui import Workspace
from flow.watch_frames import FrameRequests
from flow.watch_view import Viewing
from flow.youtube_media import Media

VIDEO = "example_123"
OTHER = "another_123"
LINK = f"https://youtu.be/{VIDEO}?t=24s"
JPEG = b"\xff\xd8sample"
pytestmark = pytest.mark.asyncio


def sample(video=VIDEO):
    url = "https://video.googlevideo.com/?sig=SECRET"
    formats = [dict(format_id="137", url=url, vcodec="avc", acodec="none", height=1080, ext="mp4", filesize=2500),
               dict(format_id="140", url=url, vcodec="none", acodec="aac", language="en", ext="m4a", filesize=1000)]
    sub = dict(ext="vtt", url="https://www.youtube.com/api/timedtext?sig=SECRET")
    data = dict(title="Part 1 / 2. Preview", id=video, duration=120, formats=formats, subtitles={"en": [sub]})
    return Media(data, video)


@pytest.fixture
def app(monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(youtube_view, "youtube_browser", lambda _: "chrome")
    monkeypatch.setattr(youtube_view.youtube_cover, "fetch", lambda _: JPEG)
    monkeypatch.setattr(youtube_view.Warmup, "prepare", lambda self, tracks: None)
    monkeypatch.setattr(youtube_view, "resolve", lambda url, **_: sample(url[-11:]))
    return Workspace()


def fields(view):
    return {item["key"]: item for item in view["fields"]}


def event(view, name, op="press", value=None):
    return dict(op=op, id=fields(view)[name]["id"], value=value, screen=view["screen"],
                revision=view["revision"], choices=view["choices"])


async def until(pilot, ready):
    async with asyncio.timeout(5):
        while not ready():
            await pilot.pause(.025)


async def test_empty_youtube_form_keeps_choices_through_paste_and_play(app, monkeypatch, tmp_path):
    db = Database()
    db.set_setting("youtube_buffer", "long")
    launches = []
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        monkeypatch.setattr(page, "launch", lambda *args: launches.append(args))
        await until(pilot, lambda: "yt-intro" in fields(app.view()))
        items = fields(app.view())
        assert {"yt-buffer", "yt-skip", "yt-parallel", "yt-download", "yt-account"} <= items.keys()
        assert items["yt-buffer"]["index"] == 2
        assert items["yt-skip"]["index"] == 1
        assert page.download_plan().mode == "smart"
        assert db.setting("youtube_skip") is None  # Displaying a default is not a user choice.
        assert app.apply(event(app.view(), "yt-skip", "choose", 0))
        await until(pilot, lambda: db.setting("youtube_skip") == "original")
        page.activate()
        assert page.value("skip") == page.download_plan().mode == "original"
        for key in ("yt-download", "yt-account", "yt-parallel"):
            assert app.apply(event(app.view(), key, "check", True))
        await until(pilot, lambda: not fields(app.view()).get("yt-when", {}).get("disabled", True))
        items = fields(app.view())
        assert {"yt-folder", "yt-destination", "yt-file-skip", "yt-help"} <= items.keys()
        assert {"yt-video", "yt-quality", "yt-audio", "yt-subtitle", "yt-file-quality", "yt-play",
                "yt-save", "yt-sync", "yt-open-site", "yt-poster", "yt-inspect"}.isdisjoint(items)
        for key, index in (("yt-buffer", 1), ("yt-skip", 1), ("yt-when", 2), ("yt-file-skip", 1)):
            assert app.apply(event(app.view(), key, "choose", index))
        page.activate()  # Delayed tab event before pending choices reach the database.
        assert page.value("buffer") == "short" and page.value("skip") == "smart"
        page.change_folder(str(tmp_path))
        assert app.apply(event(app.view(), "yt-source", "edit", LINK))
        await until(pilot, lambda: "yt-video" in fields(app.view()))
        assert "yt-intro" not in fields(app.view())
        await until(pilot, lambda: db.setting("youtube_buffer") == "short" and db.setting("youtube_skip") == "smart")
        assert app.apply(event(app.view(), "yt-play"))
        await until(pilot, lambda: launches)
        session, at, parallel = launches.pop()
        assert session.buffer == "short" and session.smart and at == 24 and parallel
        assert session.download == youtube_view.DownloadPlan(str(tmp_path), (0, "", ""), "original", 120)
        assert session.browser == "chrome"


async def test_add_jump_selection_stale_video_and_signin(app, monkeypatch):
    monkeypatch.setattr("flow.ui.analyze", lambda *args, **kwargs: None)
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(event(app.view(), "sources", "edit", LINK))
        await until(pilot, lambda: "youtube-open" in fields(app.view()))
        assert app.apply(event(app.view(), "youtube-open"))
        await until(pilot, lambda: fields(app.view()).get("yt-video", {}).get("facts", {}).get("cover"))
        view = app.view()
        items = fields(view)
        assert view["page"] == "youtube" and items["yt-source"]["value"] == LINK
        assert {"yt-play", "yt-save", "yt-download", "yt-quality", "yt-audio", "yt-subtitle",
                "yt-buffer", "yt-skip", "yt-account", "yt-parallel"} <= items.keys()
        assert "yt-history" in items
        assert {"yt-inspect", "yt-folder", "yt-sync", "yt-poster"}.isdisjoint(items)
        assert base64.b64decode(items["yt-video"]["facts"]["cover"]) == JPEG
        assert app.apply(event(view, "yt-download", "check", True))
        assert app.apply(event(app.view(), "yt-account", "check", True))
        await until(pilot, lambda: {"yt-open-site", "yt-folder", "yt-sync", "yt-file-skip",
                                    "yt-file-quality", "yt-when"} <= fields(app.view()).keys())
        view = app.view()
        items = fields(view)
        assert "SECRET" not in json.dumps(view)
        row = items["yt-video"]["media"][0]
        assert row["name"] == "Part 1 / 2. Preview" and row["fraction"] == .2 and row["duration"] == 120
        assert items["yt-video"]["facts"]["frameSource"] == "youtube"
        for invalid in (-1, True, 120, "15", float("nan")):
            assert not app.apply(event(view, "yt-video", "youtube-position", invalid))
        assert app.apply(event(view, "yt-video", "youtube-position", 90))
        assert fields(app.view())["yt-video"]["media"][0]["fraction"] == .75
        assert app.apply(event(view, "yt-buffer", "choose", 1))
        page = app.query_one("#youtube-view")
        assert page.value("buffer") == "short"
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media and page.media.video_id == OTHER)
        assert not app.apply(event(view, "yt-video", "youtube-position", 50))
        assert not app.apply(event(view, "yt-quality", "choose", 1))
        assert not app.apply(event(view, "yt-sync", "check", True))
        assert page.value("sync")
        assert not app.apply(event(view, "yt-play"))
        assert not page.positions[OTHER]
        page.reset(LINK)
        page.resolving = True
        assert app.view()["loading"] == "youtube"
        page.resolving = False
        problem = dict(title="Sign in", steps="Open Chrome", recovery="challenge", chromeAction="signin",
                       youtubeID=VIDEO, browser="Chrome")
        page.set_note("Sign in", problem)
        view = app.view()
        assert fields(view)["yt-note"]["facts"] == problem
        gate = dict(id="youtube-challenge:" + VIDEO, revision=view["revision"], screen=view["screen"])
        assert app.youtube_target(gate) == {"video_id": VIDEO}
        assert app.youtube_target(gate | {"id": "youtube-login:" + OTHER}) is None
        page.set_note()
        assert app.youtube_target(gate) is None


async def test_poster_while_waiting_and_retry_after_failure(app, monkeypatch):
    release = threading.Event()

    def fail(url, **_):
        release.wait(5)
        raise youtube_view.FlowError("Unavailable")

    monkeypatch.setattr(youtube_view, "resolve", fail)
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        assert app.apply(event(app.view(), "yt-parallel", "check", True))
        page.paste(LINK)
        first = page.request
        try:
            await until(pilot, lambda: "yt-poster" in fields(app.view()) and page.cover)
            row = fields(app.view())["yt-poster"]
            assert base64.b64decode(row["facts"]["cover"]) == JPEG
            assert {"yt-play", "yt-inspect", "yt-intro"}.isdisjoint(fields(app.view()))
            assert app.apply(event(app.view(), "yt-buffer", "choose", 3))
        finally:
            release.set()
        await until(pilot, lambda: "yt-inspect" in fields(app.view()))
        assert "yt-poster" not in fields(app.view())
        assert page.value("parallel") and page.value("buffer") == "large"
        monkeypatch.setattr(youtube_view, "resolve", lambda *_, **kw: sample())
        monkeypatch.setattr(youtube_view.youtube_cover, "fetch", lambda _: None)
        assert app.apply(event(app.view(), "yt-inspect"))
        await until(pilot, lambda: "yt-video" in fields(app.view()))
        assert first.is_set()
        page.cover_ready(first, "stale")
        assert not fields(app.view())["yt-video"]["facts"]["cover"]
        assert "yt-inspect" not in fields(app.view())
        assert page.value("parallel") and page.value("buffer") == "large"
        page.paste("")
        assert "yt-intro" in fields(app.view()) and not page.value("parallel")
        assert {"yt-note", "yt-video", "yt-inspect"}.isdisjoint(fields(app.view()))


async def test_timestamp_edit_during_preparation_keeps_one_probe_and_uses_latest_position(app, monkeypatch):
    calls = []
    release = threading.Event()

    def wait(url, **kwargs):
        calls.append(url)
        assert release.wait(8)
        return sample()

    monkeypatch.setattr(youtube_view, "resolve", wait)
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        try:
            page.query_one("#yt-source").value = LINK
            await until(pilot, lambda: bool(calls))
            original = page.request
            page.query_one("#yt-source").value = LINK.replace("24s", "45s")
            await until(pilot, lambda: page.draft.endswith("45s"))
            assert page.request is original and not original.is_set()
        finally:
            release.set()
        await until(pilot, lambda: page.media)
        assert len(calls) == 1 and page.positions[VIDEO] == 45


async def test_stream_failure_after_preview_offers_retry_with_the_same_link(app, monkeypatch):
    seen = []

    def resolve(url, **kwargs):
        seen.append(url)
        return sample()

    def rejected(session, at):
        raise youtube_view.FlowError("YouTube rejected this stream")

    monkeypatch.setattr(youtube_view, "resolve", resolve)
    monkeypatch.setattr(youtube_view.Session, "open", rejected)
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        page.paste(LINK)
        await until(pilot, lambda: "yt-play" in fields(app.view()))
        page.play()
        await until(pilot, lambda: "yt-inspect" in fields(app.view()))
        assert page.draft == LINK
        assert app.apply(event(app.view(), "yt-inspect"))
        await until(pilot, lambda: len(seen) == 2 and page.media)
        assert seen[0] == seen[1] and page.positions[VIDEO] == 24


async def test_access_failure_when_opening_existing_preview_offers_folder_and_retry(app, monkeypatch):
    from flow import chrome_access, youtube_session
    from flow.source_issues import explain

    problem = explain(chrome_access.blocked_message(), LINK)

    def blocked(*args, **kwargs):
        error = youtube_view.FlowError("private upstream response")
        error.problem = problem
        raise error

    def failed_open(session, at):
        # IINA gets a generic relay failure. Flow should retain the specific
        # recovery action from the resolver, without relaying private details.
        with pytest.raises(youtube_view.FlowError):
            session.refresh()
        raise youtube_view.FlowError("IINA")

    monkeypatch.setattr(youtube_session, "resolve", blocked)
    monkeypatch.setattr(youtube_session.Session, "open", failed_open)
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        page.paste(LINK)
        await until(pilot, lambda: "yt-play" in fields(app.view()))
        page.play()
        await until(pilot, lambda: "yt-inspect" in fields(app.view()))
        view = app.view()
        assert fields(view)["yt-note"]["facts"] == problem
        assert "private upstream response" not in str(view)
        gate = dict(id="youtube-folder:" + VIDEO, revision=view["revision"], screen=view["screen"])
        assert app.youtube_target(gate) == {"folder": True}
        old = page.request
        assert app.apply(event(view, "yt-inspect"))
        await until(pilot, lambda: old.is_set() and "yt-play" in fields(app.view()))
        assert app.youtube_target(gate) is None
        assert {"yt-inspect", "yt-note"}.isdisjoint(fields(app.view()))


async def test_delayed_save_keeps_the_original_selection_and_does_not_duplicate(app, monkeypatch, tmp_path):
    launches, saves, warmed = [], [], []
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        monkeypatch.setattr(page.warmup, "prepare", warmed.append)
        monkeypatch.setattr(page, "launch", lambda *args: launches.append(args))
        monkeypatch.setattr(page, "queue_video", lambda *args: saves.append(args))
        page.paste(LINK)
        await until(pilot, lambda: warmed and "yt-download" in fields(app.view()))
        assert warmed[-1] == page.media.select()
        assert app.apply(event(app.view(), "yt-download", "check", True))
        await until(pilot, lambda: "yt-when" in fields(app.view()))
        assert not app.apply(event(app.view(), "yt-when", "choose", 1))
        assert app.apply(event(app.view(), "yt-parallel", "check", True))
        await until(pilot, lambda: not page.query_one("#yt-when").disabled)
        for key, index in (("yt-when", 1), ("yt-file-quality", 2), ("yt-file-skip", 3)):
            assert app.apply(event(app.view(), key, "choose", index))
        page.change_folder(str(tmp_path))
        assert app.apply(event(app.view(), "yt-play"))
        await until(pilot, lambda: launches)
        session, at, parallel = launches.pop()
        assert session.warmup is page.warmup and parallel and at == 24
        assert session.download == youtube_view.DownloadPlan(str(tmp_path), (1080, "", ""), "cut", 30)
        assert session.choice == (0, "", "")
        player = dict(fresh=True, state="playing", position=24, sampled=100, duration=120)
        monkeypatch.setattr(session, "snapshot", lambda: dict(player=player, transfer={}))
        monkeypatch.setattr(page, "return_to_viewing", lambda key: True)
        page.started(session, parallel, "")
        assert not saves and page.pending
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media and page.media.video_id == OTHER)
        assert not page.value("parallel")
        page.change_folder(str(tmp_path / "elsewhere"))
        for i in range(1, 31):
            assert not saves
            player.update(position=24 + i, sampled=100 + i)
            page.sample_viewing()
        assert saves == [(session, session.media, session.tracks, session.download)]
        assert page.pending is None
        page.saving = False
        page.sample_viewing()
        assert len(saves) == 1


async def test_returning_to_iina_does_not_rearm_a_submitted_download(app, monkeypatch):
    launches, saves = [], []
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        monkeypatch.setattr(page, "launch", lambda *args: launches.append(args))
        monkeypatch.setattr(page, "return_to_viewing", lambda key: True)
        monkeypatch.setattr(app, "start_worker", lambda: None)
        page.paste(LINK)
        await until(pilot, lambda: page.media and "yt-video" in fields(app.view()))
        page.query_one("#yt-parallel").value = True
        page.query_one("#yt-when").value = 30
        page.play()
        session, _, parallel = launches.pop()
        player = dict(fresh=True, state="playing", position=24, sampled=100, duration=120)
        monkeypatch.setattr(session, "snapshot", lambda: dict(player=player, transfer={}))
        # A finished or cancelled job no longer prevents a second enqueue.
        monkeypatch.setattr(session, "save", lambda folder, mode: (saves.append((folder, mode)), True))
        page.started(session, parallel, "")
        page.pending.remaining = 0
        page.sample_viewing()
        await until(pilot, lambda: not page.saving)
        assert len(saves) == 1
        page.play()
        assert not launches and page.pending is None
        page.save_active()
        await until(pilot, lambda: not page.saving)
        assert len(saves) == 2


async def test_youtube_stale_storyboard_and_inactive_tab(app):
    sent = []
    frames = FrameRequests(app, sent.append)
    entered, release = threading.Event(), threading.Event()

    def blocking(at):
        assert at == 27
        entered.set()
        release.wait(4)
        return JPEG

    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        page.paste(LINK)
        await until(pilot, lambda: page.media and "yt-video" in fields(app.view()))
        token = fields(app.view())["yt-video"]["facts"]["frameScreen"]
        req = dict(screen=token, value=27, id="first")
        page.media.frame = blocking
        try:
            await frames.submit(req)
            await until(pilot, entered.is_set)
            # Repeated scrubs replace the pending target, never the live HTTP
            # read. Changing videos must invalidate the replacement as well.
            for at in range(28, 36):
                await frames.submit(req | dict(value=at, id=f"later-{at}"))
                await asyncio.sleep(0)
                assert len(frames.tasks) == 1
            page.ready(page.request, sample(OTHER))
            release.set()
            await until(pilot, lambda: not frames.tasks)
            assert frames.storyboard is None
            assert not sent
            await frames.submit(req)
            assert sent.pop() == dict(thumbnail="first", jpeg="")
            req.update(screen=fields(app.view())["yt-video"]["facts"]["frameScreen"])
            page.media.frame = lambda _: JPEG
            await frames.submit(req | dict(lane=3))
            assert sent.pop()["jpeg"] == ""
            await frames.submit(req)
            await until(pilot, lambda: sent)
            assert base64.b64decode(sent.pop()["jpeg"]) == JPEG
            assert app.apply(dict(op="tab", value="history"))
            assert not frames.visible()
            await frames.submit(req)
            assert sent == [dict(thumbnail="first", jpeg="")]
        finally:
            release.set()
            await frames.stop()


async def test_youtube_closes_monitor_if_playback_ends_before_mount(app):
    async with app.run_test(size=(140, 46)) as pilot:
        page = app.query_one("#youtube-view")
        previous = app.screen
        media = sample()
        data = dict(player=dict(fresh=True, state="playing", position=21, duration=120))
        session = SimpleNamespace(media=media, entry=youtube_view.entry(media, media.select()),
                                  close=lambda: None, snapshot=lambda: data, finished=lambda: None)
        page.started(session, False, "")
        assert page.return_to_viewing(page.viewing.key)
        assert app.screen is not previous and not app.screen.is_mounted
        data = dict(player=dict(state="inactive"))
        page.sample_viewing()
        await until(pilot, lambda: app.screen is previous)
        assert page.viewing is None and app.playing is None


async def test_return_to_latest_viewer_and_monitor_frames_use_playing_video(app, monkeypatch):
    captured = []
    async with app.run_test(size=(140, 46)) as pilot:
        page = app.query_one("#youtube-view")
        library = app.query_one("#watch-browser")
        older = Viewing("cloud:", dict(Name="older.mp4", rel="older.mp4"), False, False)
        older.update(dict(player=dict(fresh=True, state="playing", position=1, duration=100)))
        library.viewing = older
        monkeypatch.setattr(library, "read_viewing", lambda _: None)
        current = sample()
        current.frame = lambda at: JPEG
        data = dict(player=dict(fresh=True, state="playing", position=21, duration=120, reserve=6),
                    transfer=dict(source="youtube", speed=2048))
        session = SimpleNamespace(media=current, entry=youtube_view.entry(current, current.select()),
                                  close=lambda: None, snapshot=lambda: data)
        page.started(session, False, "")
        app.viewing_changed(library)
        assert app.playing["title"] == current.title and app.playing["values"]["position"] == "0:21"
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media and page.media.video_id == OTHER)
        page.media.frame = lambda _: pytest.fail("Fetched a frame for the edited link instead of the active video")
        assert not app.apply(dict(op="return-viewing", value=older.key))
        assert app.apply(dict(op="return-viewing", value=page.viewing.key))
        await until(pilot, lambda: app.screen.is_mounted and app.view()["modal"] == "WatchActions")
        view = app.view()
        items = fields(view)
        assert "yt-monitor-save" in items and "download-video" not in items
        assert items["playback-status"]["facts"]["source"] == "YouTube"
        facts = items["watch-item"]["facts"]
        assert facts["videoID"] == VIDEO and "strip" not in facts
        frames = FrameRequests(app, captured.append)
        try:
            await frames.submit(dict(id="playing", screen=facts["frameScreen"], value=20))
            await until(pilot, lambda: captured)
            assert base64.b64decode(captured.pop()["jpeg"]) == JPEG
        finally:
            await frames.stop()
        monkeypatch.setattr(page, "save_active", lambda: captured.append("saved"))
        assert app.apply(event(view, "yt-monitor-save"))
        await until(pilot, lambda: captured)
        assert captured == ["saved"]
        page.viewing = None
        app.viewing_changed(page)
        assert app.playing["id"] == older.key
        library.viewing = None


async def test_history_pages_and_old_click_cannot_open_another_video(app):
    history = youtube_view.history
    for i in range(youtube_view.PAGE_SIZE + 1):
        history._save(dict(id=f"{i:011d}", title=f"Example {i}", at=25, duration=100))
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        await until(pilot, lambda: "yt-history" in fields(app.view()))
        assert app.apply(event(app.view(), "yt-history"))
        await until(pilot, lambda: fields(app.view()).get("yt-recent-0", {}).get("facts", {}).get("cover"))
        listing = app.view()
        assert fields(listing)["yt-recent-0"]["progress"] == .25
        assert "yt-play" not in fields(listing)
        assert app.apply(event(listing, "yt-older"))
        await until(pilot, lambda: "yt-newer" in fields(app.view()))
        assert not app.apply(event(listing, "yt-recent-0"))
        assert app.apply(event(app.view(), "yt-recent-0"))
        await until(pilot, lambda: "yt-video" in fields(app.view()))
        page = app.query_one("#youtube-view")
        assert page.media.video_id == "00000000000" and page.positions[page.media.video_id] == 25
        assert page.history_page is None
        page.clear_history(True)
        assert not history.recent() and "yt-recent-0" not in fields(app.view())


async def test_segment_selection_follows_video_and_export_but_not_next_link(app, monkeypatch):
    rows = [dict(category="sponsor", segment=[a, a + 12], actionType="skip", videoDuration=120)
            for a in (0, 65)]
    monkeypatch.setattr(youtube_view.skip, "fetch", lambda video: rows)
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        page.paste(LINK)
        await until(pilot, lambda: "yt-marks" in fields(app.view()))
        assert page.value("skip") == "smart"
        assert app.apply(event(app.view(), "yt-marks", "check", True))
        await until(pilot, lambda: fields(app.view()).get("yt-exclude", {}).get("options"))
        assert app.apply(event(app.view(), "yt-exclude", "choose", 0))
        await until(pilot, lambda: page.excluded)
        assert [row[-1] for row in fields(app.view())["yt-summary"]["rows"]] == ["off", "on"]
        launches = []
        monkeypatch.setattr(page, "launch", lambda *args: launches.append(args))
        page.play()
        session = launches[0][0]
        assert session.skip_options == json.loads(session.download.markers)
        assert session.skip_options["skip_excluded"] == ["0-12000-sponsor"]
        page.opening = False
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media and page.media.video_id == OTHER)
        assert page.download_plan().markers == "" and not page.excluded


async def test_buffer_controls_and_opt_out_survive_a_draft(app):
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        page.paste(LINK)
        await until(pilot, lambda: "yt-video" in fields(app.view()))
        for key in ("yt-buffer-settings", "yt-account"):
            assert app.apply(event(app.view(), key, "check", True))
        await until(pilot, lambda: "yt-sync" in fields(app.view()))
        assert page.value("sync")
        assert app.apply(event(app.view(), "yt-sync", "check", False))
        assert app.apply(event(app.view(), "yt-buffer", "choose", 5))
        await until(pilot, lambda: "yt-policy-minimum" in fields(app.view()))
        assert app.apply(event(app.view(), "yt-policy-maximum", "choose", 8))
        assert app.apply(event(app.view(), "yt-policy-disk_mb", "choose", 0))
        await until(pilot, lambda: page.policy.maximum == 1800 and page.policy.disk_mb == 0)
        assert page.query_one("#yt-policy-keep").disabled
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media and page.media.video_id == OTHER)
        assert not page.value("sync") and not youtube_view.history.reporting()
        assert youtube_view.BufferPolicy.load("custom") == page.policy


async def test_clear_only_after_success_and_confirm_switch(app, monkeypatch):
    launches = []
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        monkeypatch.setattr(page, "launch", lambda *args: launches.append(args))
        monkeypatch.setattr(page, "return_to_viewing", lambda key: True)
        page.paste(LINK)
        await until(pilot, lambda: page.media)
        page.play()
        page.started(None, False, "Failed")
        assert page.draft == LINK and page.value("source") == LINK
        page.play()
        session = launches[-1][0]
        player = dict(fresh=True, state="playing", position=24, sampled=100, duration=120)
        monkeypatch.setattr(session, "snapshot", lambda: dict(player=player, transfer={}))
        page.started(session, False, "")
        assert not page.draft and not page.value("source") and page.media is None
        page.paste(LINK)
        await until(pilot, lambda: page.media)
        page.play()
        assert len(launches) == 2 and page.viewing and not page.draft
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media and page.media.video_id == OTHER)
        page.play()
        await until(pilot, lambda: app.view()["modal"] == "Confirm")
        app.screen.dismiss(False)
        await pilot.pause()
        assert len(launches) == 2 and page.active is session
        page.play()
        await until(pilot, lambda: app.view()["modal"] == "Confirm")
        app.screen.dismiss(True)
        await until(pilot, lambda: len(launches) == 3)
        assert launches[-1][0].media.video_id == OTHER and page.active is session


async def test_relay_recovery_respects_new_input(app):
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        ended = SimpleNamespace(media=sample())
        problem = dict(youtubeID=VIDEO, title="Access", steps="Retry", recovery="signin")
        assert page.show_refresh_problem(problem, ended=ended)
        await pilot.pause()
        assert page.value("source") == youtube_view.history.link(VIDEO)
        assert page.retry and not page.resolving and page.media is None
        page.paste("https://youtu.be/" + OTHER)
        await until(pilot, lambda: page.media)
        assert not page.show_refresh_problem(problem, ended=ended)
        assert page.value("source").endswith(OTHER) and not page.retry


async def test_draft_before_switch_cannot_save_old_tracks(app, monkeypatch):
    from flow import youtube_history

    save_config({"youtube_chrome_flow": True})
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        page.paste(LINK)
        await until(pilot, lambda: page.media is not None)
        old = page.media
        youtube_history.new_login()
        monkeypatch.setattr(page, "queue_video", lambda *_: pytest.fail("old account"))
        page.save()
        await until(pilot, lambda: page.media and page.media is not old)
        assert page.login == youtube_history.binding(LINK)


async def test_account_change_discards_late_results_and_delayed_download(app, monkeypatch):
    from flow import youtube_history

    save_config({"youtube_chrome_flow": True})
    async with app.run_test(size=(140, 46)) as pilot:
        assert app.apply(dict(op="tab", value="youtube"))
        page = app.query_one("#youtube-view")
        monkeypatch.setattr(page, "read_media", lambda *_: None)
        monkeypatch.setattr(page, "queue_video", lambda *_: pytest.fail("unexpected account"))
        page.paste(LINK)
        await until(pilot, lambda: page.resolving)
        old = page.request
        stale = SimpleNamespace(login=page.login, source=LINK)
        youtube_history.new_login()
        page.ready(old, sample())
        assert old.is_set() and not page.media and page.retry and not page.resolving
        page.pending = object()
        page.save(stale)
        assert not page.pending and not page.saving
        page.inspect(LINK, force=True)
        page.ready(page.request, sample())
        assert page.media
        youtube_history.new_login()
        page.activate()
        assert page.retry and not page.media and not page.cover
