from __future__ import annotations

import json
import shutil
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
from textual.theme import Theme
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
    Switch,
    TabbedContent,
    TabPane,
    TextArea,
)
from . import __version__
from .catalog import analyze, audit, compare_or_wait, episode, folder_key, import_library, output_name, upload_item, video_details, size_details, suggested_folder
from .config import GIB, config, pretty_bytes, save_config
from .db import ACTIVE, Database, STATES
from .dialogs import choose_folder, choose_file
from .safety import FlowError, destination, join, remote, safe_relative, synced, volume_identity, planned_volume
from .storage import listing, mkdir, remotes
from .sizes import size_label, total_label, byte_progress, resolution_label, resolution_rank
from .transfer_graph import TransferGraphs
from .history import history_window
from .history_view import HistoryGraph, clock
from .queue_view import QueueTable, QueueTotals, column_layout, remaining_label
from .queue_stats import display_group, group_totals, work_elapsed, transfer_eta
from .capacity import capacity_snapshot, capacity_label
from . import encoding_status as encoding
from .watch_view import WatchBrowser
from .help_view import HelpView
from .update_view import UpdatePanel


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
        return "Выберите папку на MacBook, внешнем накопителе или в облаке."
    if remote(path):
        name, folder = path.split(":", 1)
        title = {"gdrive": "Google Drive · gdrive", "gdrive-flow": "Google Drive"}.get(name, name)
        return f"{title} › {folder or 'Мой диск'}"
    expanded = str(Path(path).expanduser().absolute())
    if expanded.startswith("/Volumes/"):
        return "Внешний диск › " + expanded.removeprefix("/Volumes/")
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


class Confirm(ModalScreen[bool]):
    def __init__(self, message):
        super().__init__()
        self.message = message

    def compose(self):
        with Vertical(id="dialog"):
            yield Static(self.message)
            with Horizontal(classes="buttons"):
                yield Button("Подтвердить", id="yes", variant="primary")
                yield Button("Отмена", id="no")

    @on(Button.Pressed)
    def pressed(self, event):
        self.dismiss(event.button.id == "yes")


class Details(ModalScreen):
    BINDINGS = [("escape", "close", "Закрыть")]

    def __init__(self, job):
        super().__init__()
        self.job = job
        self.phase = "encoding" if encoding.is_encoding(job) else job["state"] if job["state"] in ("downloading", "uploading", "processing") else "downloading"
        with Database().connect() as c:
            last = c.execute("SELECT phase FROM transfer_samples WHERE job_id=? ORDER BY at DESC LIMIT 1", (job["id"],)).fetchone()
        if last and job["state"] not in ("downloading", "uploading", "processing"):
            self.phase = last["phase"]
        self.period = None
        self.follow_phase = True
        self.window = None
        self.history_key = None

    def compose(self):
        with Vertical(id="details-dialog"):
            yield Static(Text(queue_title(self.job)), classes="section")
            with VerticalScroll(id="details-body"):
                yield Static("", id="detail-status")
                with Horizontal(id="detail-selectors"):
                    yield Select([("Скачивание", "downloading"), ("Google Диск / облако", "uploading"),
                                  ("Подготовка / локальная копия", "processing"), ("Сжатие видео", "encoding")], value=self.phase, allow_blank=False, id="detail-phase")
                    yield Select([("1 минута", "60"), ("10 минут", "600"), ("1 час", "3600"),
                                  ("Всё время", "all")], value="all", allow_blank=False, id="detail-period")
                yield Static("", id="detail-current-speed")
                yield HistoryGraph(self.job["id"], self.phase, id="detail-graph")
                yield Static("", id="detail-chart-note", classes="muted")
                yield Static("", id="detail-stats")
                yield Static("", id="detail-file", classes="muted")
                if self.job["kind"] == "torrent":
                    yield Button("Изменить выбранные файлы…", id="torrent-info", disabled=self.job["state"] != "paused")
                with Collapsible(title="Технические сведения", collapsed=True):
                    yield Static(Text(json.dumps({"источник": self.job["source"], "попыток": self.job["attempts"],
                        "настройки": self.job["options"], "события": Database().events(self.job["id"])},
                        ensure_ascii=False, indent=2)))
            yield Button("Закрыть", id="close")

    def on_mount(self):
        self.refresh_details()
        self.set_interval(1, self.refresh_details)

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
        self.history_key = None
        self.refresh_details()

    def on_resize(self):
        self.history_key = None
        if self.query("#detail-graph"):
            self.refresh_details()

    def refresh_details(self):
        if not self.query("#detail-graph"):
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
        key = (int(time.time()) if phase == self.phase else None, job["state"], self.phase, self.period, columns)
        if self.history_key != key:
            with db.connect() as c:
                self.window = history_window(c, job["id"], self.phase, self.period, columns,
                                             live=phase == self.phase)
            graph.set_window(self.window, self.phase)
            self.history_key = key
        self.query_one("#detail-chart-note", Static).update("Линия — замеры движка. Наведение — реальный замер, время по часам Mac." if self.period == 60 else "Линия — сглаженная средняя; приглушённые точки — пики и просадки. Наведение — реальный замер, время по часам Mac.")
        self.query_one("#detail-status", Static).update(Text(STATES[job["state"]] + (" · " + job["meta"]["active_variant"] if job["meta"].get("active_variant") else "") + " · " + (("≈" if encoded["approximate_progress"] else "") + encoding.percent_label(encoded["fraction"]) if encoded else encoding.percent_label(job["progress"])) + " · " + (encoding.amount_label(encoded) if encoded else byte_progress(job))))
        current = "Сейчас: —"
        if phase == self.phase and self.phase in ("downloading", "uploading", "processing", "encoding"):
            if (encoded["fresh"] if self.phase == "encoding" and encoded else 0 <= time.time() - job.get("progress_at", 0) < 8):
                if self.phase == "encoding":
                    current = "Темп: " + (encoding.rate_label(encoded["rate"], encoded["estimated_rate"]) if encoded else "—")
                else:
                    current = f"Сейчас: {pretty_bytes(job['speed'])}/с"
            else:
                current += " · нет свежего замера"
        self.query_one("#detail-current-speed", Static).update(Text(current))
        w = self.window
        stats = (f"Средняя замеров: {pretty_bytes(w['average'])}/с    Максимум: {pretty_bytes(w['peak'])}/с\n"
                 f"Замеров за период: {w['count']}    Запись: {clock(w['first'], True)} — {clock(w['last'], True)}"
                 if w and w["count"] else "Средняя и максимум неизвестны: за этот период нет записанных замеров.")
        if self.phase == "encoding":
            self.query_one("#detail-chart-note", Static).update("Секунд видео за секунду работы. График рассчитан по изменению обработанной длительности; прежние отсутствующие замеры не восстанавливаются.")
            stats = (f"Средняя замеров: {encoding.rate_label(w['average'])}    Максимум: {encoding.rate_label(w['peak'])}" if w and w["count"] else "График появится по новым замерам обработки видео.")
        self.query_one("#detail-stats", Static).update(Text(current + "\n" + stats))
        events = db.job_events([job["id"]])
        elapsed = work_elapsed([job], events)
        dates = []
        from datetime import datetime
        for label, at in (("Добавлен", job["created"]), ("Завершён", job.get("finished"))):
            if at:
                dates.append(label + ": " + datetime.fromtimestamp(at).astimezone().strftime("%d.%m.%Y %H:%M:%S"))
        eta = encoded["eta"] if encoded else transfer_eta(job)
        info = (f"Прошло активного времени: {remaining_label(elapsed)}    "
                f"Осталось: {'≈ ' + remaining_label(eta) if eta is not None else '—'}\n"
                + " · ".join(dates) + "\nНазначение: " + destination_label(job["dest"]))
        if job['kind'] == 'cloud':
            info += '\nСохранение выбранного файла с Google Drive без изменения качества. Облачный оригинал остаётся.'
            if job['meta'].get('cloud_cached_source'):
                info += '\nИспользуется уже подготовленная копия на Mac; повторное скачивание не требуется.'
        if encoded:
            info += "\n\n" + encoding.description(encoded)
        if job["meta"].get("active_variant") and job["state"] == "processing":
            info += "\nПодготавливается версия видео. После паузы незавершённое сжатие этой версии начнётся заново; готовые версии и подтверждённая отправка сохраняются."
        if job["state"] == "uploading":
            info += ("\nПауза: подтверждённые Google байты сохраняются для продолжения." if job["meta"].get("upload_resume_supported")
                     else "\nЭта отправка может начаться заново после паузы; приложение предупредит.")
        if job["error"]:
            info += "\n" + job["error"]
        if job.get("output"):
            info += "\nРезультат: " + job["output"]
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
                raise FlowError("Сначала приостановите торрент")
            tid = job["meta"].get("torrent_id")
            if not tid:
                raise FlowError("Список ещё не получен. Повторите подготовку торрента на вкладке «Добавить».")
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
                raise FlowError("Состояние изменилось. Сначала приостановите торрент.")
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
            self.app.call_from_thread(self.app.notify, "Выбор сохранён. Нажмите «Продолжить» в очереди.")
        except Exception as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error")


class DestinationPicker(ModalScreen[tuple[str, str]]):
    BINDINGS = [Binding("escape", "cancel", "Отмена")]

    def __init__(self, current, *, local_only=False):
        super().__init__()
        self.current, self.local_only = current, local_only

    def compose(self):
        with VerticalScroll(id="destination-dialog"):
            yield Static("Куда сохранять?", classes="section")
            yield Button("На MacBook…", id="destination-local", variant="primary")
            yield Button("На внешний / сетевой диск…", id="destination-external")
            yield Static("Откроется окно macOS: выберите папку и нажмите «Выбрать».", classes="muted")
            if not self.local_only:
                yield Static("В облако", classes="section")
                yield Select([], prompt="Загружаем список облаков…", id="destination-cloud")
                yield Button("Google Drive в Finder…", id="destination-drive-finder", disabled=True)
                yield Button("Выбрать папку в облаке…", id="destination-cloud-open", disabled=True)
                yield Static("", id="destination-cloud-status", classes="muted")
                yield Button("Подключить Google Диск…", id="destination-setup")
            yield Button("Отмена", id="destination-cancel")

    def on_mount(self):
        if not self.local_only:
            self.load_clouds()

    @work(thread=True, exclusive=True)
    def load_clouds(self):
        try:
            self.app.call_from_thread(self.fill_clouds, remotes(), None)
        except Exception:
            self.app.call_from_thread(
                self.fill_clouds, [], "Не удалось получить список облаков. Проверьте диагностику."
            )

    def fill_clouds(self, clouds, error):
        if self not in self.app.screen_stack:
            return
        selector = self.query_one("#destination-cloud", Select)
        options = [(destination_label(p), p) for p in clouds]
        selector.set_options(options)
        selector.prompt = "Выберите облако" if clouds else "Нет подключённых облаков"
        if clouds:
            current = self.current.split(":", 1)[0] + ":" if remote(self.current) else None
            selector.value = (
                current if current in clouds else ("gdrive-flow:" if "gdrive-flow:" in clouds else clouds[0])
            )
        self.query_one("#destination-cloud-open", Button).disabled = not clouds
        self.query_one("#destination-cloud-open", Button).label = "Облачный список папок…"
        self.query_one("#destination-drive-finder", Button).disabled = not clouds
        self.query_one("#destination-cloud-status", Static).update(
            error or ("Подключите Диск или выберите локальную папку." if not clouds else "")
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
            yield Static("Выберите папку назначения", classes="section")
            yield Input(value=self.path, id="browser-path")
            with Horizontal(classes="buttons"):
                yield Button("Открыть", id="browser-open", variant="primary")
                yield Button("↑ Выше", id="browser-up")
                yield Button("Избранное ★", id="browser-favorite")
            yield ListView(id="directories")
            yield Input(placeholder="Название новой папки", id="new-folder")
            with Horizontal(classes="buttons"):
                yield Button("Создать папку", id="browser-mkdir")
                yield Button("Выбрать эту папку", id="browser-select", variant="primary")
                yield Button("Отмена", id="browser-cancel")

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
        self.entries = sorted(items, key=lambda f: f["Name"].casefold())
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
            self.app.notify("Папка добавлена в избранное")

    @work(thread=True)
    def create_folder(self):
        try:
            name = self.query_one("#new-folder", Input).value
            if not name or "/" in name:
                raise FlowError("Введите название одной папки")
            mkdir(join(destination(self.query_one("#browser-path", Input).value), safe_relative(name)))
            self.app.call_from_thread(self.load)
        except Exception as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error")


class AudioPicker(ModalScreen):
    BINDINGS = [("escape", "dismiss", "Отмена")]

    def __init__(self, title, tracks, checked):
        super().__init__()
        self.title, self.tracks, self.checked = title, tracks, checked

    def compose(self):
        with VerticalScroll(id="dialog"):
            yield Static("Аудиодорожки", classes="section")
            yield Static(Text(self.title))
            for i, track in enumerate(self.tracks):
                yield Checkbox(Text(track["label"]), value=track["id"] in self.checked, id=f"audio-track-{i}")
            with Horizontal(classes="buttons"):
                yield Button("Выбрать", id="audio-apply", variant="primary")
                yield Button("Автовыбор", id="audio-auto")
                yield Button("Отмена", id="audio-cancel")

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
                self.app.notify("Выберите хотя бы одну дорожку.", severity="warning")


class WatchTools(ModalScreen):
    BINDINGS = [('escape', 'dismiss', 'Закрыть')]

    def __init__(self, browser):
        super().__init__()
        self.browser = browser
        self.root = config()['watch_root']

    def compose(self):
        with Vertical(id='watch-tools-dialog'):
            with VerticalScroll():
                yield Static('Просмотр · дополнительные действия', classes='section')
                yield Static(Text(destination_label(self.root)))
                yield Static(self.browser.folder_summary(), classes='muted')
                yield Static('Размер указан для файлов открытой папки, без содержимого вложенных папок.', classes='muted')
                yield Button('Изменить папку просмотра…', id='tools-folder')
                with Collapsible(title='Проверка файлов и плейлистов', collapsed=True):
                    yield Static('Импорт запоминает ID ранее загруженных файлов для поиска совпадений. Проверка ищет отсутствующие или изменённые файлы в учёте Flow. Сами файлы не меняются.', classes='muted')
                    yield Button('Импортировать существующие файлы', id='tools-import')
                    yield Button('Проверить учтённые файлы', id='tools-audit')
                    yield Static('Сверка заново изучит источник плейлиста и покажет недостающие серии на вкладке загрузки.', classes='muted')
                    yield Select([(json.loads(p['metadata']).get('title', p['source']), p['source'])
                                  for p in Database().playlists()], prompt='Ранее изученные плейлисты', id='tools-playlist')
                    yield Button('Сверить плейлист с источником', id='tools-compare')
                    yield DataTable(id='tools-results', cursor_type='row')
                    yield Static('Остановка сервера прервёт активный просмотр в браузере и IINA.', classes='muted')
                    yield Button('Остановить сервер просмотра', id='tools-stop')
                yield Static('', id='tools-status', classes='muted')
            yield Button('Закрыть', id='tools-close')

    def on_mount(self):
        self.query_one('#tools-results', DataTable).add_columns('Файл', 'Проверка')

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
            self.check_status('Сервер просмотра остановлен. При открытии следующего видео он запустится снова.')
        elif action == 'tools-compare':
            source = self.query_one('#tools-playlist', Select).value
            if source == Select.BLANK:
                self.app.notify('Выберите плейлист', severity='warning')
                return
            app = self.app
            self.dismiss()
            app.query_one('#sources', TextArea).load_text(source)
            app.query_one('#destination', Input).value = self.root
            app.action_new()
            app.analyze_sources()

    @work(thread=True, exclusive=True)
    def check_files(self, action):
        self.app.call_from_thread(self.check_status, 'Проверяем…')
        try:
            if action == 'tools-import':
                imported, uncertain = import_library(destination(self.root))
                self.app.call_from_thread(self.check_status, f'Распознано ID: {imported}. Без надёжного ID: {uncertain}.')
            else:
                rows = audit()
                self.app.call_from_thread(self.show_results, rows)
        except Exception as error:
            self.app.call_from_thread(self.check_status, 'Не удалось проверить: ' + str(error))

    def check_status(self, message):
        if self.is_mounted:
            self.query_one('#tools-status', Static).update(Text(message))

    def show_results(self, rows):
        if not self.is_mounted:
            return
        table = self.query_one('#tools-results', DataTable)
        table.clear()
        labels = {'present': 'Есть · размер/доступные хеши', 'missing': 'Отсутствует', 'corrupt': 'Повреждён или изменён'}
        for path, state in rows.items():
            table.add_row(Text(path), Text(labels.get(state, state)))
        self.check_status(f'Проверено файлов: {len(rows)}')


SETTING_LABELS = {
    "destination": "Папка назначения по умолчанию",
    "watch_root": "Облачная папка просмотра",
    "watch_show_progress": "Показывать просмотренное время у видео",
    "watch_table_background": "Подложка списка во вкладке Смотреть",
    "movie_folders": "Создавать отдельную папку для фильма и его версий",
    "mode": "Способ скачивания",
    "parallelism": "Одновременных заданий при ручном запуске / в быстром режиме (1–4)",
    "quality": "Качество видео",
    "container": "Формат видео",
    "audio_only": "По умолчанию только аудио",
    "audio_format": "Формат аудио",
    "audio_language": "Языки аудио по умолчанию (ru,en)",
    "cookie_file": "Файл cookies Netscape для источников с авторизацией (необязательно)",
    "subtitles": "Языки субтитров (например ru,en; пусто — без субтитров)",
    "metadata": "Встраивать метаданные",
    "thumbnail": "Встраивать обложку",
    "min_free_gib": "Защитный резерв свободного места, ГБ",
    "temp_limit_gib": "Лимит временной области, ГБ",
    "retries": "Число повторных попыток",
    "rate_limit": "Лимит скорости (например 5M; пусто — без лимита)",
    "temp_dir": "Рабочая папка внутри данных Flow",
    "notifications": "Уведомления macOS",
    "background": "Продолжать работу после закрытия интерфейса",
    "autostart": "Автозапуск очереди при входе в macOS",
    "check_updates": "Проверять новые версии на GitHub при запуске, не чаще раза в день",
    "naming": "Имена: {title}, {id}, {playlist}",
    "auto_cleanup": "Удалять проверенные временные файлы Flow",
    "playlist_folders": "Предлагать отдельную папку плейлиста",
    "series_folders": "Автоматически распределять серии по сезонам",
}


class FlowApp(App):
    CSS_PATH = "ui.tcss"
    ENABLE_COMMAND_PALETTE = False
    TITLE = "Flow"
    BINDINGS = [
        Binding("ctrl+q", "quit_flow", "Выход"),
        Binding("ctrl+n", "new", "Новая загрузка"),
        Binding("ctrl+r", "refresh", "Обновить", show=False),
        Binding("ctrl+t", "theme_switch", "Свет / тьма", show=False),
        Binding("space", "toggle", "Выбрать", show=False),
        Binding("f5", "analyze", "Предпросмотр", show=False),
        Binding("f6", "add", "Скачать"),
        Binding("f1", "help", "Помощь"),
    ]

    def __init__(self, sources=None, upload=False):
        super().__init__()
        self.sources = sources or []
        self.upload_mode = upload
        from .setup_view import first_run
        self.show_welcome = first_run() and not self.sources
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
        self.transfer_graphs = TransferGraphs()
        self.worker_failure = ""
        self.queue_summary = ""
        self.capacity_info = {}
        self.connected_clouds = set()
        self.capacity_key = None
        self.register_theme(
            Theme(
                name="flow-dark",
                primary="#bada98",
                secondary="#c9b99a",
                accent="#bada98",
                foreground="#e8ebe2",
                background="#141915",
                surface="#202720",
                panel="#252e25",
                dark=True,
            )
        )
        self.register_theme(
            Theme(
                name="flow-light",
                primary="#486d35",
                secondary="#826644",
                accent="#486d35",
                foreground="#253020",
                background="#f5f6ef",
                surface="#ffffff",
                panel="#e9eedf",
                dark=False,
            )
        )
        self.theme = config()["theme"]

    def compose(self):
        cfg = config()
        with Horizontal(id="brand"):
            yield Static(f"[b]Flow[/b]  [dim]{__version__}[/dim]", id="logo")
            yield Static("Загрузки под контролем", id="tagline")
        yield Static("", id="health")
        with TabbedContent(initial="new", id="tabs"):
            with TabPane("Добавить", id="new"):
                with FormScroll(id="new-form"):
                    yield Static("1. Выберите источник", classes="section")
                    with Horizontal(id="source-type-row"):
                        yield Select(
                            [("Видео / ссылка", "link"), ("Торрент", "torrent"), ("Файл / папка", "upload"), ("Google Диск", "cloud")],
                            value="upload" if self.upload_mode else "link",
                            allow_blank=False,
                            id="source-kind",
                        )
                        yield TextArea("\n".join(self.sources), id="sources", show_line_numbers=False)
                        yield Static("", id="cloud-source-name", classes="hidden")
                    with Horizontal(id="source-actions", classes="row"):
                        yield Button("Файл…", id="native-file")
                        yield Button("Папка…", id="native-source-folder")
                        yield Button("Из списка…", id="cloud-source-picker", tooltip="Открыть список файлов Google Диска в Flow")
                    yield Static(
                        "Вставьте ссылку. Можно несколько — по одной на строку.", id="source-hint", classes="muted"
                    )
                    yield Static("2. Куда сохранить", classes="section")
                    with Horizontal(classes="row", id="destination-row"):
                        yield Static(destination_label(cfg["destination"]), id="destination-summary")
                        yield Button("Изменить папку…", id="browse")
                    with Collapsible(title="Недавние папки", id="location-options", collapsed=True):
                        yield Input(
                            cfg["destination"], id="destination", classes="hidden"
                        )
                        yield Select(
                            [(x, x) for x in dict.fromkeys(cfg["favorites"] + cfg["recent"])],
                            prompt="Избранные и недавние папки",
                            id="favorite",
                        )
                    yield Static("3. Что сохранится", classes="section")
                    yield Static("", id="download-summary", classes="muted")
                    yield Static("", id="version-plan", classes="muted")
                    with Horizontal(id="format-actions"):
                        yield Button("Выбрать версии…", id="edit-versions", classes="text-action")
                        yield Button("Аудиодорожки…", id="choose-audio-tracks", classes="text-action")
                    with Collapsible(title="Качество и способ скачивания", id="download-options", collapsed=True):
                        with Horizontal(classes="row"):
                            yield Select(
                                [
                                    ("Лучшее качество", "best"),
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
                                [("MKV · исходные кодеки", "mkv"), ("MP4 · без перекодирования", "mp4")],
                                value=cfg["container"],
                                allow_blank=False,
                                id="container",
                            )
                            yield Select(
                                [
                                    ("По одному файлу · надёжно", "safe"),
                                    ("Параллельно · больше места", "fast"),
                                    ("Поток для прямой ссылки", "stream"),
                                ],
                                value=cfg["mode"],
                                allow_blank=False,
                                id="mode",
                            )
                        with Collapsible(title="Звук, субтитры и имена", id="advanced-options", collapsed=True):
                            with Horizontal(classes="row"):
                                yield Checkbox("Только аудио", value=cfg["audio_only"], id="audio-only")
                                yield Checkbox("Метаданные", value=cfg["metadata"], id="metadata")
                                yield Checkbox("Обложка", value=cfg["thumbnail"], id="thumbnail")
                            with Horizontal(classes="row"):
                                yield Input(
                                    cfg["audio_language"], placeholder="Языки по умолчанию: ru,en", id="audio-language"
                                )
                                yield Input(cfg["subtitles"], placeholder="Субтитры: ru,en", id="subtitles")
                            with Horizontal(classes="row"):
                                yield Input(placeholder="Название сериала (необязательно)", id="series")
                                yield Input(placeholder="Сезон", id="season")
                                yield Input(placeholder="Серия для одного видео", id="episode")
                            yield Input(placeholder="Точный ID формата yt-dlp (необязательно)", id="format-id")
                            yield Select(
                                [
                                    ("Аудио M4A", "m4a"),
                                    ("Аудио MP3", "mp3"),
                                    ("Аудио Opus", "opus"),
                                    ("Аудио FLAC", "flac"),
                                ],
                                value=cfg["audio_format"],
                                allow_blank=False,
                                id="audio-format",
                            )
                            yield Input(
                                placeholder="Имя файла без расширения для одного видео (необязательно)", id="filename"
                            )
                    with Collapsible(title="Версии для просмотра и хранения", id="viewing-options", collapsed=True):
                        yield Static("Сжатые копии легче смотреть при медленном интернете. Оригинал не изменяется.", id="variants-intro", classes="muted")
                        with Horizontal(id="variant-headings"):
                            yield Static("Версия", classes="variant-label")
                            yield Static("В выбранную папку", id="variant-dest-heading", classes="variant-target")
                            yield Static("Ещё на Mac", classes="variant-target")
                        from .variants import PROFILES, DEFAULT_PROFILES
                        labels = {"original": "Оригинал", "high": "Сжатое · до 4K", "qhd": "2K · 1440p",
                                  "fhd": "Full HD · 1080p", "small": "Экономное · 720p"}
                        for key in PROFILES:
                            with Horizontal(classes="variant-row"):
                                yield Static(labels[key], classes="variant-label")
                                yield Checkbox("", value=key in DEFAULT_PROFILES, id="variant-dest-" + key,
                                               tooltip=labels[key] + " → выбранная папка")
                                yield Checkbox("", id="variant-local-" + key,
                                               tooltip=labels[key] + " → сохранить дополнительно на Mac")
                        with Horizontal(classes="row", id="variants-local-folder"):
                            yield Input(str(Path.home() / "Movies" / "Flow"), placeholder="Папка для копий на Mac", id="variants-local-dir")
                            yield Button("Выбрать папку…", id="variants-folder")
                        yield Checkbox("Создать отдельную папку для фильма и всех его версий", value=cfg["movie_folders"], id="movie-folders")
                        with Collapsible(title="Формат, звук и качество", collapsed=True, id="variants-format-options"):
                            yield Static("Сжатые копии: MP4/HEVC и AAC стерео. Для видео по ссылке сохраняются выбранные дорожки. Совместимый HDR сохраняется; Dolby Vision и все исходные дорожки остаются в оригинале. 2K — 2560×1440; разрешение не увеличивается. Версии создаются последовательно и требуют времени и места. Для обычных файлов без видео эти настройки не применяются.", classes="muted")
                    with Vertical(id="upload-options"):
                        yield Checkbox(
                            "Переместить: удалить оригинал только после проверки копии", id="delete-original"
                        )
                        yield Static(
                            "Без этой отметки оригиналы остаются на месте. Перемещение потребует подтверждения.",
                            classes="muted",
                        )
                    yield Static("", id="torrent-preview", classes="muted")
                    yield Input(id="torrent-indices", classes="hidden")
                    with Collapsible(title="Сведения и выбор файлов", id="selection", collapsed=True):
                        yield Static("", id="size-summary")
                        yield Static("", id="row-summary")
                        with Horizontal(classes="buttons", id="selection-actions"):
                            yield Button("Отметить нескачанные", id="select-missing")
                            yield Button("Принять совпадения", id="accept-matches")
                            yield Button("Форматы видео", id="formats")
                            yield Button("Предложить папку", id="suggest-folder")
                            yield Button("Файлы торрента…", id="torrent-choose")
                        yield DataTable(id="analysis", cursor_type="row", zebra_stripes=True)
                yield Static("Ссылка → папка → «Начать загрузку».", id="analysis-status")
                with Horizontal(id="primary-actions"):
                    yield Button("Начать загрузку", variant="primary", id="enqueue")
                    yield Button("Отмена", id="stop-analysis")
                    yield Button("Размер и сведения", id="analyze")
            with TabPane("Очередь", id="queue"):
                yield Static(
                    "«В очередь» — ждать и продолжить автоматически. «Продолжить» / «Запустить сейчас» — запуск сейчас, в том числе параллельно.", id="queue-status"
                )
                yield QueueTable(id="jobs", cursor_type="row", zebra_stripes=True,
                                cursor_foreground_priority="renderable")
                yield QueueTotals(id="queue-totals")
                with Horizontal(id="queue-actions", classes="buttons"):
                    for label, id_ in (
                        ("Пауза", "pause"),
                        ("Продолжить", "resume"),
                        ("В очередь", "queue-later"),
                        ("Подробности", "details"),
                        ("Отменить", "cancel"),
                    ):
                        yield Button(label, id=id_)
                with Collapsible(title="Порядок очереди", collapsed=True):
                    yield Button("Выше в очереди", id="up")
                yield Static("", id="job-summary", classes="muted")
                yield Static(
                    "Экран можно выключить: Flow предотвращает автоматический сон во время передачи. Закрытая крышка или принудительный сон приостанавливают сеть; очередь восстановится после пробуждения.",
                    classes="muted",
                    id="queue-note",
                )
            with TabPane("Смотреть", id="library"):
                with Vertical(id="watch-pane"):
                    with Horizontal(id="watch-root-toolbar"):
                        yield Static(destination_label(cfg["watch_root"]), id="library-summary")
                        yield Button("⋯", id="watch-tools", tooltip="Папка просмотра и дополнительные действия")
                    yield WatchBrowser(id="watch-browser")
            with TabPane("История", id="history"):
                yield DataTable(id="history-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="buttons"):
                    yield Button("Подробности", id="history-details")
                    yield Button("Удалить запись из истории", id="forget")
            with TabPane("Настройки", id="settings"):
                with VerticalScroll():
                    yield Static("Flow · ваши правила загрузки", classes="section")
                    yield Button("Быстрая настройка…", id="setup-open", variant="primary")
                    yield Static("Папка загрузки, Google Диск и индикатор свободного места", classes="muted")
                    yield UpdatePanel()
                    groups = {
                        "Загрузки и место": (
                            "quality",
                            "container",
                            "mode",
                            "parallelism",
                            "retries",
                            "rate_limit",
                            "min_free_gib",
                            "temp_limit_gib",
                            "auto_cleanup",
                        ),
                        "Фоновая работа": ("background", "autostart", "notifications", "check_updates"),
                        "Видео, аудио и имена": (
                            "audio_only",
                            "audio_format",
                            "audio_language",
                            "subtitles",
                            "metadata",
                            "thumbnail",
                            "naming",
                            "playlist_folders",
                            "series_folders",
                        ),
                        "Хранилища и служебные параметры": (
                            "destination",
                            "watch_root",
                            "watch_show_progress",
                            "watch_table_background",
                            "movie_folders",
                            "cookie_file",
                            "temp_dir",
                        ),
                    }
                    choices = {
                        "mode": [
                            ("Надёжный · по одному файлу", "safe"),
                            ("Быстрый · параллельно", "fast"),
                            ("Потоковый · прямые ссылки", "stream"),
                        ],
                        "quality": [
                            ("Лучшее доступное", "best"),
                            *[(x + "p", x) for x in ("2160", "1440", "1080", "720", "480", "360")],
                        ],
                        "container": [("MKV", "mkv"), ("MP4", "mp4")],
                        "audio_format": [(x.upper(), x) for x in ("m4a", "mp3", "opus", "flac")],
                    }
                    for title, keys in groups.items():
                        with Collapsible(title=title, collapsed=title != "Загрузки и место"):
                            for key in keys:
                                yield Label(SETTING_LABELS[key])
                                if isinstance(cfg[key], bool):
                                    yield Switch(cfg[key], id="setting-" + key)
                                elif key in choices:
                                    yield Select(
                                        choices[key], value=str(cfg[key]), allow_blank=False, id="setting-" + key
                                    )
                                else:
                                    value = cfg[key] * GIB / 10**9 if key in ("min_free_gib", "temp_limit_gib") else cfg[key]
                                    yield Input(str(value), id="setting-" + key)
                    with Collapsible(title="Диагностика и хранилища", collapsed=True):
                        yield Button("Выбрать папку загрузки…", id="storage-browse")
                        yield Button("Обновить список хранилищ", id="storage-refresh")
                        yield Static("", id="storage-list")
                        with Horizontal(classes="buttons"):
                            yield Button("Диагностика", id="doctor")
                            yield Button("Уведомление · тест", id="notify-test")
                            yield Button("Запустить очередь", id="start-worker")
                        yield Static("", id="diagnostics")
                yield Button("Сохранить настройки", id="save-settings", variant="primary")
            with TabPane("Помощь", id="help"):
                yield HelpView(id="help-view")
        yield Footer()

    def on_mount(self):
        for selector, columns in (
            ("#jobs", ("Задание", "Состояние", "Прогресс", "Скорость", "Осталось", "Ошибка")),
            ("#history-table", ("Задание", "Состояние", "Назначение")),
        ):
            self.query_one(selector, DataTable).add_columns(*columns)
        table = self.query_one("#analysis", DataTable)
        table.add_column("Выбор", key="selected", width=5)
        table.add_column("Название", key="title", width=34 if self.size.width >= 100 else 24)
        table.add_column("Размер", key="size", width=17)
        table.add_column("Состояние", key="state", width=24)
        table.add_column("Папка / найденный файл", key="match", width=40)
        self.set_interval(1, self.refresh_queue)
        self.set_interval(60, self.refresh_capacity)
        self.set_interval(1, self.refresh_preparation)
        self.refresh_queue()
        self.refresh_source_ui()
        self.query_one("#selection").display = False
        self.storage_refresh()
        if self.show_welcome:
            self.call_after_refresh(self.open_setup)
        if config()["background"]:
            self.start_worker()

    def open_setup(self):
        from .setup_view import QuickSetup
        self.push_screen(QuickSetup(), self.setup_finished)

    def setup_finished(self, values):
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
            self.notify("Готово. Настройки можно изменить в любой момент.")
        if self.show_welcome:
            self.show_welcome = False
            self.query_one("#sources").focus()

    @on(TabbedContent.TabActivated)
    def watch_tab(self, event):
        self.refresh_bindings()
        if event.pane.id == 'library':
            self.query_one('#watch-browser', WatchBrowser).activate()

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

    def action_new(self):
        self.query_one("#tabs", TabbedContent).active = "new"
        self.query_one("#sources").focus()

    def action_refresh(self):
        self.refresh_queue()
        self.storage_refresh()

    def show_queue(self, job_id=None):
        self.query_one("#tabs", TabbedContent).active = "queue"
        self.refresh_queue()
        if job_id:
            def reveal():
                if not self.query("#jobs"):
                    return
                table = self.query_one("#jobs", DataTable)
                if any(key.value == job_id for key in table.rows):
                    table.move_cursor(row=table.get_row_index(job_id), scroll=True)

            self.call_after_refresh(reveal)

    def action_theme_switch(self):
        self.theme = "flow-light" if self.theme == "flow-dark" else "flow-dark"
        save_config({"theme": self.theme})

    def on_unmount(self):
        self.analysis_cancel.set()
        self.size_cancel.set()
        if not config()["background"]:
            from .services import stop_service

            stop_service("worker")

    def action_quit_flow(self):
        self.analysis_cancel.set()
        self.size_cancel.set()
        if not config()["background"]:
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
        cloud = kind == "cloud"
        self.query_one("#source-actions").display = kind in ("upload", "torrent", "cloud")
        self.query_one("#sources").display = not cloud
        self.query_one("#cloud-source-picker").display = cloud
        self.query_one("#cloud-source-name").set_class(not cloud, "hidden")
        self.query_one("#cloud-source-name", Static).update(
            Text(self.cloud_source[1]["Name"] if self.cloud_source else "Источник не выбран"))
        dest = self.cloud_destination if cloud else self.query_one("#destination", Input).value
        label = "Выберите папку на Mac, внешнем или сетевом диске" if cloud and not dest else destination_label(dest)
        self.query_one("#destination-summary", Static).update(Text(label))
        if cloud:
            self.query_one("#analysis-status", Static).update("Файл или папка с Google Диска → Mac или подключённый диск.")
            self.query_one("#enqueue", Button).disabled = self.cloud_adding
        self.query_one("#native-source-folder").display = kind in ("upload", "cloud")
        self.query_one("#native-file", Button).label = ".torrent-файл…" if kind == "torrent" else "Файл…"
        self.query_one("#upload-options").display = kind == "upload"
        self.query_one("#download-options").display = kind == "link"
        self.query_one("#analyze").display = not self.preparing and not self.cloud_adding
        if not self.results:
            self.query_one("#analyze", Button).label = "Размер и сведения"
        self.query_one("#choose-audio-tracks").display = kind == "link" and not self.query_one("#audio-only", Checkbox).value
        self.query_one("#source-hint", Static).update(
            {
                "link": "Вставьте ссылку. Можно несколько — по одной на строку.",
                "torrent": "Вставьте magnet или выберите .torrent. Для списка magnet нужен обмен с участниками P2P.",
                "upload": "Выберите файл или папку на Mac, внешнем диске или в сетевом хранилище.",
                "cloud": "Выберите файл или папку на Google Диске.",
            }.get(kind, "")
        )
        self.refresh_download_summary()
        if not self.preparing and not self.results:
            self.query_one("#enqueue", Button).label = {
                "link": "Начать загрузку",
                "upload": "Передать файлы",
                "torrent": "Выбрать файлы торрента",
                "cloud": ("Выбрать на Google Диске…" if not self.cloud_source else
                          "Куда сохранить…" if not self.cloud_destination else "Начать загрузку"),
            }.get(kind, "Начать загрузку")

    def refresh_download_summary(self):
        if not self.query("#download-summary"):
            return
        kind = self.query_one("#source-kind", Select).value
        if kind == "link":
            quality = self.query_one("#quality", Select).value
            mode = self.query_one("#mode", Select).value
            text = (
                ("Лучшее качество" if quality == "best" else str(quality) + "p")
                + " · "
                + str(self.query_one("#container", Select).value).upper()
            )
            text += " · " + {
                "safe": "по одному файлу",
                "fast": "параллельно",
                "stream": "поток, если поддерживается",
            }.get(mode, "")
        elif kind == "torrent":
            text = "Перед запуском покажем файлы, общий размер и правила раздачи."
        elif kind == "cloud":
            text = "Оригиналы на Google Диске сохранятся."
        else:
            text = (
                "Копирование: оригиналы останутся на месте."
                if not self.query_one("#delete-original", Checkbox).value
                else "Перемещение: оригиналы удалятся после проверки результата."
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
        target_label = ("На Google Drive" if dest.split(":", 1)[0] in ("gdrive", "gdrive-flow") else "В облако") if cloud else "В выбранную папку"
        self.query_one("#variant-dest-heading", Static).update(target_label)
        labels = {"original": "оригинал", "high": "сжатое до 4K", "qhd": "сжатое 2K", "fhd": "сжатое Full HD", "small": "сжатое 720p"}
        plan = self.version_plan()
        lines = []
        if plan and {k: v for k, v in plan.items() if v} == {"original": ["destination"]}:
            lines.append("Только оригинал · сжатие выключено")
        elif plan:
            main = [labels[key] for key, targets in plan.items() if "destination" in targets]
            kept = [labels[key] for key, targets in plan.items() if "local" in targets]
            if main:
                lines.append(target_label + ": " + ", ".join(main) + ".")
            if kept:
                lines.append("На Mac: " + ", ".join(kept) + " → " + self.query_one("#variants-local-dir", Input).value)
            if any(key != "original" and targets for key, targets in plan.items()):
                lines.append("Сжатые версии будут созданы после скачивания исходного видео.")
            if cloud and not kept:
                lines.append("Копии версий на Mac не выбраны.")
        else:
            lines.append("Без дополнительного сжатия · исходный файл" if available else
                         "Только аудио" if self.query_one("#audio-only", Checkbox).value else "Без сжатия · потоковый режим")
            if available:
                lines.append("Для удобного просмотра можно выбрать сжатые версии и место их хранения.")
            else:
                lines.append("Версии недоступны для аудио и потокового режима; выбранные отметки сохранены.")
        if cloud and self.query_one("#movie-folders", Checkbox).value:
            lines.append("В отдельную папку фильма; серии — в папку сезона.")
        elif from_cloud and self.query_one("#movie-folders", Checkbox).value and any(
            key != "original" and targets for key, targets in (plan or {}).items()
        ):
            lines.append("Отдельный фильм и его версии — в одной папке.")
        self.query_one("#version-plan", Static).update(Text("\n".join(lines)))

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

    @on(Select.Changed, "#source-kind")
    def source_kind_changed(self, event):
        if event.value != Select.BLANK:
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
                self.cancel_preparation("Способ загрузки изменён. Проверьте источник и папку.")
            self.results = []
            self.analysis_source = None
            self.query_one("#analysis-status", Static).update({
                "link": "Нажмите «Начать загрузку». Для плейлиста откроется выбор серий.",
                "torrent": "Перед скачиванием выберите нужные файлы.",
                "upload": "Проверьте папку назначения перед передачей.",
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
        if self.results and event.select.id in ("quality", "audio-format"):
            self.start_sizes()

    @on(Checkbox.Changed, "#audio-only")
    def audio_size_changed(self):
        self.refresh_source_ui()
        if self.results:
            self.start_sizes()

    @on(Input.Changed, "#audio-language, #format-id")
    def format_size_changed(self):
        if not self.results:
            return
        self.size_cancel.set()
        self.size_marker = None
        for row in self.results:
            row["item"].pop("_size", None)
        for i in range(self.query_one("#analysis", DataTable).row_count):
            self.query_one("#analysis", DataTable).update_cell(str(i), "size", "Уточняется…")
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
        from .variant_jobs import visible_queue, status as version_status
        for job in jobs:
            encoding.register_running(job, db)
        encodings = {j["id"]: encoding.status(j, db) for j in jobs if encoding.is_encoding(j)}
        by_id = {j["id"]: j for j in jobs}
        events = db.job_events([j["id"] for j in jobs])
        now = time.time()
        elapsed = {j["id"]: work_elapsed([j], events, now) for j in jobs}
        self.transfer_graphs.sample(jobs)
        snapshot = [
            (
                j["id"],
                j["state"],
                int(j["progress"] * 100),
                int(j["speed"]),
                int(j["eta"]),
                j["error"],
                j["priority"],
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
            for j in jobs
        ]
        if snapshot != self.last_queue:
            for selector, rows in (
                ("#jobs", visible_queue(jobs)),
                ("#history-table", [j for j in jobs if j["state"] in ("done", "cancelled")]),
            ):
                table = self.query_one(selector, DataTable)
                cursor = table.cursor_row
                selected_id = (table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
                               if table.row_count else None)
                table.clear(columns=True)
                if selector == "#jobs":
                    compact, columns = column_layout(self.size.width)
                    for label, width in columns:
                        table.add_column(label, width=width)
                    table.inline_graphs = {}
                else:
                    table.add_column("Задание", width=24 if self.size.width < 85 else 40)
                    table.add_columns("Состояние", "Назначение")
                    if self.size.width >= 85:
                        table.add_column("Размер")
                    table.add_column("Прошло")
                for j in rows:
                    if selector == "#jobs":
                        encoded = encodings.get(j["id"])
                        eta = encoded["eta"] if encoded else transfer_eta(j, now)
                        fraction = encoded["fraction"] if encoded else j["progress"]
                        percent = int(fraction * 100)
                        percent_text = ("≈" if encoded and encoded["approximate_progress"] else "") + encoding.percent_label(fraction)
                        bar = "━" * (percent // 20) + "─" * (5 - percent // 20)
                        graphed = j["id"] in self.transfer_graphs.histories
                        label = queue_title(j)
                        if graphed:
                            table.inline_graphs[j["id"]] = self.transfer_graphs.lines(
                                j, self.size.width - (3 if self.size.width < 85 else 5), self.theme == "flow-light")
                        status = Text(version_status(j, by_id), no_wrap=True, overflow="ellipsis")
                        cells = [
                            Text(label),
                            status,
                            percent_text if compact else f"{percent_text} {bar}",
                        ]
                        fresh = time.time() - j.get("progress_at", 0) < 8
                        if not compact:
                            cells.extend(
                                [
                                    Text((encoding.amount_label(encoded) if encoded else byte_progress(j)).replace(" ", "").replace("/", " / "), no_wrap=True),
                                    encoding.rate_label(encoded["rate"], encoded["estimated_rate"]) if encoded else pretty_bytes(j["speed"]) + "/с" if j["speed"] and fresh else "—",
                                    ("≈ " + remaining_label(eta)) if eta is not None else "—",
                                ]
                            )
                        if compact and encoded:
                            cells[2] = Text(f"{percent_text}\n{encoding.rate_label(encoded['rate'], encoded['estimated_rate'])}\n" + encoding.amount_label(encoded).replace(' ', ''), no_wrap=True)
                        elif compact and graphed:
                            cells[2] = Text(f"{percent}% · {pretty_bytes(j['speed'] if fresh else 0)}/с", no_wrap=True)
                        elif compact and j["state"] == "queued":
                            cells[2] = Text(size_label({"bytes": j["bytes_total"], "approximate": j["bytes_approx"]})
                                            if j["bytes_total"] else byte_progress(j), no_wrap=True)
                        if compact and self.size.width >= 80:
                            cells.append(("≈ " + remaining_label(eta)) if eta is not None else "—")
                        cells.append(remaining_label(elapsed[j["id"]]))
                        table.add_row(*cells, key=j["id"], height=4 if graphed else 3 if compact and encoded else 1)
                    else:
                        cells = [Text(queue_title(j)), STATES[j["state"]], Text(j["dest"])]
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
        cfg = config()
        active = sum(j["state"] not in ("done", "cancelled", "error", "paused") for j in jobs)
        key = self.capacity_targets(cfg)
        if key != self.capacity_key:
            self.capacity_key = key
            self.capacity_info = {"cloud_state": "loading" if any(key[:2]) else "none",
                                  "storage_label": Path(key[2]).name if key[2] else ""}
            self.refresh_capacity()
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
        group = display_group(jobs)
        totals = group_totals(group, events, now)
        current_encodes = [encodings[j['id']] for j in group if encodings.get(j['id'])]
        if totals and totals['eta'] is None and len(current_encodes) == 1 and current_encodes[0]['eta'] is not None:
            totals = {**totals, 'eta': current_encodes[0]['eta'], 'eta_scope': 'Сжатие'}
        self.query_one("#queue-totals", QueueTotals).set_totals(totals, self.size.width)
        self.queue_summary = ""
        if self.worker_failure:
            self.worker_status(self.worker_failure)
        elif pending and not any(j["state"] in ACTIVE for j in pending) and (
                waiting := next((j for j in pending if j["state"] != "paused"), None)
        ) and waiting["state"] == "waiting_network":
            delay = max(0, int(waiting["next_try"] - now))
            self.worker_status(f"Ждём соединения. Автоматическая попытка через {delay} с. Очередь сохранена.")
        elif pending and not any(j["state"] in ACTIVE for j in pending) and all(
                j["state"] in ("waiting_network", "waiting_space", "waiting_disk", "error", "paused") for j in pending):
            self.worker_status(
                "Очередь ждёт задания «"
                + pending[0]["title"][:70]
                + "». Нажмите «Продолжить» после исправления; «Отменить» пропустит задание."
            )
        elif pending:
            current = next((j for j in pending if j["state"] in ACTIVE), pending[0])
            dest = destination_label(current["dest"])
            if current["kind"] == "cloud":
                route = "Google Диск → " + dest
            elif current["kind"] == "upload":
                route = "Копирование → " + dest if not current["options"].get("delete_original") else "Перемещение → " + dest
            elif current["state"] == "downloading" and (current["kind"] in ("video", "direct")
                                                        or remote(current["dest"])):
                route = "Сначала на Mac → " + dest
            else:
                route = "Сохранить → " + dest
            self.worker_status(route)
        else:
            self.worker_status(
                "Обнаружен прежний статус раздачи. Проверьте состояние Transmission."
                if any(j["state"] == "seeding" for j in jobs)
                else "Добавьте ссылку, торрент или файл на вкладке «Добавить»."
            )

    def capacity_targets(self, cfg):
        def configured(path):
            return path if remote(path) and path.split(":", 1)[0] + ":" in self.connected_clouds else ""
        return (configured(cfg["destination"]), configured(cfg["watch_root"]), cfg["header_volume"])

    @work(thread=True, exclusive=True, group="capacity")
    def refresh_capacity(self):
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

    def refresh_job_summary(self):
        # A queued RowHighlighted can arrive after the table is unmounted.
        if not self.query("#jobs") or not self.query("#job-summary"):
            return
        try:
            job = self.selected_job()
        except FlowError:
            job = None
        for name in ("pause", "resume", "queue-later", "details", "cancel", "up"):
            button = self.query_one("#" + name, Button)
            button.disabled = job is None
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
                button.label = (("Сейчас" if self.size.width < 85 else "Запустить сейчас")
                                if job and job["state"] == "queued" else "Продолжить")
                button.tooltip = "Запустить сейчас, в том числе параллельно с текущими файлами"
            if name == "queue-later":
                button.tooltip = "Ждать завершения текущих файлов и продолжить автоматически"
                button.disabled = job is None or job["state"] not in (
                    "paused", "error", "waiting_network", "waiting_space", "waiting_disk", "queued")
                if job and job["state"] == "queued" and not job.get("run_requested") and job["options"].get("mode", "safe") == "safe":
                    button.disabled = True
            if job and name == "pause":
                button.disabled = job["state"] in ("paused", "done", "cancelled")
            if job and name in ("up", "cancel") and job["state"] in ("done", "cancelled"):
                button.disabled = True
            if job and job["control"] in ("pause", "cancel"):
                button.disabled = name in ("pause", "resume", "queue-later", "up", "cancel")
        text = "Очередь пуста. Новые задания появятся здесь после запуска."
        if job:
            text = queue_title(job) + " · " + destination_label(job["dest"])
            text += "\n" + STATES[job["state"]] + " · " + byte_progress(job)
            from .variant_jobs import details as version_details
            if job["options"].get("variant_parent"):
                text += "\n" + version_details(job, Database()).split("\n")[0]
            if job["state"] == "queued" and job.get("run_requested"):
                text += "\nРучной запуск запрошен; ожидает свободного места среди одновременно работающих заданий."
            if job["state"] == "queued" and not job.get("run_requested"):
                text += "\nВ последовательной очереди: продолжится автоматически после текущих файлов."
            if job["state"] == "paused":
                text += "\nПауза сохраняется. «В очередь» — ждать автоматически; «Продолжить» — запуск сейчас."
            if job["state"] == "uploading" and not job["meta"].get("upload_resume_supported"):
                text += "\nПосле паузы эта отправка может начаться заново; потребуется подтверждение. Локальная копия сохранена."
            if job["error"]:
                text += "\n" + job["error"]
            if job["state"] == "waiting_network":
                text += f"\nАвтоматическая попытка через {max(0, int(job['next_try'] - time.time()))} с. Можно нажать «Продолжить» сейчас."
        self.query_one("#job-summary", Static).update(Text(text))

    def queue_control(self, jid, action):
        Database().control(jid, action)
        if action in ("resume", "queue"):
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
            raise FlowError("Выберите задание")
        return Database().get(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)

    @on(Button.Pressed)
    async def button(self, event):
        action = event.button.id
        try:
            if action == "setup-open":
                self.open_setup()
            elif action == "cloud-source-picker":
                self.pick_cloud_source()
            elif action == "browse" and self.query_one("#source-kind", Select).value == "cloud":
                recent = Database().setting("watch_download_folder", str(Path.home() / "Downloads"))
                self.push_screen(DestinationPicker(self.cloud_destination or recent, local_only=True),
                                 self.cloud_destination_choice)
            elif action in ("browse", "storage-browse"):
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
                    raise FlowError("Выберите строки с неподтверждёнными совпадениями")
                self.push_screen(
                    Confirm(
                        "Подтвердить, что выбранные существующие файлы соответствуют видео источника?\nБудет сохранено ваше сопоставление; файлы не меняются."
                    ),
                    lambda yes: self.accept_matches(rows) if yes else None,
                )
            elif action == "enqueue":
                self.start_download()
            elif action == "stop-analysis":
                self.cancel_preparation()
            elif action in ("pause", "resume", "queue-later", "up", "cancel"):
                action = "queue" if action == "queue-later" else action
                j = self.selected_job()
                if action == "pause" and j["state"] == "uploading" and not j["meta"].get("upload_resume_supported"):
                    self.push_screen(Confirm("Эта отправка использует прежний способ передачи. После паузы файл может отправляться с начала. "
                                             "Локальная копия сохранится. Приостановить?"),
                                     lambda yes: self.queue_control(j["id"], action) if yes else None)
                elif action in ("resume", "queue") and j["meta"].get("upload_restart_key"):
                    self.push_screen(Confirm("Google больше не подтверждает прежнюю сессию. Отправить этот файл заново с 0%? "
                                             "Исходник сохранён."),
                                     lambda yes: self.restart_upload(j["id"], action) if yes else None)
                else:
                    self.queue_control(j["id"], action)
            elif action in ("details", "history-details"):
                self.push_screen(Details(self.selected_job(action == "history-details")))
            elif action == "forget":
                j = self.selected_job(True)
                self.push_screen(
                    Confirm("Удалить только запись из истории? Файлы останутся."),
                    lambda yes: self.forget(j["id"]) if yes else None,
                )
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
        if p:
            volume_identity(p)
            cfg = config()
            recent = ([p] + [x for x in cfg["recent"] if x != p])[:12]
            save_config({"destination": p, "recent": recent})
            self.query_one("#destination", Input).value = p
            self.query_one("#setting-destination", Input).value = p
            choices = list(dict.fromkeys(cfg["favorites"] + recent))
            self.query_one("#favorite", Select).set_options([(x, x) for x in choices])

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
        self.query_one("#favorite", Select).set_options([(path, path) for path in choices])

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
        self.refresh_source_ui()
        if error:
            self.notify(error, severity="error", timeout=10)
            return
        if created:
            self.reset_versions()
        self.start_worker()
        self.show_queue(jid)
        self.notify("Скачивание добавлено в очередь" if created else "Источник уже в очереди")

    def destination_chosen(self, choice):
        if choice:
            kind, start = choice
            if kind == "setup":
                self.open_setup()
            elif kind == "local":
                self.native_folder(start)
            elif kind == "drive-finder":
                self.native_drive_folder(start)
            else:
                self.push_screen(Browser(start), self.picked)

    @work(thread=True, exclusive=True, group="native-folder")
    def native_drive_folder(self, start):
        try:
            from .drive_folders import finder_root, cloud_choice

            self.app.call_from_thread(self.notify, "Открываем Google Drive в окне выбора папки macOS…")
            root = finder_root(start)
            relative = start.split(":", 1)[1]
            initial = root / relative if relative else root
            selected = choose_folder(str(initial if initial.is_dir() else root))
            if selected:
                cloud = cloud_choice(start, root, selected)
                self.app.call_from_thread(self.picked, cloud)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error", timeout=12)

    @work(thread=True, exclusive=True, group="native-folder")
    def native_folder(self, start):
        try:
            selected = choose_folder(start)
            if selected:
                self.app.call_from_thread(self.picked, selected)
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")

    @on(Input.Changed, "#destination")
    def destination_changed(self, event):
        if event.value != self.query_one("#destination", Input).value:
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
            self.cancel_preparation("Папка изменена. Нажмите «Начать загрузку».")
        self.analysis_marker = uuid.uuid4().hex
        if self.results:
            self.results = []
            self.query_one("#analysis", DataTable).clear()
            self.query_one("#analysis-status", Static).update("Папка назначения изменена. Нажмите «Начать загрузку».")
        self.query_one("#enqueue", Button).label = "Начать загрузку"
        self.query_one("#enqueue", Button).disabled = False
        self.refresh_source_ui()

    @on(TextArea.Changed, "#sources")
    def source_changed(self, event):
        if event.text_area.text == self.analysis_source:
            return
        if self.preparing:
            self.cancel_preparation("Ссылка изменена. Нажмите «Начать загрузку».")
        self.results = []
        for key in ("series", "season", "episode", "filename"):
            self.query_one("#" + key, Input).value = ""
        self.size_cancel.set()
        self.size_marker = None
        self.analysis_source = None
        self.query_one("#analysis", DataTable).clear()
        self.query_one("#enqueue", Button).label = "Начать загрузку"
        self.query_one("#enqueue", Button).disabled = False
        self.query_one("#analyze", Button).label = "Размер и сведения"
        first = event.text_area.text.strip().splitlines()[0] if event.text_area.text.strip() else ""
        current = self.query_one("#source-kind", Select).value
        inferred = None
        if first.startswith("magnet:") or (first.lower().endswith(".torrent") and current != "upload"):
            inferred = "torrent"
        elif first.startswith(("/", "~/")):
            inferred = "upload"
        elif first.startswith(("https://", "http://")):
            inferred = "link"
        if inferred and inferred != current:
            self.query_one("#source-kind", Select).value = inferred
        self.query_one("#selection").display = False
        self.refresh_source_ui()

    @on(Select.Changed, "#favorite")
    def favorite_changed(self, event):
        if event.value != Select.BLANK:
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
            "present": "Есть · ID/история",
            "missing": "Отсутствует",
            "uncertain": "Есть по имени · проверить",
            "corrupt": "Размер/хеш отличается",
            "new": "Новое задание",
            "unavailable": "Накопитель отсутствует · не проверено",
            "checking": "Проверяем новую папку…",
        }
        for i, r in enumerate(self.results):
            table.add_row(
                "●" if r["selected"] else "○",
                Text(r["item"].get("title", "Без названия")),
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
        self.query_one("#enqueue", Button).label = f"Скачать выбранное ({selected})"
        self.query_one("#enqueue", Button).disabled = selected == 0
        if self.preparing:
            self.query_one("#enqueue", Button).disabled = True
        self.query_one("#analyze", Button).label = (
            "Обновить список и совпадения" if any(r["kind"] == "video" for r in self.results) else "Обновить сведения")
        self.refresh_size_summary()
        if len(self.results) == 1 and self.results[0]["state"] in ("new", "missing"):
            self.query_one("#analysis-status", Static).update(
                "Всё готово к запуску. Проверьте папку и нажмите «Скачать выбранное»." if selected
                else "Файл не выбран. Нажмите на строку, чтобы выбрать его.")
            return
        if not any(counts.values()):
            self.query_one("#analysis-status", Static).update(
                f"Выбрано {selected} из {len(self.results)}. Enter меняет выбор строки.")
            return
        self.query_one("#analysis-status", Static).update(
            f"Найдено {len(self.results)} · Выбрано {selected} · Не скачано {counts['missing']} · Уже есть {counts['present']} · Есть по имени {counts['uncertain']}\nИтоговая папка каждой серии показана справа. Enter меняет выбор строки."
        )

    def folder_options(self):
        options = config()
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
        label = "лучшее качество" if quality == "best" else str(quality) + "p"
        video_items = [r["item"] for r in self.results if r["kind"] == "video"]
        resolution = ""
        if video_items and not self.query_one("#audio-only", Checkbox).value:
            measured = [item.get("_size", {}).get("resolution") for item in video_items]
            maximum = max(filter(None, measured), key=resolution_rank, default=None)
            pending = any("_size" not in item for item in video_items)
            status = resolution_label(maximum) if maximum else ("уточняется…" if pending else "не сообщено")
            if maximum and not all(measured):
                status += f" · известно для {sum(bool(value) for value in measured)} из {len(measured)}"
            resolution = f"\nМаксимум у источника: {status}"
        self.query_one("#size-summary", Static).update(
            Text(
                (f"Весь список ({len(all_items)}): {total_label(all_items)} · Выбрано ({len(chosen)}): "
                 + (total_label(chosen) if chosen else "0 Б") if len(all_items) > 1 else
                 "Размер  ·  " + total_label(all_items))
                + ("  ·  " + ("только аудио" if self.query_one("#audio-only", Checkbox).value else label)
                   + "  ·  до обработки" if video_items else "")
                + resolution
                + ("\nСохранение: " + " · ".join(targets[:3])
                   + (f" · ещё папок: {len(targets) - 3}" if len(targets) > 3 else "") if targets else "")
            )
        )
        self.refresh_row_summary()

    @on(DataTable.RowHighlighted, "#analysis")
    def refresh_row_summary(self):
        from .sizes import positive
        from .watch_catalog import clock

        # RowHighlighted may still be queued after closing the form.
        if not self.query("#analysis") or not self.query("#row-summary"):
            return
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
                    parts.append("Выбрано " + resolution_label(info["picture"]))
                if info.get("type"):
                    parts.append(str(info["type"])[:80])
            if info and not info.get("bytes") and not info.get("known"):
                parts.append("Нет данных о размере. Попробуйте обновить сведения.")
        summary = self.query_one("#row-summary", Static)
        summary.display = bool(parts)
        prefix = f"Строка {index + 1}  ·  " if len(self.results) > 1 else ""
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

    def start_sizes(self):
        self.size_cancel.set()
        self.size_cancel = threading.Event()
        marker = self.size_marker = uuid.uuid4().hex
        options = self.size_options()
        self.size_options_key = tuple(
            str(options.get(k) or "")
            for k in ("quality", "audio_only", "audio_format", "preferred_audio", "format_id", "cookie_file")
        )
        self.size_options_key += (tuple(sorted((key, tuple(value)) for key, value in self.audio_selections.items())),)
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
        self.load_sizes(marker, [(i, k) for i, k in items if "_size" not in i], options, self.size_cancel)

    @work(thread=True, exclusive=True, group="sizes")
    def load_sizes(self, marker, items, options, cancel):
        def resolve(entry):
            item, kind = entry
            if cancel.is_set():
                return None
            try:
                if kind == "video":
                    selections = options.get("selected_audio_by_source", {})
                    return size_details(item, {**options, "audio_tracks": selections.get(item["webpage_url"])},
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
            except Exception:
                return {"bytes": 0, "approximate": True}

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
        item["_size"] = info
        if info.get("bytes") and any(r["item"] is item and r["kind"] == "video" for r in self.results):
            self.size_cache[(item["webpage_url"], self.size_options_key)] = (time.monotonic(), info)
            if len(self.size_cache) > 2000:
                self.size_cache.pop(next(iter(self.size_cache)))
        table = self.query_one("#analysis", DataTable)
        for i, row in enumerate(self.results):
            if row["item"] is item and table.row_count > i:
                table.update_cell(str(i), "size", size_label(info))
        self.refresh_size_summary()

    def recheck_destination(self, target):
        self.analysis_cancel.set()
        self.analysis_cancel = threading.Event()
        marker = self.analysis_marker = uuid.uuid4().hex
        rows = [dict(row) for row in (self.recheck_rows if self.recheck_rows is not None else self.results)]
        self.results = [{**row, "state": "checking", "file": None} for row in rows]
        self.preparing = True
        self.analysis_started = time.monotonic()
        self.analysis_phase = "Список сохранён · проверяем совпадения в новой папке…"
        self.fill_analysis(self.query_one("#analysis", DataTable).cursor_row)
        self.query_one("#analyze", Button).disabled = True
        self.query_one("#analyze").display = False
        self.query_one("#stop-analysis", Button).display = True
        self.recheck_rows = rows
        self.check_destination(marker, rows, self.analysis_destination, target, self.folder_options(), self.analysis_cancel)

    @work(thread=True, exclusive=True, group="destination-check")
    def check_destination(self, marker, rows, old_target, target, options, cancel):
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
                self.app.call_from_thread(self.destination_checked, marker, result, target)
        except Exception as error:
            if not cancel.is_set():
                self.app.call_from_thread(self.destination_check_failed, marker, str(error))

    def destination_checked(self, marker, rows, target):
        if marker != self.analysis_marker or target != self.query_one("#destination", Input).value:
            return
        self.finish_preparation()
        self.recheck_rows = None
        self.results, self.analysis_destination = rows, target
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
            Text("Список сохранён. Не удалось проверить новую папку: " + error)
        )

    def analyze_sources(self, autostart=False):
        if self.preparing:
            return
        self.size_cancel.set()
        raw = self.query_one("#sources", TextArea).text
        if not raw.strip():
            self.query_one("#analysis-status", Static).update("Сначала вставьте ссылку или выберите исходный файл.")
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
        self.analysis_phase = "Получаем сведения об источнике…"
        self.query_one("#enqueue", Button).label = "Подготовка…"
        self.query_one("#enqueue", Button).disabled = True
        self.query_one("#analyze", Button).disabled = True
        self.query_one("#analyze").display = False
        self.query_one("#stop-analysis", Button).display = True
        self.refresh_preparation()
        self._analyze_sources(marker, raw, self.analysis_destination, self.folder_options(), autostart, self.analysis_cancel)

    def refresh_preparation(self):
        if self.preparing and self.query("#analysis-status"):
            elapsed = int(time.monotonic() - self.analysis_started)
            self.query_one("#analysis-status", Static).update(Text(f"{self.analysis_phase} · {elapsed} с"))

    def analysis_step(self, marker, message):
        if marker == self.analysis_marker and self.preparing:
            self.analysis_phase = message
            self.refresh_preparation()

    def finish_preparation(self):
        self.preparing = False
        self.query_one("#enqueue", Button).disabled = False
        self.query_one("#enqueue", Button).label = "Начать загрузку"
        self.query_one("#analyze", Button).disabled = False
        self.query_one("#analyze").display = True
        self.query_one("#stop-analysis", Button).display = False

    def cancel_preparation(self, message="Подготовка отменена. Загрузка не запущена."):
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
                self.query_one("#analysis-status", Static).update("Готовим копирование с Google Диска…")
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
                Confirm("Удалить локальные оригиналы после проверки передачи? Удаление необратимо."),
                lambda yes: self.enqueue() if yes else None,
            )
        else:
            self.enqueue()

    @work(thread=True, exclusive=True, group="analysis")
    def _analyze_sources(self, marker, raw, raw_dest, options, autostart, cancel):
        try:
            sources = [s.strip() for s in raw.splitlines() if s.strip()]
            dest = destination(raw_dest)
            results = []
            review = len(sources) > 1
            for index, source in enumerate(sources, 1):
                if cancel.is_set():
                    return
                self.app.call_from_thread(
                    self.analysis_step, marker, f"Получаем сведения об источнике {index}/{len(sources)}…"
                )
                if self.upload_mode and Path(source).expanduser().exists():
                    p = Path(source).expanduser().absolute()
                    result = {"kind": "upload", "items": [upload_item(p)]}
                else:
                    result = analyze(source, cancel=cancel.is_set)
                review = review or result.get("is_playlist", False) or result["kind"] == "torrent"
                if result["kind"] == "torrent":
                    from .torrent import inspect

                    tid, info = inspect(source, cancel=cancel.is_set)
                    result["items"][0].update(torrent_id=tid, title=info.get("name", "Торрент"), torrent_info=info)
                    text = f"Торрент · {len(info.get('files', []))} файлов · {pretty_bytes(info.get('totalSize', 0))}."
                    if cancel.is_set():
                        return
                    self.app.call_from_thread(self.query_one("#torrent-preview", Static).update, Text(text))
                self.app.call_from_thread(
                    self.analysis_step, marker, f"Найдено {len(result['items'])} · Проверяем файлы в папке назначения…"
                )
                rows = (
                    compare_or_wait(result["items"], dest, options=options, cancel=cancel.is_set)
                    if result["kind"] == "video"
                    else [{"item": i, "state": "new", "selected": True, "file": None} for i in result["items"]]
                )
                for row in rows:
                    row.update(kind=result["kind"], group=source)
                results += rows
            if cancel.is_set():
                return
            self.app.call_from_thread(self.analysis_complete, marker, results, autostart and not review, autostart)
        except Exception as e:
            if not cancel.is_set():
                self.app.call_from_thread(self.analysis_failed, marker, str(e))

    def analysis_complete(self, marker, results, autostart, requested_start=False):
        if marker != self.analysis_marker:
            return
        self.finish_preparation()
        previous = {r["item"]["webpage_url"]: r for r in self.previous_analysis}
        for row in results:
            source = row["item"]["webpage_url"]
            if source in previous:
                row["selected"] = checked_selection(previous[source], row,
                                                    self.previous_analysis_destination, self.analysis_destination)
        self.previous_analysis = []
        self.results = results
        self.fill_analysis()
        if not (autostart and len(results) == 1 and results[0]["selected"]):
            self.start_sizes()
        if len(results) == 1 and results[0]["kind"] == "torrent":
            self.pick_torrent(results[0], launch=requested_start)
            return
        if len(results) == 1:
            ep = episode(results[0]["item"], self.folder_options())
            for key in ("series", "season", "episode"):
                if ep.get(key) is not None:
                    self.query_one("#" + key, Input).value = str(ep[key])
        if autostart and len(results) == 1 and results[0]["selected"]:
            self.enqueue_confirmed()
            return
        self.query_one("#selection", Collapsible).collapsed = False
        self.query_one("#selection", Collapsible).scroll_visible(top=True, animate=False)
        count = sum(r["selected"] for r in results)
        self.query_one("#enqueue", Button).label = f"Скачать выбранное ({count})"
        if results and all(r["state"] == "present" for r in results):
            self.query_one("#analysis-status", Static).update("Все найденные видео уже есть в выбранной папке.")

    def pick_torrent(self, row, launch=False):
        if row["kind"] != "torrent":
            self.notify("Выберите строку торрента", severity="warning")
            return
        from .ui_torrent import TorrentPicker

        item = row["item"]

        def selected(choice):
            if choice is None:
                self.query_one("#analysis-status", Static).update(
                    "Торрент не запущен. Выбор файлов можно открыть повторно."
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
            self.query_one("#enqueue", Button).label = "Начать загрузку торрента"
            self.query_one("#analysis-status", Static).update(
                f"Выбрано файлов торрента: {len(choice['indices'])}. Назначение: "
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

    def analysis_failed(self, marker, error):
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
        lowered = error.lower()
        if any(x in lowered for x in ("clip was deleted", "video has been removed", "video is unavailable")):
            error = "Источник сообщает, что видео удалено или недоступно. Проверьте ссылку на сайте."
        elif any(x in lowered for x in ("login required", "sign in to confirm", "private video", "members-only")):
            error = "Для этого видео требуется вход или разрешение на сайте. Проверьте доступ в браузере; для поддерживаемых источников можно указать ваш файл cookies в настройках."
        elif any(x in lowered for x in ("invalid_grant", "token has been expired", "invalid credentials")):
            error = "Нужно повторно подключить Google Drive. Откройте диагностику в настройках. Загрузка не началась."
        self.query_one("#analysis-status", Static).update(Text("Не удалось подготовить загрузку: " + error))
        self.notify("Загрузка не началась. Причина показана над кнопкой запуска.", severity="error")

    @work(thread=True)
    def accept_matches(self, rows):
        try:
            from .storage import stat_file

            dest = destination(self.query_one("#destination", Input).value)
            for r in rows:
                path = join(r.get("dest", dest), r["file"]["Path"])
                actual = stat_file(path)
                if not actual or actual["IsDir"] or actual["Size"] <= 0:
                    raise FlowError("Файл исчез или пуст; сопоставление не сохранено")
                Database().record(
                    {**r["item"], "confirmed_by_user": True}, path, actual["Size"], actual.get("Hashes", {})
                )
                r["state"] = "present"
                r["selected"] = False
            self.app.call_from_thread(self.fill_analysis)
            self.app.call_from_thread(self.notify, f"Подтверждено соответствий: {len(rows)}")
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
                "Ничего не выбрано. Отметьте нужные строки в списке видео."
            )
            return
        try:
            dest = destination(self.query_one("#destination", Input).value)
            folder_options = self.folder_options()
            if any(r.get("dest") and r.get("folder_key") != folder_key(r["item"], folder_options)
                   for r in selected if r["kind"] == "video"):
                self.recheck_destination(dest)
                self.notify("Параметры сериала изменены. Проверяю итоговые папки; затем нажмите загрузку ещё раз.")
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
                raise FlowError("Для перемещения с удалением исходника выберите оригинал в назначение. Иначе используйте копирование.")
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
            active = {
                (j["kind"], j["source"], j["dest"])
                for j in db.jobs()
                if j["state"] not in ("done", "cancelled", "error")
            }
            added = 0
            first_added = None
            for r in selected:
                item = r["item"]
                options = opts.copy()
                target = r.get("dest", dest)
                if item.get("_size", {}).get("bytes"):
                    options["expected_bytes"] = item["_size"]["bytes"]
                source = item["webpage_url"]
                if (r["kind"], source, target) in active:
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
                        raise FlowError("Этот торрент уже находится в очереди")
                if r["kind"] == "upload":
                    options["source_volume"] = volume_identity(source)
                    options["preserve_source_folder"] = not options["delete_original"]
                    if options["delete_original"] and synced(Path(source)):
                        raise FlowError("Оригинал в синхронизируемой папке: выберите копирование")
                if r["kind"] == "video":
                    from .audio import preferred

                    options["preferred_audio"] = options.pop("audio_language")
                    preferred(options["preferred_audio"])
                    if source in self.audio_selections and not options["format_id"] and not options["audio_only"]:
                        options["audio_tracks"] = self.audio_selections[source]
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
                active.add((r["kind"], source, target))
            save_config({"destination": dest, "movie_folders": opts["movie_folders"]})
            if added:
                self.reset_versions()
            self.start_worker()
            self.show_queue(first_added)
            self.size_cancel.set()
            self.results = []
            for key in ("series", "season", "episode", "filename"):
                self.query_one("#" + key, Input).value = ""
            self.query_one("#selection").display = False
            self.analysis_source = None
            self.query_one("#analysis", DataTable).clear()
            self.query_one("#enqueue", Button).label = "Начать загрузку"
            self.query_one("#analysis-status", Static).update("Задания переданы на вкладку «Очередь».")
            self.notify(f"Добавлено заданий: {added}" if added else "Эти задания уже находятся в очереди")
        except Exception as e:
            self.query_one("#analysis-status", Static).update(Text("Не удалось добавить задание: " + str(e)))
            self.notify(str(e), severity="error")

    def suggest_folder(self):
        if self.preparing:
            self.notify("Дождитесь проверки выбранной папки.")
            return
        if not self.results:
            self.notify("Сначала проанализируйте источник", severity="warning")
            return
        item = self.results[0]["item"]
        cfg = self.folder_options()
        current = destination(self.query_one("#destination", Input).value)
        row = self.results[0]
        planned = row.get("dest") if row.get("folder_key") == folder_key(item, cfg) else None
        if planned == current and any(r.get("file") for r in self.results):
            self.notify("В выбранной папке уже найдены совпадения. Папка и отметки сохранены.")
            return
        proposed = planned if planned and planned != current else suggested_folder(current, item, cfg)
        if proposed == current:
            self.notify("Папка уже выбрана. Список и результаты проверки сохранены.")
            return
        if proposed:
            self.push_screen(
                Confirm("Использовать предложенную папку?\n" + proposed),
                lambda yes: self.picked(proposed) if yes else None,
            )
        else:
            self.notify("Источник не сообщил достаточно данных о сериале или плейлисте")

    def save_settings(self):
        c = config()
        try:
            for key in SETTING_LABELS:
                w = self.query_one("#setting-" + key)
                if isinstance(c[key], bool):
                    c[key] = w.value
                elif key in ("min_free_gib", "temp_limit_gib"):
                    displayed = float(w.value)
                    if displayed != c[key] * GIB / 10**9:
                        c[key] = displayed * 10**9 / GIB
                elif isinstance(c[key], int):
                    c[key] = int(w.value)
                elif isinstance(c[key], float):
                    c[key] = float(w.value)
                else:
                    c[key] = w.value
            save_config(c)
            for name, key in (
                ("quality", "quality"),
                ("container", "container"),
                ("mode", "mode"),
                ("audio-format", "audio_format"),
            ):
                self.query_one("#" + name, Select).value = str(c[key])
            for name, key in (("audio-only", "audio_only"), ("metadata", "metadata"), ("thumbnail", "thumbnail")):
                self.query_one("#" + name, Checkbox).value = c[key]
            self.query_one("#destination", Input).value = str(c["destination"])
            self.query_one("#library-summary", Static).update(Text(destination_label(c["watch_root"])))
            self.query_one("#movie-folders", Checkbox).value = c["movie_folders"]
            self.query_one("#watch-browser", WatchBrowser).loaded = False
            from .services import configure_autostart

            configure_autostart(c["autostart"])
            from .services import ensure_worker

            if c["background"]:
                ensure_worker()
            self.notify("Настройки сохранены")
        except Exception as e:
            self.notify(str(e), severity="error")

    def forget(self, jid):
        Database().control(jid, "forget")
        self.refresh_queue()

    @work(thread=True)
    def start_worker(self):
        try:
            from .services import ensure_worker

            ensure_worker()
            self.app.call_from_thread(
                self.worker_status, "Обработчик работает. Состояние каждого задания показано в таблице."
            )
        except Exception as e:
            self.app.call_from_thread(
                self.worker_status,
                "Обработчик не запустился: " + str(e) + " Задания сохранены; повторите запуск кнопкой «Продолжить».",
            )
            self.app.call_from_thread(self.notify, str(e), severity="error")

    def worker_status(self, message):
        if message.startswith("Обработчик не запустился"):
            self.worker_failure = message
        elif message.startswith("Обработчик работает"):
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

        notify("Flow", "Загрузки под контролем. Проверка уведомлений.", "test", 0)
        self.app.call_from_thread(
            self.notify, "Уведомление отправлено macOS; отображение зависит от разрешений и фокусирования"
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
                clouds = ", ".join(names) or "Подключите Google Диск в быстрой настройке."
            except (FlowError, RuntimeError, OSError):
                clouds = "Облака недоступны. Для Google Диска проверьте rclone в диагностике."
            from .capacity import mounted_volumes
            disks = mounted_volumes()
            text = (
                "Облака: "
                + clouds
                + "\n\nНакопители: "
                + ", ".join(disks)
                + "\n\nИзбранное:\n"
                + "\n".join(config()["favorites"])
            )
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
                self.notify("Для просмотра выберите папку Google Drive", severity="warning")
                return
            self.query_one("#library-summary", Static).update(Text(destination_label(path)))
            self.query_one("#setting-watch_root", Input).value = path
            save_config({"watch_root": path})
            self.query_one("#watch-browser", WatchBrowser).load_folder("")

    def choose_audio_tracks(self):
        from .audio import preferred

        if self.query_one("#format-id", Input).value:
            raise FlowError("Очистите точный ID формата, чтобы выбрать дорожки отдельно.")
        raw = self.query_one("#sources", TextArea).text.splitlines()
        if not any(line.strip() for line in raw):
            raise FlowError("Сначала вставьте ссылку на видео.")
        row = self.results[self.query_one("#analysis", DataTable).cursor_row] if self.results else None
        source = next(line.strip() for line in raw if line.strip())
        if row:
            source = row["item"]["webpage_url"]
        opts = self.size_options()
        languages = preferred(opts["preferred_audio"])
        self.notify("Получаем список аудиодорожек…")
        self.load_audio_tracks(source, languages, opts["quality"])

    @work(thread=True, exclusive=True, group="audio-tracks")
    def load_audio_tracks(self, source, languages, quality):
        from .audio import catalog, choose

        try:
            info = video_details(source)
            rows = catalog(info, probe_embedded=True, quality=quality)
            if not rows:
                raise FlowError("Источник не предоставил список отдельных дорожек.")
            canonical = info.get("webpage_url") or source
            selected = self.audio_selections.get(canonical) or self.audio_selections.get(source, [])
            available = {row["id"] for row in rows}
            checked = [track for track in selected if track in available]
            checked = checked or [row["id"] for row in choose(rows, languages)] or [rows[0]["id"]]
            dialog = AudioPicker(info.get("title") or "Видео", rows, checked)
            self.app.call_from_thread(self.push_screen, dialog, lambda result: self.audio_picked(source, canonical, result))
        except Exception as error:
            self.app.call_from_thread(self.notify, str(error), severity="warning", timeout=8)

    def audio_picked(self, source, canonical, result):
        if result is None:
            return
        for key in {source, canonical}:
            if result:
                self.audio_selections[key] = result
            else:
                self.audio_selections.pop(key, None)
        self.notify(f"Выбрано аудиодорожек: {len(result)}" if result else "Аудио: автовыбор")
        if self.results:
            self.start_sizes()

    @work(thread=True)
    def formats(self):
        try:
            source = self.query_one("#sources", TextArea).text.splitlines()[0]
            data = video_details(source)
            rows = []
            for f in data.get("formats", []):
                rows.append(
                    f"{f.get('format_id')} · {f.get('resolution', 'аудио')} · {f.get('ext')} · {f.get('vcodec')} / {f.get('acodec')} · {f.get('language', '')}"
                )
            message = (
                "Доступные форматы\n\n"
                + "\n".join(rows)
                + "\n\nВыберите разрешение и контейнер в форме. MP4 сам по себе не гарантирует поддержку кодека проигрывателем."
            )
            self.app.call_from_thread(self.push_screen, Confirm(message))
        except Exception as e:
            self.app.call_from_thread(self.notify, str(e), severity="error")
