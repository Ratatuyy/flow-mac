"""Optional browser sign-in shared by quick setup and preferences."""
from __future__ import annotations

import subprocess

from rich.text import Text
from textual import on, work
from textual.widgets import Button, Collapsible, Static

from . import mac_agent, youtube_profile
from .i18n import translate as _t
from .safety import FlowError


YOUTUBE_HINT = _t("Можно смотреть без входа. Для Chrome полный доступ к диску не нужен. После входа Chrome можно закрыть.")
CHROME_HINT = _t("Войдите в YouTube в отдельном профиле Flow. Если включить «Сразу использовать вход Chrome», Flow применит cookies этого профиля к каждой ссылке на отдельный ролик. Иначе сначала попробует без входа. YouTube может ограничить аккаунт.")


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
