"""Playback observations only. Resolving, downloading and seeking are not views."""
from __future__ import annotations

import json
import re
import secrets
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


def new_login():
    # A local generation, never an email, cookie, account ID or browser path.
    Database().set_setting("youtube_login_generation", secrets.token_hex(16))


def binding(source):
    browser = youtube_browser(source)
    if browser not in ("chrome", "safari"):
        return ""
    return browser + ":" + str(Database().setting("youtube_login_generation", "initial"))


def reporting():
    return Database().setting("youtube_report_completed", True) is True


def _migrate(conn):
    old = conn.execute("SELECT value FROM settings WHERE key=?", (KEY,)).fetchone()
    if old:
        try:
            rows = _valid_rows(json.loads(old[0]))
        except (ValueError, RecursionError):
            rows = []
        conn.executemany("INSERT OR IGNORE INTO youtube_views VALUES (?,?)",
                         [(r["id"], json.dumps(r)) for r in reversed(rows)])
        conn.execute("DELETE FROM settings WHERE key=?", (KEY,))


def recent(limit=LIMIT, offset=0):
    with Database().connect() as conn:
        if conn.execute("SELECT 1 FROM settings WHERE key=?", (KEY,)).fetchone():
            conn.execute("BEGIN IMMEDIATE")
            _migrate(conn)
        rows = conn.execute("SELECT details FROM youtube_views ORDER BY rowid DESC LIMIT ? OFFSET ?",
                            (min(LIMIT, limit), offset))
        return _valid_rows([json.loads(row[0]) for row in rows])


def clear():
    with Database().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM settings WHERE key=?", (KEY,))
        conn.execute("DELETE FROM youtube_views")


def resume(video, duration):
    with Database().connect() as conn:
        row = conn.execute("SELECT details FROM youtube_views WHERE video=?", (video,)).fetchone()
    rows = _valid_rows([json.loads(row[0])]) if row else recent()
    entry = next((r for r in rows if r["id"] == video), None)
    if not entry or entry.get("completed") or entry["at"] >= duration:
        return 0
    return entry["at"]


def _save(row):
    with Database().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _migrate(conn)
        conn.execute("INSERT OR REPLACE INTO youtube_views VALUES(?,?)", (row["id"], json.dumps(row)))


def local_video(path, *, with_binding=False):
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
    result = video, row["title"] or video
    if with_binding:
        return (*result, metadata.get("flow_youtube_login", ""))
    return result


def mark_watched(video, browser, login=None):
    """One explicit request for the current browser account. No account ID or server acknowledgement."""
    url = link(video)
    if browser not in ("chrome", "safari") or youtube_browser(url) != browser:
        return False
    with cookie_options(source=url, expected=browser) as args:
        # The profile can change between scheduling and acquiring browser access.
        if login is not None and (binding(url) != login or not reporting()):
            return False
        if "--cookies-from-browser" not in args:
            return False
        cmd = [tool("yt-dlp"), "--ignore-config", "--no-cache-dir", "--no-playlist", "--simulate",
               "--mark-watched", "--socket-timeout", "10", "--retries", "0", "--extractor-retries", "0",
               "--no-colors", *args, "--", url]
        result = subprocess.run(cmd, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=45, env=yt_dlp_env(cmd))
    return result.returncode == 0 and b"unable to mark" not in result.stderr.lower()


class Observation:
    """Keep exact local positions independent of account reporting.

    Never send fractional progress. Only request a watched mark after playing
    most of the distinct timeline and reaching the tail in this session.
    """

    def __init__(self, video, title, notify=None, *, browser="", downloaded="", login=None):
        self.video, self.title, self.notify = video, title, notify
        current = binding(link(video)) if browser or downloaded else ""
        self.login = current if login is None else login
        self.downloaded = bool(downloaded and current == downloaded)
        if self.downloaded:
            browser = current.partition(":")[0]
        self.browser = browser if (browser and current == self.login and current.startswith(browser + ":")
                                   and reporting()) else ""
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
        if (root != ROOT and not self.downloaded) or not self.browser or self.reported:
            return
        covered = self._coverage(old, pos)
        if end and covered >= .9 * duration:
            self.reported = True
            threading.Thread(target=self._report, daemon=True, name="YouTube watched").start()

    def _report(self):
        try:
            ok = reporting() and binding(link(self.video)) == self.login and mark_watched(self.video, self.browser, self.login)
        except (FlowError, OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
            ok = False
        if self.notify:
            self.notify(ok)
