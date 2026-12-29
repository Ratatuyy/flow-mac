"""YouTube links have their own draft, independent of Add and the file browser."""
from __future__ import annotations

import re
import subprocess
import threading
import webbrowser
from urllib.parse import parse_qs, urlsplit

from rich.text import Text
from textual import on, work
from textual.containers import VerticalScroll
from textual.widgets import Button, Checkbox, Input, Select, Static

from . import youtube_history as history
from .config import config
from .db import Database
from .i18n import translate as _t
from .process import youtube_browser
from .safety import FlowError
from .watch_view import Viewing, WatchActions
from .youtube_media import canonical, resolve
from .youtube_session import BUFFERS, Session, enqueue, entry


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
        self.picked_time = False
        self.previous = None

    def compose(self):
        yield Input(placeholder=_t("Ссылка на видео YouTube"), id="yt-source", max_length=8192)
        yield Button(_t("Получить сведения"), id="yt-inspect")
        yield Select([], prompt=_t("Недавно смотрели"), id="yt-history")
        yield Button(_t("Очистить историю YouTube в Flow"), id="yt-history-clear")
        yield Static("", id="yt-note", markup=False)
        yield Static("", id="yt-video", markup=False)
        for key, label, pairs in (
            ("quality", _t("Качество"), [(_t("Лучшее"), 0)]),
            ("audio", _t("Звук"), [(_t("Автоматически"), "")]),
            ("subtitle", _t("Субтитры"), [(_t("Без субтитров"), "")]),
            ("skip", _t("Интеграции"), [(_t("Оригинал"), "original"), (_t("Умный пропуск"), "smart")]),
            ("buffer", _t("Буфер"), [(_t("Авто · 90 с"), "auto"), (_t("15 секунд"), "short"),
                                   (_t("5 минут"), "long"), (_t("15 минут"), "large")]),
        ):
            if not getattr(self.app, "companion", False):
                yield Static(label, id="yt-label-" + key, classes="muted")
            yield Select(pairs, value=pairs[0][1], allow_blank=False, id="yt-" + key)
        yield Checkbox(_t("Скачивать во время просмотра"), id="yt-parallel")
        yield Static("", id="yt-destination", markup=False)
        yield Button(_t("Папка…"), id="yt-folder")
        yield Checkbox(_t("Отметить досмотренное в текущем аккаунте YouTube"), id="yt-sync")
        yield Static("", classes="muted", id="yt-help")
        yield Button(_t("Открыть на YouTube с этого места"), id="yt-open-site")
        yield Button(_t("Смотреть в IINA"), variant="primary", id="yt-play")
        yield Button(_t("Скачать"), id="yt-save")

    def on_mount(self):
        self.refresh_controls()
        self.set_interval(1, self.sample_viewing)

    def activate(self):
        self.show_progress = config()["watch_show_progress"]
        self.recent()
        self.refresh_controls()

    def recent(self):
        rows = history.recent()
        pairs = [(Text(row["title"] + " · " + clock(row["at"])), row["id"]) for row in rows]
        select = self.query_one("#yt-history", Select)
        select.set_options(pairs)
        select.display = self.query_one("#yt-history-clear").display = bool(pairs)

    def set_note(self, message="", problem=None):
        self.problem = problem
        label = self.query_one("#yt-note", Static)
        label.update(Text(message))
        label.display = bool(message)

    def value(self, key):
        return self.query_one("#yt-" + key).value

    @property
    def choice(self):
        return self.value("quality"), self.value("audio"), self.value("subtitle")

    def refresh_controls(self):
        ready = self.media is not None
        for widget in self.children:
            key = widget.id.removeprefix("yt-").removeprefix("label-") if widget.id else ""
            if key in ("history", "history-clear", "note"):
                if self.previous is None:
                    widget.display = False
            elif key in ("source", "inspect"):
                widget.disabled = self.opening or (key == "inspect" and self.resolving)
            else:
                widget.display = ready and not (
                    (key == "audio" and not self.media.audio)
                    or (key == "subtitle" and not self.media.subtitles)
                    or (key == "sync" and not youtube_browser(history.link(self.media.video_id))))
                widget.disabled = self.opening or (key == "save" and self.saving)
        self.previous = ready
        if not ready:
            return
        self.query_one("#yt-destination", Static).update(Text(self.folder or config()["destination"]))
        self.query_one("#yt-help", Static).update(
            _t("Буфер в памяти ограничен по размеру и очищается через 2 минуты после просмотра. "
               "Точное место сохраняется в Flow. YouTube может принять только отметку о полном просмотре.")
        )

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
        self.reset(event.value.strip())
        if single(self.draft):
            self.set_timer(.4, lambda: self.inspect(event.value) if event.value == self.value("source") else None)

    def reset(self, draft):
        self.request.set()
        self.request = threading.Event()
        self.draft, self.media, self.entry = draft, None, None
        self.resolving = self.picked_time = False
        self.query_one("#yt-sync", Checkbox).value = False
        self.set_note()
        self.refresh_controls()

    @on(Input.Submitted, "#yt-source")
    def submitted(self, event):
        event.stop()
        self.inspect(event.value, force=True)

    def inspect(self, source, force=False):
        source = source.strip()
        if self.opening or (source == self.draft and (self.resolving or self.media and not force)):
            return
        self.reset(source)
        url = single(source)
        if not url:
            self.set_note(_t("Вставьте HTTPS-ссылку на один ролик YouTube."))
            return
        self.resolving = True
        self.refresh_controls()
        self.set_note(_t("Получаем качество, звук и субтитры…"))
        self.read_media(url, self.request)

    @work(thread=True)
    def read_media(self, url, request):
        try:
            media = resolve(url, cancel=request.is_set)
        except Exception as error:
            message = str(error) if isinstance(error, FlowError) else _t("Не удалось получить сведения о видео.")
            if not request.is_set():
                self.app.call_from_thread(self.ready, request, None, message, getattr(error, "problem", None))
        else:
            if not request.is_set():
                self.app.call_from_thread(self.ready, request, media)

    def ready(self, request, media, message="", problem=None):
        if not self.is_mounted or request is not self.request:
            return
        self.resolving = False
        self.set_note(message, problem)
        self.media = media
        if media:
            self.entry = entry(media, media.select())
            at = timestamp(self.draft, media.duration)
            self.positions[media.video_id] = history.resume(media.video_id, media.duration) if at is None else at
            self.picked_time = at is not None
            for key, options in (
                ("quality", [(_t("Лучшее"), 0), *[(str(h) + "p", h) for h in media.heights]]),
                ("audio", [(_t("Автоматически"), ""), *[(Text(label), key) for key, label in media.audio]]),
                ("subtitle", [(_t("Без субтитров"), ""), *[(Text(label), key) for key, label in media.subtitles]]),
            ):
                field = self.query_one("#yt-" + key, Select)
                field.set_options(options)
                field.value = options[0][1]
            mode = Database().setting("youtube_buffer", "auto")
            self.query_one("#yt-buffer", Select).value = mode if isinstance(mode, str) and mode in BUFFERS else "auto"
            smart = Database().setting("youtube_skip", config().get("skip_mode")) == "smart"
            self.query_one("#yt-skip", Select).value = "smart" if smart else "original"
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
        if event.select.id == "yt-history":
            event.select.value = Select.BLANK
            self.paste(history.link(event.value))
        elif self.media and event.select.id in ("yt-skip", "yt-buffer"):
            Database().set_setting("youtube_" + event.select.id[3:], event.value)
        elif self.media and event.select.id in ("yt-quality", "yt-audio", "yt-subtitle"):
            try:
                self.entry = entry(self.media, self.media.select(*self.choice))
            except FlowError as exc:
                self.set_note(str(exc))

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        key = event.button.id
        if key == "yt-inspect":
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
            Database().set_setting(history.KEY, [])
            self.positions.clear()
            if self.media:
                self.positions[self.media.video_id] = 0
                self.update_title()
            self.recent()

    def change_folder(self, path):
        if path:
            self.folder = str(path)
            self.refresh_controls()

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

    def play(self):
        media = self.media
        if self.opening:
            return
        smart = self.value("skip") == "smart"
        parallel = self.value("parallel")
        mode = self.value("buffer")
        if (self.viewing and self.active.media.video_id == media.video_id and not self.picked_time
                and self.active.choice == self.choice and self.active.smart == smart and self.active.buffer == mode):
            if parallel:
                self.save_active()
            self.return_to_viewing(self.viewing.key)
            return
        try:
            session = Session(media, self.choice, mode, smart, self.marked)
        except FlowError as exc:
            self.set_note(str(exc))
            return
        if self.value("sync"):
            session.browser = youtube_browser(session.source) or ""
        self.opening = True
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
                self.app.call_from_thread(self.started, None, False, message)
            return
        if self.is_mounted and not self.request.is_set():
            self.app.call_from_thread(self.started, session, parallel, session.notice)
        else:
            session.close()

    def started(self, session, parallel, notice):
        self.opening = False
        self.set_note(notice)
        self.refresh_controls()
        if notice:
            self.app.notify(notice)
        if not session:
            return
        old, self.active = self.active, session
        if old:
            self.retire(old)
        self.query_one("#yt-sync", Checkbox).value = False
        self.picked_time = False
        self.viewing = Viewing(self.root, session.entry, False, False)
        self.sample_viewing()
        if parallel:
            self.save_active()
        if self.app.screen is self.screen and self.app.query_one("#tabs").active == "youtube":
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
            session = self.active
            session.finished()
            self.set_timer(120, lambda: self.expire(session))
            if here:
                screen.dismiss()
            self.recent()
            if self.media and not self.picked_time and self.media.video_id == video:
                self.positions[video] = history.resume(video, self.media.duration)
                self.update_title()
        else:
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
        self.request.set()
        if self.active:
            self.active.close()

    def save_active(self):
        if self.active:
            self.save(self.active)

    def save(self, session=None):
        if self.saving:
            return
        try:
            if not session and self.active and self.active.media.video_id == self.media.video_id and (
                    self.active.choice == self.choice and self.active.smart == (self.value("skip") == "smart")):
                session = self.active
            media = session.media if session else self.media
            tracks = session.tracks if session else media.select(*self.choice)
            smart = session.smart if session else self.value("skip") == "smart"
        except FlowError as exc:
            self.set_note(str(exc))
            return
        self.saving = True
        self.refresh_controls()
        self.queue_video(session, media, tracks, smart, self.folder or config()["destination"])

    @work(thread=True)
    def queue_video(self, session, media, tracks, smart, folder):
        try:
            _, created = session.save(folder) if session else enqueue(media, tracks, folder, smart)
            message = _t("Видео добавлено в очередь.") if created else _t("Видео уже в очереди.")
            error = False
        except Exception as exc:
            message = str(exc) if isinstance(exc, FlowError) else _t("Не удалось добавить видео в очередь.")
            error = True
        if self.is_mounted:
            self.app.call_from_thread(self.queued, message, error)

    def queued(self, message, error):
        self.saving = False
        self.refresh_controls()
        if not error:
            self.app.start_worker()
        self.app.notify(message, severity="error" if error else "information")
