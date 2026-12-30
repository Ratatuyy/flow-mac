"""One IINA playback session. Only expiring loopback endpoints reach the player."""
from __future__ import annotations

import errno
import json
from dataclasses import dataclass
import re
import threading
import time
from urllib.parse import urlsplit

from . import handoff, skip, youtube_history as history
from .config import HOME, config
from .db import Database
from .i18n import translate as _t
from .player_sync import PlayerSync
from .safety import FlowError, destination, planned_volume
from .youtube_media import resolve
from .youtube_buffer import BUFFERS, BufferPolicy
from .youtube_stream import Stream


@dataclass(frozen=True)
class DownloadPlan:
    """Capture the intended file before IINA opens or the user pastes another link."""
    folder: str
    choice: tuple
    mode: str
    delay: int = 0
    markers: str = ""


class PlaybackDelay:
    """Advance only on consecutive, moving player samples. Seeking never pays off the timer."""

    def __init__(self, plan):
        self.plan = plan
        self.remaining = plan.delay
        self.previous = None

    def due(self, player):
        if self.remaining <= 0:
            return True
        previous, self.previous = self.previous, None
        if (not player.get("fresh") or player.get("state") != "playing" or
                player.get("paused") or player.get("buffering")):
            return False
        pos, now = player.get("position"), player.get("sampled")
        if not isinstance(pos, (int, float)) or not isinstance(now, (int, float)):
            return False
        self.previous = pos, now
        if previous:
            elapsed = now - previous[1]
            if 0 < elapsed <= 4 and 0 < pos - previous[0] <= elapsed * 4 + .4:
                self.remaining -= elapsed
        return self.remaining <= 0


def stream_options(title, mode, policy=None):
    policy = policy or BufferPolicy.load(mode)
    seconds, memory = policy.maximum, BUFFERS[mode][1]
    return {"force-media-title": title[:180], "cache": "yes", "cache-secs": str(seconds),
            "demuxer-readahead-secs": str(seconds), "demuxer-max-bytes": str(memory * 1024**2),
            "cache-pause-initial": "yes", "cache-pause": "yes", "cache-pause-wait": str(policy.minimum),
            "cache-on-disk": "no", "network-timeout": "45",
            "ytdl": "no", "save-position-on-quit": "no", "pause": "yes"}


def _track_failure():
    return FlowError(_t("IINA не подключила видео или звук. Попробуйте другое качество или перезапустите IINA."))


def _wait_for_tracks(cmd, url, closed, required, *, timeout=15):
    """The private path is visible before mpv has opened its demuxer."""
    deadline = time.monotonic() + timeout
    while not closed.is_set():
        if cmd(["get_property", "path"]) != url:
            raise FlowError(_t("Не удалось открыть IINA."))
        try:
            tracks = cmd(["get_property", "track-list"]) or []
        except FlowError:
            tracks = []  # Property unavailable during loading.
        selected = {t.get("type") for t in tracks if isinstance(t, dict) and t.get("selected")}
        if required <= selected:
            return selected
        if time.monotonic() >= deadline:
            raise _track_failure()
        time.sleep(.05)
    raise FlowError(_t("Не удалось открыть IINA."))


def entry(media, tracks):
    sizes = [track["size"] for key, track in tracks.items() if key != "sub"]
    estimates = [track["size"] or track.get("estimate", 0) for key, track in tracks.items() if key != "sub"]
    video = tracks["video"]
    return {"Name": media.title + "." + video["ext"], "rel": media.video_id,
            "Info": {"duration": media.duration, "width": video.get("width"), "height": video.get("height")},
            "IsDir": False, "Size": sum(sizes) if all(sizes) else 0,
            "estimate": sum(estimates) if all(estimates) and not all(sizes) else 0,
            "youtube": True}


def selector(tracks):
    ids = [str(tracks[k]["format_id"]) for k in ("video", "audio") if k in tracks]
    if not all(re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", value) for value in ids):
        raise FlowError(_t("Выбранная дорожка или качество недоступны. Очистите поле и вставьте ссылку ещё раз."))
    return "+".join(ids)


def enqueue(media, tracks, folder, smart, ticket="", *, mode=None, markers="", login=None):
    from .catalog import output_name
    source = history.link(media.video_id)
    cfg = config()
    folder = destination(folder)
    db = Database()
    fmt = selector(tracks)
    amount = entry(media, tracks)["Size"]
    meta = dict(id=media.video_id, webpage_url=source, title=media.title, duration=media.duration,
                extractor_key="Youtube", _size={"bytes": amount, "approximate": True})
    if ticket and login is not None:
        meta["flow_youtube_login"] = login
    sub = tracks.get("sub", {}).get("format_id", "")
    if not re.fullmatch(r"(auto:)?[A-Za-z0-9_-]{0,50}", sub):
        raise FlowError(_t("Выбранная дорожка или качество недоступны. Очистите поле и вставьте ссылку ещё раз."))
    options = dict(format_id=fmt, quality="best", mode="safe", audio_only=False, container="mkv",
                   subtitles=sub.removeprefix("auto:"), youtube_auto_sub=sub.startswith("auto:"),
                   metadata=False, thumbnail=False, movie_folders=cfg["movie_folders"],
                   naming=cfg["naming"], rate_limit=cfg["rate_limit"], volume=planned_volume(folder),
                   expected_bytes=amount, youtube_duration=media.duration, youtube_ticket=ticket,
                   skip_mode=mode if mode in skip.MODES else "smart" if smart else "original",
                   **{"skip_" + key: cfg["skip_" + key] for key in skip.CATEGORIES})
    if markers and options["skip_mode"] != "original":
        options.update(json.loads(markers))
    output_name(meta, options)
    match = ("format_id", "subtitles", "youtube_auto_sub", "skip_mode")
    with db.connect() as conn:
        for jid, saved in conn.execute(
                "SELECT id,options FROM jobs WHERE kind='video' AND source=? AND dest=? "
                "AND state NOT IN ('done','cancelled')", (source, folder)):
            previous = json.loads(saved)
            if (all(previous.get(key) == options[key] for key in match)
                    and previous.get("skip_excluded", []) == options.get("skip_excluded", [])
                    and (not markers or previous.get("skip_snapshot") == options.get("skip_snapshot"))):
                return jid, False
    return db.add("video", source, media.title, folder, options, meta), True


class Session:
    def __init__(self, media, choice, buffer, smart, notify=None, *, policy=None):
        self.media, self.choice, self.buffer, self.smart = media, choice, buffer, smart
        self.policy = policy or BufferPolicy.load(buffer)
        self.source = history.link(media.video_id)
        self.tracks = media.select(*choice)
        self.entry = entry(media, self.tracks)
        self.closed = threading.Event()
        self.share = self.stream = self.player = None
        self.refresh_problem = None
        self.notice = ""
        self.notify = notify
        self.browser = ""
        self.login = history.binding(self.source)
        self.skip_options = {}
        self.warmup = None
        self.download = None
        self.start_at = 0
        self.saved_job = None
        self._marks_ready = threading.Event()
        self._marks = None
        self._share_lock = threading.Lock()
        self._lease = None

    def _fetch_marks(self):
        try:
            self._marks = skip.fetch(self.media.video_id)
        finally:
            self._marks_ready.set()

    def refresh(self):
        # The local stream deliberately hides upstream errors from IINA.
        # Keep only the resolver's public recovery card for this video in Flow.
        self.refresh_problem = None

        def cancelled():
            return self.closed.is_set() or self.login != history.binding(self.source)

        def check_login():
            if cancelled():
                message = _t("Способ входа в YouTube изменился. Повторите попытку.")
                if not self.closed.is_set():
                    self.refresh_problem = {"youtubeID": self.media.video_id, "title": "YouTube", "steps": message}
                raise FlowError(message)

        check_login()
        try:
            fresh = resolve(self.source, cancel=cancelled)
        except FlowError as exc:
            check_login()
            problem = getattr(exc, "problem", None)
            if problem and problem.get("youtubeID") == self.media.video_id and not self.closed.is_set():
                self.refresh_problem = problem
            raise
        check_login()
        return fresh.select(*self.choice)

    def open(self, at):
        self.start_at = min(max(at, 0), max(0, self.media.duration - .15))
        try:
            self._lease = handoff.hold_playback(HOME)
            factory = self.warmup.take if self.warmup else Stream
            self.stream = factory(self.tracks, self.refresh, cache_mb=BUFFERS[self.buffer][2])
            self.stream.configure(self.media.video_id, self.policy, full=self.buffer == "maximum")
            self.player = PlayerSync(streaming=True)
            self.player.on_position = history.Observation(self.media.video_id, self.media.title, self.notify,
                                                         browser=self.browser, login=self.login)
            if "skip_snapshot" in self.skip_options:
                self._marks = self.skip_options["skip_snapshot"]
                self._marks_ready.set()
            elif self.smart:
                # SponsorBlock and IINA can start together. Never hold up the
                # first frame indefinitely if the optional service is offline.
                threading.Thread(target=self._fetch_marks, name="Flow Skip", daemon=True).start()
            self.stream.prepare_playback()
            options = stream_options(self.media.title, self.buffer, self.policy)
            self.player.open(history.ROOT, self.media.video_id, self.stream.urls["video"], self.start_at,
                             stream_options=options, start_stream=self.attach)
            self.player.playback_snapshot(history.ROOT, self.media.video_id)
            return self
        except Exception as exc:
            self.close()
            if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise FlowError(_t("На Mac не хватает места для запуска просмотра. Освободите место и попробуйте снова.")) from None
            if isinstance(exc, FlowError) and str(exc).startswith("IINA: "):
                raise _track_failure() from None
            raise

    def attach(self, player):
        cmd = player.request
        urls = self.stream.urls
        if cmd(["get_property", "path"]) != urls["video"]:
            raise FlowError(_t("Не удалось открыть IINA."))
        cmd(["set_property", "pause", True])
        required = {"video"} if self.tracks["video"].get("silent") else {"video", "audio"}
        _wait_for_tracks(cmd, urls["video"], self.closed, {"video"} if "audio" in urls else required)
        # Some IINA versions ignore per-file external audio options at launch.
        # Attach over this player's own socket and verify selection before play.
        if "audio" in urls:
            if self.closed.is_set() or cmd(["get_property", "path"]) != urls["video"]:
                raise FlowError(_t("Не удалось открыть IINA."))
            try:
                cmd(["audio-add", urls["audio"], "select"])
            except FlowError:
                raise _track_failure() from None
            _wait_for_tracks(cmd, urls["video"], self.closed, required)
        if "sub" in urls:
            if self.closed.is_set() or cmd(["get_property", "path"]) != urls["video"]:
                raise FlowError(_t("Не удалось открыть IINA."))
            try:
                cmd(["sub-add", urls["sub"], "select"])
            except FlowError:
                self.notice = _t("Субтитры недоступны. Видео открыто без них.")
            else:
                selected = _wait_for_tracks(cmd, urls["video"], self.closed, required)
                if "sub" not in selected:
                    self.notice = _t("Субтитры недоступны. Видео открыто без них.")
        if self.smart:
            self.install_marks(cmd, urls["video"])
        # Never leave playback sitting ahead of the selected timestamp while
        # connecting a second stream or waiting for a subtitle request.
        if self.closed.is_set() or cmd(["get_property", "path"]) != urls["video"]:
            raise FlowError(_t("Не удалось открыть IINA."))
        cmd(["seek", self.start_at, "absolute+exact"])
        cmd(["set_property", "pause", False])

    def install_marks(self, cmd, url):
        raw = self._marks if self._marks_ready.wait(4) else None
        if self.closed.is_set() or cmd(["get_property", "path"]) != url:
            raise FlowError(_t("Не удалось открыть IINA."))
        if raw is None:
            self.notice = _t("SponsorBlock недоступен. Видео открыто без пропуска.")
            return
        report = skip.report(self.media.video_id, self.media.duration, config() | self.skip_options, raw)
        if not report["segments"]:
            return
        # Scope marker data to this one random relay path. No credentials or
        # addresses are ever written to plugin prefs, media tags or the DB.
        payload = json.dumps([urlsplit(url).path[:9], skip.comment(report)], separators=(",", ":"))
        try:
            cmd(["set_property", "user-data/flow-skip", payload])
        except FlowError:
            self.notice = _t("Установите последнюю версию Flow Skip в IINA.")

    def save(self, folder, *, mode=None, markers=""):
        from .youtube_reuse import Share
        with self._share_lock:
            if self.share is None and not self.closed.is_set():
                self.share = Share(self.stream, self.media.video_id, self.tracks)
            ticket = self.share.ticket if self.share else ""
        jid, created = enqueue(self.media, self.tracks, folder, self.smart, ticket, mode=mode, markers=markers, login=self.login)
        self.saved_job = jid
        return jid, created

    def snapshot(self):
        player = self.player.playback_snapshot(history.ROOT, self.media.video_id)
        self.stream.observe(player)
        return {"player": player, "transfer": self.stream.snapshot()}

    def finished(self):
        if self.stream:
            self.stream.retire()
        if self._lease:
            self._lease.close()
            self._lease = None

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            if self.player and self.stream:
                self.player.stop_stream(self.stream.urls.get("video"))
        finally:
            self.finished()
            with self._share_lock:
                if self.share:
                    self.share.close()
            if self.stream:
                self.stream.close()
