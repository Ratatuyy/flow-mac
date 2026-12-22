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

from textual.widgets import (
    Button, Checkbox, Collapsible, DataTable, Input, ListView, Markdown, ProgressBar,
    Select, Static, Switch, TabbedContent, TextArea,
)

from . import dialogs, encoding_status, i18n
from .config import pretty_bytes
from .db import Database
from .help_view import HelpView
from .history import history_window
from .history_view import HistoryGraph, clock
from .menubar import time_text
from .playback_view import PlaybackGraph
from .queue_view import QueueTotals
from .safety import redacted
from .ui import FlowApp, destination_label

TABS = ("new", "queue", "library", "history", "settings", "help")
SKIP = {"setup-logo", "prefs-nav", "edit-versions", "palette-caption", "prefs-setup-hint",
        "health", "setup-spacer", "variant-headings", "watch-open"}
SELECTED = {"jobs", "history-table", "analysis", "watch-files"}


def words(value):
    return str(getattr(value, "plain", value) or "").strip()


def text(widget):
    return words(getattr(widget, "content", ""))


def chart(widget):
    if isinstance(widget, HistoryGraph):
        window = widget.window
        if not window or not window["count"]:
            return {"kind": "note", "text": words(widget.render())}
        return recorded_chart(window, widget.phase)
    # Playback telemetry uses monotonic time, unlike SQLite history.
    points = widget.points[-120:]
    if not points:
        return {}
    return chart_data(points, points[0][0], points[-1][0], wall_offset=time.time() - time.monotonic())


def recorded_chart(window, phase):
    points = sorted({(b[f"{k}_at"], b[k]) for b in window["buckets"] for k in ("low", "high")})
    return chart_data(points, window["start"], window["plot_end"], encoding=phase == "encoding")


def chart_data(points, start, end, *, encoding=False, wall_offset=0):
    # The compact chart has a 60-unit viewport. Keep the real timestamp and
    # measured rate on each point, even for windows spanning several days.
    samples = [dict(age=60 * (1 - (at-start) / max(end-start, .001)), value=speed,
                    clock=clock(at+wall_offset, end-start >= 86400),
                    rate=encoding_status.rate_label(speed) if encoding else pretty_bytes(speed)+i18n.translate("/с"))
               for at, speed in points]
    return {"kind": "graph", "samples": samples, "text": max(samples, key=lambda s: s["value"])["rate"]}


def quantity(label):
    value = label.replace(".0 ", " ")
    return value if i18n.LANGUAGE == "en" else value.replace(".", ",")


def queue_chart(jid, period):
    """Read only the selected job's current phase. Freeze the axis when paused."""
    db = Database()
    job = db.get(jid)
    if not job:
        return {}
    phase = "encoding" if encoding_status.is_encoding(job) else job["state"]
    live = phase in {"downloading", "uploading", "processing", "encoding"}
    with db.connect() as conn:
        if not live:
            # An encoder tick can also record a generic processing sample.
            last = conn.execute("SELECT phase FROM transfer_samples WHERE job_id=? "
                                "ORDER BY at DESC, phase='encoding' DESC LIMIT 1", (jid,)).fetchone()
            phase = last[0] if last else ""
        window = history_window(conn, jid, phase, period or None, 145, live=live) if phase else None
    if not window or not window["count"]:
        return dict(period=period, style=phase, samples=[])
    data = recorded_chart(window, phase)
    for sample in data["samples"]:
        sample["rate"] = quantity(sample["rate"])
    return dict(period=period, style=phase, samples=data["samples"], text=quantity(data["text"]))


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
        return [(id(child), [text(child.query_one(Static))]) for child in widget.children]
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


class Workspace(FlowApp):
    companion = True

    def __init__(self):
        super().__init__()
        self.show_welcome = False
        self.handles = weakref.WeakKeyDictionary()
        self.serial = count(1)
        self.actions = {}
        self.banner = ""
        self.warning = False
        self.expiry = 0
        self.visible_panel = True
        self.queue_plot = None
        self.plot_key = None
        self.picker = None
        self.pick_event = threading.Event()
        self.pick_lock = threading.Lock()
        self.picked_path = None

    def notify(self, message, *, title="", severity="information", timeout=5, **kwargs):
        self.banner = redacted((title + "  " if title else "") + str(message))
        self.warning = severity != "information"
        self.expiry = time.monotonic() + (timeout or 5)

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

    def controls(self, widget, depth=0):
        name = widget.id or ""
        if (name in SKIP or (not widget.display and name != "prefs-picker")
                or type(widget).__name__ == "CollapsibleTitle"):
            return
        uid = self.handle(widget)
        base = dict(id=uid, key=name, depth=depth, disabled=widget.is_disabled)
        opts = None
        if isinstance(widget, Collapsible):
            data = dict(kind="fold", text=words(widget.title), on=not widget.collapsed)
        elif isinstance(widget, Button):
            label = words(widget.label).replace("██████", "").strip()
            data = dict(kind="button", text=label, style=widget.variant)
        elif isinstance(widget, (Checkbox, Switch)):
            label = words(getattr(widget, "label", ""))
            data = dict(kind="toggle", text=label, on=widget.value)
        elif isinstance(widget, Select):
            opts = [(words(label), val) for label, val in widget._options if val != Select.BLANK]
            selected = next((i for i, (_, val) in enumerate(opts) if val == widget.value), -1)
            data = dict(kind="select", text=words(widget.prompt), options=[x[0] for x in opts], index=selected)
        elif isinstance(widget, (TextArea, Input)):
            data = dict(kind="input", text=words(getattr(widget, "placeholder", "")),
                        value=widget.text if isinstance(widget, TextArea) else widget.value)
        elif isinstance(widget, (DataTable, ListView)):
            content = rows(widget)
            active = widget.index if isinstance(widget, ListView) else widget.cursor_row
            opts = [k for k, _ in content]
            data = dict(kind="table", rows=[cells for _, cells in content], index=active)
            if name == "jobs" and self.queue_plot:
                jid, period = self.queue_plot
                if not (0 <= active < len(opts)) or opts[active] != jid:
                    self.queue_plot = None
                else:
                    # A view is also built on every input event. Read history
                    # at most once per refresh, never on hover or while folded.
                    key = (jid, period, int(time.monotonic()))
                    if self.plot_key != key:
                        self.plot_data = queue_chart(jid, period)
                        self.plot_key = key
                    data.update(self.plot_data)
        elif isinstance(widget, (HistoryGraph, PlaybackGraph)):
            data = chart(widget)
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
            data = dict(kind="manual", text=i18n.help_path("help-brief" if page == "brief" else "help").read_text())
        elif isinstance(widget, Static):
            if "prefs-title" in widget.classes and widget.parent.id == "page-space":
                yield base | dict(key="capacity", kind="capacity", rows=free_space(self.capacity_info))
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
                i18n.translate("Нажмите «Начать загрузку». Для плейлиста откроется выбор серий."),
                i18n.translate("Проверьте папку назначения перед передачей."),
                i18n.translate("Файл или папка с Google Диска → Mac или подключённый диск."),
                i18n.translate("Перед скачиванием выберите нужные файлы."),
            }:
                return
            if value.startswith(("Enter или пробел", "Enter or Space")):
                value = ("Click a file to include or exclude it." if i18n.LANGUAGE == "en"
                         else "Нажмите на файл, чтобы поставить или снять галочку.")
            if name == "detail-chart-note":
                value = ("Hover for a measured rate and its local time." if i18n.LANGUAGE == "en" else
                         "Наведите на график, чтобы увидеть время и скорость замера.")
            if "prefs-intro" in widget.classes and widget.parent.id == "page-look":
                value = ("Theme and layout apply to Terminal. The menu uses the system appearance."
                         if i18n.LANGUAGE == "en" else "Тема и вид меняются в терминале. В меню действует оформление macOS.")
            if name == "setup-manual" or value.startswith("{"):
                value = redacted(value)
            style = ("heading" if "section" in widget.classes else "note" if "muted" in widget.classes
                     else "label" if "pref-label" in widget.classes else "text")
            data = dict(kind=style, text=value)
        else:
            for child in widget.children:
                yield from self.controls(child, depth)
            return
        self.actions[uid] = widget, opts
        yield base | data
        if isinstance(widget, Collapsible) and not widget.collapsed:
            for child in widget.children:
                yield from self.controls(child, depth+1)

    def view(self):
        tab = self.query_one("#tabs", TabbedContent).active or "new"
        modal = len(self.screen_stack) > 1
        root = self.screen if modal else self.query_one("#" + tab)
        self.actions = {}
        fields = list(self.controls(root))
        target = []
        choices = []
        for uid, (widget, keys) in self.actions.items():
            if keys is not None:
                choices.append((uid, keys))
            if widget.id in SELECTED and keys and widget.cursor_row < len(keys):
                target.append((uid, keys[widget.cursor_row]))
        if choices != getattr(self, "_choices", None):
            self._choices = choices
            self.choice_revision = str(next(self.serial))
        # The view identity changes when a dialog opens or the selected item
        # changes. A late click must never act on the new selection.
        signature = (self.handle(root), getattr(root, "step", None), target)
        if signature != getattr(self, "_view_signature", None):
            self._view_signature = signature
            self.revision = str(next(self.serial))
        return dict(page=tab, modal=type(root).__name__ if modal else "", screen=self.handle(root),
                    revision=self.revision, choices=self.choice_revision, fields=fields, picker=self.picker,
                    notice=self.banner if time.monotonic() < self.expiry else "", warning=self.warning)

    def apply(self, request):
        op = request.get("op")
        if op == "visible":
            self.visible_panel = bool(request.get("value"))
            if self.visible_panel:
                self.refresh_queue()
            return True
        if op == "picked":
            if self.picker and request.get("id") == self.picker["id"]:
                self.picked_path = request.get("value")
                self.picker = None
                self.pick_event.set()
                return True
            return False
        if not self.visible_panel or self.picker:
            return False
        if op == "tab":
            page = request.get("value")
            if len(self.screen_stack) > 1 or page not in TABS:
                return False
            self.query_one("#tabs", TabbedContent).active = page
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
        if op == "queue-plot":
            if (widget.id != "jobs" or request.get("revision") != current["revision"]
                    or not options or not 0 <= widget.cursor_row < len(options)
                    or type(value) is not int or value not in (-1, 60, 600, 3600, 0)):
                return False
            self.queue_plot = None if value == -1 else (options[widget.cursor_row], value)
            self.plot_key = None
        elif op == "edit" and isinstance(value, str):
            if isinstance(widget, TextArea):
                widget.text = value
            elif isinstance(widget, Input):
                widget.value = value
            else:
                return False
        elif op == "choose" and type(value) is int and options and 0 <= value < len(options):
            if options != before[1] or request.get("choices") != current["choices"]:
                return False
            if isinstance(widget, Select):
                widget.value = options[value][1]
            elif isinstance(widget, DataTable):
                widget.move_cursor(row=value)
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
                widget.value = value
        elif op == "press" and isinstance(widget, Button) and request.get("revision") == current["revision"]:
            widget.press()
        else:
            return False
        return True

    def refresh_queue(self):
        if self.visible_panel:
            super().refresh_queue()


async def serve(app, stream, send):
    serial = 0
    last = None
    try:
        while app.is_running:
            try:
                raw = await asyncio.wait_for(stream.readline(), timeout=.25 if app.visible_panel else 1)
            except asyncio.TimeoutError:
                pass
            else:
                if not raw:
                    break
                request = json.loads(raw)
                serial = request["seq"]
                if not app.apply(request):
                    app.notify("Please try again." if i18n.LANGUAGE == "en" else "Экран изменился. Повторите действие.",
                               severity="warning")
                # Allow the controller to handle the event (including a modal
                # or a tab change) before acknowledging a native edit.
                await asyncio.sleep(.035)
            if app.visible_panel and app.is_running and app.screen_stack:
                view = app.view()
                view["seq"] = serial
                if view != last:
                    send(view)
                    last = view
    finally:
        app.pick_event.set()
        app.exit()


async def main():
    stream = asyncio.StreamReader(limit=2**22)
    loop = asyncio.get_running_loop()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stream), sys.stdin.buffer)
    app = Workspace()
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
