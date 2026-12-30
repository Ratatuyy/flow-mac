"""One preferences section at a time, with a live, reversible appearance preview."""
from __future__ import annotations

import math
from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Select, Static, Switch

from .appearance import LAYOUTS, PALETTES
from .cache_view import CachePanel
from .config import GIB, STRIP_LIMITS, config, set_strip_folder
from . import skip, torrent_preferences, youtube_profile
from .permission_view import (
    ACCOUNT_HINT, CHROME_HINT, PREVIOUS_HINT, YOUTUBE_HINT, SafariAccess, YouTubeCheck, check_outcome, chrome_action, launch_chrome,
)
from .safety import FlowError, redacted
from .update_view import UpdatePanel, VideoUpdater
from .i18n import translate as _t, SWITCH


GROUPS = {
    "look": (_t("Оформление"), _t("Выберите тему и примерьте её на любой вкладке."), (
        ("watch_show_progress", _t("Показывать время просмотра")),
        ("watch_table_background", _t("Подложка списка в «Смотреть»")),
    )),
    "downloads": (_t("Загрузки"), _t("Эти параметры действуют для новых заданий."), (
        ("mode", _t("Порядок загрузки")),
        ("parallelism", _t("Одновременно файлов · 1–4")),
        ("retries", _t("Повторных попыток · 0–20")),
        ("rate_limit", _t("Лимит скорости")),
        ("auto_cleanup", _t("Очищать временные файлы после проверки")),
    )),
    "torrents": (_t("Торренты"), _t("Во время загрузки другие участники могут скачивать у вас части файла. После завершения раздача остановится."), (
        ("torrent_upload_kbps", _t("Лимит отдачи")),
        ("torrent_port_mapping", _t("Открывать порт на роутере")),
    )),
    "video": (_t("Видео и звук"), _t("Сжатие выключено. Дополнительные копии можно выбрать при добавлении."), (
        ("quality", _t("Качество видео")), ("container", _t("Формат видео")),
        ("audio_only", _t("Скачивать только звук")), ("audio_format", _t("Формат аудио")),
        ("audio_language", _t("Языки звука")), ("subtitles", _t("Языки субтитров")),
        ("metadata", _t("Сохранять метаданные")), ("thumbnail", _t("Добавлять обложку")),
    )),
    "folders": (_t("Папки и имена"), _t("Куда складывать новые файлы и как упорядочивать сериалы."), (
        ("destination", _t("Сохранять в")), ("watch_root", _t("Папка для просмотра")),
        ("movie_folders", _t("Отдельная папка для фильма и его версий")),
        ("series_folders", _t("Разделять серии по сезонам")),
        ("playlist_folders", _t("Предлагать папку для плейлиста")),
        ("naming", _t("Шаблон имени")),
    )),
    "space": (_t("Место на диске"), _t("Общий лимит временных файлов. Укажите 0, чтобы Flow использовал свободное место сверх резерва."), (
        ("min_free_gib", _t("Оставлять свободно, ГБ")),
        ("temp_limit_gib", _t("Для временных файлов, ГБ")),
        ("temp_dir", _t("Рабочая папка Flow")),
    )),
    "system": (_t("Фоновая работа"), _t("Как Flow ведёт себя после закрытия окна и при входе в macOS."), (
        ("background", _t("Продолжать после закрытия")),
        ("menu_bar", _t("Показывать Flow в строке меню")),
        ("autostart", _t("Запускать очередь при входе в macOS")),
        ("notifications", _t("Показывать уведомления")),
    )),
    "updates": (_t("Обновления"), _t("Новая версия устанавливается только с вашего согласия."), (
        ("check_updates", _t("Автоматически проверять обновления")),
    )),
    "tools": (_t("YouTube и диагностика"), _t("Проверка программ, доступ к источникам и служебные действия."), (
        ("youtube_chrome_flow", _t("Отдельный профиль Chrome для Flow")),
        ("youtube_chrome_first", _t("Сразу использовать вход Chrome")),
        ("youtube_safari", _t("Вход в YouTube через Safari")),
        ("cookie_file", _t("Путь к файлу cookies")),
    )),
    "skip": ("Flow Skip", _t("Для новых видео с YouTube. Разметку предоставляет SponsorBlock."), (
        ("skip_mode", _t("Режим")), *(("skip_"+k, title) for k, title in skip.CATEGORIES.items()),
    )),
    "strips": (_t("Предпросмотр кадров"), _t("Flow готовит миниатюры в фоновом режиме, когда Mac свободен и подключён к питанию."), (
        ("strip_auto", _t("Готовить кадры после загрузки видео")),
        ("strip_limit_mb", _t("Место для миниатюр")),
    )),
    "cache": (_t("Кэш"), _t("Локальные данные просмотра. Скачанные файлы хранятся отдельно."), ()),
}
CHOICES = {
    "strip_limit_mb": [(f"{n} " + _t("МБ") if n < 1024 else f"{n // 1024} " + _t("ГБ"), str(n)) for n in STRIP_LIMITS],
    "skip_mode": [(v, k) for k, v in skip.MODES.items()],
    "mode": [(_t("По одному файлу"), "safe"), (_t("Параллельно"), "fast"), (_t("Поток для прямых ссылок"), "stream")],
    "quality": [(_t("Лучшее доступное"), "best"), *[(x + "p", x) for x in ("2160", "1440", "1080", "720", "480", "360")]],
    "container": [("MKV", "mkv"), ("MP4", "mp4")],
    "audio_format": [(x.upper(), x) for x in ("m4a", "mp3", "opus", "flac")],
}
HINTS = {
    "rate_limit": _t("Без лимита · например, 5M"), "audio_language": _t("Автоматически · например, ru,en"),
    "subtitles": _t("Без субтитров · например, ru,en"), "cookie_file": _t("Необязательно · формат Netscape"),
    "naming": "{title} [{id}]",
}
SPACE = ("min_free_gib", "temp_limit_gib")
YOUTUBE_BROWSERS = ("youtube_chrome_flow", "youtube_safari")
YOUTUBE_OPTIONS = (*YOUTUBE_BROWSERS, "youtube_chrome_first")
FIELDS = {key: (section, title) for section, (_, _, fields) in GROUPS.items() for key, title in fields}


def displayed(key, value):
    if isinstance(value, bool):
        return value
    return str(value * GIB / 10**9 if key in SPACE else value)


class Preferences(Vertical):
    def __init__(self, cfg):
        super().__init__(id="preferences")
        self.original = cfg.copy()
        self.preview_theme = cfg["theme"]
        self.page = "look"
        self.ready = False
        self.strip_busy = False
        self.strip_trim_pending = False
        self.youtube_busy = False
        self.chrome_folder_busy = False
        self.youtube_revision = 0

    def compose(self):
        with Horizontal(id="prefs-head"):
            yield Button(_t("Быстрая настройка…"), id="setup-open", classes="text-action",
                         tooltip=_t("Установить программы, выбрать папку или подключить Google Диск"))
            yield Static(_t("Программы, папка и Google Диск"), id="prefs-setup-hint")
            yield Button(SWITCH, id="prefs-language", classes="text-action")
        yield Select([(title, key) for key, (title, _, _) in GROUPS.items()],
                     value=self.page, allow_blank=False, id="prefs-picker")
        with Horizontal(id="prefs-body"):
            with VerticalScroll(id="prefs-nav"):
                for section, (title, _, _) in GROUPS.items():
                    yield Button(title, id="nav-" + section, classes="prefs-link")
            with VerticalScroll(id="prefs-content"):
                for section, (title, hint, fields) in GROUPS.items():
                    with Vertical(id="page-" + section, classes="prefs-page"):
                        yield Static(title, classes="section prefs-title")
                        yield Static(hint, classes="prefs-intro")
                        if section == "look":
                            with Vertical(id="palette-list"):
                                for name in PALETTES:
                                    yield Button("", id="palette-" + name, classes="palette")
                            yield Static("", id="palette-caption")
                            yield Static(_t("Вид интерфейса"), classes="section layout-title")
                            yield Select([(name, key) for key, (name, _) in LAYOUTS.items()],
                                         value=self.original["ui_layout"], allow_blank=False, id="prefs-layout")
                            yield Static("", id="layout-caption")
                        if section == "skip":
                            yield Button(_t("Установить Flow Skip в IINA…"), id="install-skip", classes="text-action")
                        if section == "tools":
                            yield Static(YOUTUBE_HINT, classes="muted", id="youtube-note")
                        for key, label in fields:
                            value = displayed(key, self.original[key])
                            toggle = isinstance(value, bool)
                            with Horizontal(classes="pref-row pref-toggle" if toggle else "pref-row pref-field"):
                                yield Static(label, classes="pref-label")
                                if toggle:
                                    yield Switch(value, id="setting-" + key, animate=False)
                                elif key == "torrent_upload_kbps":
                                    yield Select(torrent_preferences.upload_choices(int(value)), value=value,
                                                 allow_blank=False, id="setting-" + key)
                                elif key in CHOICES:
                                    yield Select(CHOICES[key], value=value, allow_blank=False, id="setting-" + key)
                                else:
                                    yield Input(value, placeholder=HINTS.get(key, ""), id="setting-" + key)
                            if key == "torrent_upload_kbps":
                                yield Static(_t("Слишком низкий лимит замедляет скачивание. Новый лимит действует со следующего запуска торрента."), classes="muted")
                            if key == "torrent_port_mapping":
                                yield Static(_t("Входящие подключения помогают найти больше пиров, если роутер поддерживает UPnP или NAT-PMP."), classes="muted")
                                yield Static(torrent_preferences.check_notice(), classes="muted", id="peer-port-notice")
                                yield Button(_t("Проверить входящий порт"), id="peer-port-check", classes="text-action")
                                yield Static("", id="peer-port-result")
                            if key == "destination":
                                yield Button(_t("Выбрать папку…"), id="storage-browse", classes="text-action")
                            if key == "youtube_chrome_first":
                                yield Button(chrome_action(), id="youtube-login", classes="text-action")
                                yield Button(_t("Сменить аккаунт YouTube…"), id="youtube-account", classes="text-action")
                                yield Button(_t("Вернуться к предыдущему аккаунту…"), id="youtube-previous", classes="text-action")
                                yield Button(_t("Разрешить доступ к профилю Chrome…"), id="youtube-folder", classes="text-action")
                                yield Static(_t("Если macOS блокирует профиль, выберите только папку «Flow YouTube-…». Полный доступ к диску для Chrome не нужен."), id="youtube-folder-note", classes="muted")
                                yield Static("", id="youtube-session-note")
                                yield Static(CHROME_HINT, classes="muted", id="youtube-chrome-note")
                            if key == "youtube_safari":
                                yield Static(_t("Войдите на YouTube в обычном окне Safari. Для роликов YouTube загрузчик прочитает общее хранилище cookies Safari, включая другие сайты. Файл выбирать не нужно. YouTube может ограничить аккаунт."), classes="muted", id="youtube-safari-note")
                                yield SafariAccess()
                                yield Static(_t("Flow проверит доступ к открытому ролику без скачивания. Основной профиль Chrome и личные файлы cookies не используются."), classes="muted", id="youtube-check-note")
                                yield Button(_t("Проверить доступ к YouTube"), id="youtube-check", classes="text-action")
                                yield YouTubeCheck("", id="youtube-check-result")
                        if section == "folders":
                            yield Static(_t("В имени можно использовать {title}, {id} и {playlist}."), classes="muted")
                        if section == "strips":
                            yield Static("", classes="muted", id="strip-used")
                            yield Button(_t("Очистить миниатюры…"), id="strip-clear", classes="text-action")
                            yield Static(_t("Папки для фоновой подготовки"), classes="section", id="strip-hint")
                            yield Static(_t("Во вкладке «Смотреть» откройте папку и выберите «Готовить кадры». Вложенные папки добавляются отдельно."), classes="muted", id="strip-folders-hint")
                            yield Select([("", "")], allow_blank=False, id="strip-folder-list")
                            yield Button(_t("Остановить подготовку в папке"), id="strip-stop", classes="text-action")
                        if section == "cache":
                            yield CachePanel()
                        if section == "space":
                            yield Button(_t("Обновить список дисков"), id="storage-refresh", classes="text-action")
                            yield Static("", id="storage-list")
                        if section == "system":
                            yield Button(_t("Проверить уведомления"), id="notify-test")
                        if section == "updates":
                            yield UpdatePanel()
                            yield VideoUpdater()
                        if section == "tools":
                            with Horizontal(classes="buttons"):
                                yield Button(_t("Диагностика"), id="doctor")
                                yield Button(_t("Запустить очередь"), id="start-worker")
                            yield Static("", id="diagnostics")
        yield Static("", id="prefs-error")
        with Horizontal(id="prefs-foot"):
            yield Button(_t("Сохранить"), id="save-settings", variant="primary")
            yield Button(_t("Отменить изменения"), id="prefs-undo", classes="text-action")
            yield Static("", id="prefs-state")

    def on_mount(self):
        self.go("look")
        self.show_safari_access(self.original["youtube_safari"])
        self.mark_theme()
        self.ready = True
        self.call_after_refresh(self.feedback)

    def go(self, section):
        self.page = section
        for name in GROUPS:
            self.query_one("#page-" + name).display = name == section
            self.query_one("#nav-" + name).set_class(name == section, "active-pref")
        self.query_one("#prefs-picker", Select).value = section
        self.query_one("#prefs-content").scroll_home(animate=False)
        if section == "strips":
            self.strip_action()
        if section == "cache":
            self.query_one(CachePanel).scan()
        if section == "tools":
            self.query_one("#youtube-login", Button).label = chrome_action()
            self.show_chrome_account()

    @on(Button.Pressed, "#strip-clear")
    @on(Button.Pressed, "#strip-stop")
    def change_strips(self, event):
        from .ui import Confirm

        event.stop()
        if event.button.id == "strip-stop":
            folder = self.query_one("#strip-folder-list", Select).value
            if isinstance(folder, str) and folder:
                self.strip_action(remove=folder)
        else:
            self.app.push_screen(Confirm(_t("Очистить миниатюры на этом Mac? Видео и выбранные папки сохранятся.")),
                                 lambda yes: self.strip_action(clear=True) if yes else None)

    def _strip_controls_ready(self):
        # Textual removes children before their containing preferences view.
        # is_mounted alone stays true during that window.
        return self.is_mounted and len(self.query(
            "#strip-used, #strip-clear, #strip-folder-list, #strip-stop"
        )) == 4

    def strip_action(self, *, clear=False, remove=None, trim=False):
        if not self._strip_controls_ready():
            return
        if self.strip_busy:
            self.strip_trim_pending |= trim
            return
        self.strip_busy = True
        self.query_one("#strip-clear").disabled = True
        self.query_one("#strip-folder-list").display = False
        self.query_one("#strip-stop").display = False
        self.query_one("#strip-used", Static).update(_t("Очищаем…") if clear else _t("Проверяем…"))
        self._strip_action(clear, remove, trim)

    @work(thread=True, group="strip-cache")
    def _strip_action(self, clear, remove, trim):
        # Cache accounting and folder changes can wait on disk or the queue worker.
        folders = []
        low_space = False
        try:
            import shutil
            from . import strip_cache
            from .config import HOME
            from .strip_worker import required_space

            cfg = config()
            folders = set_strip_folder(remove, False) if remove else cfg["strip_folders"]
            if clear:
                strip_cache.clear()
            elif trim:
                strip_cache.trim(cfg["strip_limit_mb"])
            size = strip_cache.usage()
            low_space = shutil.disk_usage(HOME).free < required_space(cfg)
        except Exception:
            size = None
        # Deliver to this widget's queue so closing it also cancels the callback.
        self.call_later(self._strip_result, folders, size, low_space)

    def _strip_result(self, folders, size, low_space):
        from .ui import destination_label

        self.strip_busy = False
        if not self._strip_controls_ready():
            return
        if self.strip_trim_pending:
            self.strip_trim_pending = False
            self.strip_action(trim=True)
            return
        if size is None:
            message = _t("Не удалось обновить данные миниатюр. Повторите позже.")
        else:
            amount = f"{size / 1024**2:.1f} " + _t("МБ") if size < GIB else f"{size / GIB:.2f} " + _t("ГБ")
            message = _t("На диске занято {}").format(amount)
            if low_space:
                message += "\n" + _t("Подготовка ждёт свободного места. Flow сохраняет резерв диска.")
        self.query_one("#strip-used", Static).update(message)
        self.query_one("#strip-clear").disabled = not size
        choices = self.query_one("#strip-folder-list", Select)
        selected = choices.value
        choices.set_options([(Text(destination_label(p)), p) for p in folders] or [("", "")])
        if folders:
            choices.value = selected if selected in folders else folders[0]
        choices.display = self.query_one("#strip-stop").display = bool(folders)

    @on(Button.Pressed, ".prefs-link")
    def page_selected(self, event):
        event.stop()
        self.go(event.button.id.removeprefix("nav-"))

    @on(Select.Changed, "#prefs-picker")
    def page_picked(self, event):
        if event.value in GROUPS and event.value != self.page and event.select.value == event.value:
            self.go(event.value)

    def mark_theme(self):
        for name, p in PALETTES.items():
            selected = name == self.preview_theme
            button = self.query_one("#palette-" + name, Button)
            button.set_class(selected, "chosen")
            button.label = Text.assemble(("✓ " if selected else "  "), ("██", p.primary),
                                         ("██", p.secondary), ("██", p.panel), "  " + p.label)
        label = PALETTES[self.preview_theme].label
        self.query_one("#palette-caption", Static).update(_t('Тема «{}»    ·    Ctrl+T переключает «Хвою» и «Лён»').format(label))

    @on(Button.Pressed, ".palette")
    def select_theme(self, event):
        event.stop()
        self.preview_theme = event.button.id.removeprefix("palette-")
        self.mark_theme()
        self.apply_preview()

    @property
    def layout_name(self):
        return self.query_one("#prefs-layout", Select).value

    def apply_preview(self):
        self.app.set_appearance(self.preview_theme, self.layout_name)
        self.feedback()

    def feedback(self):
        if not self.ready or not self.is_mounted or not self.query("#prefs-state"):
            return
        changed = self.preview_theme != self.original["theme"] or self.layout_name != self.original["ui_layout"]
        changed = changed or any(self.query_one("#setting-" + k).value != displayed(k, self.original[k]) for k in FIELDS)
        self.query_one("#layout-caption", Static).update(LAYOUTS[self.layout_name][1])
        self.query_one("#prefs-state", Static).update(_t("Есть изменения") if changed else _t("Сохранено"))
        self.query_one("#prefs-undo").disabled = not changed

    @on(Button.Pressed, "#peer-port-check")
    def check_port(self, event):
        event.stop()
        if self.query_one("#setting-torrent_port_mapping").value != self.original["torrent_port_mapping"]:
            self.query_one("#peer-port-result", Static).update(_t("Сначала сохраните или отмените изменение порта."))
            return
        self.port_action()

    def port_action(self, mapping=None):
        # Only an explicit check may contact the external port test service.
        self.query_one("#peer-port-check").disabled = True
        self.query_one("#setting-torrent_port_mapping").disabled = True
        self.query_one("#peer-port-result", Static).update(
            _t("Проверяем порт…") if mapping is None else _t("Применяем настройку порта…"))
        self._port_action(mapping)

    @work(thread=True, group="peer-port")
    def _port_action(self, mapping):
        from .torrent import apply_peer_mapping, check_peer_port

        try:
            if mapping is None:
                message = check_peer_port()
            else:
                apply_peer_mapping(mapping)
                message = ""
        except FlowError as exc:
            message = str(exc) if mapping is None else torrent_preferences.mapping_warning()
        except Exception:
            # Keep the controller usable even if the local service returns malformed data.
            message = _t("Проверка порта не удалась. Повторите позже.") if mapping is None else torrent_preferences.mapping_warning()
        self.app.call_from_thread(self._port_result, message, mapping is not None)

    def _port_result(self, message, changed_mapping):
        self.query_one("#peer-port-check").disabled = False
        self.query_one("#setting-torrent_port_mapping").disabled = False
        self.query_one("#peer-port-result", Static).update(Text(message))
        if message and changed_mapping:
            self.app.notify(message, severity="warning")

    @on(Button.Pressed, "#install-skip")
    def install_skip(self, event):
        from .skip_install import offer
        event.stop()
        self.error(offer(manual=True))

    def show_chrome_account(self):
        chosen = self.query_one("#setting-youtube_chrome_flow", Switch).value
        first = self.query_one("#setting-youtube_chrome_first", Switch)
        first.parent.display = chosen
        if not chosen:
            first.value = False
        linked = chosen and youtube_profile.chrome() is not None
        self.query_one("#youtube-account").display = linked
        self.query_one("#youtube-previous").display = linked and youtube_profile.previous_available()
        self.show_chrome_folder()
        if not chosen:
            self.query_one("#youtube-session-note", Static).update("")

    def show_chrome_folder(self):
        from . import chrome_access

        visible = (self.original["youtube_chrome_flow"] and self.query_one("#setting-youtube_chrome_flow", Switch).value
                   and not self.query_one("#setting-youtube_safari", Switch).value and chrome_access.offered())
        self.query_one("#youtube-folder").display = self.query_one("#youtube-folder-note").display = visible
        return visible

    @on(Button.Pressed, "#youtube-folder")
    def request_chrome_folder(self, event):
        event.stop()
        self.allow_chrome_folder()

    def allow_chrome_folder(self):
        if self.chrome_folder_busy or self.youtube_busy or self.youtube_unsaved() or not self.show_chrome_folder():
            return
        self.chrome_folder_busy = True
        self.reset_youtube_check()
        self.query_one("#youtube-session-note", Static).update("")
        self._request_chrome_folder(self.youtube_revision)

    @work(thread=True, group="chrome-folder")
    def _request_chrome_folder(self, revision):
        from . import chrome_access

        try:
            message = chrome_access.request()
        except FlowError as exc:
            message = redacted(str(exc))
        except Exception:
            message = _t("Не удалось открыть доступ к профилю Chrome.")
        if self.is_mounted and self.app.is_running:
            self.app.call_from_thread(self._chrome_folder_done, revision, message)

    def _chrome_folder_done(self, revision, message):
        self.chrome_folder_busy = False
        if not self.is_mounted or not self.query("#youtube-folder"):
            return
        self.show_youtube_check("")
        if revision == self.youtube_revision and self.show_chrome_folder():
            self.query_one("#youtube-session-note", Static).update(Text(message))

    @on(Button.Pressed, "#youtube-account")
    @on(Button.Pressed, "#youtube-previous")
    @on(Button.Pressed, "#youtube-login")
    def open_login(self, event):
        event.stop()
        if not event.button.display:
            return
        if event.button.id == "youtube-previous":
            self.open_youtube(previous=True)
        elif event.button.id == "youtube-account":
            self.open_youtube(change_account=True)
        else:
            self.open_youtube()

    def open_youtube(self, **destination):
        if self.youtube_busy or self.chrome_folder_busy:
            return
        note = self.query_one("#youtube-session-note", Static)
        note.update("")
        message = launch_chrome(self.query_one("#youtube-login", Button), **destination)
        if not message:
            self.reset_youtube_check()
            self.query_one("#setting-youtube_chrome_flow", Switch).value = True
            if not self.original["youtube_chrome_flow"] and not destination:
                self.query_one("#setting-youtube_chrome_first", Switch).value = True
            if destination.get("change_account"):
                message = ACCOUNT_HINT
            elif destination.get("previous"):
                message = PREVIOUS_HINT
            elif destination.get("video_id"):
                message = _t("Пройдите проверку на странице ролика и закройте окно Chrome.")
            else:
                message = _t("Войдите в YouTube в отдельном окне и закройте его.")
            if self.youtube_unsaved():
                message += " " + _t("Нажмите «Сохранить» в Flow.")
            else:
                message += " " + _t("Затем нажмите «Проверить доступ к YouTube».")
            note.update(Text(message))
            message = ""
        self.show_chrome_account()
        self.error(message)

    def show_safari_access(self, enabled):
        guide = self.query_one(SafariAccess)
        if not enabled:
            guide.collapsed = True
        guide.display = self.query_one("#youtube-safari-note").display = enabled

    def youtube_unsaved(self):
        return any(self.query_one("#setting-" + key).value != self.original[key] for key in YOUTUBE_OPTIONS)

    def reset_youtube_check(self):
        self.youtube_revision += 1
        self.show_youtube_check("")

    def show_youtube_check(self, result, *, state="", stage=""):
        pending = self.youtube_unsaved()
        busy = self.youtube_busy or self.chrome_folder_busy
        for key in ("youtube-login", "youtube-account", "youtube-previous"):
            self.query_one("#" + key).disabled = busy
        self.query_one("#youtube-check").disabled = self.query_one("#youtube-folder").disabled = pending or busy
        note = self.query_one("#youtube-check-result", YouTubeCheck)
        if pending:
            note.show_result(_t("Перед проверкой сохраните или отмените изменение способа входа."))
        elif self.chrome_folder_busy:
            note.show_result(stage="folder")
        elif self.youtube_busy:
            note.show_result(stage=stage or "profile")
        else:
            note.show_result(result, state=state)

    @on(Button.Pressed, "#youtube-check")
    def check_youtube(self, event):
        event.stop()
        if self.youtube_busy or self.chrome_folder_busy or self.youtube_unsaved():
            return
        self.youtube_busy = True
        self.query_one("#youtube-session-note", Static).update("")
        self.show_youtube_check("")
        self._check_youtube(self.youtube_revision)

    def _youtube_progress(self, revision, stage):
        if self.is_mounted and self.youtube_busy and revision == self.youtube_revision:
            self.show_youtube_check("", stage=stage)

    @work(thread=True, group="youtube-check")
    def _check_youtube(self, revision):
        def progress(stage):
            if self.is_mounted and self.app.is_running:
                self.app.call_from_thread(self._youtube_progress, revision, stage)

        state = "error"
        try:
            result = youtube_profile.check_access(progress=progress)
            state, result = check_outcome(result, chrome=self.original["youtube_chrome_flow"])
        except FlowError as exc:
            result = str(exc)
        except Exception:
            # Never forward raw subprocess output or browser paths.
            result = ""
        if self.is_mounted and self.app.is_running:
            self.app.call_from_thread(self._youtube_checked, revision, state, redacted(result) if result else
                                      _t("Не удалось проверить доступ к YouTube. Попробуйте позже."))

    def _youtube_checked(self, revision, state, result):
        self.youtube_busy = False
        if self.is_mounted:
            if revision == self.youtube_revision:
                self.show_youtube_check(result, state=state)
            else:
                self.show_youtube_check("")

    @on(Switch.Changed)
    @on(Input.Changed)
    @on(Select.Changed)
    def setting_changed(self, event):
        if not self.ready or not event.control.id or not self.is_mounted:
            return
        field = event.control.id.removeprefix("setting-")
        if field in YOUTUBE_BROWSERS:
            if event.control.value:
                for other in YOUTUBE_BROWSERS:
                    if other != field:
                        self.query_one("#setting-" + other, Switch).value = False
        if field in YOUTUBE_OPTIONS:
            self.reset_youtube_check()
        if event.control.id == "setting-youtube_safari":
            self.show_safari_access(event.control.value)
        if event.control.id == "setting-youtube_chrome_flow":
            self.show_chrome_account()
        if event.control.id == "setting-torrent_port_mapping" and not event.control.disabled:
            self.query_one("#peer-port-result", Static).update("")
        if event.control.id == "prefs-layout" and self.layout_name in LAYOUTS:
            self.apply_preview()
        elif event.control.id.startswith("setting-"):
            self.feedback()

    def error(self, message, key=None):
        if key:
            self.go(FIELDS[key][0])
            self.query_one("#setting-" + key).focus()
        self.query_one("#prefs-error", Static).update(Text(message))

    def values(self):
        result = {}
        for key, (_, label) in FIELDS.items():
            w = self.query_one("#setting-" + key)
            if w.value == displayed(key, self.original[key]):
                continue
            try:
                if key in SPACE:
                    value = float(w.value.strip().replace(",", ".")) * 10**9 / GIB
                    if not math.isfinite(value) or (value < 1 and not (key == "temp_limit_gib" and value == 0)):
                        raise ValueError
                elif key in ("torrent_upload_kbps", "strip_limit_mb"):
                    value = int(w.value)
                elif key in ("parallelism", "retries"):
                    value = int(w.value)
                    if value not in (range(1, 5) if key == "parallelism" else range(21)):
                        raise ValueError
                else:
                    value = w.value
                if key in ("destination", "watch_root", "temp_dir") and not value.strip():
                    self.error(label + _t(" — укажите папку."), key)
                    return None
                result[key] = value
            except (ValueError, OverflowError):
                hint = _t("Укажите не меньше 1,074 ГБ.") if key in SPACE else _t("Введите целое число в указанном диапазоне.")
                if key == "temp_limit_gib":
                    hint = _t("Укажите 0 для автоматического режима или не меньше 1,074 ГБ.")
                self.error(label + ". " + hint, key)
                return None
        for key, value in (("theme", self.preview_theme), ("ui_layout", self.layout_name)):
            if value != self.original[key]:
                result[key] = value
        return result

    def remember(self, **saved):
        # A wizard or a destination picker can also commit individual settings.
        if "strip_limit_mb" in saved and saved["strip_limit_mb"] != self.original["strip_limit_mb"]:
            self.strip_action(trim=True)
        self.original.update(saved)
        for key in FIELDS.keys() & saved.keys():
            field = self.query_one("#setting-" + key)
            value = displayed(key, saved[key])
            if field.value != value:
                if key == "torrent_upload_kbps":
                    field.set_options(torrent_preferences.upload_choices(int(value)))
                field.value = value
        if "theme" in saved:
            self.preview_theme = saved["theme"]
            self.mark_theme()
        if any(key in saved for key in YOUTUBE_OPTIONS):
            self.query_one("#youtube-session-note", Static).update("")
            self.show_chrome_folder()
            self.reset_youtube_check()
        self.feedback()

    @on(Button.Pressed, "#prefs-undo")
    def discard(self, event):
        event.stop()
        cfg = config()
        self.query_one("#prefs-layout", Select).value = cfg["ui_layout"]
        self.remember(**cfg)
        self.error("")
        self.apply_preview()
