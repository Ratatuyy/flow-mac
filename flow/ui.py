from __future__ import annotations

import json
import os
import shutil
import re
import threading
import time
import uuid
import concurrent.futures
from pathlib import Path
from rich.text import Text
from textual import on, work
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Offset
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    DataTable,
    Footer,
    Input,
    Label,
    ListItem,
    ListView,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)
from . import __version__
from .catalog import analyze, audit, compare_or_wait, episode, folder_key, import_library, output_name, upload_item, video_details, size_details, suggested_folder
from .catalog import remember_analysis
from .config import config, pretty_bytes, save_config
from .db import ACTIVE, Database, STATES
from .dialogs import choose_folder, choose_file
from .safety import FlowError, destination, join, remote, safe_relative, synced, volume_identity, planned_volume, redacted, space_problem
from .source_issues import explain, temporary_failure, youtube_video_id
from .audio import selection_for
from .storage import entry_order, listing, mkdir, remotes
from .sizes import size_label, total_label, byte_progress, resolution_label, resolution_rank
from .transfer_graph import TransferGraphs
from .history import history_window
from .history_view import HistoryGraph, clock
from .queue_view import QueueTable, QueueTotals, column_layout, remaining_label
from .queue_stats import display_group, group_totals, work_elapsed, transfer_eta
from .capacity import capacity_snapshot, capacity_label
from . import encoding_status as encoding
from .watch_view import WatchBrowser
from .youtube_view import YouTubeView, single as single_youtube
from .help_view import HelpView
from .settings_view import Preferences
from .appearance import DOWNLOAD_ICON, UPLOAD_ICON, PALETTES, text_theme, wordmark
from .i18n import translate as _t, OTHER_LANGUAGE, set_language


from . import skip, skip_view


class AddPreview:
    """A single-use, in-memory read shared by a paste and the ensuing click."""

    def __init__(self, source, key):
        self.source = source
        self.key = key
        self.started = False
        self.cancel = threading.Event()
        self.ready = threading.Event()
        self.result = None
        self.error = None
        self.expires = time.monotonic() + 90

    def fetch(self, link, settings):
        try:
            if not self.cancel.is_set():
                self.result = analyze(link, cancel=self.cancel.is_set, preview=settings, remember=False)
        except FlowError as exc:
            # Don't retain tracebacks holding extractor output or repeat a
            # challenge immediately if the user clicks during the request.
            self.error = redacted(str(exc))
            self.expires = time.monotonic() + 5
        except Exception:
            # An optional read must never affect the app or hide a real error
            # from the normal foreground path.
            pass
        finally:
            self.ready.set()


class FormScroll(VerticalScroll):
    """One terminal line per wheel event, with no queued scrolling animation."""

    def scroll_to(self, x=None, y=None, **kwargs):
        # Expansion/focus can schedule an automatic animated scroll after a wheel
        # event. Keep those movements immediate as well, so no old motion resumes.
        kwargs["animate"] = False
        kwargs["immediate"] = True
        super().scroll_to(x, y, **kwargs)

    def scroll_to_region(self, region, **kwargs):
        # A deferred reveal from an expanded section must not undo a wheel event.
        explicit = kwargs.get('top') or kwargs.get('center') or kwargs.get('force')
        if time.monotonic() < getattr(self, '_manual_until', 0) and not explicit:
            return Offset()
        kwargs['animate'] = False
        return super().scroll_to_region(region, **kwargs)

    def on_key(self):
        self._manual_until = 0  # Keyboard focus/navigation may reveal its target.

    def on_mouse_scroll_down(self, event):
        if not event.ctrl and not event.shift:
            event.prevent_default()
            event.stop()
            self._manual_until = time.monotonic() + .5
            self.scroll_to(y=self.scroll_y + 1, animate=False, immediate=True)

    def on_mouse_scroll_up(self, event):
        if not event.ctrl and not event.shift:
            event.prevent_default()
            event.stop()
            self._manual_until = time.monotonic() + .5
            self.scroll_to(y=self.scroll_y - 1, animate=False, immediate=True)


def destination_label(path):
    if not path.strip():
        return _t("Выберите папку на MacBook, внешнем накопителе или в облаке.")
    if remote(path):
        name, folder = path.split(":", 1)
        title = {"gdrive": "Google Drive · gdrive", "gdrive-flow": "Google Drive"}.get(name, name)
        if re.fullmatch("flow-[0-9a-f]{10}", name):
            title = "Google Drive"
        return f"{title} › {folder or _t('Мой диск')}"
    expanded = str(Path(path).expanduser().absolute())
    if expanded.startswith("/Volumes/"):
        return _t("Внешний диск › ") + expanded.removeprefix("/Volumes/")
    return "MacBook › " + expanded.replace(str(Path.home()), "~", 1)


def checked_selection(old, new, old_base="", new_base=""):
    """Keep intentional omissions, never inherit a missing mark onto a found file."""
    state = new["state"]
    if state == "present":
        return False
    if old["state"] == state:
        if state in ("missing", "new"):
            return old["selected"]
        same_folder = old.get("dest", old_base) == new.get("dest", new_base)
        same_file = (old.get("file") or {}).get("Path") == (new.get("file") or {}).get("Path")
        if state in ("uncertain", "corrupt") and same_folder and same_file:
            return old["selected"]
    return new["selected"]


def source_queue_title(job):
    """Keep the episode number visible even when a long title is clipped."""
    if job["kind"] == "video":
        ep = episode({**job["meta"], "title": job["title"]})
        season = job["options"].get("season") or ep.get("season")
        number = job["options"].get("episode") or ep.get("episode")
        series = job["options"].get("series") or ep.get("series")
        if season is not None and number is not None and series:
            try:
                return f"S{int(season):02}E{int(number):02} · {series}"
            except (TypeError, ValueError):
                pass
    active = job.get("meta", {}).get("active_variant")
    return job["title"] + (" · " + active if active else "")


def queue_title(job):
    from .variant_jobs import title
    label = title(job)
    if label:
        job = {**job, "meta": {**job["meta"], "active_variant": ""}}
    return (label + " · " if label else "") + source_queue_title(job)


def history_row_key(job):
    """Inputs of the history row, including episode and variant titles.

    Keep neither complete metadata nor options alive between menu refreshes.
    State transitions commit the final elapsed-time event with the job.
    """
    meta, options = job["meta"], job["options"]
    variants = options.get("video_variants")
    return (job["id"], job["state"], job["created"], job["finished"], job["kind"],
            job["title"], job["dest"], job["bytes_total"], job["bytes_approx"], job["error"],
            meta.get("active_variant"), meta.get("variant_dimensions"), meta.get("series"),
            meta.get("season_number"), meta.get("episode_number"), options.get("series"),
            options.get("season"), options.get("episode"), options.get("variant_profile"),
            options.get("split_variants"), isinstance(variants, dict) and bool(variants.get("original")))


class Confirm(ModalScreen[bool]):
    BINDINGS = [("escape", "dismiss_no", _t("Отмена"))]

    def __init__(self, message, *, destructive=False):
        super().__init__()
        self.message = message
        self.destructive = destructive

    def action_dismiss_no(self):
        self.dismiss(False)

    def on_mount(self):
        if self.destructive:
            self.query_one("#no").focus()

    def compose(self):
        with Vertical(id="dialog"):
            yield Static(self.message, markup=False)
            with Horizontal(classes="buttons"):
                yield Button(_t("Удалить") if self.destructive else _t("Подтвердить"), id="yes",
                             variant="error" if self.destructive else "primary")
                yield Button(_t("Отмена"), id="no")

    @on(Button.Pressed)
    def pressed(self, event):
        self.dismiss(event.button.id == "yes")


class Details(ModalScreen):
    BINDINGS = [("escape", "close", _t("Закрыть"))]

    def __init__(self, job, *, from_history=False):
        super().__init__()
        self.job = job
        self.phase = "encoding" if encoding.is_encoding(job) else job["state"] if job["state"] in ("downloading", "uploading", "processing") else "downloading"
        with Database().connect() as c:
            phases = c.execute("SELECT phase, MAX(at) FROM transfer_samples WHERE job_id=? "
                               "GROUP BY phase ORDER BY MAX(at) DESC", (job["id"],)).fetchall()
        self.recorded_phases = [row[0] for row in phases]
        if from_history and "downloading" in self.recorded_phases:
            self.phase = "downloading"
        elif phases and job["state"] not in ("downloading", "uploading", "processing"):
            self.phase = phases[0][0]
        self.period = None
        self.minute = 0
        self.zoom = None
        self.follow_phase = True
        self.window = None
        self.history_key = None
        self.history_cache = {}
        self.skip_info = None
        self.skip_video = (skip.youtube_video_id(job["source"]) if job["kind"] == "video"
                           and not job["options"].get("audio_only") else "")

    def compose(self):
        with Vertical(id="details-dialog"):
            yield Static(Text(queue_title(self.job)), classes="section")
            with VerticalScroll(id="details-body"):
                yield Static("", id="detail-status")
                with Collapsible(title=_t("Рекламные интеграции"), id="skip-detail"):
                    yield skip_view.Summary("", id="skip-report")
                with Horizontal(id="detail-selectors"):
                    yield Select([(_t("Скачивание"), "downloading"), (_t("Google Диск / облако"), "uploading"),
                                  (_t("Подготовка / локальная копия"), "processing"), (_t("Сжатие видео"), "encoding")], value=self.phase, allow_blank=False, id="detail-phase")
                    yield Select([(_t("1 минута"), "60"), (_t("10 минут"), "600"), (_t("1 час"), "3600"),
                                  (_t("Всё время"), "all")], value="all", allow_blank=False, id="detail-period")
                yield Static("", id="detail-current-speed")
                yield HistoryGraph(self.job["id"], self.phase, id="detail-graph")
                yield Static("", id="detail-chart-note", classes="muted")
                yield Static("", id="detail-stats")
                if self.app.companion and self.job["kind"] == "torrent":
                    for key, title in (("torrent-summary", _t("Торрент · пиры и сиды")),
                                       ("torrent-sources", _t("От кого скачиваем")),
                                       ("torrent-recipients", _t("Кому отдаём"))):
                        with Collapsible(title=title, collapsed=key != "torrent-summary", id=key):
                            yield Static(" ", id=key + "-rows")
                yield Static("", id="detail-file", classes="muted")
                if self.job["kind"] == "torrent":
                    yield Button(_t("Изменить выбранные файлы…"), id="torrent-info", disabled=self.job["state"] != "paused")
                with Collapsible(title=_t("Технические сведения"), collapsed=True, id="detail-technical"):
                    if self.app.companion:
                        yield Static(" ", id="detail-events")
                    else:
                        yield Static(Text(json.dumps({_t("источник"): self.job["source"], _t("попыток"): self.job["attempts"],
                            _t("настройки"): self.job["options"], _t("события"): Database().events(self.job["id"])},
                            ensure_ascii=False, indent=2)))
            yield Button(_t("Закрыть"), id="close")

    def on_mount(self):
        self.refresh_details()
        self.set_interval(1, self.refresh_details)

    @on(Collapsible.Expanded, "#skip-detail")
    def request_skip(self):
        if self.skip_video and not self.skip_info and not self.job["meta"].get("flow_skip"):
            self.query_one("#skip-report", skip_view.Summary).update(_t("Ищем метки SponsorBlock…"))
            self.inspect_skip(self.job)

    @work(thread=True, exclusive=True, group="skip-details")
    def inspect_skip(self, job):
        duration = job["meta"].get("duration") or (job["meta"].get("_size") or {}).get("duration")
        data = skip.report(self.skip_video, duration, job["options"], skip.fetch(self.skip_video))
        if self.is_attached:
            self.app.call_from_thread(self.show_skip, data)

    def show_skip(self, data):
        if self.is_attached:
            self.skip_info = data
            self.refresh_details()

    @on(Select.Changed, "#detail-period")
    @on(Select.Changed, "#detail-phase")
    def history_choice(self, event):
        event.stop()
        if event.select.id == "detail-period":
            self.period = None if event.value == "all" else int(event.value)
        else:
            if self.phase != str(event.value):
                self.follow_phase = False
            self.phase = str(event.value)
        self.minute = 0
        self.zoom = None
        self.history_key = None
        self.refresh_details()

    def on_resize(self):
        self.history_key = None
        if self.query("#detail-graph"):
            self.refresh_details()

    def refresh_details(self):
        if not getattr(self.app, "visible_panel", True) or not self.query("#detail-graph"):
            return
        db = Database()
        job = db.get(self.job["id"])
        if not job:
            return
        self.job = job
        encoding.register_running(job, db)
        encoded = encoding.status(job, db)
        phase = "encoding" if encoding.is_encoding(job) else job["state"]
        if self.follow_phase and phase in ("downloading", "uploading", "processing", "encoding") and self.phase != phase:
            self.phase = phase
            self.query_one("#detail-phase", Select).value = self.phase
        graph = self.query_one("#detail-graph", HistoryGraph)
        graph.styles.height = max(8, min(22, self.app.size.height // 2))
        columns = max(2, graph.content_size.width - graph.AXIS)
        if self.app.companion and self.period != 60:
            columns = 78
        key = (int(time.time()) if phase == self.phase else None, job["state"], self.phase, self.period,
               columns, self.minute, self.zoom)
        if self.history_key != key:
            # A finished job is immutable. Keep only a few visited views,
            # scoped to this dialog, and never reuse a live measurement.
            if job["state"] != "done":
                self.history_cache.clear()
            if key not in self.history_cache:
                with db.connect() as c:
                    self.window = history_window(c, job["id"], self.phase, self.period, columns,
                                                 live=phase == self.phase, minute=self.minute, zoom=self.zoom)
                if job["state"] == "done":
                    if len(self.history_cache) >= 16:
                        self.history_cache.pop(next(iter(self.history_cache)))
                    self.history_cache[key] = self.window
            else:
                self.window = self.history_cache[key]
            graph.set_window(self.window, self.phase)
            self.history_key = key
        self.query_one("#detail-chart-note", Static).update(_t("Линия — замеры движка. Наведение — реальный замер, время по часам Mac.") if self.period == 60 else _t("Линия — сглаженная средняя; приглушённые точки — пики и просадки. Наведение — реальный замер, время по часам Mac."))
        from .torrent_stats import waiting, explanation
        wait = waiting(job)
        state = wait or STATES[job["state"]]
        if job["meta"].get("active_variant"):
            state += " · " + job["meta"]["active_variant"]
        fraction = encoded["fraction"] if encoded else job["progress"]
        percent = ("≈" if encoded and encoded["approximate_progress"] else "") + encoding.percent_label(fraction)
        amount = encoding.amount_label(encoded) if encoded else byte_progress(job)
        self.query_one("#detail-status", Static).update(Text(" · ".join((state, percent, amount))))
        marks = job["meta"].get("flow_skip") or self.skip_info
        self.query_one("#skip-detail").display = bool(marks or self.skip_video)
        if marks:
            self.query_one("#skip-report", skip_view.Summary).show_marks(marks)
        current = _t("Сейчас: —")
        if phase == self.phase and self.phase in ("downloading", "uploading", "processing", "encoding"):
            if (encoded["fresh"] if self.phase == "encoding" and encoded else 0 <= time.time() - job.get("progress_at", 0) < 8):
                if self.phase == "encoding":
                    current = _t("Темп: ") + (encoding.rate_label(encoded["rate"], encoded["estimated_rate"]) if encoded else "—")
                else:
                    current = _t('Сейчас: {}/с').format(pretty_bytes(job['speed']))
            else:
                current += _t(" · нет свежего замера")
        self.query_one("#detail-current-speed", Static).update(Text(current))
        w = self.window
        stats = (_t('Средняя замеров: {}/с    Максимум: {}/с\nЗамеров за период: {}    Запись: {} — {}').format(pretty_bytes(w['average']), pretty_bytes(w['peak']), w['count'], clock(w['first'], True), clock(w['last'], True))
                 if w and w["count"] else _t("Средняя и максимум неизвестны: за этот период нет записанных замеров."))
        if self.phase == "encoding":
            self.query_one("#detail-chart-note", Static).update(_t("Секунд видео за секунду работы. График рассчитан по изменению обработанной длительности; прежние отсутствующие замеры не восстанавливаются."))
            stats = (_t('Средняя замеров: {}    Максимум: {}').format(encoding.rate_label(w['average']), encoding.rate_label(w['peak'])) if w and w["count"] else _t("График появится по новым замерам обработки видео."))
        self.query_one("#detail-stats", Static).update(Text(current + "\n" + stats))
        events = db.job_events([job["id"]])
        elapsed = work_elapsed([job], events)
        dates = []
        from datetime import datetime
        for label, at in ((_t("Добавлен"), job["created"]), (_t("Завершён"), job.get("finished"))):
            if at:
                dates.append(label + ": " + datetime.fromtimestamp(at).astimezone().strftime("%d.%m.%Y %H:%M:%S"))
        eta = encoded["eta"] if encoded else transfer_eta(job)
        if self.app.companion:
            self.menu_events = [[datetime.fromtimestamp(event["at"]).strftime("%d.%m  %H:%M:%S"),
                                 STATES.get(event["state"], event["state"])] for event in events[job["id"]]]
            average = "—"
            if w and w["count"]:
                average = (encoding.rate_label(w["average"]) if self.phase == "encoding"
                           else pretty_bytes(w["average"]) + _t("/с"))
            self.menu_facts = dict(state=state, percent=percent, amount=amount, average=average,
                                   transferState=job["state"], transferID=job["id"],
                                   attempts=str(job["attempts"]), measurements=str(w["count"] if w else 0),
                                   peak=((encoding.rate_label(w["peak"]) if self.phase == "encoding" else
                                          pretty_bytes(w["peak"]) + _t("/с")) if w and w["count"] else "—"),
                                   destination=destination_label(job["dest"]), elapsed=remaining_label(elapsed),
                                   eta="≈ " + remaining_label(eta) if eta is not None else "—",
                                   error=job["error"] or "")
            self.menu_fraction = fraction
            if job["kind"] == "torrent":
                from .torrent_stats import sections
                self.menu_torrent = sections(job)
                for key, rows in self.menu_torrent.items():
                    self.query_one("#" + key, Collapsible).display = bool(rows)
        info = (_t('Прошло активного времени: {}    Осталось: {}\n').format(remaining_label(elapsed), '≈ ' + remaining_label(eta) if eta is not None else '—')
                + " · ".join(dates) + _t("\nНазначение: ") + destination_label(job["dest"]))
        if self.app.companion:
            info = destination_label(job["dest"]) + "\n" + "\n".join(dates)
        if job['kind'] == 'cloud':
            info += _t('\nСохранение выбранного файла с Google Drive без изменения качества. Облачный оригинал остаётся.')
            if job['meta'].get('cloud_cached_source'):
                info += _t('\nИспользуется уже подготовленная копия на Mac; повторное скачивание не требуется.')
        if wait and not self.app.companion:
            if note := explanation(job["meta"]["torrent_stats"]):
                info += "\n" + note
        if encoded:
            info += "\n\n" + encoding.description(encoded)
        if job["meta"].get("active_variant") and job["state"] == "processing":
            info += _t("\nПодготавливается версия видео. После паузы незавершённое сжатие этой версии начнётся заново; готовые версии и подтверждённая отправка сохраняются.")
        if job["state"] == "uploading":
            info += (_t("\nПауза: подтверждённые Google байты сохраняются для продолжения.") if job["meta"].get("upload_resume_supported")
                     else _t("\nЭта отправка может начаться заново после паузы; приложение предупредит."))
        if job["error"]:
            info += "\n" + job["error"]
        if job.get("output"):
            info += _t("\nРезультат: ") + job["output"]
        from .variant_jobs import details as version_details
        version_info = version_details(job, db)
        if version_info:
            info += "\n\n" + version_info
        self.query_one("#detail-file", Static).update(Text(info))
        if self.query("#torrent-info"):
            self.query_one("#torrent-info", Button).disabled = job["state"] != "paused"

    def action_close(self):
        self.dismiss()

    @on(Button.Pressed, "#close")
    def close(self, event):
        event.stop()
        self.dismiss()

    @on(Button.Pressed, "#torrent-info")
    def torrent_info(self, event):
        event.stop()
        self.load_torrent()

    @work(thread=True)
    def load_torrent(self):
        try:
            from .torrent import Transmission

            job = Database().get(self.job["id"])
            if job["state"] != "paused":
                raise FlowError(_t("Сначала приостановите торрент"))
            tid = job["meta"].get("torrent_id")
            if not tid:
                raise FlowError(_t("Список ещё не получен. Повторите подготовку торрента на вкладке «Добавить»."))
            self.app.call_from_thread(self.show_torrent, Transmission().info(tid), job)
        except Exception as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error")

    def show_torrent(self, info, job):
        from .ui_torrent import TorrentPicker

        def selected(choice):
            if choice:
                self.save_torrent(choice)

        self.app.push_screen(
            TorrentPicker(
                info,
                job["dest"],
                selected=job["options"].get("torrent_files"),
                policy=job["options"].get("torrent_policy"),
            ),
            selected,
        )

    @work(thread=True)
    def save_torrent(self, choice):
        try:
            from .torrent import Transmission

            job = Database().get(self.job["id"])
            if job["state"] != "paused":
                raise FlowError(_t("Состояние изменилось. Сначала приостановите торрент."))
            tr = Transmission()
            tr.pause(job["meta"]["torrent_id"])
            tr.select(job["meta"]["torrent_id"], choice["indices"])
            info = tr.info(job["meta"]["torrent_id"])
            wanted = [f for i, f in enumerate(info["files"]) if i in choice["indices"]]
            total = sum(f["length"] for f in wanted)
            meta = {**job["meta"], "torrent_total_bytes": total,
                    "torrent_downloaded_bytes": sum(f.get("bytesCompleted", 0) for f in wanted),
                    "torrent_download_complete": False, "_size": {"bytes": total, "approximate": False}}
            Database().update(
                job["id"],
                options={**job["options"], "torrent_files": choice["indices"], "torrent_policy": choice["policy"],
                         "expected_bytes": total}, meta=meta,
            )
            self.app.call_from_thread(self.app.notify, _t("Выбор сохранён. Нажмите «Продолжить» в очереди."))
        except Exception as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error")


class DestinationPicker(ModalScreen[tuple[str, str]]):
    BINDINGS = [Binding("escape", "cancel", _t("Отмена"))]

    def __init__(self, current, *, local_only=False):
        super().__init__()
        self.current, self.local_only = current, local_only

    def compose(self):
        with VerticalScroll(id="destination-dialog"):
            yield Static(_t("Куда сохранять?"), classes="section")
            yield Button(_t("На MacBook…"), id="destination-local", variant="primary")
            yield Button(_t("На внешний / сетевой диск…"), id="destination-external")
            yield Static(_t("Откроется окно macOS: выберите папку и нажмите «Выбрать»."), classes="muted")
            if not self.local_only:
                yield Static(_t("В облако"), classes="section")
                yield Select([], prompt=_t("Загружаем список облаков…"), id="destination-cloud")
                yield Button(_t("Google Drive в Finder…"), id="destination-drive-finder", disabled=True)
                yield Button(_t("Выбрать папку в облаке…"), id="destination-cloud-open", disabled=True)
                yield Static("", id="destination-cloud-status", classes="muted")
                yield Button(_t("Подключить Google Диск…"), id="destination-setup")
            yield Button(_t("Отмена"), id="destination-cancel")

    def on_mount(self):
        if not self.local_only:
            self.load_clouds()

    @work(thread=True, exclusive=True)
    def load_clouds(self):
        try:
            self.app.call_from_thread(self.fill_clouds, remotes(), None)
        except Exception:
            self.app.call_from_thread(
                self.fill_clouds, [], _t("Не удалось получить список облаков. Проверьте диагностику.")
            )

    def fill_clouds(self, clouds, error):
        if self not in self.app.screen_stack:
            return
        selector = self.query_one("#destination-cloud", Select)
        options = [(destination_label(p), p) for p in clouds]
        selector.set_options(options)
        selector.prompt = _t("Выберите облако") if clouds else _t("Нет подключённых облаков")
        if clouds:
            current = self.current.split(":", 1)[0] + ":" if remote(self.current) else None
            selector.value = (
                current if current in clouds else ("gdrive-flow:" if "gdrive-flow:" in clouds else clouds[0])
            )
        self.query_one("#destination-cloud-open", Button).disabled = not clouds
        self.query_one("#destination-cloud-open", Button).label = _t("Облачный список папок…")
        self.query_one("#destination-drive-finder", Button).disabled = not clouds
        self.query_one("#destination-cloud-status", Static).update(
            error or (_t("Подключите Диск или выберите локальную папку.") if not clouds else "")
        )
        self.query_one("#destination-setup").display = not clouds

    @on(Button.Pressed)
    def button(self, event):
        event.stop()
        action = event.button.id
        if action == "destination-local":
            start = self.current if self.current and not remote(self.current) else str(Path.home() / "Downloads")
            self.dismiss(("local", start))
        elif action == "destination-external":
            self.dismiss(("local", "/Volumes"))
        elif action in ("destination-cloud-open", "destination-drive-finder"):
            cloud = self.query_one("#destination-cloud", Select).value
            if cloud != Select.BLANK:
                start = self.current if self.current.startswith(str(cloud)) else str(cloud)
                self.dismiss(("drive-finder" if action == "destination-drive-finder" else "cloud", start))
        elif action == "destination-setup":
            self.dismiss(("setup", ""))
        elif action == "destination-cancel":
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)


class Browser(ModalScreen[str]):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.entries = []

    def compose(self):
        with Vertical(id="large-dialog"):
            yield Static(_t("Выберите папку назначения"), classes="section")
            yield Input(value=self.path, id="browser-path")
            with Horizontal(classes="buttons"):
                yield Button(_t("Открыть"), id="browser-open", variant="primary")
                yield Button(_t("↑ Выше"), id="browser-up")
                yield Button(_t("Избранное ★"), id="browser-favorite")
            yield ListView(id="directories")
            yield Input(placeholder=_t("Название новой папки"), id="new-folder")
            with Horizontal(classes="buttons"):
                yield Button(_t("Создать папку"), id="browser-mkdir")
                yield Button(_t("Выбрать эту папку"), id="browser-select", variant="primary")
                yield Button(_t("Отмена"), id="browser-cancel")

    def on_mount(self):
        self.load()

    @work(thread=True, exclusive=True)
    def load(self):
        try:
            path = destination(self.query_one("#browser-path", Input).value)
            items = [f for f in listing(path) if f["IsDir"]]
            self.path = path
            self.app.call_from_thread(self.fill, items)
        except Exception as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error")

    def fill(self, items):
        view = self.query_one("#directories", ListView)
        view.clear()
        self.entries = sorted(items, key=entry_order)
        view.extend(ListItem(Label(Text("▱  " + f["Name"]))) for f in self.entries)

    @on(ListView.Selected)
    def entered(self, event):
        i = event.list_view.index
        if i is not None and i < len(self.entries):
            self.path = join(self.path, self.entries[i]["Name"])
            self.query_one("#browser-path", Input).value = self.path
            self.load()

    @on(Button.Pressed)
    def button(self, event):
        action = event.button.id
        if action == "browser-open":
            self.load()
        elif action == "browser-up":
            p = self.query_one("#browser-path", Input).value
            if remote(p):
                name, rel = p.split(":", 1)
                p = name + ":" + rel.rstrip("/").rsplit("/", 1)[0] if "/" in rel.rstrip("/") else name + ":"
            else:
                p = str(Path(p).expanduser().parent)
            self.query_one("#browser-path", Input).value = p
            self.load()
        elif action == "browser-select":
            try:
                p = destination(self.query_one("#browser-path", Input).value)
                volume_identity(p)
                recent = [p] + [x for x in config()["recent"] if x != p]
                save_config({"recent": recent[:12]})
                self.dismiss(p)
            except Exception as e:
                self.app.notify(str(e), severity="error")
        elif action == "browser-cancel":
            self.dismiss(None)
        elif action == "browser-mkdir":
            self.create_folder()
        elif action == "browser-favorite":
            favorites = config()["favorites"]
            p = self.query_one("#browser-path", Input).value
            if p not in favorites:
                save_config({"favorites": favorites + [p]})
            self.app.notify(_t("Папка добавлена в избранное"))

    @work(thread=True)
    def create_folder(self):
        try:
            name = self.query_one("#new-folder", Input).value
            if not name or "/" in name:
                raise FlowError(_t("Введите название одной папки"))
            mkdir(join(destination(self.query_one("#browser-path", Input).value), safe_relative(name)))
            self.app.call_from_thread(self.load)
        except Exception as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error")


class AudioPicker(ModalScreen):
    BINDINGS = [("escape", "dismiss", _t("Отмена"))]

    def __init__(self, title, tracks, checked):
        super().__init__()
        self.title, self.tracks, self.checked = title, tracks, checked

    def compose(self):
        with VerticalScroll(id="dialog"):
            yield Static(_t("Аудиодорожки"), classes="section")
            yield Static(Text(self.title))
            for i, track in enumerate(self.tracks):
                yield Checkbox(Text(track["label"]), value=track["id"] in self.checked, id=f"audio-track-{i}")
            with Horizontal(classes="buttons"):
                yield Button(_t("Выбрать"), id="audio-apply", variant="primary")
                yield Button(_t("Автовыбор"), id="audio-auto")
                yield Button(_t("Отмена"), id="audio-cancel")

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        action = event.button.id
        if action == "audio-auto":
            self.dismiss([])
        elif action == "audio-cancel":
            self.dismiss()
        else:
            chosen = [track["id"] for i, track in enumerate(self.tracks)
                      if self.query_one(f"#audio-track-{i}", Checkbox).value]
            if chosen:
                self.dismiss(chosen)
            else:
                self.app.notify(_t("Выберите хотя бы одну дорожку."), severity="warning")


class WatchTools(ModalScreen):
    BINDINGS = [('escape', 'dismiss', _t('Закрыть'))]

    def __init__(self, browser):
        super().__init__()
        self.browser = browser
        self.root = config()['watch_root']

    def compose(self):
        with Vertical(id='watch-tools-dialog'):
            with VerticalScroll():
                yield Static(_t('Просмотр · дополнительные действия'), classes='section')
                yield Static(Text(destination_label(self.root)))
                yield Static(self.browser.folder_summary(), classes='muted')
                yield Static(_t('Размер включает вложенные папки. Знак ≥ показывает сумму известных размеров.'), classes='muted')
                yield Button(_t('Изменить папку просмотра…'), id='tools-folder')
                with Collapsible(title=_t('Проверка файлов и плейлистов'), collapsed=True):
                    yield Static(_t('Импорт запоминает ID ранее загруженных файлов для поиска совпадений. Проверка ищет отсутствующие или изменённые файлы в учёте Flow. Сами файлы не меняются.'), classes='muted')
                    yield Button(_t('Импортировать существующие файлы'), id='tools-import')
                    yield Button(_t('Проверить учтённые файлы'), id='tools-audit')
                    yield Static(_t('Сверка заново изучит источник плейлиста и покажет недостающие серии на вкладке загрузки.'), classes='muted')
                    yield Select([(json.loads(p['metadata']).get('title', p['source']), p['source'])
                                  for p in Database().playlists()], prompt=_t('Ранее изученные плейлисты'), id='tools-playlist')
                    yield Button(_t('Сверить плейлист с источником'), id='tools-compare')
                    yield DataTable(id='tools-results', cursor_type='row')
                    yield Static(_t('Остановка сервера прервёт активный просмотр в браузере и IINA.'), classes='muted')
                    yield Button(_t('Остановить сервер просмотра'), id='tools-stop')
                yield Static('', id='tools-status', classes='muted')
            yield Button(_t('Закрыть'), id='tools-close')

    def on_mount(self):
        self.query_one('#tools-results', DataTable).add_columns(_t('Файл'), _t('Проверка'))

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        action = event.button.id
        if action == 'tools-close':
            self.dismiss()
        elif action == 'tools-folder':
            app = self.app
            self.dismiss()
            app.push_screen(Browser(self.root), app.library_chosen)
        elif action in ('tools-import', 'tools-audit'):
            self.check_files(action)
        elif action == 'tools-stop':
            from .services import stop_service
            stop_service('watch')
            self.check_status(_t('Сервер просмотра остановлен. При открытии следующего видео он запустится снова.'))
        elif action == 'tools-compare':
            source = self.query_one('#tools-playlist', Select).value
            if source == Select.BLANK:
                self.app.notify(_t('Выберите плейлист'), severity='warning')
                return
            app = self.app
            self.dismiss()
            app.query_one('#sources', TextArea).load_text(source)
            app.query_one('#destination', Input).value = self.root
            app.action_new()
            app.analyze_sources()

    @work(thread=True, exclusive=True)
    def check_files(self, action):
        self.app.call_from_thread(self.check_status, _t('Проверяем…'))
        try:
            if action == 'tools-import':
                imported, uncertain = import_library(destination(self.root))
                self.app.call_from_thread(self.check_status, _t('Распознано ID: {}. Без надёжного ID: {}.').format(imported, uncertain))
            else:
                rows = audit()
                self.app.call_from_thread(self.show_results, rows)
        except Exception as error:
            self.app.call_from_thread(self.check_status, _t('Не удалось проверить: ') + str(error))

    def check_status(self, message):
        if self.is_mounted:
            self.query_one('#tools-status', Static).update(Text(message))

    def show_results(self, rows):
        if not self.is_mounted:
            return
        table = self.query_one('#tools-results', DataTable)
        table.clear()
        labels = {'present': _t('Есть · размер/доступные хеши'), 'missing': _t('Отсутствует'), 'corrupt': _t('Повреждён или изменён')}
        for path, state in rows.items():
            table.add_row(Text(path), Text(labels.get(state, state)))
        self.check_status(_t('Проверено файлов: {}').format(len(rows)))


class FlowApp(App):
    companion = False
    tabs_class = TabbedContent
    visible_panel = True
    CSS_PATH = "ui.tcss"
    ENABLE_COMMAND_PALETTE = False
    TITLE = "Flow"
    BINDINGS = [
        Binding("ctrl+q", "quit_flow", _t("Выход")),
        Binding("ctrl+n", "new", _t("Новая загрузка")),
        Binding("ctrl+r", "refresh", _t("Обновить"), show=False),
        Binding("ctrl+t", "theme_switch", _t("Свет / тьма"), show=False),
        Binding("space", "toggle", _t("Выбрать"), show=False),
        Binding("f5", "analyze", _t("Предпросмотр"), show=False),
        Binding("f6", "add", _t("Скачать")),
        Binding("f1", "help", _t("Помощь")),
    ]

    def __init__(self, sources=None, upload=False):
        super().__init__()
        self.sources = sources or []
        self.add_preview = None
        self.add_preview_timer = None
        self.add_preview_text = "\n".join(self.sources)
        self.upload_mode = upload
        from .setup_view import first_run
        self.show_welcome = (os.environ.pop("FLOW_OPEN_SETUP", "") == "1" or first_run()) and not self.sources
        self.audio_selections = {}
        self.cloud_source = None
        self.cloud_destination = ''
        self.cloud_adding = False
        self.copy_profiles = {"variant-dest-original": True}
        self.other_profiles = None
        self.results = []
        self.analysis_destination = None
        self.analysis_source = None
        self.analysis_cancel = threading.Event()
        self.preparing = False
        self.analysis_phase = ""
        self.analysis_started = 0
        self.size_cancel = threading.Event()
        self.size_marker = None
        self.size_cache = {}
        self.size_timer = None
        self.recheck_rows = None
        self.previous_analysis = []
        self.previous_analysis_destination = None
        self.last_queue = None
        self.last_history = None
        self.pending_queue_selection = None
        self.transfer_graphs = TransferGraphs()
        self.worker_failure = ""
        self.analysis_problem = None
        self.analysis_index = None
        self.queue_summary = ""
        self.capacity_info = {}
        self.connected_clouds = set()
        self.capacity_key = None
        for name in PALETTES:
            self.register_theme(text_theme(name))
        cfg = config()
        self.set_appearance(cfg["theme"], cfg["ui_layout"])

    def set_appearance(self, theme, layout):
        if self.theme != theme:
            self.theme = theme
            self.last_queue = None
            if self.is_running:
                for logo in self.query("#logo"):
                    logo.update(wordmark(PALETTES[theme], __version__))
        self.set_class(layout == "compact", "dense-ui")
        self.set_class(layout == "focus", "focus-ui")

    def compose(self):
        cfg = config()
        with Horizontal(id="brand"):
            yield Static(wordmark(PALETTES[self.theme], __version__), id="logo")
        yield Static("", id="health")
        with self.tabs_class(initial="new", id="tabs"):
            with TabPane(_t("Добавить"), id="new"):
                with FormScroll(id="new-form"):
                    yield Static(_t("1. Выберите источник"), classes="section")
                    with Horizontal(id="source-type-row"):
                        yield Select(
                            [(_t("Видео / ссылка"), "link"), (_t("Торрент"), "torrent"), (_t("Файл / папка"), "upload"), (_t("Google Диск"), "cloud")],
                            value="upload" if self.upload_mode else "link",
                            allow_blank=False,
                            id="source-kind",
                        )
                        yield TextArea("\n".join(self.sources), id="sources", show_line_numbers=False)
                        yield Static("", id="cloud-source-name", classes="hidden")
                    yield Button(_t("Смотреть в IINA…"), id="youtube-open", classes="text-action hidden")
                    with Horizontal(id="source-actions", classes="row"):
                        yield Button(_t("Файл…"), id="native-file")
                        yield Button(_t("Папка…"), id="native-source-folder")
                        yield Button(_t("Из списка…"), id="cloud-source-picker", tooltip=_t("Открыть список файлов Google Диска в Flow"))
                    yield Static(
                        _t("Вставьте ссылку. Можно несколько — по одной на строку."), id="source-hint", classes="muted"
                    )
                    yield Static(_t("2. Куда сохранить"), classes="section")
                    with Horizontal(classes="row", id="destination-row"):
                        yield Static(destination_label(cfg["destination"]), id="destination-summary")
                        yield Button(_t("Изменить папку…"), id="browse")
                    yield Input(cfg["destination"], id="destination", classes="hidden")
                    paths = dict.fromkeys(cfg["favorites"] + cfg["recent"])
                    recent = Select([(Text(destination_label(x)), x) for x in paths],
                                    prompt=_t("Избранное и недавние папки"), id="favorite")
                    recent.display = bool(paths)
                    yield recent
                    yield Static(_t("3. Что сохранится"), id="save-heading", classes="section")
                    yield Static("", id="download-summary", classes="muted")
                    yield Static("", id="version-plan", classes="muted")
                    yield skip_view.Options(cfg)
                    with Horizontal(id="format-actions"):
                        yield Button(_t("Выбрать версии…"), id="edit-versions", classes="text-action")
                        yield Button(_t("Аудиодорожки…"), id="choose-audio-tracks", classes="text-action")
                    with Collapsible(title=_t("Качество и способ скачивания"), id="download-options", collapsed=True):
                        with Horizontal(classes="row"):
                            yield Select(
                                [
                                    (_t("Лучшее качество"), "best"),
                                    ("4K", "2160"),
                                    ("1440p", "1440"),
                                    ("1080p", "1080"),
                                    ("720p", "720"),
                                    ("480p", "480"),
                                    ("360p", "360"),
                                ],
                                value=str(cfg["quality"]),
                                allow_blank=False,
                                id="quality",
                            )
                            yield Select(
                                [(_t("MKV · исходные кодеки"), "mkv"), (_t("MP4 · без перекодирования"), "mp4")],
                                value=cfg["container"],
                                allow_blank=False,
                                id="container",
                            )
                            yield Select(
                                [
                                    (_t("По одному файлу · надёжно"), "safe"),
                                    (_t("Параллельно · больше места"), "fast"),
                                    (_t("Поток для прямой ссылки"), "stream"),
                                ],
                                value=cfg["mode"],
                                allow_blank=False,
                                id="mode",
                            )
                        with Collapsible(title=_t("Звук, субтитры и имена"), id="advanced-options", collapsed=True):
                            with Horizontal(classes="row"):
                                yield Checkbox(_t("Только аудио"), value=cfg["audio_only"], id="audio-only")
                                yield Checkbox(_t("Метаданные"), value=cfg["metadata"], id="metadata")
                                yield Checkbox(_t("Обложка"), value=cfg["thumbnail"], id="thumbnail")
                            with Horizontal(classes="row"):
                                yield Input(
                                    cfg["audio_language"], placeholder=_t("Языки по умолчанию: ru,en"), id="audio-language"
                                )
                                yield Input(cfg["subtitles"], placeholder=_t("Субтитры: ru,en"), id="subtitles")
                            with Horizontal(classes="row"):
                                yield Input(placeholder=_t("Название сериала (необязательно)"), id="series")
                                yield Input(placeholder=_t("Сезон"), id="season")
                                yield Input(placeholder=_t("Серия для одного видео"), id="episode")
                            yield Input(placeholder=_t("Точный ID формата yt-dlp (необязательно)"), id="format-id")
                            yield Select(
                                [
                                    (_t("Аудио M4A"), "m4a"),
                                    (_t("Аудио MP3"), "mp3"),
                                    (_t("Аудио Opus"), "opus"),
                                    (_t("Аудио FLAC"), "flac"),
                                ],
                                value=cfg["audio_format"],
                                allow_blank=False,
                                id="audio-format",
                            )
                            yield Input(
                                placeholder=_t("Имя файла без расширения для одного видео (необязательно)"), id="filename"
                            )
                    with Collapsible(title=_t("Версии для просмотра и хранения"), id="viewing-options", collapsed=True):
                        yield Static(_t("Сжатые копии легче смотреть при медленном интернете. Оригинал не изменяется."), id="variants-intro", classes="muted")
                        with Horizontal(id="variant-headings"):
                            yield Static(_t("Версия"), classes="variant-label")
                            yield Static(_t("В выбранную папку"), id="variant-dest-heading", classes="variant-target")
                            yield Static(_t("Ещё на Mac"), classes="variant-target")
                        from .variants import PROFILES, DEFAULT_PROFILES
                        labels = {"original": _t("Оригинал"), "high": _t("Сжатое · до 4K"), "qhd": "2K · 1440p",
                                  "fhd": "Full HD · 1080p", "small": _t("Экономное · 720p")}
                        for key in PROFILES:
                            with Horizontal(classes="variant-row"):
                                yield Static(labels[key], classes="variant-label")
                                yield Checkbox("", value=key in DEFAULT_PROFILES, id="variant-dest-" + key,
                                               tooltip=labels[key] + _t(" → выбранная папка"))
                                yield Checkbox("", id="variant-local-" + key,
                                               tooltip=labels[key] + _t(" → сохранить дополнительно на Mac"))
                        with Horizontal(classes="row", id="variants-local-folder"):
                            yield Input(str(Path.home() / "Movies" / "Flow"), placeholder=_t("Папка для копий на Mac"), id="variants-local-dir")
                            yield Button(_t("Выбрать папку…"), id="variants-folder")
                        yield Checkbox(_t("Создать отдельную папку для фильма и всех его версий"), value=cfg["movie_folders"], id="movie-folders")
                        with Collapsible(title=_t("Формат, звук и качество"), collapsed=True, id="variants-format-options"):
                            yield Static(_t("Сжатые копии: MP4/HEVC и AAC стерео. Для видео по ссылке сохраняются выбранные дорожки. Совместимый HDR сохраняется; Dolby Vision и все исходные дорожки остаются в оригинале. 2K — 2560×1440; разрешение не увеличивается. Версии создаются последовательно и требуют времени и места. Для обычных файлов без видео эти настройки не применяются."), classes="muted")
                    with Vertical(id="upload-options"):
                        yield Checkbox(
                            _t("Переместить: удалить оригинал только после проверки копии"), id="delete-original"
                        )
                        yield Static(
                            _t("Без этой отметки оригиналы остаются на месте. Перемещение потребует подтверждения."),
                            classes="muted",
                        )
                    yield Static("", id="torrent-preview", classes="muted")
                    yield Input(id="torrent-indices", classes="hidden")
                    with Collapsible(title=_t("Сведения и выбор файлов"), id="selection", collapsed=True):
                        yield Static("", id="size-summary")
                        yield Static("", id="row-summary")
                        with Collapsible(title=_t("Рекламные интеграции"), id="skip-inspection"):
                            yield skip_view.Summary("", id="skip-summary")
                            yield Select([], prompt=_t("Включить или исключить фрагмент"), id="skip-exclude")
                            yield Button(_t("Обновить метки"), id="skip-reload", classes="text-action")
                        with Horizontal(classes="buttons", id="selection-actions"):
                            yield Button(_t("Отметить нескачанные"), id="select-missing")
                            yield Button(_t("Принять совпадения"), id="accept-matches")
                            yield Button(_t("Форматы видео"), id="formats")
                            yield Button(_t("Предложить папку"), id="suggest-folder")
                            yield Button(_t("Файлы торрента…"), id="torrent-choose")
                        yield DataTable(id="analysis", cursor_type="row", zebra_stripes=True)
                yield Static(_t("Ссылка → папка → «Начать загрузку»."), id="analysis-status")
                if not self.companion:
                    yield Button("", id="analysis-youtube-login", classes="text-action hidden")
                with Horizontal(id="primary-actions"):
                    yield Button(_t("Начать загрузку"), variant="primary", id="enqueue")
                    yield Button(_t("Отмена"), id="stop-analysis")
                    yield Button(_t("Размер и сведения"), id="analyze")
            with TabPane(_t("Очередь"), id="queue"):
                yield Static(
                    _t("«В очередь» — ждать и продолжить автоматически. «Продолжить» / «Запустить сейчас» — запуск сейчас, в том числе параллельно."), id="queue-status"
                )
                yield QueueTable(id="jobs", cursor_type="row", zebra_stripes=True,
                                cursor_foreground_priority="renderable")
                yield QueueTotals(id="queue-totals")
                with Horizontal(id="queue-actions", classes="buttons"):
                    for label, id_ in (
                        (_t("Пауза"), "pause"),
                        (_t("Продолжить"), "resume"),
                        (_t("В очередь"), "queue-later"),
                        (_t("Подробности"), "details"),
                        (_t("Удалить"), "remove"),
                    ):
                        yield Button(label, id=id_)
                with Collapsible(title=_t("Порядок очереди и сон Mac"), collapsed=True):
                    with Horizontal(classes="buttons"):
                        yield Button(_t("Выше в очереди"), id="up")
                        yield Button(_t("Отменить без очистки"), id="cancel")
                    yield Static(_t("Экран можно погасить. При закрытой крышке или принудительном сне "
                                 "передача может приостановиться до пробуждения Mac."), classes="muted", id="queue-note")
                yield Static("", id="job-summary", classes="muted")
                if not self.companion:
                    yield Button("", id="job-youtube-login", classes="text-action hidden")
            with TabPane(_t("Смотреть"), id="library"):
                with Vertical(id="watch-pane"):
                    with Horizontal(id="watch-root-toolbar"):
                        if not self.companion:
                            yield Select([(_t("Google Диск"), "drive"), (_t("Папка загрузок"), "downloads"),
                                          (_t("Выбрать папку…"), "custom"), (_t("Открыть по ссылке…"), "shared")],
                                         prompt=_t("Источник"), id="watch-source-picker")
                        yield Static(destination_label(cfg["watch_root"]), id="library-summary")
                        yield Button("⋯", id="watch-tools", tooltip=_t("Папка просмотра и дополнительные действия"))
                    yield WatchBrowser(id="watch-browser")
            with TabPane("YouTube", id="youtube"):
                yield YouTubeView(id="youtube-view")
            with TabPane(_t("История"), id="history"):
                yield DataTable(id="history-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="buttons"):
                    yield Button(_t("Подробности"), id="history-details")
                    yield Button(_t("Удалить запись из истории"), id="forget")
            with TabPane(_t("Настройки"), id="settings"):
                yield Preferences(cfg)
            with TabPane(_t("Помощь"), id="help"):
                yield HelpView(id="help-view")
        yield Footer()

    def on_mount(self):
        for selector, columns in (
            ("#jobs", (_t("Задание"), _t("Состояние"), _t("Прогресс"), _t("Скорость"), _t("Осталось"), _t("Ошибка"))),
            ("#history-table", (_t("Задание"), _t("Состояние"), _t("Назначение"))),
        ):
            self.query_one(selector, DataTable).add_columns(*columns)
        table = self.query_one("#analysis", DataTable)
        table.add_column(_t("Выбор"), key="selected", width=5)
        table.add_column(_t("Название"), key="title", width=34 if self.size.width >= 100 else 24)
        table.add_column(_t("Размер"), key="size", width=17)
        table.add_column(_t("Состояние"), key="state", width=24)
        table.add_column(_t("Папка / найденный файл"), key="match", width=40)
        self.set_interval(1, self.refresh_queue)
        self.set_interval(60, self.refresh_capacity)
        self.set_interval(1, self.refresh_preparation)
        self.refresh_queue()
        self.refresh_source_ui()
        self.query_one("#selection").display = False
        if self.visible_panel:
            self.storage_refresh()
        if self.companion:
            if self.show_welcome:
                self.call_after_refresh(self.open_setup)
            elif self.visible_panel:
                self.call_after_refresh(self.offer_youtube_setup)
            return  # The companion never starts another worker.
        from .menubar import start_if_enabled
        start_if_enabled()
        open_queue = os.environ.pop("FLOW_OPEN_QUEUE", "") == "1"
        if self.show_welcome:
            self.call_after_refresh(self.open_setup)
        elif open_queue:
            self.call_after_refresh(self.show_queue)
        elif not self.sources:
            self.call_after_refresh(self.offer_youtube_setup)
        if config()["background"]:
            self.start_worker()

    def open_setup(self):
        from .setup_view import QuickSetup
        self.push_screen(QuickSetup(), self.setup_finished)

    def offer_youtube_setup(self):
        from .setup_view import YouTubeSetup, claim_youtube_welcome

        if self.visible_panel and not self.show_welcome and len(self.screen_stack) == 1 and claim_youtube_welcome():
            self.push_screen(YouTubeSetup(), self.youtube_setup_finished)

    def youtube_setup_finished(self, open_tools):
        if open_tools:
            self.call_after_refresh(self.open_setup)

    def setup_finished(self, values):
        # Dismiss pops the sheet before this callback runs. In the meantime
        # the panel may have closed or the user may have selected another tab.
        if not self.is_running or not self.screen_stack or not self.query("#sources"):
            return
        if values is not None:
            if "destination" in values:
                self.query_one("#destination", Input).value = values["destination"]
                self.query_one("#setting-destination", Input).value = values["destination"]
                if not remote(values["destination"]):
                    self.cloud_destination = values["destination"]
            if "watch_root" in values:
                self.query_one("#setting-watch_root", Input).value = values["watch_root"]
                self.query_one("#library-summary", Static).update(Text(destination_label(values["watch_root"])))
                self.query_one("#watch-browser", WatchBrowser).loaded = False
                self.cloud_source = None
            self.storage_refresh()
            self.refresh_queue()
            self.refresh_source_ui()
            self.query_one(Preferences).remember(**values)
            self.notify(_t("Готово. Настройки можно изменить в любой момент."))
        if self.show_welcome:
            self.show_welcome = False
            if self.query_one("#tabs", TabbedContent).active == "new":
                self.query_one("#sources").focus()

    @on(TabbedContent.TabActivated)
    def watch_tab(self, event):
        # A pending tab activation can arrive after Textual has popped the last screen.
        if not self.is_running or not self.screen_stack:
            return
        self.refresh_bindings()
        if event.pane.id != "new":
            self.cancel_add_preview()
        if event.pane.id == 'library':
            self.query_one('#watch-browser', WatchBrowser).activate()
        elif event.pane.id == 'youtube':
            self.query_one(YouTubeView).activate()

    def check_action(self, action, parameters):
        if action in ("add", "analyze", "toggle"):
            return bool(len(self.screen_stack) == 1 and self.query("#tabs") and
                        self.query_one("#tabs", TabbedContent).active == "new")
        return super().check_action(action, parameters)

    def action_analyze(self):
        from .preview import FilePreview

        kind = self.query_one("#source-kind", Select).value
        if self.preparing or self.cloud_adding:
            return
        if kind == "cloud":
            if self.cloud_source:
                self.push_screen(FilePreview(*self.cloud_source))
            else:
                self.pick_cloud_source()
            return
        self.analyze_sources()

    def action_help(self):
        self.query_one("#tabs", TabbedContent).active = "help"
        self.query_one(HelpView).show_page("basic")

    def action_add(self):
        # Preserve confirmation for destructive upload mode, including keyboard invocation.
        self.query_one("#enqueue", Button).press()

    def on_resize(self, event):
        self.set_class(event.size.width < 85, "narrow")
        self.set_class(event.size.height < 24, "short-terminal")
        self.last_queue = None
        if self.is_mounted and self.query("#jobs"):
            self.call_after_refresh(self.refresh_queue)

    def action_new(self):
        self.query_one("#tabs", TabbedContent).active = "new"
        self.query_one("#sources").focus()

    def action_refresh(self):
        self.refresh_queue()
        self.storage_refresh()

    def show_queue(self, job_id=None):
        self.pending_queue_selection = job_id
        self.query_one("#tabs", TabbedContent).active = "queue"
        self.refresh_queue()

    def action_theme_switch(self):
        if len(self.screen_stack) > 1:
            return
        prefs = self.query_one(Preferences)
        name = "flow-light" if self.current_theme.dark else "flow-dark"
        save_config({"theme": name})
        self.set_appearance(name, prefs.layout_name)
        prefs.remember(theme=name)

    def on_unmount(self):
        self.cancel_add_preview()
        self.analysis_cancel.set()
        self.size_cancel.set()
        if not self.companion and not config()["background"]:
            from .services import stop_service

            stop_service("worker")

    def action_quit_flow(self):
        self.cancel_add_preview()
        self.analysis_cancel.set()
        self.size_cancel.set()
        if not self.companion and not config()["background"]:
            from .services import stop_service

            stop_service("worker")
        self.exit()

    def action_toggle(self):
        if self.focused is self.query_one("#analysis"):
            self.toggle_selected()

    def refresh_source_ui(self):
        if not self.query("#source-kind"):
            return
        kind = self.query_one("#source-kind", Select).value
        self.upload_mode = kind == "upload"
        self.query_one(skip_view.Options).refresh_visible()
        self.query_one("#source-hint").set_class(kind == "torrent", "torrent-hint")
        cloud = kind == "cloud"
        self.query_one("#source-actions").display = kind in ("upload", "torrent", "cloud")
        self.query_one("#sources").display = not cloud
        self.show_youtube_link()
        self.query_one("#cloud-source-picker").display = cloud
        self.query_one("#cloud-source-name").set_class(not cloud, "hidden")
        self.query_one("#cloud-source-name", Static).update(
            Text(self.cloud_source[1]["Name"] if self.cloud_source else _t("Источник не выбран")))
        dest = self.cloud_destination if cloud else self.query_one("#destination", Input).value
        label = _t("Выберите папку на Mac, внешнем или сетевом диске") if cloud and not dest else destination_label(dest)
        self.query_one("#destination-summary", Static).update(Text(label))
        if cloud:
            self.query_one("#analysis-status", Static).update(_t("Файл или папка с Google Диска → Mac или подключённый диск."))
            self.query_one("#enqueue", Button).disabled = self.cloud_adding
        self.query_one("#native-source-folder").display = kind in ("upload", "cloud")
        self.query_one("#native-file", Button).label = _t(".torrent-файл…") if kind == "torrent" else _t("Файл…")
        self.query_one("#upload-options").display = kind == "upload"
        self.query_one("#download-options").display = kind == "link"
        self.query_one("#analyze").display = not self.preparing and not self.cloud_adding
        if not self.results:
            self.query_one("#analyze", Button).label = _t("Размер и сведения")
        self.query_one("#choose-audio-tracks").display = kind == "link" and not self.query_one("#audio-only", Checkbox).value
        self.query_one("#source-hint", Static).update(
            {
                "link": _t("Вставьте ссылку. Можно несколько — по одной на строку."),
                "torrent": _t("Вставьте magnet или выберите .torrent. Для списка magnet нужен обмен с участниками P2P."),
                "upload": _t("Выберите файл или папку на Mac, внешнем диске или в сетевом хранилище."),
                "cloud": _t("Выберите файл или папку на Google Диске."),
            }.get(kind, "")
        )
        self.refresh_download_summary()
        if not self.preparing and not self.results:
            self.query_one("#enqueue", Button).label = {
                "link": _t("Начать загрузку"),
                "upload": _t("Передать файлы"),
                "torrent": _t("Выбрать файлы торрента"),
                "cloud": (_t("Выбрать на Google Диске…") if not self.cloud_source else
                          _t("Куда сохранить…") if not self.cloud_destination else _t("Начать загрузку")),
            }.get(kind, _t("Начать загрузку"))

    def refresh_download_summary(self):
        if not self.query("#download-summary"):
            return
        kind = self.query_one("#source-kind", Select).value
        if kind == "link":
            quality = self.query_one("#quality", Select).value
            mode = self.query_one("#mode", Select).value
            text = (
                (_t("Лучшее качество") if quality == "best" else str(quality) + "p")
                + " · "
                + str(self.query_one("#container", Select).value).upper()
            )
            text += " · " + {
                "safe": _t("по одному файлу"),
                "fast": _t("параллельно"),
                "stream": _t("поток, если поддерживается"),
            }.get(mode, "")
        elif kind == "torrent":
            text = _t("Перед запуском покажем файлы, общий размер и правила раздачи.")
        elif kind == "cloud":
            text = _t("Оригиналы на Google Диске сохранятся.")
        else:
            text = (
                _t("Копирование: оригиналы останутся на месте.")
                if not self.query_one("#delete-original", Checkbox).value
                else _t("Перемещение: оригиналы удалятся после проверки результата.")
            )
        self.query_one("#download-summary", Static).update(Text(text))
        self.refresh_version_plan()

    def version_plan(self):
        from .variants import PROFILES
        if not self.versions_available():
            return None
        plan = {key: [target for target, widget in (("destination", "dest"), ("local", "local"))
                      if self.query_one("#variant-" + widget + "-" + key, Checkbox).value]
                for key in PROFILES}
        return plan if any(plan.values()) else None

    def versions_available(self):
        return self.query_one("#source-kind", Select).value == "cloud" or (
            not self.query_one("#audio-only", Checkbox).value and self.query_one("#mode", Select).value != "stream"
        )

    def variant_options(self):
        plan = self.version_plan()
        if self.companion and self.versions_available() and not plan:
            raise FlowError(_t("Выберите хотя бы одну версию и место хранения"))
        if not plan or {k: v for k, v in plan.items() if v} == {"original": ["destination"]}:
            return {"split_variants": False, "video_variants": None}
        from .variants import selection

        directory = self.query_one("#variants-local-dir", Input).value
        opts = {"split_variants": True, "video_variants": plan, "variants_local_dir": directory}
        if any("local" in targets for targets in plan.values()):
            opts["variants_local_volume"] = planned_volume(directory)
        selection(opts)
        return opts

    def refresh_version_plan(self):
        if not self.query("#version-plan"):
            return
        available = self.versions_available()
        for box in self.query(".variant-row Checkbox"):
            box.disabled = not available
        local = available and any(self.query_one("#variant-local-" + key, Checkbox).value for key in ("original", "high", "qhd", "fhd", "small"))
        self.query_one("#variants-local-folder").display = local
        from_cloud = self.query_one("#source-kind", Select).value == "cloud"
        dest = self.cloud_destination if from_cloud else self.query_one("#destination", Input).value
        cloud = remote(dest)
        target_label = (_t("На Google Drive") if dest.split(":", 1)[0] in ("gdrive", "gdrive-flow") else _t("В облако")) if cloud else _t("В выбранную папку")
        self.query_one("#variant-dest-heading", Static).update(target_label)
        labels = {"original": _t("оригинал"), "high": _t("сжатое до 4K"), "qhd": _t("сжатое 2K"), "fhd": _t("сжатое Full HD"), "small": _t("сжатое 720p")}
        plan = self.version_plan()
        lines = []
        if plan and {k: v for k, v in plan.items() if v} == {"original": ["destination"]}:
            lines.append(_t("Только оригинал · сжатие выключено"))
        elif plan:
            main = [labels[key] for key, targets in plan.items() if "destination" in targets]
            kept = [labels[key] for key, targets in plan.items() if "local" in targets]
            if main:
                lines.append(target_label + ": " + ", ".join(main) + ".")
            if kept:
                lines.append(_t("На Mac: ") + ", ".join(kept) + " → " + self.query_one("#variants-local-dir", Input).value)
            if any(key != "original" and targets for key, targets in plan.items()):
                lines.append(_t("Сжатые версии будут созданы после скачивания исходного видео."))
            if cloud and not kept:
                lines.append(_t("Копии версий на Mac не выбраны."))
        else:
            lines.append(_t("Без дополнительного сжатия · исходный файл") if available else
                         _t("Только аудио") if self.query_one("#audio-only", Checkbox).value else _t("Без сжатия · потоковый режим"))
            if available:
                lines.append(_t("Для удобного просмотра можно выбрать сжатые версии и место их хранения."))
            else:
                lines.append(_t("Версии недоступны для аудио и потокового режима; выбранные отметки сохранены."))
        if cloud and self.query_one("#movie-folders", Checkbox).value:
            lines.append(_t("В отдельную папку фильма; серии — в папку сезона."))
        elif from_cloud and self.query_one("#movie-folders", Checkbox).value and any(
            key != "original" and targets for key, targets in (plan or {}).items()
        ):
            lines.append(_t("Отдельный фильм и его версии — в одной папке."))
        self.query_one("#version-plan", Static).update(Text("\n".join(lines)))

    def reset_submission(self):
        """Only after insertion. Keep the source tab, destination and saved preferences."""
        # A programmatic reset is one UI update. Queued change events could
        # otherwise arrive after a tab switch or during window teardown.
        with self.prevent(TextArea.Changed, Input.Changed, Select.Changed, Checkbox.Changed):
            self.clear_submission_fields(config())
        self.refresh_source_ui()
        self.query_one("#new-form").scroll_home(animate=False)

    def clear_submission_fields(self, cfg):
        self.cancel_add_preview()
        self.query_one(skip_view.Options).reset_options(cfg)
        self.size_cancel.set()
        self.analysis_cancel.set()
        self.analysis_marker = uuid.uuid4().hex
        self.size_marker = self.analysis_source = self.analysis_destination = None
        self.recheck_rows = self.previous_analysis_destination = None
        self.results, self.previous_analysis, self.sources = [], [], []
        self.audio_selections.clear()
        self.cloud_source = None
        self.query_one("#sources", TextArea).load_text("")
        for key in ("series", "season", "episode", "filename", "format-id", "torrent-indices"):
            self.query_one("#" + key, Input).value = ""
        for key in ("quality", "mode", "container", "audio-format"):
            self.query_one("#" + key, Select).value = str(cfg[key.replace("-", "_")])
        for key in ("audio-only", "metadata", "thumbnail"):
            self.query_one("#" + key, Checkbox).value = cfg[key.replace("-", "_")]
        for key in ("subtitles", "audio-language"):
            self.query_one("#" + key, Input).value = cfg[key.replace("-", "_")]
        self.query_one("#variants-local-dir", Input).value = str(Path.home() / "Movies" / "Flow")
        for block in self.query("#new-form Collapsible"):
            block.collapsed = True
        for key in ("size-summary", "row-summary", "torrent-preview", "analysis-status"):
            self.query_one("#" + key, Static).update("")
        self.query_one("#analysis", DataTable).clear()
        self.query_one("#selection").display = False
        self.reset_versions()

    def reset_versions(self):
        """Compression, local copies and destructive moves are per submission."""
        self.copy_profiles = {"variant-dest-original": True}
        if self.other_profiles is not None:
            self.other_profiles = self.copy_profiles.copy()
        for box in self.query(".variant-row Checkbox"):
            box.value = box.id == "variant-dest-original"
        self.query_one("#delete-original", Checkbox).value = False
        self.query_one("#viewing-options", Collapsible).collapsed = True
        self.refresh_download_summary()

    @on(Checkbox.Changed)
    def variant_selection_changed(self, event):
        if (event.checkbox.id or "").startswith("variant-") or event.checkbox.id == "movie-folders":
            if self.is_mounted:
                self.refresh_version_plan()

    @on(Input.Changed, "#variants-local-dir")
    def local_version_folder_changed(self):
        if self.is_mounted:
            self.refresh_version_plan()

    @on(Select.Changed, "#watch-source-picker")
    def select_library_source(self, event):
        if event.value != Select.BLANK:
            self.query_one(WatchBrowser).select_source(event.value)
            event.select.clear()

    @on(Select.Changed, "#source-kind")
    def source_kind_changed(self, event):
        if event.value != Select.BLANK:
            if event.value != "link":
                self.cancel_add_preview()
            self.set_analysis_problem(None)
            boxes = list(self.query(".variant-row Checkbox"))
            if event.value in ("cloud", "upload") and self.other_profiles is None:
                self.other_profiles = {box.id: box.value for box in boxes}
                for box in boxes:
                    box.value = self.copy_profiles.get(box.id, False)
                current = self.query_one("#destination", Input).value
                if not self.cloud_destination and current and not remote(current):
                    self.cloud_destination = current
            elif event.value not in ("cloud", "upload") and self.other_profiles is not None:
                self.copy_profiles = {box.id: box.value for box in boxes}
                for box in boxes:
                    box.value = self.other_profiles[box.id]
                self.other_profiles = None
            self.refresh_recent_destinations(event.value == "cloud")
            self.size_cancel.set()
            self.size_marker = None
            if self.preparing:
                self.cancel_preparation(_t("Способ загрузки изменён. Проверьте источник и папку."))
            self.results = []
            self.analysis_source = None
            self.query_one("#analysis-status", Static).update({
                "link": _t("Нажмите «Начать загрузку». Для плейлиста откроется выбор серий."),
                "torrent": _t("Перед скачиванием выберите нужные файлы."),
                "upload": _t("Проверьте папку назначения перед передачей."),
            }.get(event.value, ""))
            self.query_one("#enqueue", Button).disabled = False
            self.query_one("#analysis", DataTable).clear()
            self.query_one("#selection").display = False
            if event.value != "upload":
                self.query_one("#delete-original", Checkbox).value = False
            self.refresh_source_ui()

    @on(Select.Changed, "#quality, #container, #mode, #audio-format")
    def option_changed(self, event):
        self.refresh_download_summary()
        if event.select.id in ("quality", "audio-format"):
            if self.results:
                self.start_sizes()
            elif self.add_preview:
                self.schedule_add_preview()

    @on(Checkbox.Changed, "#audio-only")
    def audio_size_changed(self):
        self.refresh_source_ui()
        if self.results:
            self.start_sizes()
        elif self.add_preview:
            self.schedule_add_preview()

    @on(Input.Changed, "#audio-language, #format-id")
    def format_size_changed(self):
        if not self.results:
            if self.add_preview:
                self.schedule_add_preview()
            return
        self.size_cancel.set()
        self.size_marker = None
        for row in self.results:
            row["item"].pop("_size", None)
        for i in range(self.query_one("#analysis", DataTable).row_count):
            self.query_one("#analysis", DataTable).update_cell(str(i), "size", _t("Уточняется…"))
        self.refresh_size_summary()
        if self.size_timer:
            self.size_timer.stop()
        self.size_timer = self.set_timer(0.8, self.start_sizes)

    @on(Checkbox.Changed, "#delete-original")
    def move_changed(self):
        self.refresh_download_summary()

    def refresh_queue(self):
        if not self.query("#health") or not self.query("#jobs"):
            return
        db = Database()
        jobs = db.jobs()
        from .variant_jobs import status as version_status
        group = display_group(jobs)
        for job in group:
            encoding.register_running(job, db)
        encodings = {j["id"]: encoding.status(j, db) for j in group if encoding.is_encoding(j)}
        by_id = {j["id"]: j for j in jobs}
        # The native queue changes every second. Leave its separate history
        # table and cursor alone on progress ticks. Completed siblings still
        # belong to the active batch, so always include them in the totals.
        history = [j for j in jobs if j["state"] in ("done", "cancelled")]
        history_key = [history_row_key(j) for j in history] if self.companion else None
        keep_history = self.companion and self.last_queue is not None and history_key == self.last_history
        timed = group if keep_history else jobs
        events = db.job_events([j["id"] for j in timed]) if timed else {}
        now = time.time()
        elapsed = {j["id"]: work_elapsed([j], events, now) for j in timed}
        self.transfer_graphs.sample(group)
        snapshot = [
            (
                j["id"],
                j["state"],
                int(j["progress"] * 100),
                int(j["speed"]),
                int(j["eta"]),
                j["error"],
                j["priority"],
                j["control"],
                j["bytes_done"],
                j["bytes_total"],
                j["bytes_approx"],
                j["meta"].get("_size", {}).get("bytes"),
                j["meta"].get("variant_step"),
                encodings.get(j["id"], {}).get("size") if encodings.get(j["id"]) else None,
                j["meta"].get("variant_sources_ready"),
                version_status(j, by_id),
                j.get("progress_at", 0),
                int(elapsed[j["id"]]) if elapsed[j["id"]] is not None else None,
                int(now) if j["id"] in self.transfer_graphs.histories else 0,
            )
            for j in (group if self.companion else jobs)
        ]
        if snapshot != self.last_queue or history_key != self.last_history:
            tables = [("#jobs", group)]
            if not keep_history:
                history.sort(key=lambda j: (j["finished"] or j["created"], j["created"]), reverse=True)
                tables.append(("#history-table", history))
            for selector, rows in tables:
                table = self.query_one(selector, DataTable)
                cursor = table.cursor_row
                selected_id = (table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
                               if table.row_count else None)
                if selector == "#jobs" and self.companion:
                    self.track_queue_changes(getattr(table, "menu_progress", {}), by_id)
                if selector == "#jobs" and self.companion and rows:
                    # Follow a just-finished item once. A manually selected
                    # paused or already completed row stays selected.
                    previous = getattr(table, "menu_progress", {}).get(selected_id, {})
                    current = by_id.get(selected_id)
                    if (not current or current["state"] == "cancelled"
                            or (current["state"] == "done" and previous.get("state") != "done")):
                        fallback = next((j for j in rows if j["state"] != "done"), rows[0])
                        selected_id = next((j["id"] for j in rows if j["state"] in ACTIVE), fallback["id"])
                table.clear(columns=True)
                if selector == "#jobs":
                    compact, columns = column_layout(self.size.width)
                    for label, width in columns:
                        table.add_column(label, width=width)
                    table.inline_graphs = {}
                    if self.companion:
                        table.menu_progress = {}
                else:
                    table.add_column(_t("Задание"), width=24 if self.size.width < 85 else 40)
                    table.add_columns(_t("Состояние"), _t("Назначение"))
                    if self.size.width >= 85:
                        table.add_column(_t("Размер"))
                    table.add_column(_t("Прошло"))
                for j in rows:
                    if selector == "#jobs":
                        encoded = encodings.get(j["id"])
                        eta = encoded["eta"] if encoded else transfer_eta(j, now)
                        fraction = encoded["fraction"] if encoded else j["progress"]
                        if self.companion:
                            table.menu_progress[j["id"]] = dict(id=j["id"], state=j["state"],
                                                               fraction=fraction, at=j["progress_at"] or 0)
                            if j["state"] == "error" and j["error"]:
                                table.menu_progress[j["id"]]["problem"] = explain(j["error"], j["source"])
                            elif j["state"] == "waiting_space" and j["error"]:
                                table.menu_progress[j["id"]]["problem"] = space_problem(j)
                        percent = int(fraction * 100)
                        percent_text = ("≈" if encoded and encoded["approximate_progress"] else "") + encoding.percent_label(fraction)
                        filled = min(5, max(0, round(fraction * 5)))
                        progress = Text(f"{percent_text:<4}", no_wrap=True)
                        progress.append("━" * filled, self.current_theme.primary)
                        progress.append("─" * (5 - filled), "dim")
                        graphed = j["id"] in self.transfer_graphs.histories
                        label = Text(no_wrap=True, overflow="ellipsis")
                        if j["state"] == "done":
                            label.append("✓ ", self.current_theme.primary)
                        elif graphed:
                            icon = DOWNLOAD_ICON if j["state"] == "downloading" else UPLOAD_ICON
                            label.append(icon + " ", "bold " + self.current_theme.primary)
                            # The native panel draws its own chart from recorded samples.
                            if not self.companion:
                                table.inline_graphs[j["id"]] = self.transfer_graphs.lines(
                                    j, self.size.width - (3 if self.size.width < 85 else 5), color=self.current_theme.primary)
                        label.append(queue_title(j))
                        state = _t("Останавливается") if j["control"] == "cancel" else version_status(j, by_id)
                        status = Text(state, no_wrap=True, overflow="ellipsis",
                                      style=self.current_theme.primary if graphed else "bold" if j["error"] else "")
                        cells = [
                            label,
                            status,
                            percent_text if compact else progress,
                        ]
                        fresh = j["state"] in ACTIVE and time.time() - j.get("progress_at", 0) < 8
                        if not compact:
                            amount = encoding.amount_label(encoded) if encoded else byte_progress(j)
                            if not self.companion:
                                amount = amount.replace(" ", "").replace("/", " / ")
                            cells.extend(
                                [
                                    Text(amount, no_wrap=True),
                                    encoding.rate_label(encoded["rate"], encoded["estimated_rate"]) if encoded else pretty_bytes(j["speed"]) + _t("/с") if fresh and (j["speed"] or j["bytes_done"]) else "—",
                                    ("≈ " + remaining_label(eta)) if eta is not None else "—",
                                ]
                            )
                        if compact and encoded:
                            cells[2] = Text(f"{percent_text}\n{encoding.rate_label(encoded['rate'], encoded['estimated_rate'])}\n" + encoding.amount_label(encoded).replace(' ', ''), no_wrap=True)
                        elif compact and graphed:
                            rate = pretty_bytes(j["speed"]).replace(" ", "") + _t("/с") if fresh and j["speed"] else "—"
                            cells[2] = Text(f"{percent}% {rate}", no_wrap=True)
                        elif compact and j["state"] == "queued":
                            cells[2] = Text(size_label({"bytes": j["bytes_total"], "approximate": j["bytes_approx"]})
                                            if j["bytes_total"] else byte_progress(j), no_wrap=True)
                        if compact and self.size.width >= 80:
                            cells.append(("≈ " + remaining_label(eta)) if eta is not None else "—")
                        cells.append(remaining_label(elapsed[j["id"]]))
                        height = 4 if graphed and not self.companion else 3 if compact and encoded else 1
                        table.add_row(*cells, key=j["id"], height=height)
                    else:
                        state = _t("Остались части") if j["state"] == "cancelled" and j["error"] == _t(
                            "Задание остановлено. Не все временные файлы удалось безопасно удалить.") else STATES[j["state"]]
                        cells = [Text(queue_title(j)), state, Text(j["dest"])]
                        if self.size.width >= 85:
                            cells.append(
                                size_label({"bytes": j["bytes_total"], "approximate": bool(j["bytes_approx"])})
                            )
                        cells.append(remaining_label(elapsed[j["id"]]))
                        table.add_row(*cells, key=j["id"])
                if table.row_count:
                    ids = [j["id"] for j in rows]
                    table.move_cursor(row=ids.index(selected_id) if selected_id in ids else min(cursor, len(ids) - 1))
            self.last_queue = snapshot
            self.last_history = history_key
        # The menu can defer refreshing while hidden. Select once on the
        # first real refresh, before publishing the row actions. DataTable
        # handles scrolling after layout without overriding a later click.
        if self.pending_queue_selection is not None:
            jid, self.pending_queue_selection = self.pending_queue_selection, None
            table = self.query_one("#jobs", DataTable)
            if jid in table.rows:
                table.move_cursor(row=table.get_row_index(jid), scroll=True)
        cfg = config()
        active = sum(j["state"] not in ("done", "cancelled", "error", "paused") for j in jobs)
        key = self.capacity_targets(cfg)
        if key != self.capacity_key:
            self.capacity_key = key
            self.capacity_info = {"cloud_state": "loading" if any(key[:2]) else "none",
                                  "storage_label": Path(key[2]).name if key[2] else ""}
            self.refresh_capacity()
        prefs = self.query_one(Preferences)
        if cfg["menu_bar"] != prefs.original["menu_bar"] and prefs.query("#setting-menu_bar"):
            prefs.remember(menu_bar=cfg["menu_bar"])
        # Follow a save in the other interface without losing a local preview.
        if cfg["theme"] != prefs.original["theme"] and prefs.preview_theme == prefs.original["theme"]:
            prefs.remember(theme=cfg["theme"])
            self.set_appearance(cfg["theme"], prefs.layout_name)
        self.capacity_info["mac"] = shutil.disk_usage(Path.home()).free
        health = capacity_label(self.capacity_info, active, float(cfg["min_free_gib"]), self.size.width - 2)
        self.query_one("#health", Static).update(Text(health))
        self.refresh_job_summary()
        pending = [
            j
            for j in jobs
            if j["state"] not in ("done", "cancelled", "seeding")
            and not (j["state"] == "paused" and j["kind"] == "torrent" and j["meta"].get("torrent_download_complete"))
        ]
        totals = group_totals(group, events, now)
        current_encodes = [encodings[j['id']] for j in group if encodings.get(j['id'])]
        if totals and totals['eta'] is None and len(current_encodes) == 1 and current_encodes[0]['eta'] is not None:
            totals = {**totals, 'eta': current_encodes[0]['eta'], 'eta_scope': _t('Сжатие')}
        self.query_one("#queue-totals", QueueTotals).set_totals(totals, self.size.width)
        self.queue_summary = ""
        if self.worker_failure:
            self.worker_status(self.worker_failure)
        elif pending and all(j["state"] == "paused" for j in pending):
            # A deliberate pause is already labelled on its row. An error
            # banner would move the Resume button away from the pointer.
            self.worker_status("")
        elif pending and not any(j["state"] in ACTIVE for j in pending) and (
                waiting := next((j for j in pending if j["state"] != "paused"), None)
        ) and waiting["state"] == "waiting_network":
            delay = max(0, int(waiting["next_try"] - now))
            self.worker_status(_t('Ждём соединения. Автоматическая попытка через {} с. Очередь сохранена.').format(delay))
        elif pending and not any(j["state"] in ACTIVE for j in pending) and all(
                j["state"] in ("waiting_network", "waiting_space", "waiting_disk", "error", "paused") for j in pending):
            self.worker_status(
                _t("Очередь ждёт задания «")
                + next(j["title"] for j in pending if j["state"] != "paused")[:70]
                + _t("». Нажмите «Продолжить» после исправления; «Отменить» пропустит задание.")
            )
        elif pending:
            current = next((j for j in pending if j["state"] in ACTIVE), pending[0])
            dest = destination_label(current["dest"])
            if current["kind"] == "cloud":
                route = _t("Google Диск → ") + dest
            elif current["kind"] == "upload":
                route = _t("Копирование → ") + dest if not current["options"].get("delete_original") else _t("Перемещение → ") + dest
            elif current["state"] == "downloading" and (remote(current["dest"]) or (
                    current["kind"] in ("video", "direct") and current["dest"].startswith("/Volumes/"))):
                route = _t("Сначала на Mac → ") + dest
            else:
                route = _t("Сохранить → ") + dest
            # The compact queue keeps the destination in the file details.
            # Connection warnings and worker failures above must remain visible.
            self.worker_status("" if self.companion else route)
        else:
            self.worker_status(
                _t("Обнаружен прежний статус раздачи. Проверьте состояние Transmission.")
                if any(j["state"] == "seeding" for j in jobs)
                else _t("Добавьте ссылку, торрент или файл на вкладке «Добавить».")
            )

    def capacity_targets(self, cfg):
        def configured(path):
            return path if remote(path) and path.split(":", 1)[0] + ":" in self.connected_clouds else ""
        return (configured(cfg["destination"]), configured(cfg["watch_root"]), cfg["header_volume"])

    @work(thread=True, exclusive=True, group="capacity")
    def refresh_capacity(self):
        if not self.visible_panel:
            return
        cfg = config()
        key = self.capacity_targets(cfg)
        result = capacity_snapshot(*key)
        try:
            self.app.call_from_thread(self.capacity_ready, key, result)
        except RuntimeError:
            pass  # An in-flight read may finish after the terminal closes.

    def capacity_ready(self, key, result):
        if key == self.capacity_key:
            self.capacity_info = result
            self.refresh_queue()

    @on(DataTable.RowHighlighted, "#jobs")
    def job_highlighted(self):
        self.refresh_job_summary()

    def show_youtube_action(self, area, problem):
        if self.companion:
            return
        action = (problem or {}).get("chromeAction")
        if problem and problem.get("recovery") == "chrome-folder" and problem.get("youtubeID"):
            action = "folder"
        for button in self.query("#" + area + "-youtube-login"):
            button.set_class(not action, "hidden")
            button.youtube_action = action
            if action == "folder":
                button.label = _t("Разрешить доступ к профилю Chrome…")
            elif action:
                button.label = _t("Скачать Chrome ↗") if action == "install" else _t("Войти в YouTube через Chrome…")

    def set_analysis_problem(self, problem):
        self.analysis_problem = problem
        self.show_youtube_action("analysis", problem)

    def refresh_job_summary(self):
        # A queued RowHighlighted can arrive after the table is unmounted.
        if not self.query("#jobs") or not self.query("#job-summary"):
            return
        try:
            job = self.selected_job()
        except FlowError:
            job = None
        problem = None
        if not self.companion and job and job["state"] == "error" and job["error"]:
            problem = explain(job["error"], job["source"])
        self.show_youtube_action("job", problem)
        for name in ("pause", "resume", "queue-later", "details", "cancel", "remove", "up"):
            button = self.query_one("#" + name, Button)
            button.disabled = job is None
            if name == "details":
                button.label = _t("Детали") if self.size.width < 75 else _t("Подробности")
            if job and name == "resume":
                button.disabled = job["state"] not in (
                    "queued",
                    "paused",
                    "error",
                    "waiting_network",
                    "waiting_space",
                    "waiting_disk",
                )
            if name == "resume":
                button.label = ((_t("Сейчас") if self.size.width < 85 else _t("Запустить сейчас"))
                                if job and job["state"] == "queued" else _t("Далее") if self.size.width < 75 else _t("Продолжить"))
                button.tooltip = _t("Запустить сейчас, в том числе параллельно с текущими файлами")
            if name == "queue-later":
                button.tooltip = _t("Ждать завершения текущих файлов и продолжить автоматически")
                button.disabled = job is None or job["state"] not in (
                    "paused", "error", "waiting_network", "waiting_space", "waiting_disk", "queued")
                if job and job["state"] == "queued" and not job.get("run_requested") and job["options"].get("mode", "safe") == "safe":
                    button.disabled = True
            if job and name == "pause":
                button.disabled = job["state"] in ("paused", "done", "cancelled")
            if job and name in ("up", "cancel", "remove") and job["state"] in ("done", "cancelled"):
                button.disabled = True
            if job and job["control"] in ("pause", "cancel"):
                button.disabled = name in ("pause", "resume", "queue-later", "up", "cancel", "remove")
        text = _t("Очередь пуста. Новые задания появятся здесь после запуска.")
        if job:
            text = queue_title(job) + " · " + destination_label(job["dest"])
            text += "\n" + STATES[job["state"]] + " · " + byte_progress(job)
            from .variant_jobs import details as version_details
            if job["options"].get("variant_parent"):
                text += "\n" + version_details(job, Database()).split("\n")[0]
            if job["state"] == "queued" and job.get("run_requested"):
                text += _t("\nРучной запуск запрошен; ожидает свободного места среди одновременно работающих заданий.")
            if job["state"] == "queued" and not job.get("run_requested"):
                text += _t("\nВ последовательной очереди: продолжится автоматически после текущих файлов.")
            if job["state"] == "paused":
                text += _t("\nПауза сохраняется. «В очередь» — ждать автоматически; «Продолжить» — запуск сейчас.")
            if job["state"] == "uploading" and not job["meta"].get("upload_resume_supported"):
                text += _t("\nПосле паузы эта отправка может начаться заново; потребуется подтверждение. Локальная копия сохранена.")
            if problem and (problem.get("chromeAction") or problem.get("recovery") == "chrome-folder"):
                text += "\n" + problem["title"] + "\n" + problem["steps"]
            elif job["error"]:
                text += "\n" + job["error"]
                if job["state"] == "waiting_space" and not self.companion:
                    text += "\n" + space_problem(job)["steps"]
            if job["state"] == "waiting_network":
                text += _t('\nАвтоматическая попытка через {} с. Можно нажать «Продолжить» сейчас.').format(max(0, int(job['next_try'] - time.time())))
        summary = self.query_one("#job-summary", Static)
        summary.update(Text(text))
        summary.display = bool(job and (job["error"] or job["state"] not in ("downloading", "uploading")
                                        or self.size.width < 114 or job["options"].get("variant_parent")
                                        or (job["state"] == "uploading" and not job["meta"].get("upload_resume_supported"))))

    def job_action(self, action, job):
        """Keep this exact job through any delayed confirmation."""
        if action == "remove":
            message = _t("Удалить «{}» из очереди?").format(job["title"][:72])
            if job["kind"] == "torrent" and not remote(job["dest"]):
                message += _t("\n\nFlow остановит незавершённый торрент и удалит его данные, включая уже скачанные файлы этой раздачи. Исходный .torrent останется. Отменить удаление нельзя.")
            else:
                message += _t("\n\nFlow остановит задание и удалит его временные файлы и недокачанные части. Исходники и готовые копии останутся. Отменить удаление нельзя.")
            if job["options"].get("split_variants"):
                message += _t("\nНезавершённые версии этого файла тоже будут удалены.")
            self.push_screen(Confirm(message, destructive=True),
                             lambda yes: self.queue_control(job["id"], "remove") if yes else None)
        elif action in ("pause", "resume", "queue-later", "up", "cancel"):
            action = "queue" if action == "queue-later" else action
            if action == "pause" and job["state"] == "uploading" and not job["meta"].get("upload_resume_supported"):
                self.push_screen(Confirm(_t("Эта отправка использует прежний способ передачи. После паузы файл может отправляться с начала. "
                                         "Локальная копия сохранится. Приостановить?")),
                                 lambda yes: self.queue_control(job["id"], action) if yes else None)
            elif action in ("resume", "queue") and job["meta"].get("upload_restart_key"):
                self.push_screen(Confirm(_t("Google больше не подтверждает прежнюю сессию. Отправить этот файл заново с 0%? "
                                         "Исходник сохранён.")),
                                 lambda yes: self.restart_upload(job["id"], action) if yes else None)
            else:
                self.queue_control(job["id"], action)
        elif action == "details":
            self.push_screen(Details(job))

    def queue_control(self, jid, action):
        if Database().control(jid, action) is False:
            self.refresh_queue()
            return
        if action == "remove" and self.companion:
            # The worker may still be writing. Wait for its terminal state.
            self.removing_jobs.add(jid)
        if action in ("resume", "queue", "remove"):
            self.start_worker()
        self.refresh_queue()

    def restart_upload(self, jid, action="resume"):
        from .drive_upload import forget
        job = Database().get(jid)
        key = job["meta"].get("upload_restart_key") if job else None
        if key:
            forget(key)
            Database().update_meta(jid, upload_restart_key="")
            self.queue_control(jid, action)

    def selected_job(self, history=False):
        table = self.query_one("#history-table" if history else "#jobs", DataTable)
        if not table.row_count:
            raise FlowError(_t("Выберите задание"))
        return Database().get(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)

    @on(Button.Pressed)
    async def button(self, event):
        action = event.button.id
        try:
            if action == "youtube-open":
                source = self.query_one("#sources", TextArea).text.strip()
                if self.query_one("#source-kind", Select).value == "link" and single_youtube(source):
                    self.query_one("#tabs", TabbedContent).active = "youtube"
                    self.query_one(YouTubeView).paste(source)
            elif action in {"analysis-youtube-login", "job-youtube-login", "yt-youtube-login"}:
                target = getattr(event.button, "youtube_action", None)
                if not target:
                    return
                self.query_one("#tabs", TabbedContent).active = "settings"
                prefs = self.query_one(Preferences)
                prefs.go("tools")
                if target == "folder":
                    prefs.allow_chrome_folder()
                else:
                    prefs.open_youtube()
            elif action == "prefs-language":
                message = ("Switch to English? Flow will reopen. Unsaved edits will be lost."
                           if OTHER_LANGUAGE == "en" else "Перейти на русский? Flow откроется заново. Несохранённые изменения пропадут.")
                def switch(confirmed):
                    if confirmed:
                        set_language(OTHER_LANGUAGE)
                        self.exit("language")
                self.push_screen(Confirm(message), switch)
            elif action == "setup-open":
                self.open_setup()
            elif action == "cloud-source-picker":
                self.pick_cloud_source()
            elif action == "browse" and self.query_one("#source-kind", Select).value == "cloud":
                recent = Database().setting("watch_download_folder", str(Path.home() / "Downloads"))
                self.push_screen(DestinationPicker(self.cloud_destination or recent, local_only=True),
                                 self.cloud_destination_choice)
            elif action == "storage-browse":
                field = self.query_one("#setting-destination", Input)
                self.push_screen(DestinationPicker(field.value), lambda choice: self.destination_chosen(
                    choice, lambda path: setattr(field, "value", path) if path else None))
            elif action == "browse":
                self.push_screen(
                    DestinationPicker(self.query_one("#destination", Input).value), self.destination_chosen
                )
            elif action == "edit-versions":
                panel = self.query_one("#viewing-options", Collapsible)
                panel.collapsed = False
                panel.scroll_visible(animate=False, top=True)
                self.query_one("#variant-dest-original", Checkbox).focus(scroll_visible=False)
            elif action == "variants-folder":
                self.choose_variants_folder()
            elif action in ("native-file", "native-source-folder") and self.query_one("#source-kind", Select).value == "cloud":
                self.native_cloud_source(action == "native-source-folder")
            elif action == "native-file":
                self.native_file()
            elif action == "native-source-folder":
                self.native_source_folder()
            elif action == "watch-tools":
                self.push_screen(WatchTools(self.query_one(WatchBrowser)))
            elif action == "torrent-choose":
                table = self.query_one("#analysis", DataTable)
                if table.row_count:
                    self.pick_torrent(self.results[table.cursor_row])
            elif action == "analyze":
                self.action_analyze()
            elif action == "suggest-folder":
                self.suggest_folder()
            elif action == "formats":
                self.formats()
            elif action == "choose-audio-tracks":
                self.choose_audio_tracks()
            elif action == "select-missing":
                self.select_missing()
            elif action == "accept-matches":
                rows = [r for r in self.results if r["selected"] and r["state"] == "uncertain" and r.get("file")]
                if not rows:
                    raise FlowError(_t("Выберите строки с неподтверждёнными совпадениями"))
                self.push_screen(
                    Confirm(
                        _t("Подтвердить, что выбранные существующие файлы соответствуют видео источника?\nБудет сохранено ваше сопоставление; файлы не меняются.")
                    ),
                    lambda yes: self.accept_matches(rows) if yes else None,
                )
            elif action == "enqueue":
                self.start_download()
            elif action == "stop-analysis":
                self.cancel_preparation()
            elif action in ("remove", "pause", "resume", "queue-later", "up", "cancel"):
                self.job_action(action, self.selected_job())
            elif action in ("details", "history-details"):
                self.push_screen(Details(self.selected_job(action == "history-details"),
                                         from_history=self.companion and action == "history-details"))
            elif action == "forget":
                self.confirm_forget(self.selected_job(True)["id"])
            elif action == "save-settings":
                self.save_settings()
            elif action == "doctor":
                self.diagnostics()
            elif action == "notify-test":
                self.notification_test()
            elif action == "start-worker":
                self.start_worker()
            elif action == "storage-refresh":
                self.storage_refresh()
            elif action == "watch":
                self.query_one("#watch-browser", WatchBrowser).load_folder("", True)
        except Exception as e:
            self.notify(str(e), severity="error", timeout=8)

    def picked(self, p):
        if p and self.is_running and self.screen_stack and self.query("#destination"):
            volume_identity(p)
            cfg = config()
            recent = ([p] + [x for x in cfg["recent"] if x != p])[:12]
            save_config({"destination": p, "recent": recent})
            self.query_one("#destination", Input).value = p
            self.query_one("#setting-destination", Input).value = p
            self.query_one(Preferences).remember(destination=p)
            self.refresh_recent_destinations(local_only=False)

    def pick_cloud_source(self):
        from .cloud_picker import CloudSourcePicker

        root = config()["watch_root"].split(":", 1)[0] + ":"
        self.push_screen(CloudSourcePicker(root), self.cloud_source_chosen)

    @work(thread=True, exclusive=True, group="cloud-source")
    def native_cloud_source(self, directory):
        from .drive_folders import finder_root, verified_choice

        remote_root = config()["watch_root"].split(":", 1)[0] + ":"
        try:
            root = finder_root(remote_root)
            selected = choose_folder(str(root), source=True) if directory else choose_file(initial=root)
            if selected:
                choice = verified_choice(remote_root, root, selected, directory=directory)
                self.app.call_from_thread(self.cloud_source_chosen, choice)
        except (FlowError, OSError, TimeoutError) as error:
            self.app.call_from_thread(self.cloud_source_fallback, str(error))

    def cloud_source_fallback(self, error):
        if self.query_one("#source-kind", Select).value == "cloud":
            self.notify(error, severity="warning", timeout=8)
            self.pick_cloud_source()

    def refresh_recent_destinations(self, local_only):
        cfg = config()
        choices = list(dict.fromkeys(cfg["favorites"] + cfg["recent"]))
        if local_only:
            choices = [path for path in choices if not remote(path)]
        picker = self.query_one("#favorite", Select)
        picker.display = bool(choices)
        picker.set_options([(Text(destination_label(path)), path) for path in choices])

    def cloud_destination_choice(self, choice):
        if choice:
            self.choose_cloud_destination(choice[1])

    def cloud_source_chosen(self, choice):
        if choice:
            self.cloud_source = choice
            self.refresh_source_ui()

    @work(thread=True, exclusive=True, group="cloud-destination")
    def choose_cloud_destination(self, start=None):
        try:
            initial = start or self.cloud_destination or Database().setting("watch_download_folder", str(Path.home() / "Downloads"))
            folder = choose_folder(initial)
            if folder:
                self.app.call_from_thread(self.cloud_destination_chosen, folder)
        except Exception as error:
            self.app.call_from_thread(self.notify, str(error), severity="error")

    def cloud_destination_chosen(self, folder):
        self.cloud_destination = folder
        self.refresh_source_ui()

    @work(thread=True, exclusive=True, group="cloud-enqueue")
    def enqueue_cloud(self, source, info, folder, options):
        from .cloud_download import enqueue

        try:
            db = Database()
            jid, created = enqueue(db, source, info, folder, variants=options)
            db.set_setting("watch_download_folder", folder)
        except Exception as error:
            self.app.call_from_thread(self.cloud_finished, None, False, str(error))
        else:
            self.app.call_from_thread(self.cloud_finished, jid, created, "")

    def cloud_finished(self, jid, created, error):
        self.cloud_adding = False
        if not self.is_running or not self.screen_stack or not self.query("#series"):
            return
        self.refresh_source_ui()
        if error:
            self.notify(error, severity="error", timeout=10)
            return
        if created:
            self.reset_submission()
        self.start_worker()
        self.show_queue(jid)
        self.notify(_t("Скачивание добавлено в очередь") if created else _t("Источник уже в очереди"))

    def destination_chosen(self, choice, picked=None):
        if choice:
            kind, start = choice
            if kind == "setup":
                self.open_setup()
            elif kind == "local":
                self.native_folder(start, picked)
            elif kind == "drive-finder":
                self.native_drive_folder(start, picked)
            else:
                self.push_screen(Browser(start), picked or self.picked)

    @work(thread=True, exclusive=True, group="native-folder")
    def native_drive_folder(self, start, picked=None):
        try:
            from .drive_folders import finder_root, cloud_choice

            self.app.call_from_thread(self.notify, _t("Открываем Google Drive в окне выбора папки macOS…"))
            root = finder_root(start)
            relative = start.split(":", 1)[1]
            initial = root / relative if relative else root
            selected = choose_folder(str(initial if initial.is_dir() else root))
            if selected:
                cloud = cloud_choice(start, root, selected)
                self.app.call_from_thread(picked or self.picked, cloud)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error", timeout=12)

    @work(thread=True, exclusive=True, group="native-folder")
    def native_folder(self, start, picked=None):
        try:
            selected = choose_folder(start)
            if selected:
                self.app.call_from_thread(picked or self.picked, selected)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    @on(Input.Changed, "#destination")
    def destination_changed(self, event):
        # Finder can finish in the same turn that Terminal closes. Textual
        # drains queued messages while removing the form from the screen.
        if not self.is_running or not self.screen_stack or not event.input.is_attached:
            return
        if event.value != event.input.value:
            return
        if self.query_one("#source-kind", Select).value == "cloud":
            return
        self.query_one("#destination-summary", Static).update(Text(destination_label(event.value)))
        if event.value == self.analysis_destination and not (self.preparing and self.results):
            return
        if self.results:
            self.recheck_destination(event.value)
            return
        if self.preparing:
            self.cancel_preparation(_t("Папка изменена. Нажмите «Начать загрузку»."))
        self.analysis_marker = uuid.uuid4().hex
        if self.results:
            self.results = []
            self.query_one("#analysis", DataTable).clear()
            self.query_one("#analysis-status", Static).update(_t("Папка назначения изменена. Нажмите «Начать загрузку»."))
        self.query_one("#enqueue", Button).label = _t("Начать загрузку")
        self.query_one("#enqueue", Button).disabled = False
        self.refresh_source_ui()

    def show_youtube_link(self):
        for button in self.query("#youtube-open"):
            button.set_class(self.query_one("#source-kind", Select).value != "link" or
                             not single_youtube(self.query_one("#sources", TextArea).text), "hidden")

    @on(TextArea.Changed, "#sources")
    def source_changed(self, event):
        if event.text_area.is_attached and self.screen_stack:
            self.show_youtube_link()
        edited = event.text_area.text != self.add_preview_text
        self.add_preview_text = event.text_area.text
        if (not self.is_running or not self.screen_stack or not event.text_area.is_attached
                or not self.query("#series") or event.text_area.text == self.analysis_source):
            return
        if self.preparing:
            self.cancel_preparation(_t("Ссылка изменена. Нажмите «Начать загрузку»."))
        self.set_analysis_problem(None)
        self.query_one("#analysis-status", Static).update("")
        self.query_one("#torrent-preview", Static).update("")
        self.results = []
        for key in ("series", "season", "episode", "filename"):
            self.query_one("#" + key, Input).value = ""
        self.size_cancel.set()
        self.size_marker = None
        self.analysis_source = None
        self.query_one("#analysis", DataTable).clear()
        self.query_one("#enqueue", Button).label = _t("Начать загрузку")
        self.query_one("#enqueue", Button).disabled = False
        self.query_one("#analyze", Button).label = _t("Размер и сведения")
        first = event.text_area.text.strip().splitlines()[0] if event.text_area.text.strip() else ""
        current = self.query_one("#source-kind", Select).value
        inferred = None
        if first.startswith("magnet:") or (first.lower().endswith(".torrent") and current != "upload"):
            inferred = "torrent"
        elif first.startswith(("/", "~/")):
            inferred = "upload"
        elif first.startswith(("https://", "http://")):
            inferred = "link"
        if getattr(self, "explicit_source", None) != event.text_area.text:
            self.explicit_source = None
            if inferred and inferred != current:
                self.query_one("#source-kind", Select).value = inferred
        self.query_one("#selection").display = False
        self.refresh_source_ui()
        if edited:
            self.schedule_add_preview()

    @on(Select.Changed, "#favorite")
    def favorite_changed(self, event):
        if self.is_running and self.screen_stack and event.value != Select.BLANK:
            # The current destination is already shown above this shortcut.
            event.select.value = Select.BLANK
            if self.query_one("#source-kind", Select).value == "cloud":
                self.cloud_destination_chosen(str(event.value))
            else:
                self.query_one("#destination", Input).value = str(event.value)

    @on(DataTable.RowSelected, "#analysis")
    def table_selected(self, event):
        self.toggle_selected()

    def toggle_selected(self):
        if self.preparing:
            return
        table = self.query_one("#analysis", DataTable)
        if table.row_count:
            i = table.cursor_row
            self.results[i]["selected"] = not self.results[i]["selected"]
            self.fill_analysis(i)

    def select_missing(self):
        if self.preparing:
            return
        for row in self.results:
            row["selected"] = row["state"] in ("missing", "new")
        self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)

    def fill_analysis(self, cursor=0):
        table = self.query_one("#analysis", DataTable)
        table.clear()
        labels = {
            "present": _t("Есть · ID/история"),
            "missing": _t("Отсутствует"),
            "uncertain": _t("Есть по имени · проверить"),
            "corrupt": _t("Размер/хеш отличается"),
            "new": _t("Новое задание"),
            "unavailable": _t("Накопитель отсутствует · не проверено"),
            "checking": _t("Проверяем новую папку…"),
        }
        for i, r in enumerate(self.results):
            table.add_row(
                "●" if r["selected"] else "○",
                Text(r["item"].get("title", _t("Без названия"))),
                size_label(r["item"].get("_size")),
                labels[r["state"]],
                Text(join(r.get("dest", self.analysis_destination or ""), r["file"]["Path"])
                     if r.get("file") else r.get("dest", "")),
                key=str(i),
            )
        if table.row_count:
            table.move_cursor(row=min(cursor, table.row_count - 1))
        counts = {k: sum(r["state"] == k for r in self.results) for k in ("present", "missing", "uncertain", "corrupt")}
        selected = sum(r["selected"] for r in self.results)
        self.query_one("#selection").display = bool(self.results)
        table.styles.height = min(15, len(self.results) + 2)
        self.query_one("#torrent-choose").display = any(r["kind"] == "torrent" for r in self.results)
        self.query_one("#select-missing", Button).disabled = self.preparing
        self.query_one("#suggest-folder", Button).disabled = self.preparing
        self.query_one("#accept-matches").display = any(r["state"] == "uncertain" for r in self.results)
        for control in ("formats", "suggest-folder", "select-missing"):
            self.query_one("#" + control).display = any(r["kind"] == "video" for r in self.results)
        self.query_one("#selection-actions").display = any(r["kind"] in ("video", "torrent") for r in self.results)
        self.query_one("#enqueue", Button).label = _t('Скачать выбранное ({})').format(selected)
        self.query_one("#enqueue", Button).disabled = selected == 0
        if self.preparing:
            self.query_one("#enqueue", Button).disabled = True
        self.query_one("#analyze", Button).label = (
            _t("Обновить список и совпадения") if any(r["kind"] == "video" for r in self.results) else _t("Обновить сведения"))
        self.refresh_size_summary()
        if len(self.results) == 1 and self.results[0]["state"] in ("new", "missing"):
            self.query_one("#analysis-status", Static).update(
                _t("Всё готово к запуску. Проверьте папку и нажмите «Скачать выбранное».") if selected
                else _t("Файл не выбран. Нажмите на строку, чтобы выбрать его."))
            return
        if not any(counts.values()):
            self.query_one("#analysis-status", Static).update(
                _t('Выбрано {} из {}. Enter меняет выбор строки.').format(selected, len(self.results)))
            return
        self.query_one("#analysis-status", Static).update(
            _t('Найдено {} · Выбрано {} · Не скачано {} · Уже есть {} · Есть по имени {}\nИтоговая папка каждой серии показана справа. Enter меняет выбор строки.').format(len(self.results), selected, counts['missing'], counts['present'], counts['uncertain'])
        )

    @on(Select.Changed, "#skip-mode")
    def recheck_skip(self):
        if self.is_running and self.screen_stack and self.query("#skip-mode") and self.results and self.analysis_destination and not self.preparing:
            opts = self.folder_options()
            if any(r.get("folder_key") and r["folder_key"] != folder_key(r["item"], opts)
                   for r in self.results if r["kind"] == "video"):
                self.recheck_destination(self.analysis_destination)

    def folder_options(self):
        options = config()
        options["skip_mode"] = self.query_one("#skip-mode", Select).value
        options["audio_only"] = self.query_one("#audio-only", Checkbox).value
        options["movie_folders"] = self.query_one("#movie-folders", Checkbox).value
        for key in ("series", "season"):
            value = self.query_one("#" + key, Input).value.strip()
            if value:
                options[key] = value
        return options

    def refresh_size_summary(self):
        if not self.query("#size-summary"):
            return
        all_items = [r["item"] for r in self.results]
        chosen = [r["item"] for r in self.results if r["selected"]]
        targets = list(dict.fromkeys(r["dest"] for r in self.results if r.get("dest") and r["selected"]))
        quality = self.query_one("#quality", Select).value
        label = _t("лучшее качество") if quality == "best" else str(quality) + "p"
        video_items = [r["item"] for r in self.results if r["kind"] == "video"]
        resolution = ""
        if video_items and not self.query_one("#audio-only", Checkbox).value:
            measured = [item.get("_size", {}).get("resolution") for item in video_items]
            maximum = max(filter(None, measured), key=resolution_rank, default=None)
            pending = any("_size" not in item for item in video_items)
            status = resolution_label(maximum) if maximum else (_t("уточняется…") if pending else _t("не сообщено"))
            if maximum and not all(measured):
                status += _t(' · известно для {} из {}').format(sum(bool(value) for value in measured), len(measured))
            resolution = _t('\nМаксимум у источника: {}').format(status)
        self.query_one("#size-summary", Static).update(
            Text(
                (_t('Весь список ({}): {} · Выбрано ({}): ').format(len(all_items), total_label(all_items), len(chosen))
                 + (total_label(chosen) if chosen else _t("0 Б")) if len(all_items) > 1 else
                 _t("Размер  ·  ") + total_label(all_items))
                + ("  ·  " + (_t("только аудио") if self.query_one("#audio-only", Checkbox).value else label)
                   + _t("  ·  до обработки") if video_items else "")
                + resolution
                + (_t("\nСохранение: ") + " · ".join(targets[:3])
                   + (_t(' · ещё папок: {}').format(len(targets) - 3) if len(targets) > 3 else "") if targets else "")
            )
        )
        self.refresh_row_summary()

    @on(Collapsible.Expanded, "#skip-inspection")
    @on(Button.Pressed, "#skip-reload")
    def expand_skip(self, event):
        if not self.is_running or not self.screen_stack or not self.query("#skip-options"):
            return
        control = self.query_one(skip_view.Options)
        if isinstance(event, Button.Pressed):
            event.stop()
            control.cache.pop(control.active, None)
        control.refresh_preview()

    @on(Select.Changed, "#skip-exclude")
    def exclude_skip(self, event):
        if isinstance(event.value, str) and self.is_running and self.screen_stack and self.query("#skip-options"):
            self.query_one(skip_view.Options).toggle(event.value)
            event.select.clear()

    @on(DataTable.RowHighlighted, "#analysis")
    def refresh_row_summary(self):
        from .sizes import positive
        from .watch_catalog import clock

        # RowHighlighted may still be queued after closing the form.
        if not self.query("#analysis") or not self.query("#row-summary"):
            return
        self.query_one(skip_view.Options).refresh_preview()
        index = self.query_one("#analysis", DataTable).cursor_row
        parts = []
        if 0 <= index < len(self.results):
            item = self.results[index]["item"]
            info = item.get("_size") or {}
            if self.results[index]["kind"] == "upload" and info:
                from .preview import attributes

                parts.extend(attributes(item.get("title", ""), info))
            else:
                if seconds := positive(info.get("duration") or item.get("duration")):
                    parts.append(clock(seconds))
                if info.get("picture"):
                    parts.append(_t("Выбрано ") + resolution_label(info["picture"]))
                if info.get("type"):
                    parts.append(str(info["type"])[:80])
            if info and not info.get("bytes") and not info.get("known"):
                parts.append(_t("Нет данных о размере. Попробуйте обновить сведения."))
        summary = self.query_one("#row-summary", Static)
        summary.display = bool(parts)
        prefix = _t('Строка {}  ·  ').format(index + 1) if len(self.results) > 1 else ""
        summary.update(Text(prefix + "  ·  ".join(parts)))

    def size_options(self):
        return {
            **config(),
            "quality": self.query_one("#quality", Select).value,
            "audio_only": self.query_one("#audio-only", Checkbox).value,
            "audio_format": self.query_one("#audio-format", Select).value,
            "preferred_audio": self.query_one("#audio-language", Input).value,
            "format_id": self.query_one("#format-id", Input).value,
        }

    def size_key(self, options):
        fields = ("quality", "audio_only", "audio_format", "preferred_audio", "format_id",
                  "cookie_file", "youtube_safari", "youtube_chrome_flow", "youtube_chrome_first")
        tracks = tuple(sorted((key, tuple(value)) for key, value in self.audio_selections.items()))
        login = Database().setting("youtube_login_generation") if (
            options.get("youtube_chrome_flow") or options.get("youtube_safari")) else None
        return tuple(str(options.get(k) or "") for k in fields) + (tracks, self.query_one(Preferences).youtube_revision, login)

    def cache_size(self, source, key, info):
        self.size_cache[(source, key)] = (time.monotonic(), info)
        if len(self.size_cache) > 2000:
            self.size_cache.pop(next(iter(self.size_cache)))

    def start_sizes(self):
        self.size_cancel.set()
        self.size_cancel = threading.Event()
        marker = self.size_marker = uuid.uuid4().hex
        options = self.size_options()
        self.size_options_key = self.size_key(options)
        options["selected_audio_by_source"] = self.audio_selections.copy()
        items = [(r["item"], r["kind"]) for r in self.results]
        for item, kind in items:
            item.pop("_size", None)
            cached = self.size_cache.get((item["webpage_url"], self.size_options_key)) if kind == "video" else None
            if cached and time.monotonic() - cached[0] < 600:
                item["_size"] = cached[1]
        table = self.query_one("#analysis", DataTable)
        for i in range(table.row_count):
            table.update_cell(str(i), "size", size_label(self.results[i]["item"].get("_size")))
        self.refresh_size_summary()
        missing = [(i, k) for i, k in items if "_size" not in i]
        if missing:
            self.load_sizes(marker, missing, options, self.size_cancel)

    @work(thread=True, exclusive=True, group="sizes")
    def load_sizes(self, marker, items, options, cancel):
        def resolve(entry):
            item, kind = entry
            if cancel.is_set():
                return None
            try:
                if kind == "video":
                    selections = options.get("selected_audio_by_source", {})
                    return size_details(item, {**options, "audio_tracks": selection_for(selections, item["webpage_url"])},
                                        cancel=cancel.is_set)
                if kind == "upload":
                    from .preview import local_info

                    return local_info(item["webpage_url"], cancel.is_set)
                if kind == "torrent":
                    files = item.get("torrent_info", {}).get("files", [])
                    wanted = item.get("selected_files", range(len(files)))
                    return {"bytes": sum(f["length"] for i, f in enumerate(files) if i in wanted), "approximate": False}
                from .preview import http_info

                return http_info(item["webpage_url"], cancel.is_set)
            except Exception as exc:
                return {"bytes": 0, "approximate": True, "problem": explain(exc, item["webpage_url"])}

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            # A bounded queue also lets a changed source cancel a long playlist promptly.
            pending = {}
            iterator = iter(items)
            while not cancel.is_set():
                while len(pending) < 2:
                    entry = next(iterator, None)
                    if entry is None:
                        break
                    pending[pool.submit(resolve, entry)] = entry[0]
                if not pending:
                    break
                done, _ = concurrent.futures.wait(pending, timeout=0.2, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    item = pending.pop(future)
                    info = future.result()
                    if info is not None and not cancel.is_set():
                        self.app.call_from_thread(self.size_complete, marker, item, info)

    def size_complete(self, marker, item, info):
        # A queued size result may arrive after the form has been unmounted.
        if marker != self.size_marker or self.size_cancel.is_set() or not self.query("#analysis"):
            return
        problem = info.pop("problem", None)
        item["_size"] = info
        if problem and len(self.results) == 1 and self.results[0]["item"] is item:
            self.set_analysis_problem(problem)
            self.query_one("#analysis-status", Static).update(Text(self.analysis_problem["title"]))
        elif self.analysis_problem and len(self.results) == 1 and self.results[0]["item"] is item:
            self.set_analysis_problem(None)
            self.query_one("#analysis-status", Static).update("")
        if info.get("bytes") and any(r["item"] is item and r["kind"] == "video" for r in self.results):
            self.cache_size(item["webpage_url"], self.size_options_key, info)
        table = self.query_one("#analysis", DataTable)
        for i, row in enumerate(self.results):
            if row["item"] is item and table.row_count > i:
                table.update_cell(str(i), "size", size_label(info))
        self.refresh_size_summary()

    def recheck_destination(self, target, *, launch=False):
        self.analysis_cancel.set()
        self.analysis_cancel = threading.Event()
        marker = self.analysis_marker = uuid.uuid4().hex
        rows = [dict(row) for row in (self.recheck_rows if self.recheck_rows is not None else self.results)]
        self.results = [{**row, "state": "checking", "file": None} for row in rows]
        self.preparing = True
        self.analysis_started = time.monotonic()
        self.analysis_phase = _t("Список сохранён · проверяем совпадения в новой папке…")
        if launch:
            self.query_one("#enqueue", Button).disabled = True
            self.refresh_preparation()
        else:
            self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)
        self.query_one("#analyze", Button).disabled = True
        self.query_one("#analyze").display = False
        self.query_one("#stop-analysis", Button).display = True
        self.recheck_rows = rows
        self.check_destination(marker, rows, self.analysis_destination, target, self.folder_options(),
                               self.analysis_cancel, launch)

    @work(thread=True, exclusive=True, group="destination-check")
    def check_destination(self, marker, rows, old_target, target, options, cancel, launch):
        try:
            dest = destination(target)
            videos = [r for r in rows if r["kind"] == "video"]
            checked = compare_or_wait([r["item"] for r in videos], dest, options=options,
                                      cancel=cancel.is_set) if videos else []
            iterator = iter(checked)
            result = []
            for old in rows:
                row = next(iterator) if old["kind"] == "video" else {**old, "state": "new"}
                row.update(kind=old["kind"], group=old["group"],
                           selected=checked_selection(old, row, old_target, target))
                result.append(row)
            if not cancel.is_set():
                self.app.call_from_thread(self.destination_checked, marker, result, target, launch)
        except Exception as error:
            if not cancel.is_set():
                self.app.call_from_thread(self.destination_check_failed, marker, str(error))

    def destination_checked(self, marker, rows, target, launch):
        if marker != self.analysis_marker or target != self.query_one("#destination", Input).value:
            return
        self.finish_preparation()
        self.recheck_rows = None
        self.results, self.analysis_destination = rows, target
        # Continue only the same explicit single-video request. An edit, a
        # duplicate, a new conflict or a changed choice still requires review.
        if (launch and len(rows) == 1 and rows[0]["selected"] and rows[0]["state"] == "missing"
                and self.analysis_source == self.query_one("#sources", TextArea).text
                and rows[0].get("folder_key") == folder_key(rows[0]["item"], self.folder_options())):
            self.enqueue_confirmed()
            return
        self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)

    def destination_check_failed(self, marker, error):
        if marker != self.analysis_marker:
            return
        self.finish_preparation()
        for row in self.results:
            row["state"] = "unavailable"
        self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)
        self.query_one("#enqueue", Button).disabled = True
        self.query_one("#analysis-status", Static).update(
            Text(_t("Список сохранён. Не удалось проверить новую папку: ") + error)
        )

    def cancel_add_preview(self):
        if self.add_preview_timer:
            self.add_preview_timer.stop()
            self.add_preview_timer = None
        if self.add_preview:
            self.add_preview.cancel.set()
            self.add_preview = None

    def add_preview_source(self):
        if (self.preparing or self.results or self.upload_mode or not self.visible_panel
                or len(self.screen_stack) != 1 or self.query_one("#tabs", TabbedContent).active != "new"
                or self.query_one("#source-kind", Select).value != "link"):
            return ""
        return single_youtube(self.query_one("#sources", TextArea).text)

    def schedule_add_preview(self):
        source = self.add_preview_source()
        if not source:
            self.cancel_add_preview()
            return
        key = self.size_key(self.size_options())
        current = self.add_preview
        if current and current.source == source and current.key == key and time.monotonic() < current.expires:
            return
        self.cancel_add_preview()
        self.add_preview = draft = AddPreview(source, key)

        def begin():
            if self.add_preview is not draft:
                return
            if self.add_preview_source() != source:
                self.cancel_add_preview()
                return
            settings = self.size_options()
            if self.size_key(settings) != key:
                self.cancel_add_preview()
                return
            settings["audio_tracks"] = selection_for(self.audio_selections, source)
            draft.started = True
            self.add_preview_timer = self.set_timer(90, expire)
            self.fetch_add_preview(draft, self.query_one("#sources", TextArea).text.strip(), settings)

        def expire():
            if self.add_preview is draft:
                self.cancel_add_preview()

        self.add_preview_timer = self.set_timer(.2, begin)

    @work(thread=True, group="add-preview")
    def fetch_add_preview(self, draft, link, settings):
        draft.fetch(link, settings)

    def analyze_sources(self, autostart=False, *, only=None):
        if self.preparing:
            return
        self.set_analysis_problem(None)
        self.size_cancel.set()
        raw = self.query_one("#sources", TextArea).text
        entries = [s.strip() for s in raw.splitlines() if s.strip()]
        if only is not None and not 0 <= only < len(entries):
            return
        self.analysis_index = only
        if not raw.strip():
            self.query_one("#analysis-status", Static).update(_t("Сначала вставьте ссылку или выберите исходный файл."))
            self.query_one("#sources", TextArea).focus()
            return
        try:
            destination(self.query_one("#destination", Input).value)
        except Exception as e:
            self.query_one("#analysis-status", Static).update(Text(str(e)))
            return
        marker = uuid.uuid4().hex
        self.analysis_marker = marker
        self.analysis_cancel.set()
        self.analysis_cancel = threading.Event()
        self.previous_analysis = self.results[:] if self.analysis_source == raw else []
        self.previous_analysis_destination = self.analysis_destination
        self.analysis_destination = self.query_one("#destination", Input).value
        self.analysis_source = raw
        if not self.previous_analysis:
            self.results = []
            self.query_one("#analysis", DataTable).clear()
        self.preparing = True
        self.analysis_started = time.monotonic()
        self.analysis_phase = _t("Получаем сведения об источнике…")
        self.query_one("#enqueue", Button).label = _t("Подготовка…")
        self.query_one("#enqueue", Button).disabled = True
        self.query_one("#analyze", Button).disabled = True
        self.query_one("#analyze").display = False
        self.query_one("#stop-analysis", Button).display = True
        self.refresh_preparation()
        preview = None
        targets = entries if only is None else [entries[only]]
        if not self.upload_mode and all(map(youtube_video_id, targets)):
            settings = self.size_options()
            preview = (settings, self.size_key(settings), self.audio_selections.copy())
        draft = self.add_preview
        if (draft and draft.started and preview and only is None and len(entries) == 1
                and draft.source == single_youtube(raw) and draft.key == preview[1]
                and time.monotonic() < draft.expires):
            # Transfer cancellation ownership to the foreground operation.
            # Hiding the panel no longer cancels a confirmed download.
            self.add_preview = None
            self.analysis_cancel = draft.cancel
        else:
            draft = None
        self.cancel_add_preview()
        self._analyze_sources(marker, entries[only] if only is not None else raw,
                              self.analysis_destination, self.folder_options(), autostart, self.analysis_cancel, preview,
                              draft)

    def refresh_preparation(self):
        if self.preparing and self.query("#analysis-status"):
            elapsed = int(time.monotonic() - self.analysis_started)
            self.query_one("#analysis-status", Static).update(Text(_t('{} · {} с').format(self.analysis_phase, elapsed)))

    def analysis_step(self, marker, message):
        if marker == self.analysis_marker and self.preparing:
            self.analysis_phase = message
            self.refresh_preparation()

    def finish_preparation(self):
        self.preparing = False
        self.query_one("#enqueue", Button).disabled = False
        self.query_one("#enqueue", Button).label = _t("Начать загрузку")
        self.query_one("#analyze", Button).disabled = False
        self.query_one("#analyze").display = True
        self.query_one("#stop-analysis", Button).display = False

    def cancel_preparation(self, message=None):
        if message is None:
            message = _t("Подготовка отменена. Загрузка не запущена.")
        self.analysis_cancel.set()
        self.analysis_marker = uuid.uuid4().hex
        if self.recheck_rows is None:
            self.results = []
        else:
            self.recheck_rows = None
            self.analysis_destination = None
            for row in self.results:
                row["state"] = "unavailable"
            self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)
        self.analysis_source = None
        self.finish_preparation()
        self.query_one("#enqueue", Button).disabled = bool(self.results)
        self.query_one("#analysis-status", Static).update(Text(message))

    def start_download(self):
        if self.query_one("#source-kind", Select).value == "cloud":
            if self.cloud_adding:
                return
            if not self.cloud_source:
                self.pick_cloud_source()
            elif not self.cloud_destination:
                self.choose_cloud_destination()
            else:
                options = {**self.variant_options(),
                           "movie_folders": self.query_one("#movie-folders", Checkbox).value}
                self.cloud_adding = True
                self.query_one("#enqueue", Button).disabled = True
                self.query_one("#analysis-status", Static).update(_t("Готовим копирование с Google Диска…"))
                self.enqueue_cloud(*self.cloud_source, self.cloud_destination, options)
            return
        if self.preparing:
            return
        if (
            self.results
            and self.analysis_source == self.query_one("#sources", TextArea).text
            and self.analysis_destination == self.query_one("#destination", Input).value
        ):
            self.enqueue_confirmed()
        else:
            self.analyze_sources(autostart=True)

    def enqueue_confirmed(self):
        unreviewed = next(
            (r for r in self.results if r["selected"] and r["kind"] == "torrent" and "selected_files" not in r["item"]),
            None,
        )
        if unreviewed:
            self.pick_torrent(unreviewed, launch=True)
            return
        if self.query_one("#delete-original", Checkbox).value and any(
            r["selected"] and r["kind"] == "upload" for r in self.results
        ):
            self.push_screen(
                Confirm(_t("Удалить локальные оригиналы после проверки передачи? Удаление необратимо.")),
                lambda yes: self.enqueue() if yes else None,
            )
        else:
            self.enqueue()

    @work(thread=True, exclusive=True, group="analysis")
    def _analyze_sources(self, marker, raw, raw_dest, options, autostart, cancel, preview=None, draft=None):
        source = ""
        pool = None
        stop = threading.Event()

        def cancelled():
            return cancel.is_set() or stop.is_set()

        def probe(link):
            if cancelled():
                return
            kwargs = {}
            if preview:
                kwargs["preview"] = {**preview[0], "audio_tracks": selection_for(preview[2], link)}
            try:
                if draft:
                    while not draft.ready.wait(.05):
                        if cancelled():
                            return
                    if cancelled():
                        return
                    current_key = self.app.call_from_thread(lambda: self.size_key(self.size_options()))
                    if cancelled():
                        return
                    if draft.key == current_key:
                        if draft.error:
                            raise FlowError(draft.error)
                        if draft.result is not None:
                            remember_analysis(draft.source, draft.result)
                            return draft.result
                return analyze(link, cancel=cancelled, **kwargs)
            except FlowError as exc:
                # Retry only interrupted metadata reads, never a login challenge.
                if cancelled() or not link.startswith(("https://", "http://")) or not temporary_failure(exc):
                    raise
                self.app.call_from_thread(self.analysis_step, marker, _t("Соединение прервалось. Повторяем запрос…"))
                if not cancel.wait(1) and not cancelled():
                    return analyze(link, cancel=cancelled, **kwargs)

        try:
            sources = [s.strip() for s in raw.splitlines() if s.strip()]
            dest = destination(raw_dest)
            results = []
            review = len(sources) > 1
            if preview and len(sources) > 1:
                # Limit concurrent metadata readers, never parallelize transfers.
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=3)
                futures = [pool.submit(probe, link) for link in sources]
            videos = []
            for index, source in enumerate(sources, 1):
                if cancel.is_set():
                    return
                self.app.call_from_thread(
                    self.analysis_step, marker, _t('Получаем сведения об источнике {}/{}…').format(index, len(sources))
                )
                if preview:
                    result = futures[index - 1].result() if pool else probe(source)
                    if cancel.is_set():
                        return
                    if result["kind"] != "video" or len(result["items"]) != 1 or result.get("is_playlist"):
                        raise FlowError(_t("YouTube вернул другой ролик или подборку. Проверьте ссылку на одно видео."))
                    videos.append(result)
                    continue
                if self.upload_mode and Path(source).expanduser().exists():
                    p = Path(source).expanduser().absolute()
                    result = {"kind": "upload", "items": [upload_item(p)]}
                else:
                    result = probe(source)
                    if cancel.is_set():
                        return
                review = review or result.get("is_playlist", False) or result["kind"] == "torrent"
                if result["kind"] == "torrent":
                    from .torrent import inspect

                    tid, info = inspect(source, cancel=cancel.is_set)
                    result["items"][0].update(torrent_id=tid, title=info.get("name", _t("Торрент")), torrent_info=info)
                    text = _t('Торрент · {} файлов · {}.').format(len(info.get('files', [])), pretty_bytes(info.get('totalSize', 0)))
                    if cancel.is_set():
                        return
                    self.app.call_from_thread(self.query_one("#torrent-preview", Static).update, Text(text))
                self.app.call_from_thread(
                    self.analysis_step, marker, _t('Найдено {} · Проверяем файлы в папке назначения…').format(len(result['items']))
                )
                rows = (
                    compare_or_wait(result["items"], dest, options=options, cancel=cancel.is_set)
                    if result["kind"] == "video"
                    else [{"item": i, "state": "new", "selected": True, "file": None} for i in result["items"]]
                )
                for row in rows:
                    row.update(kind=result["kind"], group=source)
                results += rows
            if preview and not cancel.is_set():
                self.app.call_from_thread(
                    self.analysis_step, marker, _t('Найдено {} · Проверяем файлы в папке назначения…').format(len(videos))
                )
                # Check each shared destination once. Preserve input order and
                # each link's scheduling group even when probes finish out of order.
                results = compare_or_wait([v["items"][0] for v in videos], dest, options=options, cancel=cancel.is_set)
                for row, link, video in zip(results, sources, videos, strict=True):
                    row.update(kind="video", group=link)
                    if video.get("preview"):
                        row["preview"] = (preview[1], video["preview"])
            if cancel.is_set():
                return
            self.app.call_from_thread(self.analysis_complete, marker, results, autostart and not review, autostart)
        except Exception as e:
            if not cancel.is_set():
                self.app.call_from_thread(self.analysis_failed, marker, str(e), source)
        finally:
            stop.set()
            if pool:
                pool.shutdown(cancel_futures=True)

    def analysis_complete(self, marker, results, autostart, requested_start=False):
        if marker != self.analysis_marker:
            return
        if (self.analysis_source != self.query_one("#sources", TextArea).text
                or self.analysis_destination != self.query_one("#destination", Input).value):
            self.cancel_preparation()
            return
        self.finish_preparation()
        previous = {r["item"]["webpage_url"]: r for r in self.previous_analysis}
        current_key = self.size_key(self.size_options()) if any("preview" in r for r in results) else None
        for row in results:
            source = row["item"]["webpage_url"]
            if cached := row.pop("preview", None):
                key, facts = cached
                if key == current_key:
                    # One metadata request also gives the queue its initial size
                    # and, for an unambiguous single audio stream, its fast path.
                    self.cache_size(source, key, facts)
                    row["item"]["_size"] = facts
            if source in previous:
                row["selected"] = checked_selection(previous[source], row,
                                                    self.previous_analysis_destination, self.analysis_destination)
        self.previous_analysis = []
        self.results = results
        start_one = autostart and len(results) == 1 and results[0]["selected"]
        # A Download click must not mount the review table and its detail
        # controls for a single video that is going straight to the queue.
        if start_one and results[0]["kind"] == "video":
            self.enqueue_confirmed()
            return
        self.fill_analysis()
        if not start_one:
            self.start_sizes()
        if len(results) == 1 and results[0]["kind"] == "torrent":
            self.pick_torrent(results[0], launch=requested_start)
            return
        if len(results) == 1:
            ep = episode(results[0]["item"], self.folder_options())
            for key in ("series", "season", "episode"):
                if ep.get(key) is not None:
                    self.query_one("#" + key, Input).value = str(ep[key])
        if start_one:
            self.enqueue_confirmed()
            return
        self.query_one("#selection", Collapsible).collapsed = False
        self.query_one("#selection", Collapsible).scroll_visible(top=True, animate=False)
        count = sum(r["selected"] for r in results)
        self.query_one("#enqueue", Button).label = _t('Скачать выбранное ({})').format(count)
        if results and all(r["state"] == "present" for r in results):
            self.query_one("#analysis-status", Static).update(_t("Все найденные видео уже есть в выбранной папке."))

    def pick_torrent(self, row, launch=False):
        if row["kind"] != "torrent":
            self.notify(_t("Выберите строку торрента"), severity="warning")
            return
        from .ui_torrent import TorrentPicker

        item = row["item"]

        def selected(choice):
            if choice is None:
                self.query_one("#analysis-status", Static).update(
                    _t("Торрент не запущен. Выбор файлов можно открыть повторно.")
                )
                return
            item["selected_files"] = choice["indices"]
            item["torrent_policy"] = choice["policy"]
            files = item["torrent_info"]["files"]
            item["_size"] = {
                "bytes": sum(f["length"] for i, f in enumerate(files) if i in choice["indices"]),
                "approximate": False,
            }
            row["selected"] = bool(choice["indices"])
            self.fill_analysis()
            self.query_one("#enqueue", Button).label = _t("Начать загрузку торрента")
            self.query_one("#analysis-status", Static).update(
                _t('Выбрано файлов торрента: {}. Назначение: ').format(len(choice['indices']))
                + destination_label(self.analysis_destination)
            )
            if launch:
                self.enqueue_confirmed()

        self.push_screen(
            TorrentPicker(
                item["torrent_info"],
                self.analysis_destination,
                selected=item.get("selected_files"),
                policy=item.get("torrent_policy"),
                launch=launch,
            ),
            selected,
        )

    def analysis_failed(self, marker, error, source=""):
        if marker != self.analysis_marker:
            return
        self.finish_preparation()
        self.results = self.previous_analysis
        if self.results:
            self.analysis_destination = None
            self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)
            self.query_one("#enqueue", Button).disabled = True
        from .safety import redacted

        error = redacted(error)
        help_info = explain(error, source)
        self.set_analysis_problem(help_info)
        if self.companion:
            self.query_one("#analysis-status", Static).update(Text(self.analysis_problem["title"]))
            return
        if help_info["action"] in ("tools", "updates"):
            self.query_one("#analysis-status", Static).update(Text(help_info["title"] + "\n" + help_info["steps"]))
            return
        lowered = error.lower()
        if any(x in lowered for x in ("clip was deleted", "video has been removed", "video is unavailable")):
            error = _t("Источник сообщает, что видео удалено или недоступно. Проверьте ссылку на сайте.")
        elif any(x in lowered for x in ("invalid_grant", "token has been expired", "invalid credentials")):
            error = _t("Нужно повторно подключить Google Drive. Откройте диагностику в настройках. Загрузка не началась.")
        self.query_one("#analysis-status", Static).update(Text(_t("Не удалось подготовить загрузку: ") + error))
        self.notify(_t("Загрузка не началась. Причина показана над кнопкой запуска."), severity="error")

    @work(thread=True)
    def accept_matches(self, rows):
        try:
            from .storage import stat_file

            dest = destination(self.query_one("#destination", Input).value)
            for r in rows:
                path = join(r.get("dest", dest), r["file"]["Path"])
                actual = stat_file(path)
                if not actual or actual["IsDir"] or actual["Size"] <= 0:
                    raise FlowError(_t("Файл исчез или пуст; сопоставление не сохранено"))
                Database().record(
                    {**r["item"], "confirmed_by_user": True}, path, actual["Size"], actual.get("Hashes", {})
                )
                r["state"] = "present"
                r["selected"] = False
            self.app.call_from_thread(self.fill_analysis)
            self.app.call_from_thread(self.notify, _t('Подтверждено соответствий: {}').format(len(rows)))
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    @work(thread=True)
    def choose_variants_folder(self):
        try:
            initial = self.app.call_from_thread(lambda: self.query_one("#variants-local-dir", Input).value)
            chosen = choose_folder(initial)
            if chosen:
                self.app.call_from_thread(setattr, self.query_one("#variants-local-dir", Input), "value", chosen)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    def enqueue(self):
        selected = [r for r in self.results if r["selected"]]
        if not selected:
            self.query_one("#analysis-status", Static).update(
                _t("Ничего не выбрано. Отметьте нужные строки в списке видео.")
            )
            return
        try:
            dest = destination(self.query_one("#destination", Input).value)
            folder_options = self.folder_options()
            skip_options = self.query_one(skip_view.Options).options()
            if (not folder_options["audio_only"] and skip_options["skip_mode"] != "original"
                    and not skip.selected(skip_options)
                    and any(skip.youtube_video_id(r["item"]["webpage_url"]) for r in selected if r["kind"] == "video")):
                raise FlowError(_t("Выберите хотя бы одну категорию Flow Skip."))
            if any(r.get("dest") and r.get("folder_key") != folder_key(r["item"], folder_options)
                   for r in selected if r["kind"] == "video"):
                launch = len(self.results) == 1 and selected[0]["state"] == "missing"
                # The completion guard compares the draft text verbatim. The
                # worker expands "~" and normalizes trailing separators itself.
                self.recheck_destination(self.query_one("#destination", Input).value, launch=launch)
                if not launch:
                    self.notify(_t("Параметры сериала изменены. Проверяю итоговые папки; затем нажмите загрузку ещё раз."))
                return
            opts = {
                **config(),
                "quality": self.query_one("#quality", Select).value,
                "container": self.query_one("#container", Select).value,
                "mode": self.query_one("#mode", Select).value,
                "audio_only": self.query_one("#audio-only", Checkbox).value,
                "metadata": self.query_one("#metadata", Checkbox).value,
                "thumbnail": self.query_one("#thumbnail", Checkbox).value,
                "audio_format": self.query_one("#audio-format", Select).value,
                "format_id": self.query_one("#format-id", Input).value,
                "audio_language": self.query_one("#audio-language", Input).value,
                "subtitles": self.query_one("#subtitles", Input).value,
                "delete_original": self.query_one("#delete-original", Checkbox).value,
                "movie_folders": self.query_one("#movie-folders", Checkbox).value,
                "volume": planned_volume(dest),
            }
            opts.update(self.variant_options())
            if (opts["video_variants"] and opts["delete_original"]
                    and "destination" not in opts["video_variants"].get("original", [])):
                raise FlowError(_t("Для перемещения с удалением исходника выберите оригинал в назначение. Иначе используйте копирование."))
            for key in ("series", "season"):
                if self.query_one("#" + key, Input).value:
                    opts[key] = self.query_one("#" + key, Input).value
            if len(selected) == 1:
                if self.query_one("#episode", Input).value:
                    opts["episode"] = self.query_one("#episode", Input).value
                if self.query_one("#filename", Input).value:
                    from .safety import filename

                    opts["name"] = filename(self.query_one("#filename", Input).value)
            groups = {r["group"]: uuid.uuid4().hex for r in selected}
            if len(selected) > 1 and all(r["kind"] == "torrent" for r in selected):
                torrent_group = uuid.uuid4().hex
                groups = dict.fromkeys(groups, torrent_group)
            db = Database()
            # This runs on the form thread. Avoid decoding every completed
            # download's metadata and reconstructing its variant tree.
            with db.connect() as conn:
                active = {(kind, src, dest): jid for jid, kind, src, dest in conn.execute(
                    "SELECT id,kind,source,dest FROM jobs WHERE state NOT IN ('done','cancelled','error')"
                )}
            added = 0
            first_added = None
            first_existing = None
            for r in selected:
                item = r["item"]
                options = opts.copy()
                target = r.get("dest", dest)
                if item.get("_size", {}).get("bytes"):
                    options["expected_bytes"] = item["_size"]["bytes"]
                source = item["webpage_url"]
                identity = r["kind"], source, target
                if identity in active:
                    first_existing = first_existing or active[identity]
                    continue
                if r["kind"] == "torrent":
                    raw = self.query_one("#torrent-indices", Input).value.strip()
                    if raw:
                        options["torrent_files"] = [int(x.strip()) for x in raw.split(",")]
                    if "selected_files" in item:
                        options["torrent_files"] = item["selected_files"]
                        options["torrent_policy"] = item["torrent_policy"]
                    if any(
                        j["kind"] == "torrent"
                        and j["meta"].get("torrent_id") == item.get("torrent_id")
                        and j["state"] not in ("cancelled", "done")
                        for j in db.jobs()
                    ):
                        raise FlowError(_t("Этот торрент уже находится в очереди"))
                if r["kind"] == "upload":
                    options["source_volume"] = volume_identity(source)
                    options["preserve_source_folder"] = not options["delete_original"]
                    if options["delete_original"] and synced(Path(source)):
                        raise FlowError(_t("Оригинал в синхронизируемой папке: выберите копирование"))
                if r["kind"] == "video":
                    from .audio import preferred

                    options.update(self.query_one(skip_view.Options).options(source))
                    options["preferred_audio"] = options.pop("audio_language")
                    preferred(options["preferred_audio"])
                    tracks = selection_for(self.audio_selections, source)
                    if tracks and not options["format_id"] and not options["audio_only"]:
                        options["audio_tracks"] = tracks
                    elif single := item.get("_size", {}).get("single_audio_at"):
                        options["single_audio_at"] = single
                    output_name(item, options)
                jid = db.add(
                    r["kind"],
                    source,
                    item.get("title", source),
                    target,
                    options,
                    item,
                    groups[r["group"]] if len(selected) > 1 else None,
                )
                first_added = first_added or jid
                added += 1
                active[identity] = jid
            save_config({"destination": dest, "movie_folders": opts["movie_folders"]})
            if added:
                remaining = []
                if self.analysis_index is not None and self.analysis_source:
                    entries = [s.strip() for s in self.analysis_source.splitlines() if s.strip()]
                    remaining = [s for i, s in enumerate(entries) if i != self.analysis_index]
                self.reset_submission()
                if remaining:
                    self.query_one("#sources", TextArea).load_text("\n".join(remaining))
            self.start_worker()
            if not added:
                self.query_one("#analysis-status", Static).update(_t("Эти задания уже находятся в очереди"))
            self.show_queue(first_added or first_existing)
            self.notify(_t('Добавлено заданий: {}').format(added) if added else _t("Эти задания уже находятся в очереди"))
        except Exception as e:
            self.query_one("#analysis-status", Static).update(Text(_t("Не удалось добавить задание: ") + str(e)))
            self.notify(str(e), severity="error")

    def suggest_folder(self):
        if self.preparing:
            self.notify(_t("Дождитесь проверки выбранной папки."))
            return
        if not self.results:
            self.notify(_t("Сначала проанализируйте источник"), severity="warning")
            return
        current, proposed, matched = self.folder_proposal()
        if matched:
            self.notify(_t("В выбранной папке уже найдены совпадения. Папка и отметки сохранены."))
            return
        if proposed == current:
            self.notify(_t("Папка уже выбрана. Список и результаты проверки сохранены."))
            return
        if proposed:
            self.push_screen(
                Confirm(_t("Использовать предложенную папку?\n") + proposed),
                lambda yes: self.picked(proposed) if yes else None,
            )
        else:
            self.notify(_t("Источник не сообщил достаточно данных о сериале или плейлисте"))

    def folder_proposal(self):
        row = self.results[0]
        item, cfg = row["item"], self.folder_options()
        current = destination(self.query_one("#destination", Input).value)
        planned = row.get("dest") if row.get("folder_key") == folder_key(item, cfg) else None
        matched = planned == current and any(r.get("file") for r in self.results)
        proposed = planned if planned and planned != current else suggested_folder(current, item, cfg)
        return current, proposed, matched

    def save_settings(self, *, hide_confirmed=False, mapping_confirmed=False):
        prefs = self.query_one(Preferences)
        prefs.error("")
        changes = prefs.values()
        if changes is None:
            return
        if changes.get("menu_bar") is False and not hide_confirmed:
            def confirm_hide(yes):
                if yes:
                    self.save_settings(hide_confirmed=True)
                else:
                    prefs.remember(menu_bar=config()["menu_bar"])

            message = _t("Скрыть значок Flow? При запуске Flow.app откроется Терминал. "
                         "Чтобы вернуть значок, выполните в Терминале команду ~/.local/bin/flow menubar on")
            self.push_screen(Confirm(message), confirm_hide)
            return
        if changes.get("torrent_port_mapping") is True and not mapping_confirmed:
            from .torrent_preferences import mapping_consent

            def confirm_mapping(yes):
                if yes:
                    self.save_settings(hide_confirmed=hide_confirmed, mapping_confirmed=True)
                else:
                    prefs.remember(torrent_port_mapping=config()["torrent_port_mapping"])

            self.push_screen(Confirm(mapping_consent()), confirm_mapping)
            return
        invalid = "destination"
        try:
            if changes.get("menu_bar"):
                from .menubar import allow_launch
                allow_launch()
            if "destination" in changes:
                changes["destination"] = destination(changes["destination"])
                volume_identity(changes["destination"])
            invalid = "watch_root"
            if "watch_root" in changes:
                changes["watch_root"] = destination(changes["watch_root"])
            invalid = "temp_dir" if "temp_dir" in changes else None
            recheck_workspace = save_config(changes)
        except (ValueError, OSError, FlowError) as exc:
            prefs.error(str(exc), invalid)
            return
        prefs.remember(**changes)
        if "torrent_port_mapping" in changes:
            prefs.port_action(changes["torrent_port_mapping"])
        for key in skip.DEFAULTS.keys() & changes.keys():
            self.query_one("#"+key.replace("_", "-")).value = changes[key]
        for name, key in (("quality", "quality"), ("container", "container"), ("mode", "mode"),
                          ("audio-format", "audio_format"), ("audio-only", "audio_only"),
                          ("metadata", "metadata"), ("thumbnail", "thumbnail"), ("movie-folders", "movie_folders"),
                          ("audio-language", "audio_language"), ("subtitles", "subtitles"), ("destination", "destination")):
            if key in changes:
                self.query_one("#" + name).value = changes[key]
        if "destination" in changes and not remote(changes["destination"]):
            self.cloud_destination = changes["destination"]
        if "watch_show_progress" in changes:
            browser = self.query_one("#watch-browser", WatchBrowser)
            browser.show_progress = changes["watch_show_progress"]
            if self.companion:
                self.viewing_changed(browser)
        if "watch_root" in changes:
            self.query_one("#library-summary", Static).update(Text(destination_label(changes["watch_root"])))
            self.query_one("#watch-browser", WatchBrowser).loaded = False
        if "autostart" in changes:
            from .services import configure_autostart
            configure_autostart(changes["autostart"])
        if changes.get("background"):
            from .services import ensure_worker
            ensure_worker()
        elif recheck_workspace:
            self.start_worker()
        if changes.get("menu_bar"):
            from .menubar import start_if_enabled
            start_if_enabled()
        self.notify(_t("Настройки сохранены"))

    def confirm_forget(self, jid):
        self.push_screen(
            Confirm(_t("Удалить только запись из истории? Файлы останутся.")),
            lambda yes: self.forget(jid) if yes else None,
        )

    def forget(self, jid):
        accepted = Database().control(jid, "forget")
        if self.companion and accepted is not False:
            self.note_row_event("history-table", "removedIDs", jid)
        self.refresh_queue()

    @work(thread=True)
    def start_worker(self):
        try:
            from .services import ensure_worker

            ensure_worker()
            self.app.call_from_thread(
                self.worker_status, _t("Обработчик работает. Состояние каждого задания показано в таблице.")
            )
        except Exception as e:
            self.app.call_from_thread(
                self.worker_status,
                _t("Обработчик не запустился: ") + str(e) + _t(" Задания сохранены; повторите запуск кнопкой «Продолжить»."),
            )
            self.app.call_from_thread(self.notify, str(e), severity="error")

    def worker_status(self, message):
        if message.startswith(_t("Обработчик не запустился")):
            self.worker_failure = message
        elif message.startswith(_t("Обработчик работает")):
            self.worker_failure = ""
        if self.query("#queue-status"):
            self.query_one("#queue-status", Static).update(
                Text((self.queue_summary + "\n" if self.queue_summary else "") + message)
            )

    @work(thread=True)
    def diagnostics(self):
        from .services import doctor

        result = doctor()
        text = "\n".join(("✓ " if ok else "! ") + name + " · " + detail for name, ok, detail in result)
        self.app.call_from_thread(self.query_one("#diagnostics", Static).update, Text(text))

    @work(thread=True)
    def notification_test(self):
        from .services import notify

        notify("Flow", _t("Загрузки под контролем. Проверка уведомлений."), "test", 0)
        self.app.call_from_thread(
            self.notify, _t("Уведомление отправлено macOS; отображение зависит от разрешений и фокусирования")
        )

    @work(thread=True)
    def watch(self):
        try:
            from .watch import start

            start(config()["watch_root"])
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    @work(thread=True)
    def storage_refresh(self):
        try:
            try:
                names = remotes()
                self.app.call_from_thread(setattr, self, "connected_clouds", set(names))
                clouds = ", ".join(names) or _t("Подключите Google Диск в быстрой настройке.")
            except (FlowError, RuntimeError, OSError):
                clouds = _t("Облака недоступны. Для Google Диска проверьте rclone в диагностике.")
            from .capacity import mounted_volumes
            disks = mounted_volumes()
            favorites = config()["favorites"]
            text = _t("Облака: ") + clouds
            if disks:
                text += _t("\n\nНакопители: ") + ", ".join(disks)
            if favorites:
                text += _t("\n\nИзбранное:\n") + "\n".join(favorites)
            self.app.call_from_thread(self.query_one("#storage-list", Static).update, Text(text))
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    @work(thread=True)
    def native_file(self):
        try:
            kind = self.query_one("#source-kind", Select).value
            if kind == "upload":
                path = choose_file(initial=self.local_source_start())
                if path:
                    Database().set_setting("local_source_directory", str(Path(path).parent))
            else:
                path = choose_file(torrent=kind == "torrent")
            if path:
                self.app.call_from_thread(self.query_one("#sources", TextArea).load_text, path)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    def local_source_start(self):
        recent = Database().setting("local_source_directory", "")
        if recent and Path(recent).is_dir():
            return recent
        return "/Volumes" if Path("/Volumes").is_dir() else str(Path.home())

    @work(thread=True)
    def native_source_folder(self):
        try:
            path = choose_folder(self.local_source_start(), source=True)
            if path:
                Database().set_setting("local_source_directory", str(Path(path)))
                self.app.call_from_thread(self.query_one("#sources", TextArea).load_text, path)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    def library_chosen(self, path):
        if path:
            if not remote(path):
                self.notify(_t("Для просмотра выберите папку Google Drive"), severity="warning")
                return
            self.query_one("#library-summary", Static).update(Text(destination_label(path)))
            self.query_one("#setting-watch_root", Input).value = path
            save_config({"watch_root": path})
            self.query_one(Preferences).remember(watch_root=path)
            self.query_one("#watch-browser", WatchBrowser).load_folder("", source="drive")

    def choose_audio_tracks(self):
        from .audio import preferred

        if self.query_one("#format-id", Input).value:
            raise FlowError(_t("Очистите точный ID формата, чтобы выбрать дорожки отдельно."))
        raw = self.query_one("#sources", TextArea).text.splitlines()
        if not any(line.strip() for line in raw):
            raise FlowError(_t("Сначала вставьте ссылку на видео."))
        row = self.results[self.query_one("#analysis", DataTable).cursor_row] if self.results else None
        source = next(line.strip() for line in raw if line.strip())
        if row:
            source = row["item"]["webpage_url"]
        opts = self.size_options()
        languages = preferred(opts["preferred_audio"])
        if not self.companion:
            self.notify(_t("Получаем список аудиодорожек…"))
        self.load_audio_tracks(source, languages, opts["quality"])

    @work(thread=True, exclusive=True, group="audio-tracks")
    def load_audio_tracks(self, source, languages, quality):
        from textual.worker import get_current_worker
        from .audio import catalog, choose

        worker = get_current_worker()

        def present(func, *args, **kwargs):
            # The blocking probe can outlive its originating field or menu.
            if not worker.is_cancelled and (not self.companion or (
                    self.visible_panel and len(self.screen_stack) == 1 and self.query_one("#tabs").active == "new")):
                func(*args, **kwargs)

        try:
            info = video_details(source)
            if worker.is_cancelled:
                return
            rows = catalog(info, probe_embedded=True, quality=quality)
            if not rows:
                raise FlowError(_t("Источник не предоставил список отдельных дорожек."))
            canonical = info.get("webpage_url") or source
            selected = selection_for(self.audio_selections, canonical) or self.audio_selections.get(source, [])
            available = {row["id"] for row in rows}
            checked = [track for track in selected if track in available]
            checked = checked or [row["id"] for row in choose(rows, languages)] or [rows[0]["id"]]
            dialog = AudioPicker(info.get("title") or _t("Видео"), rows, checked)
            self.app.call_from_thread(present, self.push_screen, dialog, lambda result: self.audio_picked(source, canonical, result))
        except Exception as error:
            self.app.call_from_thread(present, self.notify, str(error), severity="warning", timeout=8)

    def audio_picked(self, source, canonical, result):
        if result is None:
            return
        video = youtube_video_id(source) or youtube_video_id(canonical)
        if video:
            self.audio_selections = {key: val for key, val in self.audio_selections.items()
                                     if youtube_video_id(key) != video}
        for key in {source, canonical}:
            if result:
                self.audio_selections[key] = result
            else:
                self.audio_selections.pop(key, None)
        self.notify(_t('Выбрано аудиодорожек: {}').format(len(result)) if result else _t("Аудио: автовыбор"))
        if self.results:
            self.start_sizes()
        elif self.add_preview:
            self.schedule_add_preview()

    @work(thread=True)
    def formats(self):
        try:
            source = self.query_one("#sources", TextArea).text.splitlines()[0]
            data = video_details(source)
            rows = []
            for f in data.get("formats", []):
                rows.append(
                    f"{f.get('format_id')} · {f.get('resolution', _t('аудио'))} · {f.get('ext')} · {f.get('vcodec')} / {f.get('acodec')} · {f.get('language', '')}"
                )
            message = (
                _t("Доступные форматы\n\n")
                + "\n".join(rows)
                + _t("\n\nВыберите разрешение и контейнер в форме. MP4 сам по себе не гарантирует поддержку кодека проигрывателем.")
            )
            self.app.call_from_thread(self.push_screen, Confirm(message))
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")
