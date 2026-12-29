"""Playback observations only. Resolving, downloading and seeking are not views."""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from .config import tool
from .db import Database
from .process import cookie_options, youtube_browser, yt_dlp_env
from .safety import FlowError
from .source_issues import youtube_video_id

KEY = "youtube_recent_v1"
ROOT = "flow-youtube"
LIMIT = 50
_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def link(video, second=0):
    if not isinstance(video, str) or not _ID.fullmatch(video):
        raise ValueError("Invalid YouTube ID")
    url = "https://www.youtube.com/watch?v=" + video
    return url + ("&t=" + str(int(second)) + "s" if second >= 1 else "")


def _valid_rows(rows):
    if not isinstance(rows, list):
        return []
    return [r for r in rows[:LIMIT] if isinstance(r, dict) and isinstance(r.get("title"), str)
            and isinstance(r.get("id"), str) and _ID.fullmatch(r["id"])
            and type(r.get("at")) in (float, int) and 0 <= r["at"] < 604800
            and type(r.get("duration")) in (float, int) and 0 < r["duration"] < 604800
            and r["at"] <= r["duration"]]


def recent():
    return _valid_rows(Database().setting(KEY, []))


def resume(video, duration):
    entry = next((r for r in recent() if r["id"] == video), None)
    if not entry or entry.get("completed") or entry["at"] >= duration:
        return 0
    return entry["at"]


def _save(row):
    with Database().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT value FROM settings WHERE key=?", (KEY,)).fetchone()
        items = json.loads(old[0]) if old else []
        group = [item for item in _valid_rows(items) if item["id"] != row["id"]]
        conn.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (KEY, json.dumps([row, *group[:LIMIT-1]])))


def local_video(path):
    """Do not infer account activity from a filename or a user-supplied tag."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return None
    with Database().connect() as conn:
        row = conn.execute("SELECT source,title,size,verified,metadata FROM media WHERE key=? AND dest=?",
                           (str(path), str(path))).fetchone()
    if not row:
        return None
    try:
        stat = path.stat()
        metadata = json.loads(row["metadata"])
    except (OSError, UnicodeError, TypeError, json.JSONDecodeError):
        return None
    video = youtube_video_id(row["source"] or "")
    if (not video or stat.st_size != row["size"] or stat.st_mtime > row["verified"] + 1
            or not isinstance(metadata, dict) or metadata.get("flow_skip_mode") == "cut"):
        return None
    return video, row["title"] or video


def mark_watched(video, browser):
    """One explicit request for the current browser account. No account ID or server acknowledgement."""
    url = link(video)
    if browser not in ("chrome", "safari") or youtube_browser(url) != browser:
        return False
    with cookie_options(source=url, expected=browser) as args:
        if "--cookies-from-browser" not in args:
            return False
        cmd = [tool("yt-dlp"), "--ignore-config", "--no-cache-dir", "--no-playlist", "--simulate",
               "--mark-watched", "--socket-timeout", "10", "--retries", "0", "--extractor-retries", "0",
               "--no-colors", *args, "--", url]
        result = subprocess.run(cmd, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=45, env=yt_dlp_env(cmd))
    return result.returncode == 0 and b"unable to mark" not in result.stderr.lower()


class Observation:
    """Keep exact local positions independent of single-playback opt-in reporting.

    Never send fractional progress. Only request a watched mark after playing
    most of the distinct timeline and reaching the tail in this session.
    """

    def __init__(self, video, title, notify=None, *, browser=""):
        self.video, self.title, self.notify = video, title, notify
        self.browser = browser if browser in ("chrome", "safari") and youtube_browser(link(video)) == browser else ""
        self.previous = self.wall = self.duration = None
        self.ranges = []
        self.reported = False

    def _coverage(self, start, end):
        # Do not let repeated playback of a short excerpt count as a full
        # view. Forget old fragments conservatively on very long sessions.
        group = []
        for a, b in sorted([*self.ranges, (start, end)]):
            if group and a <= group[-1][1]:
                group[-1] = (group[-1][0], max(b, group[-1][1]))
            else:
                group.append((a, b))
        if len(group) > 128:
            group.remove(min(group, key=lambda span: span[1] - span[0]))
        self.ranges = group
        return sum(b - a for a, b in group)

    def __call__(self, root, rel, pos, duration):
        if (root == ROOT and rel != self.video
                or type(duration) not in (int, float) or not 0 < duration < 604800
                or type(pos) not in (int, float) or not 0 <= pos <= duration + 1):
            return
        now = time.monotonic()
        old, then = self.previous, self.wall
        if self.duration is not None and abs(self.duration - duration) > 1:
            self.ranges.clear()
            old = None
        self.duration = duration
        pos = min(pos, duration)
        self.previous, self.wall = pos, now
        if old is None or not 0 < pos - old <= min(10, (now - then) * 4 + .4):
            return
        end = pos >= duration - min(1.6, duration * .08)
        # PlayerSync already coalesces unchanged samples and polls once per
        # second. Always retain the final fractional sample and any replay.
        _save({"id": self.video, "title": self.title[:320], "at": pos,
               "duration": duration, "completed": end})
        if root != ROOT or not self.browser or self.reported:
            return
        covered = self._coverage(old, pos)
        if end and covered >= .9 * duration:
            self.reported = True
            threading.Thread(target=self._report, daemon=True, name="YouTube watched").start()

    def _report(self):
        try:
            ok = mark_watched(self.video, self.browser)
        except (FlowError, OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
            ok = False
        if self.notify:
            self.notify(ok)
