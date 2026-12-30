"""YouTube links have their own draft, independent of Add and the file browser."""
from __future__ import annotations

import base64
import json
import re
import subprocess
import threading
import webbrowser
from urllib.parse import parse_qs, urlsplit

from rich.text import Text
from textual import on, work
from textual.containers import VerticalScroll
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static

from . import skip, skip_view, youtube_cover, youtube_history as history
from .config import config
from .db import Database
from .i18n import translate as _t
from .process import youtube_browser
from .safety import FlowError
from .watch_view import Viewing, WatchActions
from .youtube_buffer import BufferPolicy
from .youtube_media import canonical, resolve
from .youtube_session import BUFFERS, DownloadPlan, PlaybackDelay, Session, enqueue, entry
from .youtube_warmup import Warmup


def single(source):
    try:
        return canonical(source)
    except (ValueError, FlowError):
        return ""


def timestamp(source, duration):
    url = urlsplit(source)
    query = parse_qs(url.query or "") | parse_qs(url.fragment)
    value = query.get("t", query.get("start", [""]))[0]
    match = re.fullmatch(r"(?:(\d{1,4})h)?(?:(\d{1,5})m)?(?:(\d{1,6})s?)?", value)
    if value and match:
        seconds = sum(int(part or 0) * unit for part, unit in zip(match.groups(), (3600, 60, 1), strict=True))
        if 0 <= seconds < duration:
            return seconds
    return None


def clock(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{m//60}:{m%60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"


PAGE_SIZE = 6


class YouTubeView(VerticalScroll):
    root = history.ROOT
    local = False
    show_progress = True
    viewing = active = media = problem = entry = None
    resolving = opening = saving = False

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.positions = {}
        self.request = threading.Event()
        self.draft = ""
        self.folder = ""
        self._preferences = {}
        self.history_page = None
        self.history_rows = []
        self.cover_request = threading.Event()
        self.login = ""
        self.lookup_pending = False
        self.marks = None
        self.excluded = set()
        self.policy = BufferPolicy.load("custom")
        self.picked_time = False
        self.warmup = Warmup()
        self.cover = ""
        self.pending = None
        self.retry = False

    def compose(self):
        yield Input(placeholder=_t("Ссылка на видео YouTube"), id="yt-source", max_length=8192)
        yield Button(_t("История просмотра"), id="yt-history")
        yield Static("", id="yt-history-title")
        for i in range(PAGE_SIZE):
            yield Button("", id=f"yt-recent-{i}")
        yield Button(_t("Новее"), id="yt-newer")
        yield Button(_t("Раньше"), id="yt-older")
        yield Button(_t("Очистить историю YouTube в Flow"), id="yt-history-clear")
        yield Static(_t("После вставки ссылки можно выбрать качество, звук и момент начала."),
                     classes="muted", id="yt-intro")
        yield Static(_t("Получаем качество, звук и субтитры…"), id="yt-poster")
        yield Static("", id="yt-note", markup=False)
        if not getattr(self.app, "companion", False):
            yield Button("", id="yt-youtube-login", classes="text-action hidden")
        yield Button(_t("Повторить"), id="yt-inspect")
        yield Static("", id="yt-video", markup=False)
        for key, label, pairs in (
            ("quality", _t("Качество"), [(_t("Лучшее"), 0)]),
            ("audio", _t("Звук"), [(_t("Автоматически"), "")]),
            ("subtitle", _t("Субтитры"), [(_t("Без субтитров"), "")]),
            ("skip", _t("Интеграции"), [(_t("Оригинал"), "original"), (_t("Умный пропуск"), "smart")]),
            ("buffer", _t("Буфер"), [(_t("Авто · 90 с"), "auto"), (_t("Минимальный · 15 с"), "short"),
                                   (_t("5 минут"), "long"), (_t("15 минут"), "large"),
                                   (_t("Максимальный"), "maximum"), (_t("Свой"), "custom")]),
        ):
            if not getattr(self.app, "companion", False):
                yield Static(label, id="yt-label-" + key, classes="muted")
            yield Select(pairs, value=pairs[0][1], allow_blank=False, id="yt-" + key)
            if key == "skip":
                with Collapsible(title=_t("Фрагменты на шкале"), id="yt-marks"):
                    yield skip_view.Summary("", id="yt-summary")
                    yield Select([], prompt=_t("Какие фрагменты пропускать"), id="yt-exclude")
                    yield Button(_t("Повторить"), id="yt-reload")
        with Collapsible(title=_t("Настройки буфера"), id="yt-buffer-settings"):
            yield Static("", id="yt-buffer-help", classes="muted")
            for name, label, sizes in (
                ("minimum", _t("Минимум"), (1, 3, 5, 10, 15, 30, 60)),
                ("maximum", _t("Вперёд"), (15, 30, 60, 90, 180, 300, 600, 900, 1800)),
                ("disk_mb", _t("На диске"), (0, 64, 128, 256, 512, 1024, 2048, 4096)),
            ):
                value = getattr(self.policy, name)
                def describe(n, key=name):
                    if key == "disk_mb":
                        return _t("{} МБ").format(n) if n else _t("Только в памяти")
                    return clock(n)
                if not getattr(self.app, "companion", False):
                    yield Static(label, id="yt-label-policy-" + name)
                yield Select([(describe(n), n) for n in sorted({value, *sizes})], value=value,
                             allow_blank=False, id="yt-policy-" + name)
            for name, label in (("adaptive", _t("Увеличивать запас при перебоях")),
                                ("priority", _t("Приоритет просмотра при скачивании")),
                                ("keep", _t("Оставлять буфер на диске после просмотра"))):
                yield Checkbox(label, value=getattr(self.policy, name), id="yt-policy-" + name)
        yield Checkbox(_t("Скачивать во время просмотра"), id="yt-parallel")
        with Collapsible(title=_t("Параметры скачивания"), id="yt-download"):
            yield Static("", id="yt-destination", markup=False)
            yield Button(_t("Папка…"), id="yt-folder")
            for key, label, pairs in (
                ("when", _t("Автостарт"), [(_t("Сразу"), 0), (_t("Через 30 с"), 30), (_t("Через 2 мин"), 120)]),
                ("file-quality", _t("Качество файла"), [(_t("Как в плеере"), -1)]),
                ("file-skip", _t("Интеграции"), [(_t("Как в плеере"), "player"),
                                                 *[(label, mode) for mode, label in skip.MODES.items()]]),
            ):
                if not getattr(self.app, "companion", False):
                    yield Static(label, classes="muted", id="yt-label-" + key)
                yield Select(pairs, value=pairs[0][1], allow_blank=False, id="yt-" + key)
            yield Static("", classes="muted", id="yt-file-note")
        with Collapsible(title=_t("Аккаунт и прогресс"), id="yt-account"):
            yield Checkbox(_t("Отметить досмотренное в текущем аккаунте YouTube"), value=history.reporting(), id="yt-sync")
            yield Static(_t("Позиция сохраняется в Flow. В YouTube можно отправить только отметку о полном просмотре."),
                         classes="muted", id="yt-help")
            yield Button(_t("Открыть на YouTube с этого места"), id="yt-open-site")
        yield Button(_t("Смотреть в IINA"), variant="primary", id="yt-play")
        yield Button(_t("Скачать"), id="yt-save")

    def on_mount(self):
        self.query_one("#yt-exclude").display = False
        self.query_one("#yt-reload").display = False
        self.set_note()
        self.activate()
        self.set_interval(1, self.sample_viewing)

    def activate(self):
        cfg = config()
        self.show_progress = cfg["watch_show_progress"]
        db = Database()
        mode = db.setting("youtube_buffer", "auto")
        smart = db.setting("youtube_skip", "smart") == "smart"
        saved = {
            "yt-buffer": mode if isinstance(mode, str) and mode in BUFFERS else "auto",
            "yt-skip": "smart" if smart else "original",
        }
        for key, value in saved.items():
            field = self.query_one("#" + key, Select)
            # A late tab activation can run before the Select.Changed event.
            # Never overwrite an edit that is still waiting to be persisted.
            if key not in self._preferences or field.value == self._preferences[key]:
                self._preferences[key] = value
                field.value = value
        self.show_destination(self.folder or cfg["destination"])
        self.discard_stale_draft()
        self.refresh_controls()
        self.download_hint()

    def show_destination(self, path):
        from .ui import destination_label
        self.query_one("#yt-destination", Static).update(Text(destination_label(path)))

    def set_note(self, message="", problem=None):
        self.problem = problem
        label = self.query_one("#yt-note", Static)
        label.update(Text(message))
        label.display = bool(message)
        if hasattr(self.app, "show_youtube_action"):
            self.app.show_youtube_action("yt", problem)

    def value(self, key):
        return self.query_one("#yt-" + key).value

    @property
    def choice(self):
        return self.value("quality"), self.value("audio"), self.value("subtitle")

    @work(thread=True)
    def prepare_frames(self, media, at, request):
        def cancelled():
            return request.is_set() and (not self.viewing or getattr(self.active, "media", None) is not media)
        media.preload_frames(at, cancelled)

    def close_history(self):
        self.cover_request.set()
        self.history_page = None
        self.history_rows = []

    def show_history(self, page=0):
        self.cover_request.set()
        self.cover_request = threading.Event()
        self.history_page = max(0, page)
        rows = history.recent(PAGE_SIZE + 1, self.history_page * PAGE_SIZE)
        self.history_rows = rows[:PAGE_SIZE]
        self.more_history = len(rows) > PAGE_SIZE
        title = _t("История просмотра") if rows else _t("Здесь появятся просмотренные видео")
        self.query_one("#yt-history-title", Static).update(title)
        for i, row in enumerate(self.history_rows):
            button = self.query_one(f"#yt-recent-{i}", Button)
            label = row["title"]
            if not getattr(self.app, "companion", False):
                label += " · " + clock(row["at"]) + " / " + clock(row["duration"])
            button.label = Text(label)
        self.refresh_controls()
        if rows and getattr(self.app, "companion", False):
            self.load_covers(self.history_rows, self.cover_request)

    @work(thread=True, group="history-covers", exclusive=True)
    def load_covers(self, rows, request):
        for row in rows:
            if request.is_set():
                return
            cover = youtube_cover.fetch(row["id"])
            if cover and not request.is_set():
                self.call_later(self.history_cover, request, row, base64.b64encode(cover).decode("ascii"))

    def history_cover(self, request, row, encoded):
        if request is self.cover_request and not request.is_set():
            row["cover"] = encoded

    def refresh_controls(self):
        ready = self.media is not None
        listing = self.history_page is not None
        self.query_one("#yt-history", Button).label = _t("Назад") if listing else _t("История просмотра")
        for widget in self.children:
            key = widget.id.removeprefix("yt-").removeprefix("label-") if widget.id else ""
            if key in ("source", "history"):
                widget.disabled = self.opening
            elif key.startswith("recent-"):
                widget.display = listing and int(key[7:]) < len(self.history_rows)
            elif key in ("history-title", "history-clear", "newer", "older"):
                widget.display = listing and (key == "history-title" or key == "history-clear" and bool(self.history_rows)
                                              or key == "older" and self.more_history or key == "newer" and self.history_page > 0)
            elif listing:
                widget.display = False
            elif key == "note":
                widget.display = bool(widget.content)
            elif key == "youtube-login":
                if self.problem:
                    self.app.show_youtube_action("yt", self.problem)
            elif key == "intro":
                widget.display = not self.draft
            elif key == "poster":
                widget.display = self.resolving
            elif key == "inspect":
                widget.display = self.retry
            elif key in ("skip", "buffer", "buffer-settings", "parallel", "download", "account"):
                widget.display = True
                widget.disabled = self.opening
            else:
                widget.display = ready and not (
                    (key == "audio" and not self.media.audio)
                    or (key == "subtitle" and not self.media.subtitles)
                    or (key == "marks" and self.value("skip") != "smart"))
                widget.disabled = self.opening or (key == "save" and self.saving)
        for widget in self.query("#yt-file-quality, #yt-label-file-quality, #yt-open-site"):
            widget.display = ready
        self.query_one("#yt-sync").display = (bool(youtube_browser(history.link(self.media.video_id))) if ready
                                               else bool(config()["youtube_chrome_flow"] or config()["youtube_safari"]))
        self.policy_controls()

    def policy_controls(self):
        mode = self.value("buffer")
        for widget in self.query("#yt-policy-minimum, #yt-label-policy-minimum, #yt-policy-maximum, #yt-label-policy-maximum"):
            widget.display = mode == "custom"
        self.query_one("#yt-policy-keep").disabled = not self.value("policy-disk_mb")
        self.query_one("#yt-buffer-help", Static).update(
            _t("Flow постарается загрузить видео целиком в пределах лимита. Для просмотра без сети скачайте файл.")
            if mode == "maximum" else _t("Запас зависит от сети и размера видео. При закрытии плеера буфер по умолчанию удаляется."))

    def save_policy(self):
        data = {k: self.value("policy-" + k) for k in vars(self.policy)}
        if not all(type(data[k]) is int for k in ("minimum", "maximum", "disk_mb")):
            return
        policy = BufferPolicy.from_settings("custom", data)
        if policy != self.policy:
            self.policy = policy
            Database().set_setting("youtube_buffer_settings", vars(policy))
        for k, value in vars(policy).items():
            if data[k] != value:
                self.query_one("#yt-policy-" + k).value = value
        self.policy_controls()

    @on(Checkbox.Changed)
    def preference_changed(self, event):
        if event.value != event.checkbox.value:
            return
        key = event.checkbox.id or ""
        if key == "yt-sync" and event.value != history.reporting():
            Database().set_setting("youtube_report_completed", event.value)
        elif key.startswith("yt-policy-"):
            self.save_policy()

    @on(Collapsible.Expanded, "#yt-marks")
    def expand_marks(self):
        if self.media and self.value("skip") == "smart" and not self.lookup_pending:
            if self.marks is not None:
                self.display_marks()
                return
            self.lookup_pending = True
            summary = self.query_one("#yt-summary", skip_view.Summary)
            summary.info = None
            summary.update(_t("Ищем метки SponsorBlock…"))
            self.query_one("#yt-exclude").display = False
            self.query_one("#yt-reload").display = False
            self.fetch_marks(self.media.video_id, self.request)

    @work(thread=True)
    def fetch_marks(self, video, request):
        marks = skip.fetch(video)
        if not request.is_set():
            self.app.call_from_thread(self.receive_marks, request, marks)

    def receive_marks(self, request, marks):
        if self.is_mounted and request is self.request and not request.is_set():
            self.lookup_pending = False
            self.marks = marks
            self.display_marks()

    def mark_options(self):
        if self.marks is None:
            return {}
        return dict(skip_snapshot=self.marks, skip_excluded=sorted(self.excluded))

    def display_marks(self):
        report = skip.report(self.media.video_id, self.media.duration, config() | self.mark_options(), self.marks)
        self.query_one("#yt-summary", skip_view.Summary).show_marks(report)
        self.query_one("#yt-reload").display = self.marks is None
        options = self.query_one("#yt-exclude", Select)
        options.display = bool(report["candidates"])
        options.set_options([(("✓  " if m in report["segments"] else "–  ") + skip.clock(m[0]) + " · " +
                              skip.CATEGORIES[m[2]], self.media.video_id + ":" + skip.key(m))
                             for m in report["candidates"]])

    @on(Checkbox.Changed, "#yt-parallel")
    def download_hint(self):
        auto = self.value("parallel")
        self.query_one("#yt-when").disabled = not auto
        self.query_one("#yt-file-note", Static).update(
            _t("Отсчёт идёт только во время просмотра. «Скачать» начнёт сразу.") if auto else
            _t("Для автостарта включите «Скачивать во время просмотра»."))
        if not auto and self.media and self.active and self.active.media is self.media:
            self.pending = None

    def paste(self, source):
        field = self.query_one("#yt-source", Input)
        if not self.opening:
            field.value = source.strip()
            self.inspect(field.value)

    @on(Input.Changed, "#yt-source")
    def edited(self, event):
        event.stop()
        if event.value != self.value("source") or event.value.strip() == self.draft or self.opening:
            return
        self.inspect(event.value)

    def reset(self, draft, *, resolving=False):
        self.close_history()
        self.request.set()
        self.warmup.cancel()
        self.marks = None
        self.lookup_pending = False
        self.excluded.clear()
        self.query_one("#yt-marks", Collapsible).collapsed = True
        self.query_one("#yt-exclude").display = False
        self.query_one("#yt-reload").display = False
        summary = self.query_one("#yt-summary", skip_view.Summary)
        summary.info = None
        summary.update("")
        self.cover = ""
        self.retry = False
        self.request = threading.Event()
        # An explicit choice on the empty form belongs to the next video.
        # A previous video's automatic download must not carry over to another.
        if self.media and single(draft) != history.link(self.media.video_id):
            self.query_one("#yt-parallel", Checkbox).value = False
        self.draft, self.media, self.entry = draft, None, None
        self.resolving = resolving
        self.picked_time = False
        self.set_note()
        self.refresh_controls()

    @on(Input.Submitted, "#yt-source")
    def submitted(self, event):
        event.stop()
        self.inspect(event.value, force=True)

    def inspect(self, source, force=False):
        source = source.strip()
        if self.history_page is not None:
            self.close_history()
            self.refresh_controls()
        if self.opening or (source == self.draft and (self.resolving or self.media and not force)):
            return
        url = single(source)
        # The resolver sees only the canonical video URL. A pasted timestamp or
        # sharing suffix arriving in the next edit belongs to the same request.
        if url and self.resolving and url == single(self.draft):
            self.draft = source
            return
        self.reset(source, resolving=bool(url))
        if not source:
            return
        if not url:
            self.set_note(_t("Вставьте HTTPS-ссылку на один ролик YouTube."))
            return
        if getattr(self.app, "companion", False):
            self.read_cover(url.rsplit("=", 1)[1], self.request)
        self.login = history.binding(url)
        self.read_media(url, self.request)

    @work(thread=True, group="youtube-cover", exclusive=True)
    def read_cover(self, video, request):
        if not request.is_set() and (jpeg := youtube_cover.fetch(video)) and not request.is_set():
            self.call_later(self.cover_ready, request, base64.b64encode(jpeg).decode("ascii"))

    def cover_ready(self, request, encoded):
        if self.is_mounted and self.request is request and not request.is_set():
            self.cover = encoded

    @work(thread=True)
    def read_media(self, url, request):
        if request.is_set():
            return
        try:
            media = resolve(url, cancel=request.is_set)
        except Exception as error:
            message = str(error) if isinstance(error, FlowError) else _t("Не удалось получить сведения о видео.")
            if not request.is_set():
                self.app.call_from_thread(self.ready, request, None, message, getattr(error, "problem", None))
        else:
            if not request.is_set():
                self.app.call_from_thread(self.ready, request, media)

    def discard_stale_draft(self):
        url = single(self.draft) if self.draft else ""
        if not url or self.login == history.binding(url):
            return False
        # Neither show an old account's result nor silently send its link
        # to a new account. Retry is an explicit user action.
        self.reset(self.draft)
        self.retry = True
        self.set_note(_t("Способ входа в YouTube изменился. Повторите попытку."))
        self.refresh_controls()
        return True

    def ready(self, request, media, message="", problem=None):
        if not self.is_mounted or request is not self.request or request.is_set():
            return
        if self.discard_stale_draft():
            return
        self.resolving = False
        self.retry = media is None
        self.set_note(message, problem)
        self.media = media
        if media:
            self.entry = entry(media, media.select())
            at = timestamp(self.draft, media.duration)
            self.positions[media.video_id] = history.resume(media.video_id, media.duration) if at is None else at
            self.picked_time = at is not None
            for key, options in (
                ("quality", [(_t("Лучшее"), 0), *[(str(h) + "p", h) for h in media.heights]]),
                ("file-quality", [(_t("Как в плеере"), -1), (_t("Лучшее"), 0),
                                  *[(str(h) + "p", h) for h in media.heights]]),
                ("audio", [(_t("Автоматически"), ""), *[(Text(label), key) for key, label in media.audio]]),
                ("subtitle", [(_t("Без субтитров"), ""), *[(Text(label), key) for key, label in media.subtitles]]),
            ):
                field = self.query_one("#yt-" + key, Select)
                field.set_options(options)
                field.value = options[0][1]
            self.warmup.prepare(media.select(*self.choice))
            self.prepare_frames(media, self.positions[media.video_id], self.request)
            self.update_title()
        self.refresh_controls()

    def update_title(self):
        label = self.media.title
        if not getattr(self.app, "companion", False):
            label += " · " + clock(self.positions[self.media.video_id]) + " / " + clock(self.media.duration)
        self.query_one("#yt-video", Static).update(Text(label))

    def choose_time(self, seconds):
        if self.media and not self.opening and 0 <= seconds <= self.media.duration:
            self.positions[self.media.video_id] = min(seconds, max(0, self.media.duration - .15))
            self.picked_time = True
            self.update_title()

    @on(Select.Changed)
    def selection(self, event):
        event.stop()
        if event.value == Select.BLANK or event.value != event.select.value:
            return
        key = event.select.id
        if key == "yt-exclude" and self.media:
            video, _, ident = event.value.partition(":")
            if video == self.media.video_id:
                self.excluded.symmetric_difference_update({ident})
                self.display_marks()
            return
        if key.startswith("yt-policy-"):
            self.save_policy()
            return
        if key in self._preferences and event.value != self._preferences[key]:
            Database().set_setting("youtube_" + key[3:], event.value)
            self._preferences[key] = event.value
            self.refresh_controls()
            if key == "yt-skip" and not self.query_one("#yt-marks", Collapsible).collapsed:
                self.expand_marks()
        elif self.media and event.select.id in ("yt-quality", "yt-audio", "yt-subtitle"):
            try:
                tracks = self.media.select(*self.choice)
                self.entry = entry(self.media, tracks)
                if not self.opening and not (self.viewing and self.active.media is self.media):
                    self.warmup.prepare(tracks)
            except FlowError as exc:
                self.set_note(str(exc))

    @on(Button.Pressed)
    def pressed(self, event):
        if event.button.id == "yt-youtube-login":
            return  # Handled with the Add and Queue recovery actions in FlowApp.
        event.stop()
        key = event.button.id
        if key == "yt-history":
            if self.history_page is None:
                self.show_history()
            else:
                self.close_history()
                self.refresh_controls()
        elif key in ("yt-newer", "yt-older") and self.history_page is not None:
            self.show_history(self.history_page + (1 if key == "yt-older" else -1))
        elif key.startswith("yt-recent-") and self.history_page is not None:
            index = int(key.rsplit("-", 1)[1])
            if index < len(self.history_rows):
                video = self.history_rows[index]["id"]
                self.close_history()
                self.refresh_controls()
                if self.viewing and video == self.active.media.video_id:
                    self.return_to_viewing(self.viewing.key)
                elif self.media and self.media.video_id == video:
                    self.choose_time(history.resume(video, self.media.duration))
                else:
                    self.paste(history.link(video))
        elif key == "yt-reload":
            self.expand_marks()
        elif key == "yt-inspect":
            self.inspect(self.value("source"), force=True)
        elif key == "yt-history-clear":
            from .ui import Confirm
            self.app.push_screen(Confirm(_t("Очистить историю YouTube и позиции просмотра в Flow?"),
                                         destructive=True), self.clear_history)
        elif key == "yt-folder":
            from .ui import DestinationPicker
            self.app.push_screen(DestinationPicker(self.folder or config()["destination"]),
                                 lambda choice: self.app.destination_chosen(choice, self.change_folder))
        elif self.media and not self.opening and self.draft == self.value("source").strip():
            if key == "yt-open-site":
                self.open_site(self.media.video_id, self.positions[self.media.video_id])
            elif key == "yt-play":
                self.play()
            elif key == "yt-save":
                self.save()

    def clear_history(self, confirmed):
        if confirmed:
            history.clear()
            self.show_history()
            self.positions.clear()
            if self.media:
                self.positions[self.media.video_id] = 0
                self.update_title()

    def change_folder(self, path):
        if path:
            self.folder = str(path)
            self.show_destination(self.folder)

    @work(thread=True)
    def open_site(self, video, at):
        url = history.link(video, at)
        try:
            browser = youtube_browser(url)
            if browser == "chrome":
                from .youtube_profile import open_signin
                open_signin(video_id=video, second=int(at))
            elif browser == "safari":
                subprocess.run(["/usr/bin/open", "-a", "Safari", url], check=True, timeout=10)
            elif not webbrowser.open(url):
                raise FlowError()
        except Exception:
            self.app.call_from_thread(self.app.notify, _t("Не удалось открыть YouTube."), severity="error")

    def marked(self, success):
        if self.is_mounted:
            message = _t("Запрос об отметке отправлен на YouTube.") if success else _t("YouTube не подтвердил отметку о просмотре.")
            self.app.call_from_thread(self.app.notify, message)

    def download_plan(self):
        height, sound, sub = self.choice
        if self.value("file-quality") != -1:
            height = self.value("file-quality")
        mode = self.value("file-skip")
        return DownloadPlan(self.folder or config()["destination"], (height, sound, sub),
                            self.value("skip") if mode == "player" else mode,
                            self.value("when") if self.value("parallel") else 0,
                            json.dumps(self.mark_options()) if self.marks is not None else "")

    def play(self, *, replace=None):
        media = self.media
        if self.opening or not media:
            return
        if self.viewing:
            if self.active.media.video_id == media.video_id:
                self.reset("")
                self.query_one("#yt-source", Input).value = ""
                self.return_to_viewing(self.viewing.key)
                return
            if self.active is not replace:
                from .ui import Confirm
                active = self.active

                def accepted(ok):
                    if ok and self.media is media and self.active is active and self.draft == self.value("source").strip():
                        self.play(replace=active)

                self.app.push_screen(Confirm(_t("Сейчас в IINA идёт другое видео. Заменить его новым?")), accepted)
                return
        if self.login != history.binding(history.link(media.video_id)):
            self.inspect(self.draft, force=True)
            self.set_note(_t("Способ входа изменился. Обновляем сведения о видео."))
            return
        smart = self.value("skip") == "smart"
        parallel = self.value("parallel")
        mode = self.value("buffer")
        try:
            plan = self.download_plan()
            if parallel:
                media.select(*plan.choice)
            session = Session(media, self.choice, mode, smart, self.marked)
            session.login = self.login
            session.skip_options = self.mark_options()
            session.warmup = self.warmup
            session.download = plan
        except FlowError as exc:
            self.set_note(str(exc))
            return
        if self.value("sync"):
            session.browser = youtube_browser(session.source) or ""
        self.opening = True
        self.retry = False
        self.set_note(_t("Открываем видео и подключаем звук…"))
        self.refresh_controls()
        self.launch(session, self.positions[media.video_id], parallel)

    @work(thread=True)
    def launch(self, session, at, parallel):
        try:
            session.open(at)
        except Exception as exc:
            message = str(exc) if isinstance(exc, FlowError) else _t("Не удалось открыть IINA.")
            if self.is_mounted:
                self.app.call_from_thread(self.started, None, False, message, session.refresh_problem)
            return
        if self.is_mounted and not self.request.is_set():
            self.app.call_from_thread(self.started, session, parallel, session.notice)
        else:
            session.close()

    def show_refresh_problem(self, problem, *, ended=None):
        if not problem:
            return False
        if (ended and self.media is None and not self.value("source").strip() and not self.draft
                and self.history_page is None and problem.get("youtubeID") == ended.media.video_id):
            # Recover the input for Retry without starting another network request
            # or overwriting a link being edited while the previous player closed.
            self.draft = history.link(ended.media.video_id)
            self.query_one("#yt-source", Input).value = self.draft
        video = self.media.video_id if self.media else single(self.draft).rsplit("=", 1)[-1]
        if video and problem.get("youtubeID") == video:
            self.retry = True
            self.set_note(problem["title"] + ". " + problem["steps"], problem)
            self.refresh_controls()
            return True
        return False

    def started(self, session, parallel, notice, problem=None):
        self.opening = False
        if not session and self.show_refresh_problem(problem):
            return
        # Re-resolve the same link in place if the CDN rejected our signed
        # media URLs. Leave Play available for a simple player restart.
        self.retry = session is None
        self.set_note(notice)
        self.refresh_controls()
        if notice:
            self.app.notify(notice)
        if not session:
            return
        old, self.active = self.active, session
        if old:
            self.retire(old)
        self.picked_time = False
        self.viewing = Viewing(self.root, session.entry, False, False)
        self.pending = PlaybackDelay(session.download) if parallel else None
        self.reset("")
        self.query_one("#yt-source", Input).value = ""
        self.sample_viewing()
        if self.viewing and self.app.screen is self.screen and self.app.query_one("#tabs").active == "youtube":
            self.return_to_viewing(self.viewing.key)

    def return_to_viewing(self, key):
        if self.viewing and self.viewing.key == key:
            self.app.push_screen(WatchActions(self, self.viewing.entry, session=self.viewing))
            return True
        return False

    def sample_viewing(self):
        viewing = self.viewing
        if not viewing or not self.is_mounted:
            return
        data = self.active.snapshot()
        screen = self.app.screen
        here = isinstance(screen, WatchActions) and screen.session is viewing and screen.is_mounted
        video = self.active.media.video_id
        if not viewing.update(data):
            self.viewing = None
            self.pending = None
            session = self.active
            session.finished()
            self.set_timer(120, lambda: self.expire(session))
            if not self.opening and (self.media is session.media or not self.draft):
                self.show_refresh_problem(getattr(session, "refresh_problem", None), ended=session)
            if here:
                screen.reconcile_viewing()
            if self.media and not self.picked_time and self.media.video_id == video:
                self.positions[video] = history.resume(video, self.media.duration)
                self.update_title()
        else:
            if self.pending and not self.saving and self.pending.due(data["player"]):
                plan, self.pending = self.pending.plan, None
                self.save(self.active, plan)
            position = data["player"].get("position")
            if position is not None and not self.picked_time:
                self.positions[video] = position
            if here:
                screen.show_playback(data)
        if getattr(self.app, "companion", False):
            self.app.viewing_changed(self)

    def expire(self, session):
        if self.active is session and self.viewing is None:
            self.active = None
            self.retire(session)

    @work(thread=True)
    def retire(self, session):
        session.close()

    def on_unmount(self):
        self.cover_request.set()
        self.request.set()
        self.warmup.cancel()
        if self.active:
            self.active.close()

    def save_active(self):
        if self.active:
            plan = self.download_plan() if self.active.media is self.media else self.active.download
            self.save(self.active, plan)

    def save(self, session=None, plan=None):
        if self.saving:
            return
        if session and session.login != history.binding(session.source):
            self.pending = None
            self.app.notify(_t("Вход в YouTube изменился. Чтобы скачать видео, откройте его заново."), severity="warning")
            return
        if not session and self.media and self.login != history.binding(history.link(self.media.video_id)):
            self.inspect(self.draft, force=True)
            self.set_note(_t("Способ входа изменился. Обновляем сведения о видео."))
            return
        try:
            plan = plan or self.download_plan()
            media = session.media if session else self.media
            tracks = media.select(*plan.choice)
            session = None
            if (self.active and self.active.media.video_id == media.video_id
                    and (media is self.active.media or self.active.login == self.login)):
                self.pending = None
                session = self.active
        except FlowError as exc:
            self.set_note(str(exc))
            return
        self.saving = True
        self.refresh_controls()
        self.queue_video(session, media, tracks, plan)

    @work(thread=True)
    def queue_video(self, session, media, tracks, plan):
        try:
            extra = {"markers": plan.markers} if plan.markers else {}
            if session and session.login != history.binding(session.source):
                raise FlowError(_t("Вход в YouTube изменился. Чтобы скачать видео, откройте его заново."))
            if session and tracks == session.tracks:
                _, created = session.save(plan.folder, mode=plan.mode, **extra)
            else:
                _, created = enqueue(media, tracks, plan.folder, plan.mode == "smart", mode=plan.mode, **extra)
            message = _t("Видео добавлено в очередь.") if created else _t("Видео уже в очереди.")
            error = False
        except Exception as exc:
            message = str(exc) if isinstance(exc, FlowError) else _t("Не удалось добавить видео в очередь.")
            error = True
        if self.is_mounted:
            self.app.call_from_thread(self.queued, message, error, session, plan)

    def queued(self, message, error, session, plan):
        self.saving = False
        self.refresh_controls()
        if not error:
            if session is not None and self.active is session:
                if self.pending and self.pending.plan == plan:
                    self.pending = None
            self.app.start_worker()
        self.app.notify(message, severity="error" if error else "information")
