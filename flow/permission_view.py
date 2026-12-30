"""Optional browser sign-in shared by quick setup and preferences."""
from __future__ import annotations

import subprocess

from rich.text import Text
from textual import on, work
from textual.widgets import Button, Collapsible, Static

from . import mac_agent, youtube_profile
from .i18n import translate as _t
from .safety import FlowError


YOUTUBE_HINT = _t("Можно смотреть без входа. После входа в YouTube через Chrome браузер можно закрыть.")
CHROME_HINT = _t("Войдите в YouTube в отдельном профиле Flow. Если включить «Сразу использовать вход Chrome», Flow применит cookies этого профиля к каждой ссылке на отдельный ролик. Иначе сначала попробует без входа. YouTube может ограничить аккаунт.")
ACCOUNT_HINT = _t("Выберите аккаунт Google в новом профиле Flow. Войдите только в нужный аккаунт YouTube и закройте это окно. Прежний вход можно вернуть в настройках Flow.")
PREVIOUS_HINT = _t("Выбран предыдущий профиль Chrome. Проверьте аватар на YouTube и закройте окно.")


class YouTubeCheck(Static):
    """The native menu renders these states itself. Only the terminal needs a timer."""

    check_state = ""
    check_stage = ""
    _spinner = None
    _dots = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    _frame = 0

    def show_result(self, message="", *, state="", stage=""):
        self.check_state = "busy" if stage else state
        self.check_stage = stage
        if stage and not message:
            message = {
                "profile": _t("Проверяем способ входа…"),
                "queue": _t("Проверяем доступ для очереди загрузок…"),
                "video": _t("Запрашиваем данные ролика на YouTube…"),
                "folder": _t("Выберите только предложенную папку «Flow YouTube-…»."),
            }[stage]
        if self.app.companion:
            self.update(Text(message))
            return
        if stage:
            self._caption = message
            if self._spinner is None:
                self._spinner = self.set_interval(.1, self._spin)
            self._spin()
            return
        if self._spinner is not None:
            self._spinner.stop()
            self._spinner = None
        icon, color = {"success": ("✓  ", "green"), "unconfirmed": ("!  ", "yellow"),
                       "error": ("×  ", "red")}.get(state, ("", ""))
        self.update(Text.assemble((icon, color), message))

    def _spin(self):
        if self.check_stage:
            self.update(Text(self._dots[self._frame] + "  " + self._caption))
            self._frame = (self._frame + 1) % len(self._dots)


def check_outcome(message, *, chrome=False):
    # A public video can play even if the browser supplied no usable login.
    if message in (youtube_profile.account_message("Chrome"), youtube_profile.account_message("Safari")):
        return "success", message
    if chrome and message in (_t("Тестовый ролик доступен без входа."),
                              _t("Ролик доступен, но вход в аккаунт не подтверждён.")):
        message += " " + _t("Войдите в YouTube в отдельном окне Chrome, закройте его и повторите проверку.")
    return "unconfirmed", message


def chrome_action():
    return _t("Войти в YouTube…") if youtube_profile.chrome() else _t("Скачать Chrome ↗")


def launch_chrome(button, **destination):
    """An opened window does not establish that the account is signed in."""
    installed = youtube_profile.chrome() is not None
    try:
        youtube_profile.open_signin(**destination)
    except (OSError, FlowError):
        return _t("Не удалось открыть отдельный профиль Chrome для Flow.")
    if not installed:
        button.label = _t("Проверить Chrome и войти…")
        return _t("Установите Chrome и нажмите здесь ещё раз.")
    button.label = _t("Войти в YouTube…")
    return ""


class SafariAccess(Collapsible):
    def __init__(self):
        self.prefix = "prefs-access"
        content = [Static(_t("Сохраните выбор в Flow. Разрешение потребуется, только если macOS закроет доступ к данным Safari."))]
        self.bundle = mac_agent.installed_bundle()
        if self.bundle:
            content.extend([
                Static(_t("Перетащите значок текущей версии Flow из открывшегося окна в «Полный доступ к диску» и включите Flow. Не добавляйте Python или Терминал.")),
                Static(_t("Полный доступ к диску шире доступа к Safari. Он распространяется на личные данные других программ и процессы, которые запускает Flow. Включайте его только если доверяете сборке.")),
                Button(_t("Показать Flow и открыть настройки доступа"), id=self.prefix + "-privacy", classes="text-action"),
                Static(_t("После изменения разрешений нажмите «Проверить доступ к YouTube». После обновления Flow macOS может снова запросить разрешение.")),
            ])
        else:
            content.append(Static(_t("Отдельная Flow.app в этой установке недоступна. Не выдавайте доступ Python. Для сборки на Mac установите Command Line Tools и повторите установку Flow.")))
        content.append(Static("", id=self.prefix + "-status"))
        super().__init__(*content, title=_t("Как разрешить доступ к Safari на Mac?"), id=self.prefix)

    @on(Button.Pressed)
    def open_settings(self, event):
        event.stop()
        self.open_target()

    @work(thread=True, exclusive=True)
    def open_target(self):
        try:
            mac_agent.reveal(self.bundle)
            message = ""
        except (OSError, ValueError, subprocess.SubprocessError):
            message = _t("Не удалось проверить Flow.app или открыть окно. Перезапустите Flow. Не добавляйте в разрешения другие программы.")
        if self.is_mounted:
            self.app.call_from_thread(self.query_one("#" + self.prefix + "-status", Static).update, Text(message))
