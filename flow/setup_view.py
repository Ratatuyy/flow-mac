"""First run and re-openable setup. No account access until the user requests it."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import time
import uuid
import webbrowser
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Collapsible, Select, Static

from .capacity import mounted_volumes
from .appearance import DOWNLOAD_ICON, PALETTES, wordmark
from .components import BREW_RELEASE, IINA_SITE, PACKAGES, brew_page, check_tools, install_tools
from .config import config, save_config, tool
from .db import Database
from .update_view import VideoUpdater
from .permission_view import ACCOUNT_HINT, PREVIOUS_HINT, YouTubeCheck, check_outcome, chrome_action, launch_chrome
from .dialogs import choose_folder
from .safety import FlowError, redacted, remote, volume_identity
from .i18n import translate as _t, SWITCH, OTHER_LANGUAGE, set_language


def first_run():
    db = Database()
    if db.setting("setup_done") or db.setting("setup_deferred") or db.setting("config") is not None:
        return False
    with db.connect() as conn:
        return not conn.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()


YOUTUBE_WELCOME = "youtube_upgrade_pending"


def register_youtube_welcome(*, updating):
    # Insert even for a clean install. A later release must not re-arm the
    # invitation once the user has seen either kind of welcome.
    pending = bool(updating and not first_run())
    with Database().connect() as conn:
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)",
                     (YOUTUBE_WELCOME, json.dumps(pending)))


def youtube_welcome_pending():
    try:
        return Database().setting(YOUTUBE_WELCOME) is True
    except (OSError, ValueError, sqlite3.Error):
        return False


def claim_youtube_welcome():
    # A visible terminal and the panel can open concurrently.
    if not youtube_welcome_pending():
        return False
    try:
        with Database().connect() as conn:
            return conn.execute("UPDATE settings SET value='false' WHERE key=? AND value='true'",
                                (YOUTUBE_WELCOME,)).rowcount == 1
    except (OSError, ValueError, sqlite3.Error):
        return False


def drive_command(*args, timeout=15):
    # rclone can print OAuth data on both streams. Never put it in an error or log.
    try:
        return subprocess.run(
            [tool("rclone"), *args, "--ask-password=false"], check=True, timeout=timeout,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ).stdout
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise FlowError(_t("Проверьте rclone и подключение к Google. Можно продолжить без облака.")) from exc


def drive_names():
    rows = json.loads(drive_command("listremotes", "--json"))
    return [row["name"] + ":" for row in rows if row["type"] == "drive" and remote(row["name"] + ":")]


def drive_page():
    """rclone renders .OK before it exchanges the code. Confirm Drive access in Flow."""
    from .i18n import LANGUAGE
    from .web_language import mark_uri

    page = Path(__file__).with_name("drive-auth.html").read_text(encoding="utf-8")
    for key, value in {
        "LANG": LANGUAGE, "MARK": mark_uri().decode("ascii"),
        "OK": _t("Вход подтверждён"),
        "RETURN": _t("Вернитесь в Flow. Когда приложение проверит доступ, рядом с Google Диском появится галочка."),
        "CLOSE": _t("Эту вкладку можно закрыть"),
        "FAIL": _t("Вход не завершён"),
        "RETRY": _t("Вернитесь в Flow и ещё раз нажмите «Подключить через Google»."),
        "NOT_CONNECTED": _t("Новое подключение не создано"),
    }.items():
        page = page.replace("@" + key + "@", value)
    return " ".join(page.splitlines())  # rclone config values must be single-line.


def documents_folder():
    folder = Path.home() / "Documents" / "Flow"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir():
        raise OSError("Choose a folder in Finder")
    return str(folder)


def connect_drive(name):
    if not name:
        # Never reconfigure an existing account, even if its name is a familiar default.
        name = "flow-" + uuid.uuid4().hex[:10] + ":"
        if name in drive_command("listremotes").splitlines():
            raise FlowError(_t("Это имя уже используется. Обновите список."))
        drive_command("config", "create", name[:-1], "drive", "scope=drive",
                      "config_is_local=true", "config_template=" + drive_page(), "--no-output", timeout=180)
    if name not in drive_names():
        raise FlowError(_t("Google Диск не найден. Обновите список подключений."))
    drive_command("lsf", name, "--dirs-only", "--max-depth", "1", "--retries", "1",
                  "--low-level-retries", "1", "--timeout", "10s", timeout=30)
    return name


def drive_email(name):
    """Optional display-only field. Do not retain the rclone response in settings."""
    import re
    try:
        data = json.loads(drive_command("config", "userinfo", name, "--json", timeout=6))
        email = data.get("email", "") if isinstance(data, dict) else ""
        if isinstance(email, str) and re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", email) and len(email) <= 254:
            return email
    except (ValueError, FlowError, OSError, RuntimeError):
        pass
    return ""


class PackageChoice(Checkbox):
    @property
    def BUTTON_INNER(self):
        return "●" if self.value else "○"


def package_title(package):
    return {"transmission-cli": "Transmission", "deno": "Deno", "ffmpeg": "FFmpeg", "iina": "IINA"}.get(package, package)


class YouTubeDialog(ModalScreen):
    """Shared, explicit account actions for first-run setup and upgrades."""

    def save_chrome(self, *, first):
        from .settings_view import Preferences

        values = dict(youtube_chrome_flow=True, youtube_chrome_first=first, youtube_safari=False)
        try:
            save_config(values)
        except (ValueError, OSError, sqlite3.Error, FlowError):
            self.youtube_result(_t("Не удалось сохранить профиль. Проверьте настройки YouTube."), state="error")
            return False
        self.cfg.update(values)
        for prefs in self.app.screen_stack[0].query(Preferences):
            prefs.remember(**values)
        return True

    def youtube_result(self, message="", folder=False, *, state="", stage=""):
        self.youtube_busy = bool(stage)
        for key in ("login", "use", "check", "folder"):
            self.query_one("#setup-youtube-" + key).disabled = self.youtube_busy
        for widget in self.query("#setup-youtube-account, #setup-youtube-previous"):
            widget.disabled = self.youtube_busy
        result = self.query_one("#setup-youtube-result", YouTubeCheck)
        result.show_result(message, state=state, stage=stage)
        result.display = bool(message or stage)
        self.query_one("#setup-youtube-folder").display = folder

    def youtube_progress(self, stage):
        if self.accepts_results and self.youtube_busy:
            self.query_one("#setup-youtube-result", YouTubeCheck).show_result(stage=stage)

    @work(thread=True, group="setup-youtube")
    def check_youtube(self, grant):
        from . import chrome_access, youtube_profile
        from .source_issues import explain

        def progress(stage):
            if self.is_mounted and self.app.is_running:
                self.app.call_from_thread(self.youtube_progress, stage)

        folder = False
        state = "error"
        try:
            if grant:
                message = chrome_access.request()
                folder = message == _t("Выбор отменён. Доступ не изменён.") and chrome_access.offered()
                state = ""  # Permission alone says nothing about YouTube sign-in.
            else:
                message = youtube_profile.check_access(expected="chrome", progress=progress)
                state, message = check_outcome(message, chrome=True)
        except FlowError as exc:
            message = redacted(str(exc))
            denied = explain(exc).get("recovery") == "chrome-folder"
            folder = (grant or denied) and chrome_access.offered()
            if denied and folder:
                message = chrome_access.blocked_message() + " " + _t("Выберите только предложенную папку «Flow YouTube-…».")
        except Exception:
            # Unhandled browser and subprocess errors may contain private paths.
            message = _t("Не удалось проверить доступ к YouTube. Попробуйте позже.")
        if self.is_mounted and self.app.is_running:
            self.app.call_from_thread(self.finish_youtube_check, message, folder, state)

    def finish_youtube_check(self, message, folder, state):
        if self.accepts_results:
            self.youtube_result(message, folder, state=state)

    @property
    def accepts_results(self):
        # Textual can still report is_mounted while it removes the form's children.
        return self.is_mounted and self.is_attached and self.app.is_running and self.is_active


class YouTubeSetup(YouTubeDialog):
    """Optional setup after an update, without replaying the first-run wizard."""

    BINDINGS = [("escape", "skip", _t("Закрыть"))]

    def __init__(self):
        super().__init__()
        self.cfg = config()
        self.youtube_busy = False

    def compose(self):
        from . import youtube_profile

        linked = self.cfg["youtube_chrome_flow"]
        installed = bool(youtube_profile.chrome())
        check_first = linked and installed

        # The menu can request a snapshot before Mount. Never briefly expose
        # permission or recovery actions that the user doesn't need.
        def initial(widget, visible=False):
            widget.display = visible
            return widget

        account_actions = (
            Button(_t("Войти заново…") if check_first else chrome_action(), id="setup-youtube-login", classes="text-action"),
            initial(Button(_t("Сменить аккаунт…"), id="setup-youtube-account", classes="text-action"), check_first),
            initial(Button(_t("Вернуться к предыдущему аккаунту…"), id="setup-youtube-previous", classes="text-action"),
                    check_first and youtube_profile.previous_available()),
        )
        if not installed:
            intro = _t("Установите Chrome, затем вернитесь сюда, чтобы войти в YouTube.")
        elif linked:
            intro = _t("Профиль Chrome уже выбран. Проверьте, есть ли у Flow доступ к YouTube для просмотра и скачивания.")
        else:
            intro = _t("Войдите в YouTube один раз, чтобы смотреть и скачивать видео в Flow. После входа окно Chrome можно закрыть.")
        with Vertical(id="setup-panel"):
            yield Static(_t("YouTube через Chrome"), id="setup-title", classes="section")
            with VerticalScroll(id="setup-content"):
                with Vertical(classes="setup-page"):
                    yield Static(intro, id="setup-youtube-intro")
                    with Collapsible(title=_t("Зачем подключать Chrome?"), id="setup-youtube-help"):
                        yield Static(_t("Flow откроет отдельный профиль Chrome. Синхронизация не нужна. После входа Chrome можно закрыть. Если macOS запросит доступ, выберите только предложенную папку профиля."))
                        yield Static(_t("Проверка запросит данные ролика без скачивания. Если включить «Сразу использовать вход Chrome», Flow применит профиль к каждой ссылке на видео YouTube. Иначе сначала попробует без входа. YouTube может ограничить аккаунт."), classes="muted")
                        yield Static(_t("Настроить вход позже можно в разделе «Настройки» → «YouTube и диагностика»."), classes="muted")
                    if not check_first:
                        yield from account_actions
                    label = (_t("Сразу использовать вход Chrome") if linked else
                             _t("Использовать Chrome вместо Safari") if self.cfg["youtube_safari"]
                             else _t("Использовать этот профиль Chrome"))
                    yield initial(Checkbox(label, value=linked and self.cfg["youtube_chrome_first"], id="setup-youtube-use"), check_first)
                    yield initial(Button(_t("Проверить доступ к YouTube"), id="setup-youtube-check", classes="text-action"), check_first)
                    yield initial(YouTubeCheck("", id="setup-youtube-result"))
                    yield initial(Button(_t("Разрешить доступ к профилю Chrome…"), id="setup-youtube-folder", classes="text-action"))
                    yield initial(Button(_t("Открыть быструю настройку"), id="setup-youtube-tools", classes="text-action"))
                    if check_first:
                        yield from account_actions
            with Horizontal(id="setup-actions"):
                yield Button(_t("Закрыть"), id="close")

    @on(Checkbox.Changed, "#setup-youtube-use")
    def youtube_controls(self):
        use = self.query_one("#setup-youtube-use", Checkbox)
        check = self.query_one("#setup-youtube-check", Button)
        linked = self.cfg["youtube_chrome_flow"]
        check.display = use.display and (linked or use.value)
        check.label = (_t("Проверить доступ к YouTube") if linked and use.value == self.cfg["youtube_chrome_first"]
                       else _t("Сохранить и проверить вход"))

    @on(Button.Pressed)
    def click_action(self, event):
        key = event.button.id
        if key == "close":
            self.action_skip()
            return
        if self.youtube_busy:
            return
        use = self.query_one("#setup-youtube-use", Checkbox)
        if key == "setup-youtube-tools" and event.button.display:
            self.dismiss(True)
        elif key in ("setup-youtube-login", "setup-youtube-account", "setup-youtube-previous") and event.button.display:
            from . import youtube_profile

            change = key == "setup-youtube-account"
            previous = key == "setup-youtube-previous"
            options = {"change_account": True} if change else {"previous": True} if previous else {}
            message = launch_chrome(self.query_one("#setup-youtube-login", Button), **options)
            if message:
                self.youtube_result(message)
                return
            use.display = True
            self.query_one("#setup-youtube-intro", Static).update(
                ACCOUNT_HINT if change else PREVIOUS_HINT if previous else
                _t("Войдите в YouTube в отдельном окне и закройте его."))
            self.query_one("#setup-youtube-previous").display = (self.cfg["youtube_chrome_flow"]
                                                                and youtube_profile.previous_available())
            if self.cfg["youtube_chrome_flow"]:
                self.query_one("#setup-youtube-login", Button).label = _t("Войти заново…")
            self.query_one("#setup-youtube-account").display = self.cfg["youtube_chrome_flow"]
            self.youtube_controls()
            if change or previous:
                self.youtube_result(_t("Затем нажмите «Проверить доступ к YouTube»."))
            elif self.cfg["youtube_chrome_flow"]:
                self.youtube_result(_t("После входа закройте окно Chrome и проверьте доступ к YouTube."))
            else:
                self.youtube_result(_t("После входа закройте окно Chrome, отметьте профиль и нажмите «Сохранить и проверить вход»."))
        elif key == "setup-youtube-folder" and event.button.display:
            self.youtube_result(stage="folder")
            self.check_youtube(True)
        elif key == "setup-youtube-check" and event.button.display and use.display:
            if not (self.cfg["youtube_chrome_flow"] or use.value):
                return
            try:
                tool("yt-dlp")
            except RuntimeError:
                self.youtube_result(_t("Для проверки установите yt-dlp в быстрой настройке."), state="error")
                self.query_one("#setup-youtube-tools").display = True
                return
            if not self.cfg["youtube_chrome_flow"] or self.cfg["youtube_chrome_first"] != use.value:
                if not self.save_chrome(first=use.value):
                    return
                use.label = _t("Сразу использовать вход Chrome")
                self.query_one("#setup-youtube-account").display = True
                self.youtube_controls()
            self.query_one("#setup-youtube-intro", Static).update(_t("Для просмотра и скачивания видео с YouTube выбран профиль Chrome."))
            self.youtube_result(stage="profile")
            self.check_youtube(False)

    def action_skip(self):
        self.dismiss(False)


class QuickSetup(YouTubeDialog):
    BINDINGS = [("escape", "skip", _t("Позже"))]
    titles = (_t("Добро пожаловать!"), _t("Куда сохранять файлы?"), _t("Подключим Google Диск?"), _t("Ваши настройки"))
    steps = (_t("Программы"), _t("Папка"), _t("Google Диск"), _t("Итог"))

    def __init__(self):
        super().__init__()
        self.cfg = config()
        self.folder = self.cfg["destination"]
        self.drive = ""
        self.previous_folder = None
        self.step = 0
        self.busy = False
        self.tools = {}
        self.checking = False
        self.youtube_busy = False

    def compose(self):
        with Vertical(id="setup-panel"):
            with Horizontal(id="setup-header"):
                yield Static(wordmark(PALETTES.get(self.app.theme, PALETTES["flow-dark"])), id="setup-logo")
                yield Button(SWITCH, id="setup-language", classes="text-action")
                yield Static("", id="setup-step")
            yield Static("", id="setup-title", classes="section")
            with VerticalScroll(id="setup-content"):
                with Vertical(classes="setup-page", id="setup-tools"):
                    yield Static(_t("Проверяем программы на Mac…"), id="setup-tools-note")
                    yield Static("", id="setup-live")
                    with Vertical(id="setup-programs"):
                        yield Static("", id="setup-ready")
                        with Vertical(id="setup-installed"):
                            for package in PACKAGES:
                                yield Static("", id="state-" + package, classes="pkg-state")
                        yield Static("", id="setup-missing")
                        for package in PACKAGES:
                            yield PackageChoice(id="pkg-" + package, classes="pkg")
                            if package == "iina":
                                yield Static(_t("+ Flow Skip · подтвердите установку в IINA"), classes="muted", id="setup-skip-info")
                    with Horizontal(id="setup-brew-actions"):
                        yield Button(_t("Установить"), id="setup-install", variant="primary",
                                     tooltip=_t("Скачать и установить отмеченные программы через Homebrew"))
                        yield Button(_t("Открыть Homebrew ↗"), id="setup-brew", variant="primary")
                    yield VideoUpdater("setup-video")
                    with Vertical(id="setup-help"):
                        yield Static(_t("Многие видео с YouTube доступны без входа. Для остальных подключите Chrome."), id="setup-youtube-note")
                        yield Button(chrome_action(), id="setup-youtube-login", classes="text-action")
                        label = (_t("Использовать Chrome вместо Safari") if self.cfg["youtube_safari"]
                                 else _t("Использовать этот профиль Chrome"))
                        yield Checkbox(label, value=self.cfg["youtube_chrome_flow"], id="setup-youtube-use")
                        with Collapsible(title=_t("Как подключить YouTube через Chrome?"), id="setup-youtube"):
                            yield Static(_t("1. Установите Chrome, если нужно, и нажмите «Войти в YouTube…».\n"
                                            "2. Войдите в Google в отдельном окне Chrome и закройте его. Синхронизация не нужна.\n"
                                            "3. Отметьте профиль и сохраните его с проверкой или на шаге «Готово»."))
                            yield Static(_t("При подключении Flow включит вход для каждой ссылки на ролик YouTube "
                                            "через отдельный профиль. Проверка запросит сведения о ролике без скачивания. "
                                            "YouTube может ограничить аккаунт. Сменить его можно в настройках."), classes="muted")
                            yield Button(_t("Сохранить и проверить вход"), id="setup-youtube-check", classes="text-action")
                            yield YouTubeCheck("", id="setup-youtube-result")
                            yield Button(_t("Разрешить доступ к профилю Chrome…"), id="setup-youtube-folder", classes="text-action")
                        with Collapsible(title=_t("Зачем нужен Homebrew и что проверяет Flow?"), id="setup-brew-help"):
                            yield Static(_t("Homebrew помогает установить недостающие программы. Галочка "
                                         "означает, что Flow нашёл программу на Mac. Google Диск "
                                         "подключается отдельно на шаге 3."))
                        with Collapsible(title=_t("Зачем Homebrew и какие программы выбрать?"), id="setup-choice-help"):
                            yield Static(_t("С помощью Homebrew Flow установит только отмеченные программы. "
                                         "Прямые ссылки и копирование работают и без него."))
                            for package in PACKAGES:
                                yield Static("", id="need-" + package, classes="pkg-state")
                            yield Static(_t("Для видео с сайтов выберите yt-dlp, Deno и FFmpeg. Для Google Диска "
                                         "нужен rclone, для просмотра — IINA. Для торрентов нужен Transmission "
                                         "и сеть, где разрешён P2P. «Далее» пропускает установку."))
                        with Collapsible(title=_t("Как установить вручную?"), id="setup-manual-help"):
                            yield Static(_t("Если macOS запросит инструменты "
                                         "разработчика, подтвердите установку. Затем нажмите «Проверить снова»."))
                            yield Button(_t("Скачать IINA с сайта ↗"), id="setup-iina", classes="text-action",
                                         tooltip=_t("Переместите IINA в «Программы», затем нажмите «Проверить снова»."))
                            yield Static("", id="setup-manual")
                        with Collapsible(title=_t("Как скачать первый файл?"), id="setup-start-help"):
                            yield Static(_t("Нажмите «Далее» и выберите папку. Google Диск можно пропустить. "
                                         "После настройки откройте «Добавить», вставьте ссылку и нажмите "
                                         "«Начать загрузку». Чтобы сначала узнать размер, нажмите F5."))
                with Vertical(classes="setup-page", id="setup-page-0"):
                    yield Static(_t("Сюда попадёт первая загрузка. Для каждого файла папку можно менять."))
                    yield Static("", id="setup-location")
                    with Horizontal(id="folder-shortcuts"):
                        yield Button(_t("Выбрать в Finder…"), id="setup-folder")
                        yield Button(_t("Создать «Документы/Flow»"), id="setup-documents")
                    yield Static(_t("Показывать свободное место"), classes="section")
                    yield Static(_t("Вверху всегда видны Mac и подключённое облако. Можно добавить ещё один диск. Папка загрузки не изменится."), classes="muted")
                    yield Select([(_t("Без дополнительного диска"), "off")], allow_blank=False, id="setup-volume")
                    with Collapsible(title=_t("Как выбрать флешку или сетевой диск?"), id="storage-help"):
                        yield Static(_t("Подключите диск и нажмите «Выбрать в Finder…». Чтобы видеть свободное место на нём, обновите список и выберите диск выше."))
                        yield Button(_t("Обновить список дисков"), id="setup-rescan", classes="text-action")
                with Vertical(classes="setup-page", id="setup-page-1"):
                    yield Static(_t("Для загрузки и просмотра из облака. Без Диска просто нажмите «Далее»."), id="setup-drive-intro")
                    yield Select([], prompt=_t("Уже подключённые аккаунты"), id="setup-drives")
                    yield Button(_t("Проверить и выбрать"), id="setup-verify", disabled=True)
                    yield Button(_t("Подключить через Google…"), id="setup-login", disabled=True)
                    yield Static(_t("Вход откроется в браузере. Для чтения и записи rclone запросит доступ к Диску и сохранит подключение на Mac."), id="setup-consent")
                    yield Static("", id="setup-drive-note")
                    yield Button(_t("← К программам"), id="setup-to-tools", classes="text-action")
                    yield Static("", id="setup-save-hint")
                    yield Button(_t("Сохранять в «Мой диск»"), id="setup-use-drive", classes="hidden")
                    yield Button(_t("Выбрать другой аккаунт"), id="setup-other", classes="text-action hidden")
                    with Collapsible(title=_t("Зачем давать доступ и что делать при ошибке?")):
                        yield Static(_t("Доступ позволяет открыть ваши папки и проверить загруженные копии. "
                                     "Завершите вход в браузере и вернитесь в Flow. Если подключение уже есть, "
                                     "выберите его и нажмите «Проверить и выбрать»."))
                with Vertical(classes="setup-page", id="setup-page-2"):
                    yield Static("", id="setup-result")
                    yield Static(_t("На этом Mac"), classes="section")
                    yield Static(_t("Проверяем программы…"), id="setup-summary")
                    yield Button(_t("Проверить программы"), id="setup-return", classes="text-action")
                    if getattr(self.app, "companion", False):
                        hint = _t("Добавить  →  Размер и сведения  →  Начать загрузку\nПрогресс появится в «Очереди». Для помощи нажмите «?».")
                    else:
                        hint = _t("Добавить  →  Размер и сведения  →  Начать загрузку\nПрогресс появится в «Очереди». Помощь — F1.")
                    yield Static(hint, id="setup-next-steps", classes="muted")
            yield Static("", id="setup-status")
            with Horizontal(id="setup-actions"):
                yield Button(_t("Проверить снова"), id="setup-recheck")
                yield Static("", id="setup-spacer")
                yield Button(_t("Позже"), id="setup-cancel")
                yield Button(_t("← Назад"), id="setup-back")
                yield Button(_t("Далее →"), id="setup-next", variant="primary")

    def on_mount(self):
        self.query_one("#setup-youtube-use").display = False
        self.youtube_controls()
        self.activity = self.set_interval(.2, self.draw_activity, pause=True)
        self.show_step()
        self.inspect_tools()
        self.call_after_refresh(self.scan)
        self.query_one("#setup-next").focus()

    def on_resize(self, event):
        self.set_class(event.size.height < 33, "compact-setup")
        self.set_class(event.size.height < 26, "short-setup")

    def show_step(self):
        from .ui import destination_label

        progress = Text(_t('{} · Шаг {} из {}  ').format(self.steps[self.step], self.step + 1, len(self.steps)))
        for index in range(len(self.steps)):
            reached = index <= self.step
            progress.append("●" if reached else "○", self.app.current_theme.primary if reached else "dim")
            if index + 1 < len(self.steps):
                progress.append("  ")
        self.query_one("#setup-language").display = self.step == 0
        self.query_one("#setup-step", Static).update(progress)
        self.query_one("#setup-title", Static).update(self.titles[self.step])
        for i, page in enumerate(self.query(".setup-page")):
            page.display = self.step == i
        self.query_one("#setup-back").display = self.step != 0
        self.query_one("#setup-recheck").display = self.step == 0
        self.selection_changed()
        self.query_one("#setup-next", Button).label = _t("Готово") if self.step == 3 else _t("Далее →")
        self.query_one("#setup-location", Static).update(Text(destination_label(self.folder)))
        self.query_one("#setup-result", Static).update(Text(
            _t("Сохранение  ·  ") + destination_label(self.folder) +
            _t("\nВидео  ·  только оригинал, сжатие выключено") +
            (_t("\nYouTube  ·  профиль Chrome для Flow") if self.query_one("#setup-youtube-use", Checkbox).value else "") +
            (_t("\n✓  Google Диск подключён") if self.drive else _t("\nGoogle Диск  ·  подключение не проверялось"))))
        if self.drive and self.step == 2:
            self.show_connected()
        self.query_one("#setup-content").scroll_home(animate=False)
        self.status("")

    def status(self, message):
        status = self.query_one("#setup-status", Static)
        status.display = bool(message)
        status.update(Text(message))

    @on(Checkbox.Changed, "#setup-youtube-use")
    def youtube_controls(self):
        consent = self.query_one("#setup-youtube-use", Checkbox)
        check = self.query_one("#setup-youtube-check", Button)
        check.display = consent.value and (consent.display or self.cfg["youtube_chrome_flow"])
        check.label = (_t("Проверить доступ к YouTube") if self.cfg["youtube_chrome_flow"]
                       else _t("Сохранить и проверить вход"))
        if consent.display and consent.value:
            self.query_one("#setup-youtube", Collapsible).collapsed = False
        self.youtube_result("")

    def start_youtube_check(self, grant):
        consent = self.query_one("#setup-youtube-use", Checkbox)
        if self.youtube_busy or not consent.value or self.checking:
            return
        if grant and not self.query_one("#setup-youtube-folder").display:
            return
        if not grant and self.tools.get("yt-dlp") != "ok":
            self.youtube_result(_t("Для проверки установите yt-dlp на этом шаге и нажмите «Проверить снова»."), state="error")
            return
        if not self.cfg["youtube_chrome_flow"]:
            if grant or not consent.display:
                return
            # Only this explicit save action commits a choice before Finish.
            if not self.save_chrome(first=True):
                return
            self.youtube_controls()
        self.status("")
        self.youtube_result(stage="folder" if grant else "profile")
        self.check_youtube(grant)

    def inspect_tools(self, selected=()):
        self.checking = True
        self.query_one("#setup-recheck").disabled = True
        self.started_at = time.monotonic()
        self.install_plan = list(selected)
        self.install_results = {}
        self.installing = None
        self.query_one("#setup-live").display = bool(selected)
        self.query_one("#setup-tools-note").display = True
        for selector in ("#setup-programs", "#setup-brew-actions", "#setup-help"):
            self.query_one(selector).display = False
        if selected:
            self.busy = True
            self.query_one("#setup-language").disabled = True
            self.query_one("#setup-actions").disabled = True
            self.query_one("#setup-content").scroll_home(animate=False)
        self.draw_activity()
        self.activity.resume()
        # A fast probe may finish before Textual marks the new screen mounted.
        self.call_after_refresh(self.check_packages, selected)

    def draw_activity(self):
        if not self.accepts_results or not self.checking:
            return
        elapsed = time.monotonic() - self.started_at
        spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(elapsed * 5) % 10]
        duration = f"{int(elapsed)//60:02}:{int(elapsed)%60:02}"
        count = len(self.install_plan)
        if self.installing:
            number = self.install_plan.index(self.installing) + 1
            label = _t('Установка  ·  {} из {}  ·  {}').format(number, count, package_title(self.installing))
            if self.install_fraction is not None:
                label += f"  {int(self.install_fraction * 100)}%"
        else:
            label = _t("Проверяем результат") if count else _t("Проверяем программы на Mac")
        self.query_one("#setup-tools-note", Static).update(Text(f"{spinner}  {label}    {duration}"))

    def installation_stage(self, current, completed=None, ok=False):
        if not self.accepts_results:
            return
        self.install_fraction = None
        self.installing = current
        if completed:
            self.install_results[completed] = ok
        active = self.app.current_theme.primary
        lines = Text()
        for name in self.install_plan:
            if name == current:
                marker, state, color = DOWNLOAD_ICON, _t("Устанавливается"), "bold " + active
            elif name in self.install_results:
                marker, state, color = ("✓", _t("Установлено"), "") if self.install_results[name] else (
                    "!", _t("Нужна проверка"), "bold")
            else:
                marker, state, color = "○", _t("Ожидает"), "dim"
            lines.append(f" {marker}  {package_title(name):<20} {state}\n", color)
        lines.append(_t("После установки Flow ещё раз проверит программы."), "dim")
        self.query_one("#setup-live", Static).update(lines)
        self.draw_activity()

    def download_update(self, name, fraction):
        if self.accepts_results and self.installing == name:
            self.install_fraction = fraction
            self.draw_activity()

    @work(thread=True, group="setup-tools")
    def check_packages(self, selected):
        import os
        db = Database()
        completed = 0
        try:
            if selected:
                self.app.call_from_thread(self.installation_stage, selected[0])
            for index, name in enumerate(selected):
                record = dict(name=package_title(name), total=len(selected),
                              done=completed, at=time.time(), pid=os.getpid())
                db.set_setting("package_installation", record)

                def update(package, fraction=None, record=record):
                    if fraction is not None:
                        self.app.call_from_thread(self.download_update, package, fraction)
                        step = int(fraction * 20)
                        if step != int(record.get("fraction", -1) * 20):
                            record.update(fraction=fraction, at=time.time())
                            db.set_setting("package_installation", record)
                try:
                    failed = install_tools([name], update)
                except (OSError, RuntimeError, ValueError):
                    failed = [name]
                completed += int(not failed)
                # Publish the checkmark and the next active row in the same frame.
                following = selected[index + 1] if index + 1 < len(selected) else None
                self.app.call_from_thread(self.installation_stage, following, name, not failed)
            tools = check_tools()
        finally:
            if selected:
                db.set_setting("package_installation", {})
        if self.is_mounted:
            self.app.call_from_thread(self.show_packages, tools, selected)

    def show_packages(self, tools, selected):
        if not self.accepts_results:
            return
        self.checking = False
        recheck = self.query_one("#setup-recheck", Button)
        # A fast probe can finish during Textual's click animation. While -active
        # is set Textual silently ignores new clicks even on an enabled button.
        recheck.remove_class("-active")
        recheck.disabled = False
        self.activity.pause()
        self.query_one("#setup-live").display = False
        if selected:
            self.query_one("#setup-language").disabled = False
            self.busy = False
            self.query_one("#setup-actions").disabled = False
            failed = [p for p in selected if tools[p] != "ok"]
            self.status(_t("Готово. Программы проверены.") if not failed else
                        _t("Не удалось установить ") + ", ".join(failed) + _t(". Откройте подсказку о ручной установке."))
        brew = tools["brew"] == "ok"
        missing = [p for p in PACKAGES if tools[p] != "ok"]
        self.set_class(brew and len(missing) >= 5, "many-tools")
        self.set_class(bool(missing) and (not brew or len(missing) <= 2), "few-tools")
        self.query_one("#setup-programs").display = True
        self.query_one("#setup-brew-actions").display = bool(missing)
        self.query_one("#setup-install").display = bool(missing and brew)
        self.query_one("#setup-brew").display = not brew and bool(missing)
        self.query_one("#setup-help").display = True
        self.query_one("#setup-youtube-login", Button).label = chrome_action()
        self.query_one("#setup-brew-help").display = not missing
        self.query_one("#setup-choice-help").display = bool(missing)
        self.query_one("#setup-manual-help").display = bool(missing)
        self.query_one("#setup-start-help").display = not missing
        self.query_one("#setup-iina").display = "iina" in missing
        self.query_one("#setup-skip-info").display = self.app.companion and (brew or "iina" not in missing)
        if "iina" in selected and "iina" not in missing:
            from .skip_install import offer
            offer()
        installed = [package_title(p) for p in PACKAGES if p not in missing]
        ready = self.query_one("#setup-ready", Static)
        ready.display = bool(installed or brew)
        self.query_one("#setup-installed").display = not missing
        if missing:
            if brew:
                installed.insert(0, "Homebrew")
            ready.update(Text.assemble((_t("✓  Уже на Mac   "), self.app.current_theme.primary),
                                       ", ".join(installed)))
        else:
            brew_status = {"ok": _t("Homebrew готов"), "missing": _t("Homebrew не установлен"),
                           "broken": _t("Homebrew не запускается")}[tools["brew"]]
            ready.update(Text.assemble(
                (("✓  " if brew else "") + brew_status, self.app.current_theme.primary if brew else ""),
                "   ·   ", _t('Установлено {} из {} программ').format(len(installed), len(PACKAGES))))
        self.query_one("#setup-missing").display = bool(missing and brew)
        self.query_one("#setup-missing", Static).update(_t("Выберите, что добавить"))
        for package, (task, _) in PACKAGES.items():
            box = self.query_one("#pkg-" + package, Checkbox)
            ok = tools[package] == "ok"
            box.display = not ok and brew
            box.value = tools[package] == "missing" and (
                box.value if self.tools.get(package) == "missing" else package != "transmission-cli")
            label = Text(f"{task:<30}")
            label.append(package_title(package), "dim")
            if package == "iina" and not self.app.companion:
                label.append(" + Flow Skip", "dim")
            if tools[package] == "broken":
                label.append(_t("  ·  Ошибка"), "bold")
            box.label = label
            state = self.query_one("#state-" + package, Static)
            state.display = ok
            state.update(Text.assemble((" ✓  ", self.app.current_theme.primary), label))
            needed = self.query_one("#need-" + package, Static)
            needed.display = not ok and not brew
            needed.update(Text(" ·  ") + label)
        self.tools = tools
        self.query_one(VideoUpdater).begin()
        self.selection_changed()
        note = self.query_one("#setup-tools-note", Static)
        note.display = bool(missing and not brew)
        if note.display:
            reason = _t("Для установки программ нужен Homebrew.") if tools["brew"] == "missing" else _t("Homebrew не запускается.")
            steps = _t("Скачайте и откройте .pkg.") if brew_page() == BREW_RELEASE else _t("Следуйте инструкции на brew.sh.")
            note.update(Text(_t('{} {}\nПосле установки нажмите «Проверить снова».').format(reason, steps)))
        manual = ["brew install " + ("--cask " if p == "iina" else "") + p for p in missing]
        self.query_one("#setup-manual", Static).update(Text(
            _t("Команды для Терминала после установки Homebrew\n") + "\n".join(manual) if manual else ""))
        self.query_one("#setup-summary", Static).update(Text(
            _t("✓  Все программы найдены") if not missing else
            _t("Пока недоступно\n") + "\n".join("·  " + PACKAGES[p][0] + " — " + p for p in missing)))
        self.query_one("#setup-return").display = bool(missing)
        if tools["rclone"] == "ok" and ("rclone" in selected or getattr(self, "drive_error", False)):
            self.scan()

    @on(Checkbox.Changed, ".pkg")
    def selection_changed(self):
        if not self.tools:
            return
        count = sum(box.value for box in self.query(PackageChoice) if box.display)
        install = self.query_one("#setup-install", Button)
        install.label = _t('Установить · {}').format(count)
        install.disabled = not count
        has_action = count or self.query_one("#setup-brew").display
        self.query_one("#setup-next", Button).variant = "default" if self.step == 0 and has_action else "primary"

    @work(thread=True, exclusive=True, group="setup-scan")
    def scan(self):
        volumes = mounted_volumes()
        self.app.call_from_thread(self.show_volumes, volumes)
        try:
            names = drive_names()
        except (FlowError, ValueError, KeyError, TypeError):
            names = None
        self.app.call_from_thread(self.show_drives, names)

    def show_volumes(self, volumes):
        if not self.accepts_results:
            return
        box = self.query_one("#setup-volume", Select)
        selected = box.value if getattr(self, "volumes_loaded", False) else self.cfg["header_volume"] or "off"
        if selected == "/Volumes/Recovery" and selected not in volumes:
            selected = "off"
        items = [(_t("Без дополнительного диска"), "off")]
        items.extend((Text(_t("Свободное место на {}").format(Path(p).name)), p) for p in volumes)
        if selected != "off" and selected not in volumes:
            items.append((Text(Path(selected).name + _t(" · отключён")), selected))
        box.set_options(items)
        box.value = selected
        self.volumes_loaded = True

    def show_drives(self, names):
        if not self.accepts_results or self.drive:
            return
        self.drive_error = names is None
        self.query_one("#setup-to-tools").display = self.drive_error
        box = self.query_one("#setup-drives", Select)
        box.display = self.query_one("#setup-verify").display = bool(names)
        self.query_one("#setup-login").disabled = names is None
        if names:
            box.set_options([(Text(n[:-1]), n) for n in names])
            current = self.cfg["watch_root"].split(":", 1)[0] + ":"
            box.value = current if current in names else names[0]
            self.query_one("#setup-verify").disabled = False
        self.query_one("#setup-drive-note", Static).update(
            _t("Нужен rclone. Вернитесь к программам, установите его или проверьте настройки.") if names is None else "")

    def show_connected(self):
        from .ui import destination_label

        for widget in ("setup-drive-intro", "setup-login", "setup-verify", "setup-drives", "setup-consent", "setup-to-tools"):
            self.query_one("#" + widget).display = False
        self.query_one("#setup-drive-note", Static).update(Text(_t("✓  Google Диск подключён"), style="bold"))
        self.read_account(self.drive)
        self.query_one("#setup-title", Static).update(_t("Где сохранять новые загрузки?"))
        self.query_one("#setup-save-hint", Static).update(Text(
            _t("После «Готово» папки и видео появятся в разделе «Смотреть».\n\n«Далее» оставит загрузки здесь\n{}").format(destination_label(self.folder))))
        self.query_one("#setup-other").display = True
        self.query_one("#setup-use-drive").display = self.folder != self.drive

    def action_skip(self):
        if not self.busy:
            # Suppress automatic startup but keep the shortcut until Finish.
            Database().set_setting("setup_deferred", True)
            self.dismiss(None)

    @on(Button.Pressed)
    def click_action(self, event):
        event.stop()
        if self.busy:
            return
        action = event.button.id
        if action == "setup-language":
            set_language(OTHER_LANGUAGE)
            self.app.exit("language-setup")
        elif action == "setup-cancel":
            self.action_skip()
        elif action == "setup-youtube-login" and not self.youtube_busy:
            message = launch_chrome(event.button)
            if not message:
                self.query_one("#setup-youtube", Collapsible).collapsed = False
                self.query_one("#setup-youtube-use").display = True
                self.youtube_controls()
                message = _t("Войдите в YouTube и закройте окно Chrome. Держать браузер открытым не нужно.")
            self.status(message)
        elif action in ("setup-youtube-check", "setup-youtube-folder"):
            self.start_youtube_check(action == "setup-youtube-folder")
        elif action in ("setup-brew", "setup-iina"):
            url = brew_page() if action == "setup-brew" else IINA_SITE
            try:
                opened = webbrowser.open(url)
            except (OSError, webbrowser.Error):
                opened = False
            self.status(_t("После установки нажмите «Проверить снова».") if opened else _t("Откройте ") + url)
        elif action in ("setup-recheck", "setup-install") and not self.checking:
            self.status("")
            selected = [p for p in PACKAGES if self.tools[p] != "ok" and self.query_one("#pkg-" + p, Checkbox).value]
            if action == "setup-install" and (not selected or self.tools["brew"] != "ok"):
                self.status(_t("Отметьте нужные программы или нажмите «Далее»."))
                return
            self.inspect_tools(selected if action == "setup-install" else ())
        elif action in ("setup-to-tools", "setup-return"):
            self.step = 0
            self.show_step()
        elif action == "setup-other":
            if self.folder == self.drive and self.previous_folder:
                self.folder = self.previous_folder
            self.previous_folder = None
            self.drive = ""
            self.query_one("#setup-drive-note", Static).update("")
            self.query_one("#setup-save-hint", Static).update("")
            for widget in ("setup-drive-intro", "setup-login", "setup-consent"):
                self.query_one("#" + widget).display = True
            self.query_one("#setup-other").display = self.query_one("#setup-use-drive").display = False
            self.show_step()
            self.scan()
        elif action == "setup-rescan":
            self.scan()
        elif action in ("setup-folder", "setup-documents", "setup-login", "setup-verify"):
            drive = self.query_one("#setup-drives", Select).value if action == "setup-verify" else ""
            if drive == Select.BLANK:
                return
            self.busy = True
            self.query_one("#setup-actions").disabled = True
            self.status({"setup-login": _t("Подтвердите вход в браузере. Ждём до трёх минут."),
                         "setup-documents": _t("Готовим папку Flow…"),
                         "setup-folder": _t("Выберите папку в Finder."), "setup-verify": _t("Проверяем чтение Диска…")}[action])
            self.choose(action, drive)
        elif action == "setup-use-drive" and self.drive:
            self.previous_folder = self.folder
            self.folder = self.drive
            self.step = 3
            self.show_step()
        elif action == "setup-next" and self.step == 3:
            self.finish()
        elif action in ("setup-back", "setup-next"):
            self.step += 1 if action == "setup-next" else -1
            self.show_step()

    @work(thread=True, group="setup-choice")
    def choose(self, action, drive):
        try:
            if action == "setup-documents":
                result = documents_folder()
            elif action == "setup-folder":
                result = choose_folder(self.folder if not remote(self.folder) else str(Path.home() / "Downloads"))
            else:
                result = connect_drive(drive)
        except Exception:
            self.app.call_from_thread(self.chosen, action, None, True)
        else:
            self.app.call_from_thread(self.chosen, action, result, False)

    def chosen(self, action, result, failed):
        if not self.accepts_results:
            return
        self.busy = False
        self.query_one("#setup-actions").disabled = False
        self.status("")
        if failed:
            self.status(_t("Проверьте доступ к папке.") if action in ("setup-folder", "setup-documents") else
                        _t("Нет доступа к Диску. Повторите вход или нажмите «Далее» для работы без облака."))
        elif action in ("setup-folder", "setup-documents"):
            if result:
                self.folder = result
                self.show_step()
        else:
            self.drive = result
            self.show_connected()
            self.query_one("#setup-content").scroll_home(animate=False)
            self.query_one("#setup-next").focus()

    @work(thread=True, exclusive=True, group="setup-account")
    def read_account(self, name):
        email = drive_email(name)
        if email and self.is_mounted:
            self.app.call_from_thread(self.display_account, name, email)

    def display_account(self, name, email):
        if self.accepts_results and self.drive == name:
            self.query_one("#setup-drive-note", Static).update(
                Text(_t("✓  Google Диск подключён") + "\n" + email))

    def finish(self):
        selected = self.query_one("#setup-volume", Select).value
        values = {}
        chrome = self.query_one("#setup-youtube-use", Checkbox)
        if chrome.display and chrome.value != self.cfg["youtube_chrome_flow"]:
            values["youtube_chrome_flow"] = chrome.value
            values["youtube_chrome_first"] = chrome.value
            if chrome.value:
                values["youtube_safari"] = False
        if getattr(self, "volumes_loaded", False):
            values["header_volume"] = "" if selected == "off" else selected
        if self.drive and not self.cfg["watch_root"].startswith(self.drive):
            values["watch_root"] = self.drive
        try:
            if self.folder != self.cfg["destination"]:
                volume_identity(self.folder)
                values["destination"] = self.folder
            save_config(values)
            Database().set_setting("setup_done", True)
        except (ValueError, FlowError, OSError) as exc:
            self.status(str(exc))
            return
        if self.tools.get("iina") == "ok":
            from .skip_install import offer
            offer()
        self.dismiss(values)
