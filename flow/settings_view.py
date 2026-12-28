"""One preferences section at a time, with a live, reversible appearance preview."""
from __future__ import annotations

import math
from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Select, Static, Switch

from .appearance import LAYOUTS, PALETTES
from .config import GIB, config
from . import youtube_profile, skip, torrent_preferences
from .permission_view import SafariAccess
from .safety import FlowError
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
    "space": (_t("Место на диске"), _t("При достижении лимита Flow подождёт, пока освободится место."), (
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
    "tools": (_t("Диагностика"), _t("Проверка программ, доступ к источникам и служебные действия."), (
        ("youtube_chrome_flow", _t("YouTube через отдельный Chrome для Flow")),
        ("youtube_safari", _t("Вход в YouTube через Safari")),
        ("cookie_file", _t("Путь к файлу cookies")),
    )),
    "skip": ("Flow Skip", _t("Для новых видео с YouTube. Разметку предоставляет SponsorBlock."), (
        ("skip_mode", _t("Режим")), *(("skip_"+k, title) for k, title in skip.CATEGORIES.items()),
    )),
}
CHOICES = {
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
                            if key == "youtube_chrome_flow":
                                yield Button(_t("Войти в YouTube…") if youtube_profile.chrome() else _t("Скачать Chrome ↗"),
                                             id="youtube-login", classes="text-action")
                                yield Static(_t("Вход нужен только по запросу YouTube. Откройте отдельное окно, войдите, закройте его и сохраните настройку. Flow использует cookies только этого профиля. Не открывайте в нём другие сайты. YouTube может ограничить аккаунт."), classes="muted", id="youtube-chrome-note")
                            if key == "youtube_safari":
                                yield Static(_t("Войдите на YouTube в обычном окне Safari. Для роликов YouTube загрузчик прочитает общее хранилище cookies Safari, включая другие сайты. Файл выбирать не нужно. YouTube может ограничить аккаунт."), classes="muted", id="youtube-safari-note")
                                yield SafariAccess()
                        if section == "folders":
                            yield Static(_t("В имени можно использовать {title}, {id} и {playlist}."), classes="muted")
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

    @on(Button.Pressed, "#youtube-login")
    def open_login(self, event):
        event.stop()
        try:
            installed = youtube_profile.chrome() is not None
            youtube_profile.open_signin()
            if installed:
                self.query_one("#setting-youtube_chrome_flow", Switch).value = True
                self.error(_t("После входа вернитесь в Flow и нажмите «Сохранить»."))
            else:
                self.error(_t("Установите Chrome и нажмите здесь ещё раз."))
            event.button.label = _t("Войти в YouTube…")
        except (OSError, FlowError):
            self.error(_t("Не удалось открыть отдельный профиль Chrome для Flow."))

    @on(Switch.Changed)
    @on(Input.Changed)
    @on(Select.Changed)
    def setting_changed(self, event):
        if not self.ready or not event.control.id or not self.is_mounted:
            return
        browsers = {"setting-youtube_chrome_flow": "setting-youtube_safari",
                    "setting-youtube_safari": "setting-youtube_chrome_flow"}
        if event.control.id in browsers and event.control.value:
            self.query_one("#" + browsers[event.control.id], Switch).value = False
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
                    if not math.isfinite(value) or value < 1:
                        raise ValueError
                elif key == "torrent_upload_kbps":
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
                self.error(label + ". " + hint, key)
                return None
        for key, value in (("theme", self.preview_theme), ("ui_layout", self.layout_name)):
            if value != self.original[key]:
                result[key] = value
        return result

    def remember(self, **saved):
        # A wizard or a destination picker can also commit individual settings.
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
        self.feedback()

    @on(Button.Pressed, "#prefs-undo")
    def discard(self, event):
        event.stop()
        cfg = config()
        self.query_one("#prefs-layout", Select).value = cfg["ui_layout"]
        self.remember(**cfg)
        self.error("")
        self.apply_preview()
