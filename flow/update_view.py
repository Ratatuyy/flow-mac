"""Non-blocking release notices. Installing always takes an explicit confirmation."""
from __future__ import annotations


import re
import threading
import time

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from . import __version__, handoff, updates
from .config import config
from .db import Database
from .installation import InstallError
from .i18n import translate as _t


class InstallDialog(ModalScreen):
    BINDINGS = [("escape", "close", _t("Закрыть")), ("ctrl+q", "close", _t("Закрыть"))]

    def __init__(self, tag, *, start=False):
        super().__init__()
        self.start_now = start
        self.tag = tag
        self.installing = False
        self.waiting = False
        self.menu_fraction = -1
        self.downloading = False
        self.postponed = threading.Event()

    def compose(self):
        with Vertical(id="dialog"):
            yield Static((_t("Скачать обновление Flow ") if updates.frozen() else _t("Установить Flow ")) + self.tag[1:] + "?", id="install-heading", classes="section")
            yield Static(_t("Flow проверит подпись и перезапустится. Загрузки с докачкой продолжатся автоматически. "
                            "Остальные операции завершатся до перезапуска. Просмотр продолжится, ручные паузы сохранятся. "
                            "Сохраните изменения в настройках и форме добавления."), id="install-progress")
            with Horizontal(classes="buttons"):
                yield Button(_t("Скачать") if updates.frozen() else _t("Установить"), id="install-yes", variant="primary")
                yield Button(_t("Позже"), id="install-no")

    def on_mount(self):
        if self.start_now:
            self.begin_update()

    def begin_update(self):
        if not self.installing:
            self.installing = True
            self.query_one("#install-heading", Static).update(
                _t("Устанавливаем обновление Flow {}").format(self.tag[1:]))
            self.query_one("#install-progress", Static).update(_t("Проверяем выпуск на GitHub…"))
            self.query_one(".buttons").display = False
            self.execute()

    def action_close(self):
        if self.waiting:
            self.postponed.set()
        elif not self.installing:
            self.dismiss()

    def show_progress(self, text, waiting, fraction=None):
        # Keep the last measurement in the controller. A quick download may
        # complete between two menu polls, before the signature check starts.
        download = re.fullmatch(r"Flow [0-9]+\.[0-9]+\.[0-9]+ · (\d{1,3})%", text)
        self.downloading = bool(download)
        if download:
            fraction = int(download[1]) / 100
        if fraction is not None:
            self.menu_fraction = max(self.menu_fraction, min(1, fraction))
        if self.waiting != waiting:
            self.waiting = waiting
            self.query_one("#install-yes").display = False
            self.query_one(".buttons").display = waiting
        self.query_one("#install-progress", Static).update(Text(text))

    @on(Button.Pressed)
    def act(self, event):
        event.stop()
        if event.button.id == "install-no":
            self.action_close()
        else:
            self.begin_update()

    @work(thread=True)
    def execute(self):
        report = handoff.Progress(
            lambda text, waiting: self.app.call_from_thread(self.show_progress, text, waiting),
            self.postponed,
            measured=lambda text, fraction: self.app.call_from_thread(self.show_progress, text, False, fraction),
        )
        try:
            if updates.frozen():
                downloaded = updates.apply_release(self.tag, report, image=True)
            else:
                downloaded = False
                updates.apply_release(self.tag, report)
        except handoff.Postponed:
            self.app.call_from_thread(self.dismiss)
        except InstallError as exc:
            self.app.call_from_thread(self.failed, str(exc))
        except Exception:
            self.app.call_from_thread(self.failed, _t("Не удалось установить Flow. Проверьте доступ к GitHub и место на Mac."))
        else:
            if downloaded == "installed":
                self.app.call_from_thread(self.app.exit, "relaunch")
            elif updates.frozen():
                self.app.call_from_thread(self.failed, updates.desktop_instructions())
            else:
                self.app.call_from_thread(self.app.exit, "relaunch")

    def failed(self, message):
        self.waiting = False
        self.installing = False
        self.query_one("#install-heading", Static).update("Flow " + self.tag[1:])
        self.query_one("#install-progress", Static).update(Text(message))
        self.query_one(".buttons").display = True
        self.query_one("#install-yes").display = False
        self.query_one("#install-no", Button).label = _t("Закрыть")
        self.query_one("#install-no").focus()


class UpdatePanel(Vertical):
    manual_check = False

    def compose(self):
        yield Static(f"Flow {__version__}", id="release-status")
        with Horizontal(id="release-actions"):
            yield Button(_t("Проверить обновления"), id="release-check")
            yield Button(_t("Установить…"), id="release-install", variant="primary")

    def on_mount(self):
        db = Database()
        self.verified = updates.recently_verified(db, time.time())
        self.show_result(updates.cached_tag(db), "")
        if updates.installed():
            self.set_interval(updates.POLL_SECONDS, self.refresh_release)
            self.refresh_release()

    def refresh_release(self):
        if config()["check_updates"] and not self.manual_check:
            self.check(False)

    @on(Button.Pressed)
    def act(self, event):
        event.stop()
        if event.button.id == "release-check":
            self.manual_check = True
            self.check(True)
        elif self.tag:
            if self.app.preparing or self.app.cloud_adding:
                self.app.notify(_t("Дождитесь добавления файлов в очередь."), severity="warning")
                return
            self.app.push_screen(InstallDialog(self.tag))

    @work(thread=True, exclusive=True, group="github-release")
    def check(self, manual):
        if not manual:
            db = Database()
            updates.auto_check(db)
            tag = updates.cached_tag(db)
            verified = updates.recently_verified(db, time.time())
            if not self.manual_check and (tag != self.tag or verified != self.verified):
                self.app.call_from_thread(self.show_result, tag, "", verified)
            return
        self.app.call_from_thread(self.show_result, "", _t("Проверяем GitHub…"))
        try:
            tag = updates.latest()
        except InstallError as exc:
            Database().set_setting("release_verified_at", 0)
            self.app.call_from_thread(self.show_result, "", str(exc), False)
        else:
            updates.remember(Database(), tag)
            self.app.call_from_thread(self.show_result, tag, "", True)
        finally:
            self.manual_check = False

    def show_result(self, tag, message, verified=None):
        if not self.is_attached:
            return
        if verified is not None:
            self.verified = verified
        if not tag and not message and not self.verified:
            message = _t("Проверка не завершена")
        announce = tag and tag != getattr(self, "tag", None)
        self.tag = tag
        self.query_one("#release-install").display = bool(tag)
        if announce:
            self.app.notify(_t('Доступен Flow {}. Откройте «Настройки» → «Обновления».').format(tag[1:]), timeout=10)
        text = f"Flow {__version__}   ·   " + (message or (_t("Доступен ") + tag if tag else _t("Последняя версия установлена")))
        self.query_one("#release-status", Static).update(Text(text))


class VideoUpdater(Vertical):
    """The same version check in first run and Settings. Never install on mount."""

    def __init__(self, prefix="video"):
        super().__init__(id=prefix + "-components")
        self.prefix = prefix
        self.plan = []
        self.busy = False

    def compose(self):
        yield Static("", id=self.prefix + "-versions", classes="muted")
        yield Button(_t("Проверить компоненты"), id=self.prefix + "-inspect", classes="text-action")
        yield Button(_t("Обновить компоненты"), id=self.prefix + "-upgrade")

    def on_mount(self):
        self.query_one("#" + self.prefix + "-upgrade").display = False
        self.display = self.prefix == "video"
        if self.display:
            self.query_one(Static).update(_t("Видео с сайтов · yt-dlp, Deno и FFmpeg"))
            if not self.app.show_welcome and config()["check_updates"] and updates.installed():
                self.begin()

    def begin(self, manual=False, install=False):
        if self.busy:
            return
        if install and (self.app.preparing or self.app.cloud_adding):
            self.app.notify(_t("Дождитесь добавления файлов в очередь."), severity="warning")
            return
        if self.prefix != "video" and not manual and (not config()["check_updates"] or not updates.installed()):
            return
        self.display = self.busy = True
        self.query_one(Static).update(_t("Обновляем компоненты…") if install else _t("Проверяем версии программ…"))
        for btn in self.query(Button):
            btn.disabled = True
        self.verify(manual, list(self.plan) if install else [])

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        self.begin(True, event.button.id == self.prefix + "-upgrade")

    @work(thread=True)
    def verify(self, manual, plan):
        from . import video_tools
        message = ""
        try:
            if plan:
                video_tools.upgrade(plan)
        except (InstallError, BlockingIOError):
            message = _t("Очередь занята или версии изменились. Повторите проверку позже.")
        except Exception:
            message = _t("Обновление не завершено. Проверьте сеть и место на диске.")
        try:
            result = video_tools.inspect(refresh=manual)
        except Exception:
            result = []
        if self.is_mounted:
            self.app.call_from_thread(self.show_versions, result, message, bool(plan))

    def show_versions(self, programs, message, installed):
        if not self.is_mounted:
            return
        self.busy = False
        self.plan = [p for p in programs if p.can_upgrade]
        versions = [p.name + " " + (p.current or "—") + (" → " + p.latest if p.outdated else "") for p in programs]
        if not programs or any(p.current and not p.latest for p in programs):
            versions.append(_t("Не удалось сверить все версии. Проверьте подключение."))
        if any(not p.current for p in programs):
            versions.append(_t("Недостающие программы можно установить в быстрой настройке."))
        if any(p.outdated and not p.can_upgrade for p in programs):
            versions.append(_t("Обновите программы вне Homebrew через их установщик."))
        if message:
            versions.append(message)
        elif self.plan:
            versions.append(_t("Доступно обновление") + " · " + ", ".join(p.name for p in self.plan))
        elif installed and programs and all(p.current and p.latest and not p.outdated for p in programs):
            versions.append(_t("Компоненты обновлены"))
        self.query_one(Static).update(Text("\n".join(versions)))
        for btn in self.query(Button):
            btn.disabled = False
        self.query_one("#" + self.prefix + "-upgrade").display = bool(self.plan)
        self.query_one("#" + self.prefix + "-inspect").display = self.prefix == "video" or not programs or any(
            p.current and not p.latest for p in programs)
        if self.prefix != "video" and not message and programs and not any(
                p.current and (p.outdated or not p.latest) for p in programs):
            self.display = False
