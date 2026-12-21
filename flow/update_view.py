"""Non-blocking release notices. Installing always takes an explicit confirmation."""
from __future__ import annotations

import time

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from . import __version__, updates
from .config import config
from .db import Database
from .installation import InstallError
from .i18n import translate as _t


class InstallDialog(ModalScreen):
    BINDINGS = [("escape", "close", _t("Закрыть")), ("ctrl+q", "close", _t("Закрыть"))]

    def __init__(self, tag):
        super().__init__()
        self.tag = tag
        self.installing = False

    def compose(self):
        with Vertical(id="dialog"):
            yield Static(_t("Установить Flow ") + self.tag[1:] + "?", classes="section")
            yield Static(_t("Flow проверит новую сборку и перезапустит интерфейс и свободную очередь. "
                         "Сохраните изменения в настройках и форме добавления. История и файлы останутся на месте. "
                         "Текущий просмотр не прервётся."), id="install-progress")
            with Horizontal(classes="buttons"):
                yield Button(_t("Установить"), id="install-yes", variant="primary")
                yield Button(_t("Позже"), id="install-no")

    def action_close(self):
        if not self.installing:
            self.dismiss()

    @on(Button.Pressed)
    def act(self, event):
        event.stop()
        if event.button.id == "install-no":
            self.action_close()
        elif not self.installing:
            self.installing = True
            self.query_one(".buttons").display = False
            self.execute()

    @work(thread=True)
    def execute(self):
        def report(text):
            self.app.call_from_thread(self.query_one("#install-progress", Static).update, Text(text))
        try:
            updates.apply_release(self.tag, report)
        except InstallError as exc:
            self.app.call_from_thread(self.failed, str(exc))
        except Exception:
            self.app.call_from_thread(self.failed, _t("Не удалось установить Flow. Проверьте доступ к GitHub и место на Mac."))
        else:
            self.app.call_from_thread(self.app.exit, "relaunch")

    def failed(self, message):
        self.installing = False
        self.query_one("#install-progress", Static).update(Text(message))
        self.query_one(".buttons").display = True
        self.query_one("#install-yes").display = False
        self.query_one("#install-no", Button).label = _t("Закрыть")
        self.query_one("#install-no").focus()


class UpdatePanel(Vertical):
    def compose(self):
        yield Static(f"Flow {__version__}", id="release-status")
        with Horizontal(id="release-actions"):
            yield Button(_t("Проверить обновления"), id="release-check")
            yield Button(_t("Установить…"), id="release-install", variant="primary")

    def on_mount(self):
        self.tag = ""
        self.query_one("#release-install").display = False
        if config()["check_updates"] and updates.should_check():
            self.check(False)

    @on(Button.Pressed)
    def act(self, event):
        event.stop()
        if event.button.id == "release-check":
            self.check(True)
        elif self.tag:
            if self.app.preparing or self.app.cloud_adding:
                self.app.notify(_t("Дождитесь добавления файлов в очередь."), severity="warning")
                return
            self.app.push_screen(InstallDialog(self.tag))

    @work(thread=True, exclusive=True, group="github-release")
    def check(self, manual):
        if manual:
            self.app.call_from_thread(self.show_result, "", _t("Проверяем GitHub…"))
        try:
            tag = updates.latest()
        except InstallError as exc:
            if manual:
                self.app.call_from_thread(self.show_result, "", str(exc))
        else:
            Database().set_setting("last_release_check", time.time())
            self.app.call_from_thread(self.show_result, tag, "")

    def show_result(self, tag, message):
        if not self.is_mounted:
            return
        self.tag = tag
        self.query_one("#release-install").display = bool(tag)
        if tag:
            self.app.notify(_t('Доступен Flow {}. Откройте «Настройки» → «Обновления».').format(tag[1:]), timeout=10)
        text = f"Flow {__version__}   ·   " + (message or (_t("Доступен ") + tag if tag else _t("Последняя версия установлена")))
        self.query_one("#release-status", Static).update(Text(text))
