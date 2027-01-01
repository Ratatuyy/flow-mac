"""Local controller for the native menu. The same actions, dialogs and queue as FlowApp.

One process per open workspace, two private pipes, no server. Only controls in
the currently presented screen can receive events. Control handles are local
to the session and are never stored in the database.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
import weakref
from itertools import count
from pathlib import Path, PurePosixPath

from textual import on
from textual.css.query import NoMatches
from textual.widgets import (
    Button, Checkbox, Collapsible, ContentSwitcher, DataTable, Input, ListView, Markdown, ProgressBar,
    Select, Static, Switch, TabbedContent, TabPane, TextArea,
)

from . import dialogs, encoding_status, i18n
from .appearance import PALETTES
from .viewing_trace import reading_rate
from .components import PACKAGES
from .config import pretty_bytes
from .db import Database
from .help_view import HelpView
from .history import history_window, trend_rate
from .history_view import HistoryGraph, clock
from .menubar import menu_theme, time_text
from .playback_view import PlaybackGraph
from .watch_frames import FrameRequests, frame_source, strip_available, youtube_frame_screen, youtube_media
from .watch_library import download_root, media_kind
from .queue_view import QueueTotals
from .safety import FlowError, redacted, remote
from .settings_view import GROUPS, SPACE, Preferences, displayed
from .source_issues import explain
from .ui import FlowApp, destination_label

TABS = ("new", "queue", "library", "youtube", "history", "settings", "help")
SKIP = {"setup-logo", "prefs-nav", "edit-versions", "palette-caption", "prefs-setup-hint", "tp-hint",
        "health", "setup-spacer", "variant-headings", "watch-open"}
SELECTED = {"jobs", "history-table", "analysis", "watch-files"}


def bounded_draft(value):
    return ("\0" not in value and len(value.encode("utf-8", errors="replace")) <= 32768
            and len(value.splitlines()) <= 100)


def words(value):
    return str(getattr(value, "plain", value) or "").strip()


def text(widget):
    return words(getattr(widget, "content", ""))


def chart(widget):
    if isinstance(widget, HistoryGraph):
        window = widget.window
        if not window or not window["count"]:
            return {"kind": "note", "text": words(widget.render())}
        if getattr(widget, "_menu_window", None) is not window:
            widget._menu_plot = recorded_chart(window, widget.phase)
            widget._menu_window = window
        return widget._menu_plot | {"style": widget.phase}
    # Playback telemetry uses monotonic time, unlike SQLite history.
    points = widget.points[-120:]
    if not points:
        return {}
    return chart_data(points, points[0][0], points[-1][0], wall_offset=time.time() - time.monotonic())


def history_viewport(graph):
    window = graph.window
    period = window["seconds"]
    source = f"{graph.phase}/{period or 0}"
    if window["zoomed"]:
        source += f'/{window["start"]}/{window["end"]}'
    return dict(source=source, start=window["start"], end=window["end"],
                pages=window["minutes"] if period == 60 else 0,
                page=window["minutes"] - window["minute"] if period == 60 else 0,
                zoomed=window["zoomed"])


def inspect_history(screen, graph, value):
    if not graph.window or not isinstance(value, dict):
        return False
    view = history_viewport(graph)
    if value.get("source") != view["source"]:
        return False
    action = value.get("action")
    if view["pages"]:
        if action not in ("older", "newer"):
            return False
        step = 1 if action == "older" else -1
        screen.minute = max(0, min(view["pages"] - 1, screen.minute + step))
    elif action == "reset":
        screen.zoom = None
    elif action == "zoom":
        start, end = value.get("start"), value.get("end")
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not view["start"] <= start < end <= view["end"] or end - start < .001):
            return False
        screen.zoom = start, end
    else:
        return False
    screen.refresh_details()
    return True


def recorded_chart(window, phase):
    points = sorted({(b[f"{k}_at"], b[k]) for b in window["buckets"] for k in ("low", "high")})
    data = chart_data(points, window["start"], window["plot_end"], encoding=phase == "encoding")
    data["span"] = window["last"] - window["first"]
    scale = 60 / max(.001, window["plot_end"] - window["start"])
    data["pauses"] = [dict(at=at, age=(window["plot_end"]-at) * scale) for at in window["pauses"]]
    data["average"] = quantity(encoding_status.rate_label(window["average"]) if phase == "encoding"
                               else pretty_bytes(window["average"]) + i18n.translate("/с"))
    # The marker follows the curve. Compute the peak from measured samples.
    if window["seconds"] != 60 and window["count"] > 90:
        buckets = window["buckets"]
        data["trend"] = [
            dict(age=(window["plot_end"] - (b["first_at"] + b["last_at"]) / 2) * scale,
                 at=(b["first_at"] + b["last_at"]) / 2,
                 value=trend_rate(buckets, i)) for i, b in enumerate(buckets)
        ]
    return data


def chart_data(points, start, end, *, encoding=False, wall_offset=0):
    # The compact chart has a 60-unit viewport. Keep the real timestamp and
    # measured rate on each point, even for windows spanning several days.
    samples = [dict(at=at, wall=at+wall_offset, age=60 * (1 - (at-start) / max(end-start, .001)), value=speed,
                    clock=clock(at+wall_offset, end-start >= 86400),
                    rate=encoding_status.rate_label(speed) if encoding else pretty_bytes(speed)+i18n.translate("/с"))
               for at, speed in points]
    for sample in samples:
        sample["rate"] = quantity(sample["rate"])
    return {"kind": "graph", "samples": samples, "text": max(samples, key=lambda s: s["value"])["rate"]}


def quantity(label):
    value = label.replace(".0 ", " ")
    return value if i18n.LANGUAGE == "en" else value.replace(".", ",")


def video_clock(value):
    minutes, seconds = divmod(int(value), 60)
    return (f"{minutes // 60}:{minutes % 60:02}" if minutes >= 60 else str(minutes)) + f":{seconds:02}"


def picture(info):
    width, height = int(info.get("width") or 0), int(info.get("height") or 0)
    if not width or not height:
        return ""
    edge = max(width, height)
    return next((label for limit, label in ((15360, "16K"), (7680, "8K"), (3800, "4K"), (2560, "2K"),
                                             (1920, "Full HD"), (1280, "HD")) if edge >= limit), f"{width}×{height}")


def media_title(entry):
    # A slash can be part of a YouTube title. Only file names have parents.
    path = PurePosixPath(entry["Name"])
    return entry["Name"].removesuffix(path.suffix) if entry.get("youtube") else path.stem


def media_info(browser, entry, *, inline=False):
    """The library and its action sheet share the same cached row, including privacy preferences."""
    name = PurePosixPath(entry["Name"])
    if entry["IsDir"]:
        return dict(name=entry["Name"], folder=True, caption="")
    kind = "video" if entry.get("youtube") else media_kind(entry)
    info = entry.get("Info") or {}
    duration = info.get("duration") if kind != "file" else None
    at = browser.positions.get(entry["rel"], 0) if browser.show_progress else 0
    size = quantity(pretty_bytes(entry["Size"])) if (entry.get("Size") or 0) > 0 else ""
    if not size and entry.get("youtube") and entry.get("estimate"):
        size = "≈ " + quantity(pretty_bytes(entry["estimate"]))
    caption = [video_clock(duration) if duration and not inline else "", size, picture(info), name.suffix[1:].upper()]
    if kind == "file":
        return dict(name=name.name, kind=kind, folder=False, caption="  ·  ".join(filter(None, caption)))
    return dict(name=media_title(entry), kind=kind, folder=False, caption="  ·  ".join(filter(None, caption)),
                duration=duration, position=video_clock(at) if at else "",
                fraction=min(1, at/duration) if at and duration else None)


def viewing_indicator(session, show_progress):
    if not session or not session.data:
        return None
    player, transfer = session.data["player"], session.data.get("transfer", {})
    speed = reading_rate(player, transfer)
    at, reserve = player.get("position"), player.get("reserve")
    duration = player.get("duration") or (session.entry.get("Info") or {}).get("duration")
    values = {}
    if speed is not None:
        values["readRate"] = quantity(pretty_bytes(speed) + i18n.translate("/с"))
    if reserve is not None:
        values["reserve"] = video_clock(reserve)
    if show_progress and duration and at is not None:
        at = min(at, duration)
        values.update(position=video_clock(at), length=video_clock(duration),
                      remaining=video_clock(duration - at), watched=f"{int(at * 100 / duration)}%")
    return dict(id=session.key, title=media_title(session.entry),
                paused=player.get("paused") is True, values=values)


def playback_field(screen, graph):
    """Only current player observations. The graph measures bytes read, never a bitrate estimate."""
    en = i18n.LANGUAGE == "en"
    result = dict(key="playback-status", kind="viewing", style="browser" if screen.web else "iina")
    data = screen.playback or {}
    p, transfer = data.get("player", {}), data.get("transfer", {})
    youtube = screen.entry.get("youtube")
    if not p.get("fresh") or p.get("state") == "inactive" or p.get("ended"):
        if p.get("ended") or p.get("state") == "inactive":
            status = "Playback stopped" if en else "Просмотр завершён"
        else:
            status = "Waiting for player…" if en else "Ждём данные плеера…"
        facts = dict(status=status)
        if youtube:
            facts["origin"] = "youtube"
        return result | dict(facts=facts)
    status = "Playing" if en else "Идёт просмотр"
    if p.get("state") == "loading":
        status = "Opening…" if en else "Открываем…"
    elif p.get("paused"):
        status = "Paused" if en else "Пауза"
    elif p.get("buffering"):
        status = "Buffering…" if en else "Буферизация…"
    elif p.get("idle") or p.get("remaining_cached"):
        status = "Buffered" if en else "Запас набран"
    local = transfer.get("source") == "local"
    speed = reading_rate(p, transfer)
    duration = p.get("duration") or (screen.entry.get("Info") or {}).get("duration")
    at, reserve = p.get("position"), p.get("reserve")
    facts = dict(status=status, quality=picture(p), source="Mac" if local else ("Cloud" if en else "Облако"),
                 waiting="1" if p.get("state") == "loading" or p.get("buffering") else "0",
                 speed=quantity(pretty_bytes(speed) + i18n.translate("/с")) if speed is not None else "—",
                 reserve=video_clock(reserve) if reserve is not None else "—")
    if youtube:
        facts.update(origin="youtube", source="YouTube")
        if transfer.get("target") is not None:
            facts["targetReserve"] = video_clock(transfer["target"])
        if transfer.get("disk_full"):
            facts["diskCache"] = "Writes paused" if en else "Запись на паузе"
        elif transfer.get("disk_limit"):
            facts["diskCache"] = " / ".join(quantity(pretty_bytes(transfer[k])) for k in ("disk_cached", "disk_limit"))
        elif "disk_limit" in transfer:
            facts["diskCache"] = "Memory only" if en else "Только в памяти"
        if duration and duration > 0 and isinstance(p.get("ranges"), list):
            facts["ranges"] = json.dumps([[max(0, a / duration), min(1, b / duration)]
                                          for a, b in p["ranges"] if 0 <= a < b and a < duration])
    if duration and at is not None and screen.browser.show_progress:
        facts["time"] = video_clock(at) + " / " + video_clock(duration)
        facts["duration"] = str(duration)
        result["progress"] = min(1, max(0, at/duration))
        if reserve is not None:
            result["buffered"] = min(1, max(result["progress"], (at + reserve) / duration))
    for key, value in (("bufferBytes", p.get("buffer_bytes")), ("size", screen.entry.get("Size")),
                       ("received", None if local else transfer.get("received")),
                       ("delivered", transfer.get("delivered"))):
        if value is not None and value >= 0:
            facts[key] = quantity(pretty_bytes(value))
    if not local:
        for key in ("average", "peak"):
            if transfer.get(key) is not None:
                facts[key] = quantity(pretty_bytes(transfer[key]) + i18n.translate("/с"))
    for key in ("dropped", "decoder_dropped"):
        if p.get(key) is not None:
            facts[key] = str(int(p[key]))
    if p.get("stalls") is not None:
        facts["stalls"] = str(p["stalls"])
    if p.get("reserve_peak") is not None:
        facts["reservePeak"] = video_clock(p["reserve_peak"])
    session = getattr(screen, "session", None)
    if session:
        trace = session.trace
        period, start, readings = trace.window()
        result.update(period=period, automatic=trace.period is None, span=trace.span, paused=trace.paused)
        scale = 60 / max(.001, trace.span - start)
        result["pauses"] = [dict(at=p.at, age=(trace.span-p.elapsed) * scale)
                            for p in trace.pauses if p.elapsed >= start]
        plot = {}
        if readings:
            # A refresh between observations must not shift the wall clocks
            # or reformat the entire chart (including while paused).
            if getattr(graph, "_menu_readings", None) is not readings:
                plot = chart_data([(r.at, r.rate) for r in readings], readings[0].at, readings[-1].at,
                                  wall_offset=time.time() - time.monotonic())
                for sample, r in zip(plot["samples"], readings, strict=True):
                    sample["age"] = (trace.span - r.elapsed) * scale
                graph._menu_readings, graph._menu_plot = readings, plot
            plot = graph._menu_plot
    else:
        plot = chart(graph)
    return result | dict(facts=facts, text=quantity(plot.get("text", "")), samples=plot.get("samples", []))


def download_facts(app):
    en = i18n.LANGUAGE == "en"
    def read(key):
        return app.query_one("#" + key).value

    requested = read("quality")
    quality = {"best": "Best" if en else "Лучшее", "2160": "4K"}.get(requested, f"{requested}p")
    format_id = read("format-id").strip()
    video = quality + " · " + read("container").upper()
    if read("audio-only"):
        video = ("Audio" if en else "Аудио") + " · " + read("audio-format").upper()
    elif format_id:
        video = "ID " + format_id
    mode = {"fast": "Parallel" if en else "Параллельно", "stream": "Stream" if en else "Поток"}.get(read("mode"))
    if mode:
        video += " · " + mode
    audio = "Auto" if en else "Авто"
    if app.audio_selections and not (format_id or read("audio-only")):
        audio = "Manual" if en else "Вручную"
        if len(app.audio_selections) == 1:
            audio += " · " + str(len(next(iter(app.audio_selections.values()))))
    elif languages := read("audio-language").strip():
        audio += " · " + languages.upper().replace(",", " ")
    names = {"original": "Original" if en else "Оригинал", "high": "≤4K", "qhd": "2K", "fhd": "Full HD", "small": "720p"}
    plan = app.version_plan() or {}
    target = app.cloud_destination if read("source-kind") == "cloud" else read("destination")
    cloud = remote(target)
    title = ("Cloud" if en else "Облако") if cloud else ("Folder" if en else "Папка")
    def versions(where):
        return " + ".join(names[key] for key, targets in plan.items() if where in targets)
    main, extra = versions("destination"), versions("local")
    summary = main if plan else ("Choose a version" if en else "Выберите версию")
    if extra:
        summary = (title + " · " + main + "\n" if main else "") + "Mac · " + extra
    if not app.versions_available():
        summary = "Unavailable" if en else "Недоступны"
    return dict(video=video, audio=audio, versions=summary, target=title,
                folder=("Film or season folder" if en else "Папка фильма или сезона")
                if cloud and read("movie-folders") else "")


PLOT_PHASES = {"downloading", "uploading", "processing", "encoding"}


def queue_chart(jid, period):
    """Read only the selected job's current phase. Freeze the axis when paused."""
    db = Database()
    job = db.get(jid)
    if not job:
        return {}
    phase = "encoding" if encoding_status.is_encoding(job) else job["state"]
    live = phase in PLOT_PHASES
    with db.connect() as conn:
        if not live:
            # An encoder tick can also record a generic processing sample.
            last = conn.execute("SELECT phase FROM transfer_samples WHERE job_id=? "
                                "ORDER BY at DESC, phase='encoding' DESC LIMIT 1", (jid,)).fetchone()
            phase = last[0] if last else ""
        # All-time ends at the last sample. A refresh between measurements
        # must not compress the trace and then stretch it back on arrival.
        window = history_window(conn, jid, phase, period or None, 145 if period in (None, 60) else 78,
                                live=live and period != 0, auto_minute=period is None) if phase else None
    if period is None:
        period = (window["seconds"] if window else None) or 0
    if not window or not window["count"]:
        return dict(period=period, style=phase, samples=[], span=window["last"] - window["first"] if window else 0)
    data = recorded_chart(window, phase)
    data.pop("kind")
    return dict(period=period, style=phase, paused=job["state"] == "paused", **data)


def queue_summary(t):
    """Display the same destination-aware totals as the terminal, without parsing its table."""
    en = i18n.LANGUAGE == "en"

    if t["unknown"]:
        lower_bound = max(t["received"], t["total"])
        total = "≥ " + pretty_bytes(lower_bound) if lower_bound else "—"
    else:
        total = ("≈ " if t["approximate"] else "") + pretty_bytes(t["total"])
    return dict(fraction=t["fraction"], ready=t["ready"], count=t["count"], target=t["target"],
                amount=quantity(pretty_bytes(t["received"]) + " / " + total),
                rate=quantity(pretty_bytes(t["average"])) + i18n.translate("/с") if t["average"] else "—",
                elapsed=time_text(t["elapsed"], en), scope=t["eta_scope"],
                eta=("≈ " if t["eta"] else "") + time_text(t["eta"], en))


def free_space(info):
    """Use the cached quota snapshot. Opening settings never polls a disk or Drive."""
    def available(key):
        if info.get(key) is not None:
            return i18n.translate("{:.0f} ГБ").format(info[key] / 1e9)
        state = info.get(key + "_state", "loading")
        if state == "loading":
            return "…"
        return i18n.translate("не подключён") if state == "disconnected" else i18n.translate("недоступно")

    disks = [["MacBook", available("mac")]]
    if info.get("storage_label"):
        disks.append([info["storage_label"], available("storage")])
    if info.get("cloud_state", "none") != "none":
        drive = info.get("cloud_remote", "gdrive:").startswith(("gdrive", "flow-"))
        disks.append([i18n.translate("Google Диск" if drive else "Облако"), available("cloud")])
    return disks


def rows(widget):
    if isinstance(widget, ListView):
        # ListView registers rows before their labels mount. Never publish a
        # partial list: native indices must match the original folder entries.
        result = []
        for child in widget.children:
            if not child.is_mounted:
                return []
            try:
                label = child.query_one(Static)
            except NoMatches:  # A folder change can also detach labels first.
                return []
            result.append((id(child), [text(label)]))
        return result
    result = []
    for row in widget.ordered_rows:
        cells = [words(c) for c in widget.get_row(row.key)]
        key = row.key.value
        if widget.id == "history-table":
            cells[2] = destination_label(cells[2])
        if widget.id == "jobs":
            cells[0] = re.sub(r"^[↓↑⬇⬆]\s*", "", cells[0])
            cells[2] = cells[2].split("%")[0].strip() + "%"
            if len(cells) >= 7:
                cells[3] = quantity(cells[3])
                cells[4] = quantity(cells[4])
                cells[5] = re.sub(r"(?<=[дчмhdm])(?=\d)", " ", cells[5])
        if widget.id in ("analysis", "tp-files"):
            key = (widget.id, len(result), cells[1])
        result.append((key, cells))
    return result


class MenuTabs(TabbedContent):
    # In headless mode focus is only a side effect of mounting or hiding
    # controls. A delayed Focused message must never override the native tab.
    @on(TabPane.Focused)
    def ignore_pane_focus(self, event):
        event.prevent_default()
        event.stop()


class Workspace(FlowApp):
    companion = True
    tabs_class = MenuTabs
    playing = None

    def update_styles(self, node):
        # Changing ContentSwitcher.current sets both panes' display directly.
        # A second CSS pass over *all* tabs is purely visual in the headless
        # controller. Keep mount, child visibility rules and terminal UI intact.
        if isinstance(node, ContentSwitcher) and isinstance(node.parent, MenuTabs) and node.is_mounted:
            return
        super().update_styles(node)

    def viewing_changed(self, browser):
        # Updates from an older player should not steal the title from a more
        # recently opened session. Closing the latter reveals the former.
        viewers = [view for view in self.query("#watch-browser, #youtube-view")
                   if view.viewing and view.viewing.data]
        newest = max(viewers, key=lambda view: view.viewing.started, default=browser)
        self.playing = viewing_indicator(newest.viewing, newest.show_progress)

    def __init__(self):
        super().__init__()
        from .desktop import frozen
        self.show_welcome = self.show_welcome and frozen()
        self.handles = weakref.WeakKeyDictionary()
        self.serial = count(1)
        self.actions = {}
        self.banner = ""
        self.problem = None
        self.warning = False
        self.expiry = 0
        self.visible_panel = True
        self.queue_plot = None
        self.removing_jobs = set()
        self.row_events = {}
        self.plot_key = None
        self.picker = None
        self.pick_event = threading.Event()
        self.pick_lock = threading.Lock()
        self.picked_path = None
        self.prewarmed = False
        self.dropped_local = set()
        self.pending_setup_step = None

    def notify(self, message, *, title="", severity="information", timeout=5, **kwargs):
        self.banner = redacted((title + "  " if title else "") + str(message))
        self.problem = explain(self.banner) if severity == "error" else None
        self.warning = severity != "information"
        self.expiry = time.monotonic() + min(timeout or 5, 2.2 if len(self.banner) <= 65 else 5)

    def handle(self, widget):
        if widget not in self.handles:
            self.handles[widget] = str(next(self.serial))
        return self.handles[widget]

    def choose_path(self, kind, initial):
        # Called by Flow's existing picker workers, never on the UI thread.
        if threading.current_thread() is threading.main_thread() or not self.pick_lock.acquire(False):
            return None
        try:
            self.pick_event.clear()
            self.picked_path = None
            self.picker = dict(id=str(next(self.serial)), kind=kind, path=initial)
            return self.picked_path if self.pick_event.wait(600) else None
        finally:
            self.picker = None
            self.pick_lock.release()

    def draft_warning(self):
        self.notify("Up to 100 lines and 32 KB per batch." if i18n.LANGUAGE == "en" else
                    "За один раз можно добавить до 100 строк и 32 КБ текста.", severity="warning")

    def attach_sources(self, paths, *, torrents_only=False):
        if isinstance(paths, list) and len(paths) > 100:
            self.draft_warning()
            return True
        if (not isinstance(paths, list) or not paths
                or any(not isinstance(p, str) or not Path(p).is_absolute() or p.strip() != p
                       or len(p.splitlines()) != 1 or "\0" in p for p in paths)):
            return False
        torrent = [p.lower().endswith(".torrent") for p in paths]
        if (torrents_only or any(torrent)) and not all(torrent):
            self.notify("Select .torrent files separately." if i18n.LANGUAGE == "en" else
                        "Добавьте .torrent отдельно от обычных файлов.", severity="warning")
            return True
        draft = self.query_one("#sources", TextArea)
        if all(torrent):
            existing = [s for s in draft.text.splitlines() if s.startswith("magnet:?")
                        or (s.startswith("/") and s.lower().endswith(".torrent"))]
            paths = list(dict.fromkeys(existing + paths))
        value = "\n".join(paths)
        if not bounded_draft(value):
            self.draft_warning()
            return True
        self.workers.cancel_group(self, "audio-tracks")
        self.query_one("#delete-original", Checkbox).value = False
        self.query_one("#source-kind", Select).value = "torrent" if all(torrent) else "upload"
        self.dropped_local = set() if all(torrent) else set(paths)
        draft.load_text(value)
        return True

    def note_row_event(self, table, key, jid):
        # Several revisions may be sent before the native side accepts a
        # post-dialog page. Keep the ID briefly, never the underlying record.
        self.row_events[table, key, jid] = time.monotonic() + 1

    def track_queue_changes(self, previous, jobs):
        # display_group may keep a completed sibling or drop the entire batch.
        # Use the worker's actual state, never progress or the row position.
        completed = ("done", "seeding")
        for jid, row in previous.items():
            state = jobs.get(jid, {}).get("state")
            if state in completed and row["state"] not in completed:
                self.note_row_event("jobs", "finishedIDs", jid)
            elif state == "cancelled" and jid in self.removing_jobs:
                self.note_row_event("jobs", "removedIDs", jid)
            if state in (None, "done", "cancelled"):
                self.removing_jobs.discard(jid)

    def selected_chart(self, jid, state):
        # None follows the active phase, 0 is an explicit all-time choice,
        # and -1 keeps the chart folded even while new samples arrive.
        if self.queue_plot is None:
            if state not in PLOT_PHASES:
                return {}
            self.queue_plot = (jid, None)
        _, period = self.queue_plot
        if period == -1:
            return {}
        key = (jid, state, period, int(time.monotonic()))
        if self.plot_key != key:
            self.plot_data = queue_chart(jid, period)
            self.plot_key = key
        return self.plot_data | {"automatic": period is None}

    def controls(self, widget, depth=0):
        name = widget.id or ""
        if (name in SKIP or "cache-hint" in widget.classes or (not widget.display and name != "prefs-picker")
                or type(widget).__name__ == "CollapsibleTitle"):
            return
        uid = self.handle(widget)
        base = dict(id=uid, key=name, depth=depth, disabled=widget.is_disabled)
        if name.startswith("torrent-") and name.endswith("-rows"):
            readings = getattr(self.screen, "menu_torrent", {}).get(name.removesuffix("-rows"), [])
            yield base | dict(kind="torrent-stats", rows=[[label, quantity(value)] for label, value in readings])
            return
        if name == "detail-events":
            yield base | dict(kind="timeline", rows=getattr(self.screen, "menu_events", []))
            return
        if name == "tp-name":
            yield base | dict(kind="heading", text=self.screen.info.get("name") or i18n.translate("Торрент"))
            return
        if name == "tp-folder":
            yield base | dict(kind="note", text=destination_label(self.screen.destination))
            return
        if name == "cloud-source-name":
            if self.cloud_source:
                yield base | dict(kind="source", text=self.cloud_source[1]["Name"],
                                  style="folder" if self.cloud_source[1].get("IsDir") else "file")
            return
        if name == "formats":
            # Use the existing editor instead of the raw codec listing.
            if self.versions_available():
                yield base | dict(kind="versions-shortcut")
            return
        if name == "select-missing" and (len(self.results) < 2 or not any(
                r["state"] in ("present", "uncertain", "corrupt") for r in self.results)):
            return
        if name == "suggest-folder":
            if self.preparing or not self.results:
                return
            try:
                current, proposal, matched = self.folder_proposal()
            except (FlowError, ValueError):
                return
            if matched or not proposal or proposal == current:
                return
        opts = None
        if name == "yt-poster":
            yield base | dict(kind="text", text=words(widget.content),
                              facts=dict(cover=self.query_one("#youtube-view").cover))
            return
        if name == "yt-video":
            view = self.query_one("#youtube-view")
            media = youtube_media(view)
            if not media:
                return
            self.actions[uid] = widget, None
            if not view.entry["Size"]:
                view.entry["Size"] = view.warmup.total_size()
            yield base | dict(kind="text", media=[media_info(view, view.entry, inline=True)],
                              facts=dict(videoID=media.video_id, frameSource="youtube", cover=view.cover,
                                         frameScreen=youtube_frame_screen(self, self.screen, media)))
            return
        if name == "watch-playback":
            if self.screen.session:
                self.actions[uid] = widget, (self.screen.session.key,)
            yield base | playback_field(self.screen, widget.query_one(PlaybackGraph))
            return
        if isinstance(widget, Collapsible):
            data = dict(kind="fold", text=words(widget.title), on=not widget.collapsed)
        elif isinstance(widget, Button):
            label = words(widget.label).replace("██████", "").strip()
            en = i18n.LANGUAGE == "en"
            if name == "cloud-source-picker":
                label = "Browse Google Drive…" if en else "Открыть Google Диск…"
            elif name == "native-file" and self.query_one("#source-kind", Select).value == "torrent":
                label = "Add .torrent…" if en else "Добавить .torrent…"
            elif name == "enqueue" and label == i18n.translate("Выбрать файлы торрента"):
                label = "Choose files" if en else "Выбрать файлы"
            elif name == "enqueue" and self.results and sum(r["selected"] for r in self.results):
                count = sum(r["selected"] for r in self.results)
                if label == i18n.translate("Скачать выбранное ({})").format(count):
                    label = f"Download ({count})" if en else f"Скачать ({count})"
            elif name == "analyze" and self.results:
                label = "Refresh" if en else "Обновить"
            elif name == "select-missing":
                label = "Select missing files" if en else "Выбрать недостающие"
            elif name == "destination-cloud-open":
                label = "Browse cloud folders…" if en else "Выбрать папку в облаке…"
            data = dict(kind="button", text=label, style=widget.variant)
        elif isinstance(widget, (Checkbox, Switch)):
            label = words(getattr(widget, "label", ""))
            data = dict(kind="toggle", text=label, on=widget.value)
        elif isinstance(widget, Select):
            opts = [(words(label), val) for label, val in widget._options if val != Select.BLANK]
            if name == "yt-file-skip" and opts:
                player = self.query_one("#yt-skip", Select)
                label = next(words(label) for label, val in player._options if val == player.value)
                opts[0] = (label + (" · Player" if i18n.LANGUAGE == "en" else " · Плеер"), "player")
            if name == "detail-phase" and self.query_one("#tabs").active == "history":
                opts = [(label, val) for label, val in opts if val in self.screen.recorded_phases]
                if len(opts) < 2:
                    return
            selected = next((i for i, (_, val) in enumerate(opts) if val == widget.value), -1)
            data = dict(kind="select", text=words(widget.prompt), options=[x[0] for x in opts], index=selected)
        elif isinstance(widget, (TextArea, Input)):
            data = dict(kind="input", text=words(getattr(widget, "placeholder", "")),
                        value=widget.text if isinstance(widget, TextArea) else widget.value)
            if name == "watch-link":
                data["value"] = ""
            if name == "sources" and self.dropped_local:
                data["options"] = [p for p in widget.text.splitlines() if p in self.dropped_local]
        elif isinstance(widget, (DataTable, ListView)):
            content = rows(widget)
            active = widget.index if isinstance(widget, ListView) else widget.cursor_row
            opts = [k for k, _ in content]
            data = dict(kind="table", rows=[cells for _, cells in content], index=active)
            if name == "history-table":
                data["rowIDs"] = opts
            if name in ("jobs", "history-table"):
                for table, key, jid in self.row_events:
                    if table == name:
                        data.setdefault(key, []).append(jid)
            if name == "jobs":
                data["transfers"] = [widget.menu_progress[jid] for jid in opts]
                selected = opts[active] if 0 <= active < len(opts) else None
                if self.queue_plot and self.queue_plot[0] != selected:
                    self.queue_plot = None
                if selected is not None:
                    data.update(self.selected_chart(selected, widget.menu_progress[selected]["state"]))
        elif isinstance(widget, (HistoryGraph, PlaybackGraph)):
            data = chart(widget)
            if isinstance(widget, HistoryGraph) and widget.window:
                data["span"] = widget.window["last"] - widget.window["first"]
                if self.query_one("#tabs").active == "history":
                    data["viewport"] = history_viewport(widget)
            if not data:
                return
        elif isinstance(widget, ProgressBar):
            data = dict(kind="progress", progress=widget.percentage)
        elif isinstance(widget, QueueTotals):
            if not widget.totals:
                return
            data = dict(kind="total", summary=queue_summary(widget.totals))
        elif isinstance(widget, Markdown):
            page = self.query_one(HelpView).page
            data = dict(kind="manual", text=i18n.help_path("help-brief" if page == "brief" else "help").read_text(encoding="utf-8"))
        elif isinstance(widget, Static):
            if "prefs-title" in widget.classes:
                if widget.parent.id == "page-space":
                    yield base | dict(key="capacity", kind="capacity", rows=free_space(self.capacity_info))
                return  # The native header already shows the current category.
            if "layout-title" in widget.classes:
                return
            value = text(widget)
            if not value:
                return
            if "variant-label" in widget.classes:
                key = widget.parent.query_one(Checkbox).id.removeprefix("variant-dest-")
                yield base | dict(key=key, kind="version", text=value)
                return
            if name == "analysis-status" and self.results and not self.preparing and value.startswith(
                    ("Выбрано ", "Найдено ", "Selected ", "Found ")):
                value = (f"Selected {sum(r['selected'] for r in self.results)} of {len(self.results)}"
                         if i18n.LANGUAGE == "en" else
                         f"Выбрано {sum(r['selected'] for r in self.results)} из {len(self.results)}")
            if name == "analysis-status" and value in {
                i18n.translate("Всё готово к запуску. Проверьте папку и нажмите «Скачать выбранное»."),
                i18n.translate("Нажмите «Начать загрузку». Для плейлиста откроется выбор серий."),
                i18n.translate("Проверьте папку назначения перед передачей."),
                i18n.translate("Файл или папка с Google Диска → Mac или подключённый диск."),
                i18n.translate("Перед скачиванием выберите нужные файлы."),
            }:
                return
            if name == "detail-chart-note":
                return
            if "prefs-intro" in widget.classes and widget.parent.id not in {"page-look", "page-space", "page-updates", "page-skip", "page-torrents", "page-strips"}:
                return
            if "pref-label" in widget.classes and widget.parent.query("#setting-cookie_file"):
                return
            if "prefs-intro" in widget.classes and widget.parent.id == "page-look":
                value = ("Themes change the menu accent. The background follows macOS."
                         if i18n.LANGUAGE == "en" else "В меню меняется цвет акцента. Фон следует оформлению macOS.")
            if name == "setup-manual" or value.startswith("{"):
                value = redacted(value)
            style = ("heading" if "section" in widget.classes else "note" if "muted" in widget.classes
                     else "label" if "pref-label" in widget.classes else "text")
            if "prefs-intro" in widget.classes or name in {"setup-consent", "layout-caption"}:
                style = "note"
            data = dict(kind=style, text=value)
        else:
            for child in widget.children:
                yield from self.controls(child, depth)
            return
        if name.startswith("palette-") and name[8:] in PALETTES:
            palette = PALETTES[name[8:]]
            data.update(text=palette.label, on="chosen" in widget.classes, palette=menu_theme(name[8:]))
        if name.startswith("cache-") and widget.parent.id == "cache-panel":
            if facts := widget.parent.menu_info.get(name):
                data["facts"] = facts
        if name == "preview-info":
            data["rows"] = [re.split(r"  +", line, maxsplit=1) for line in data["text"].splitlines()]
        if name == "watch-refresh":
            browser = self.query_one("#watch-browser")
            root = browser.root or ""
            folder = Path(root if browser.local else root.partition(":")[2]).name
            data["facts"] = dict(mode=browser.source_mode, downloads=Path(download_root()).name,
                                 root=folder or ("/" if browser.local else ""), folder=browser.folder)
            if browser.source_mode == "shared":
                data["facts"].update(root=browser.shared_title, folder=browser.shared_folder)
        if name == "watch-files":
            browser = widget.parent
            if len(browser.shown) == len(opts):
                data["media"] = [media_info(browser, entry) for entry in browser.shown]
        if name in {"watch-item", "watch-download-path"}:
            data["media"] = [media_info(self.screen.browser, self.screen.entry)]
            if name == "watch-item" and (source := frame_source(self.screen)):
                data["facts"] = dict(frameSource=source)
                if source == "youtube":
                    media = youtube_media(self.screen.browser, sheet=self.screen)
                    data["facts"].update(videoID=media.video_id, frameScreen=youtube_frame_screen(self, self.screen, media))
                elif source != "shared" and strip_available(self.screen):
                    data["facts"]["strip"] = "1"
            if name == "watch-item" and self.screen.other_root:
                data["media"][0].update(position="", fraction=None)
        if name == "watch-status":
            browser = widget.parent
            if browser.loaded and text(widget) == getattr(browser, "rendered_summary", None):
                total = browser.totals or {}
                if total.get("state") == "ready":
                    data["facts"] = dict(count=str(len(browser.shown)), total=str(len(browser.entries)),
                                         mode=browser.source_mode,
                                         size=("≥ " if total.get("unknown") else "") + quantity(pretty_bytes(total["bytes"])))
        if name == "skip-options":
            from .skip import MODES
            data["facts"] = {"mode": MODES[self.query_one("#skip-mode", Select).value]}
        if name.startswith("yt-recent-"):
            row = self.query_one("#youtube-view").history_rows[int(name[10:])]
            data["facts"] = dict(videoID=row["id"], cover=row.get("cover", ""),
                                 time=video_clock(row["at"]) + " / " + video_clock(row["duration"]))
            data["progress"] = 1.0 if row.get("completed") else row["at"] / row["duration"]
        if name in ("skip-summary", "skip-report", "yt-summary"):
            data.update(widget.native())
        if name == "save-heading":
            data["facts"] = download_facts(self)
        if name in ("setup-youtube-result", "youtube-check-result") and widget.check_state:
            data["facts"] = dict(checkState=widget.check_state, checkStage=widget.check_stage)
        if name == "analysis-status" and self.analysis_problem and value == self.analysis_problem["title"]:
            data["facts"] = self.analysis_problem
        if name == "yt-note" and (problem := self.query_one("#youtube-view").problem):
            data["facts"] = problem
        if name == "detail-status" and hasattr(self.screen, "menu_facts"):
            info = self.screen.menu_facts.copy()
            for label in ("average", "peak", "amount"):
                info[label] = quantity(info[label])
            for label in ("elapsed", "eta"):
                info[label] = re.sub(r"(?<=[дчмhdm])(?=\d)", " ", info[label])
            data.update(facts=info, progress=self.screen.menu_fraction)
        if name == "detail-current-speed" and not data["text"].endswith("—"):
            data["text"] = quantity(data["text"])
        if name == "install-progress" and getattr(self.screen, "installing", False) and not self.screen.waiting:
            data["progress"] = self.screen.menu_fraction
            if self.screen.downloading:
                data["facts"] = {"stage": "download"}
        if name == "setup-live":
            from .setup_view import package_title
            wizard = self.screen
            def status(key):
                if key == wizard.installing:
                    return "active"
                if key not in wizard.install_results:
                    return "pending"
                return "ok" if wizard.install_results[key] else "failed"

            data.update(rows=[[package_title(key), status(key)] for key in wizard.install_plan],
                        progress=getattr(wizard, "install_fraction", None))
        if name == "setup-ready":
            data["text"] = re.sub(r" +· +", " · ", data["text"]).replace("✓  ", "✓ ")
            if all(self.screen.tools.get(key) == "ok" for key in ("brew", *PACKAGES)):
                total = len(PACKAGES)
                data["text"] = (f"Homebrew ready · {total} of {total} installed" if i18n.LANGUAGE == "en"
                                else f"Homebrew готов · Установлено {total} из {total}")
        if name == "setup-step":
            data.update(index=self.screen.step, options=list(self.screen.steps))
        if name.startswith(("pkg-", "state-", "need-")):
            from .setup_view import package_title
            key = name.split("-", 1)[1]
            if key in PACKAGES:
                data["facts"] = dict(task=PACKAGES[key][0], tool=package_title(key),
                                     state=self.screen.tools.get(key, ""))
        self.actions[uid] = widget, opts
        yield base | data
        if isinstance(widget, Collapsible) and not widget.collapsed:
            for child in widget.children:
                yield from self.controls(child, depth+1)

    def loading(self, tab, modal):
        workers = {worker.name for worker in self.workers if worker.is_running}
        if modal:
            if type(self.screen).__name__ in {"CloudSourcePicker", "Browser"} and "load" in workers:
                return "folder"
            if "load_clouds" in workers or "measure" in workers:
                return "info"
            if getattr(self.screen, "monitoring", False) and not self.screen.playback:
                return "player"
        elif tab == "library":
            if self.query_one("#watch-browser").loading_folder:
                return "folder"
        elif tab == "youtube":
            view = self.query_one("#youtube-view")
            if view.opening:
                return "player"
            if view.saving:
                return "saving"
            if view.resolving:
                return "youtube"
        elif tab == "new":
            if self.preparing or self.cloud_adding:
                return "analysis"
            if "load_audio_tracks" in workers:
                return "audio"
            if self.results and "load_sizes" in workers:
                return "size"
            if "native_cloud_source" in workers:
                return "info"
        return ""

    def view(self):
        tab = self.query_one("#tabs", TabbedContent).active or "new"
        now = time.monotonic()
        visible_table = {"queue": "jobs", "history": "history-table"}.get(tab)
        self.row_events = {event: until for event, until in self.row_events.items()
                           if until > now and event[0] == visible_table}
        modal = len(self.screen_stack) > 1
        root = self.screen if modal else self.query_one("#" + tab)
        self.actions = {}
        fields = list(self.controls(root))
        screen = self.handle(root)
        if tab == "settings" and not modal:
            preferences = root.query_one(Preferences)
            section = preferences.page
            # Give each category its own scroll position and measurement. A delayed
            # Save or Choose from the previous screen must not target the next one.
            screen += "." + section
            compact = []
            for f in fields:
                if f["key"] in {"prefs-language", "setup-open"} and section != "look":
                    self.actions.pop(f["id"], None)
                    continue
                if f["key"] == "prefs-picker":
                    f["facts"] = {"section": section}
                key = f["key"].removeprefix("setting-")
                if key in SPACE and f["value"] == displayed(key, preferences.original[key]):
                    # Format only untouched values. Saving a different field must
                    # never round the actual byte limit or rewrite a partial edit.
                    amount = f'{float(f["value"]):.3f}'.rstrip("0").rstrip(".")
                    f["value"] = amount.replace(".", ",") if i18n.LANGUAGE == "ru" else amount
                if compact and compact[-1]["kind"] == "label" and f["key"].startswith("setting-"):
                    f["facts"] = dict(preference=compact.pop()["text"])
                compact.append(f)
            fields = compact
        target = []
        choices = []
        if tab == "library" and not modal:
            browser = self.query_one("#watch-browser")
            choices.append((browser.root, browser.folder, browser.generation))
        if tab == "youtube" and not modal:
            # Two videos may have identical option lists. Reject an old seek,
            # quality selection or launch after a different link is inspected.
            media = youtube_media(self.query_one("#youtube-view"))
            video = self.handle(media) if media else None
            choices.append(("youtube", video))
            target.append(("youtube", video))
            pane = self.query_one("#youtube-view")
            target.append(("recent", pane.history_page, tuple(row["id"] for row in pane.history_rows)))
        for uid, (widget, keys) in self.actions.items():
            if widget.id == "cache-chart":
                choices.append((uid, widget.parent.generation))
            if widget.id == "strip-folder-list":
                choices.append((uid, widget.value))
            if keys is not None:
                choices.append((uid, keys))
            if widget.id in SELECTED and keys and widget.cursor_row < len(keys):
                target.append((uid, keys[widget.cursor_row]))
        if choices != getattr(self, "_choices", None):
            self._choices = choices
            self.choice_revision = str(next(self.serial))
        # The view identity changes when a dialog opens or the selected item
        # changes. A late click must never act on the new selection.
        signature = (screen, getattr(root, "step", None), target)
        if signature != getattr(self, "_view_signature", None):
            self._view_signature = signature
            self.revision = str(next(self.serial))
        return dict(page=tab, modal=type(root).__name__ if modal else "", screen=screen,
                    revision=self.revision, choices=self.choice_revision, fields=fields, picker=self.picker,
                    notice=self.banner if time.monotonic() < self.expiry else "", warning=self.warning, problem=self.problem,
                    loading=self.loading(tab, modal), theme=menu_theme(self.theme))

    def youtube_target(self, request):
        # Re-check the visible error, including non-selected queue cards. Never
        # accept a URL from the menu or from a downloader error message.
        operation, _, video = request["id"].partition(":")
        if operation not in {"youtube-login", "youtube-challenge", "youtube-folder"} or not video:
            return None
        view = self.view()
        if (view["modal"] or request.get("screen") != view["screen"]
                or request.get("revision") != view["revision"]):
            return None
        for field in view["fields"]:
            if field["key"] in ("analysis-status", "yt-note"):
                problems = [field.get("facts")]
            elif field["key"] == "jobs":
                problems = [row.get("problem") for row in field.get("transfers", [])]
            else:
                continue
            for problem in problems:
                if not problem or problem.get("youtubeID") != video:
                    continue
                if operation == "youtube-folder":
                    if problem.get("recovery") == "chrome-folder":
                        return {"folder": True}
                    continue
                if not problem.get("chromeAction"):
                    continue
                if operation == "youtube-login":
                    return {}
                if (problem.get("recovery") == "challenge" and problem.get("browser") != "Safari"
                        and problem["chromeAction"] == "signin"):
                    return {"video_id": video}
        return None

    def apply(self, request):
        op = request.get("op")
        if op in {"edit", "choose", "press", "drop", "tab", "inspect-one", "dismiss-error"} and self.problem:
            self.problem = None
            self.banner = ""
        if op == "dismiss-error":
            return True
        if op == "visible":
            self.visible_panel = bool(request.get("value"))
            if not self.visible_panel:
                self.cancel_add_preview()
                self.workers.cancel_group(self, "audio-tracks")
            if self.visible_panel:
                if self.prewarmed:
                    self.prewarmed = False
                    self.storage_refresh()
                    self.call_after_refresh(self.offer_youtube_setup)
                self.refresh_queue()
                self.row_events.clear()  # Do not replay transitions from a hidden panel.
                self.query_one("#watch-browser").refresh_positions(include_picker=True)
                if getattr(self.screen, "monitoring", False):
                    session = getattr(self.screen, "session", None)
                    if session and session.data:
                        self.screen.show_playback(session.data)
                    self.screen.refresh_playback()
            return True
        if op == "picked":
            if self.picker and request.get("id") == self.picker["id"]:
                if self.picker["kind"] == "cookies":
                    self.picker = None
                    path = request.get("value")
                    if not path:
                        return True
                    if (not isinstance(path, str) or not Path(path).is_absolute()
                            or not bounded_draft(path) or len(path.splitlines()) != 1):
                        return False
                    self.query_one("#setting-cookie_file", Input).value = path
                    return True
                if self.picker.get("batch"):
                    self.picker = None
                    paths = request.get("value")
                    if paths in (None, "", []):
                        return True
                    if len(self.screen_stack) != 1 or self.query_one("#tabs").active != "new":
                        return False
                    return self.attach_sources(paths if isinstance(paths, list) else [paths], torrents_only=True)
                self.picked_path = request.get("value")
                self.picker = None
                self.pick_event.set()
                return True
            return False
        if not self.visible_panel or self.picker:
            return False
        if op == "return-viewing":
            key = request.get("value")
            return (len(self.screen_stack) == 1 and self.playing is not None and self.playing["id"] == key
                    and any(view.return_to_viewing(key) for view in self.query("#watch-browser, #youtube-view")))
        if op == "draft-limit":
            self.draft_warning()
            return True
        if op == "drop-error":
            self.notify("Could not read the selection. Choose up to 100 local files." if i18n.LANGUAGE == "en"
                        else "Не удалось прочитать выбор. Добавьте до 100 локальных файлов.", severity="warning")
            return True
        if op == "drop":
            if (len(self.screen_stack) != 1 or self.query_one("#tabs").active != "new"
                    or request.get("screen") != self.view()["screen"] or self.cloud_adding):
                return False
            return self.attach_sources(request.get("value"))
        if op == "tab":
            page = request.get("value")
            youtube = None
            if page == "settings" and str(request.get("id")).startswith("youtube-"):
                youtube = self.youtube_target(request)
                if youtube is None:
                    return False
            if page == "new" and (type(self.screen).__name__ == "YouTubeSetup"
                                  or self.show_welcome and type(self.screen).__name__ == "QuickSetup"):
                return True  # Initial native routing must not dismiss the first-run wizard.
            if page == "settings" and type(self.screen).__name__ == "WatchActions":
                # The native playback editor is also reachable before launch.
                # A change of category must unwind just this movie sheet.
                if request.get("screen") != self.handle(self.screen):
                    return False
                self.screen.dismiss()
            if len(self.screen_stack) > 1 or page not in TABS:
                return False
            if page != "new":
                self.workers.cancel_group(self, "audio-tracks")
            self.query_one("#tabs", TabbedContent).active = page
            if page == "settings" and request.get("id") == "release":
                from .update_view import InstallDialog
                from .updates import cached_tag
                self.query_one(Preferences).go("updates")
                tag = cached_tag(Database())
                if tag and not self.preparing and not self.cloud_adding:
                    self.push_screen(InstallDialog(tag, start=True))
            elif youtube is not None:
                prefs = self.query_one(Preferences)
                prefs.go("tools")
                if youtube.get("folder"):
                    prefs.allow_chrome_folder()
                else:
                    prefs.open_youtube(**youtube)
            elif page == "settings" and request.get("id") in GROUPS:
                self.query_one(Preferences).go(request["id"])
            self.banner = ""
            return True
        uid = request.get("id")
        before = self.actions.get(uid)
        if not before:
            return False
        current = self.view()
        if not self.actions.get(uid) or request.get("screen") != current["screen"]:
            return False
        widget, options = self.actions[uid]
        if widget.is_disabled or not widget.is_attached:
            return False
        value = request.get("value")
        if widget.id in {"watch-strip", "strip-stop"} and request.get("choices") != current["choices"]:
            return False
        if (widget.id or "").startswith("cache-") and request.get("choices") != current["choices"]:
            return False
        if widget.id in {"yt-parallel", "yt-sync"} and request.get("revision") != current["revision"]:
            return False
        if op == "youtube-position" and widget.id == "yt-video":
            if (current["modal"] or current["page"] != "youtube" or request.get("revision") != current["revision"]
                    or type(value) not in (int, float)):
                return False
            view = self.query_one("#youtube-view")
            media = youtube_media(view)
            if not media or not 0 <= value < min(media.duration, 7 * 86400):
                return False
            view.choose_time(value)
        elif op == "watch-source" and widget.id == "watch-refresh":
            browser = self.query_one("#watch-browser")
            if (current["page"] != "library" or current["modal"] or browser.opening
                    or value not in ("drive", "downloads", "custom", "shared") or current["choices"] != request.get("choices")):
                return False
            browser.select_source(value)
        elif op == "watch-link-open" and widget.id == "watch-link-open":
            if (current["modal"] != "WatchLink" or current["page"] != "library"
                    or not isinstance(value, str) or len(value) > 8192 or not value.strip()):
                return False
            self.screen.submit(value.strip())
        elif op == "cookies-picker" and widget.id == "setting-cookie_file":
            self.picker = dict(id=str(next(self.serial)), kind="cookies", path="")
        elif op == "inspect-one" and widget.id == "sources":
            if (type(value) is not dict or type(value.get("index")) is not int or self.preparing
                    or value.get("draft") != widget.text or self.cloud_adding):
                return False
            self.analyze_sources(only=value["index"])
        elif op == "playback-plot":
            session = getattr(self.screen, "session", None)
            if (widget.id != "watch-playback" or not session or before[1] != (session.key,)
                    or request.get("choices") != current["choices"] or type(value) is not int
                    or value not in (0, 60, 600, 3600) or (value > 60 and value > session.trace.span)):
                return False
            session.trace.period = value
        elif op == "queue-plot":
            if (widget.id != "jobs" or request.get("revision") != current["revision"]
                    or not options or not 0 <= widget.cursor_row < len(options)
                    or type(value) is not int or value not in (-2, -1, 60, 600, 3600, 0)):
                return False
            self.queue_plot = (options[widget.cursor_row], None if value == -2 else value)
            self.plot_key = None
        elif op == "history-graph":
            if (current["page"] != "history" or current["modal"] != "Details"
                    or not isinstance(widget, HistoryGraph) or request.get("revision") != current["revision"]):
                return False
            return inspect_history(self.screen, widget, value)
        elif op == "edit" and isinstance(value, str):
            if widget.id == "watch-link":
                return False
            if isinstance(widget, TextArea):
                if widget.id == "sources" and not bounded_draft(value):
                    self.draft_warning()
                    return True
                if widget.id == "sources" and widget.text != value:
                    self.workers.cancel_group(self, "audio-tracks")
                    self.dropped_local.intersection_update(value.splitlines())
                widget.text = value
            elif isinstance(widget, Input):
                if widget.id == "yt-source" and (len(value) > 8192 or not bounded_draft(value)
                                                 or len(value.splitlines()) > 1):
                    return False
                widget.value = value
            else:
                return False
        elif op == "choose" and type(value) is int and options and 0 <= value < len(options):
            if options != before[1] or request.get("choices") != current["choices"]:
                return False
            if isinstance(widget, Select):
                if widget.id == "source-kind":
                    self.workers.cancel_group(self, "audio-tracks")
                    # TextArea.Changed for the previous edit may still be queued.
                    # The newer explicit choice wins until the draft changes.
                    self.explicit_source = self.query_one("#sources", TextArea).text
                widget.value = options[value][1]
            elif isinstance(widget, DataTable):
                if widget.id == "watch-files" and current["loading"] == "folder":
                    return False
                if widget.id == "jobs" and request.get("job", options[value]) != options[value]:
                    return False
                widget.move_cursor(row=value)
                if widget.id == "jobs":
                    self.refresh_job_summary()
                if widget.id in ("analysis", "tp-files", "watch-files"):
                    widget.action_select_cursor()
            elif isinstance(widget, ListView):
                widget.index = value
                widget.action_select_cursor()
            else:
                return False
        elif op == "check" and isinstance(widget, (Checkbox, Switch, Collapsible)) and type(value) is bool:
            if isinstance(widget, Collapsible):
                widget.collapsed = not value
            else:
                if ((widget.id or "").startswith(("variant-dest-", "variant-local-")) and widget.value and not value
                        and sum(box.value for box in self.query(".variant-row Checkbox")) == 1):
                    return False
                widget.value = value
        elif op == "press" and isinstance(widget, Button) and request.get("revision") == current["revision"]:
            if widget.id == "forget" and current["page"] == "history" and not current["modal"]:
                # Capture the selected row before another click can change it.
                table = self.query_one("#history-table", DataTable)
                if not table.row_count:
                    return False
                jid = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
                if request.get("job", jid) != jid:
                    return False
                self.confirm_forget(jid)
                return True
            if widget.id in ("play-iina", "play-web") and value not in (None, ""):
                if current["modal"] != "WatchActions" or self.screen.monitoring or self.screen.browser.opening:
                    return False
                duration = (self.screen.entry.get("Info") or {}).get("duration", 0)
                if type(value) not in (int, float) or not 0 <= value < min(duration, 7 * 86400):
                    return False
                self.screen.launch(widget.id == 'play-web', start_at=value)
                return True
            if (current["page"] == "queue" and not current["modal"] and widget.id in
                    {"pause", "resume", "queue-later", "remove", "cancel", "up", "details"}):
                # Button.press posts an asynchronous event. Capture and dispatch
                # now so a subsequent click cannot redirect it to another row.
                jobs = self.query_one("#jobs", DataTable)
                if not jobs.row_count:
                    return False
                try:
                    job = self.selected_job()
                    if not job or request.get("job", job["id"]) != job["id"]:
                        return False
                    if jobs.menu_progress.get(job["id"], {}).get("state") != job["state"]:
                        self.refresh_queue()
                        return False
                    self.job_action(widget.id, job)
                except Exception as exc:
                    self.notify(str(exc), severity="error", timeout=8)
                return True
            if widget.id == "native-file" and self.query_one("#source-kind", Select).value == "torrent":
                self.picker = dict(id=str(next(self.serial)), kind="torrent", path="", batch=True)
                return True
            # Button.press queues its event. Two presses can arrive before
            # the first one moves the setup screen and changes its revision.
            if widget.id in {"setup-next", "setup-back"}:
                if self.pending_setup_step == current["revision"]:
                    return False
                # The last step can fail validation and must stay retryable.
                if widget.id == "setup-back" or self.screen.step < len(self.screen.steps) - 1:
                    self.pending_setup_step = current["revision"]
            widget.press()
        else:
            return False
        return True

    def refresh_queue(self):
        if self.visible_panel:
            super().refresh_queue()
            for button in self.query("#setup-open"):
                if button.display and Database().setting("setup_done"):
                    button.display = False


async def serve(app, stream, send):
    frames = FrameRequests(app, send)
    serial = 0
    last = None
    last_playing = None
    next_view = 0
    interactive_until = 0
    try:
        while app.is_running:
            try:
                tick = .075 if time.monotonic() < interactive_until else .25
                raw = await asyncio.wait_for(stream.readline(), timeout=tick if app.visible_panel or last_playing else 1)
            except asyncio.TimeoutError:
                pass
            else:
                if not raw:
                    break
                request = json.loads(raw)
                if request.get("op") == "watch-frame":
                    await frames.submit(request)
                    # Scrubbing a prepared strip can send 60 requests/s. Avoid
                    # rebuilding the whole form for every individual thumbnail.
                    if frames.visible() and time.monotonic() < next_view:
                        continue
                else:
                    serial = request["seq"]
                    if not app.apply(request):
                        app.notify("Please try again." if i18n.LANGUAGE == "en" else "Экран изменился. Повторите действие.",
                                   severity="warning")
                    # Allow the controller to handle the event (including a modal
                    # or a tab change) before acknowledging a native edit.
                    interactive_until = time.monotonic() + .5
                    await asyncio.sleep(.012 if request.get("op") in ("press", "choose", "check", "drop") else 0)
            if frames.screen is not None and not frames.visible():
                await frames.stop()
            # This independent message cannot acknowledge a form edit or
            # change the current tab. It also works with the panel closed.
            playing = getattr(app, "playing", None)
            if playing != last_playing:
                send(dict(playing=playing))
                last_playing = playing
            # A modal joins the stack before its on_mount populates facts and
            # actions. Never replace a complete page with this partial form.
            if app.visible_panel and app.is_running and app.screen_stack and app.screen.is_mounted:
                next_view = time.monotonic() + .075
                view = app.view()
                view["seq"] = serial
                if view != last:
                    send(view)
                    last = view
    finally:
        await frames.stop()
        app.pick_event.set()
        app.exit()


async def main():
    stream = asyncio.StreamReader(limit=2**22)
    loop = asyncio.get_running_loop()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stream), sys.stdin.buffer)
    app = Workspace()
    if "--prepare" in sys.argv:
        app.visible_panel = False
        app.prewarmed = True
    dialogs.panel_picker = app.choose_path
    with os.fdopen(os.dup(1), "wb") as output:
        # The protocol is the only writer on this pipe. Library output and
        # subprocesses must not be mistaken for controller messages.
        os.dup2(2, 1)
        def emit(view):
            output.write(json.dumps(view, ensure_ascii=False, allow_nan=False).encode() + b"\n")
            output.flush()

        try:
            await app.run_async(headless=True, size=(140, 45), auto_pilot=lambda _: serve(app, stream, emit))
        finally:
            transport.close()
            dialogs.panel_picker = None


if __name__ == "__main__":
    asyncio.run(main())
