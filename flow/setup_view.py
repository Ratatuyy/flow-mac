"""First run and re-openable setup. No account access until the user requests it."""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Select, Static

from .capacity import mounted_volumes
from .config import config, save_config, tool
from .db import Database
from .dialogs import choose_folder
from .safety import FlowError, remote, volume_identity


def first_run():
    db = Database()
    if db.setting("setup_done") or db.setting("config") is not None:
        return False
    with db.connect() as conn:
        return not conn.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()


def drive_command(*args, timeout=15):
    # rclone can print OAuth data on both streams. Never put it in an error or log.
    try:
        return subprocess.run(
            [tool("rclone"), *args, "--ask-password=false"], check=True, timeout=timeout,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ).stdout
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise FlowError("Проверьте rclone и подключение к Google. Можно продолжить без облака.") from exc


def drive_names():
    rows = json.loads(drive_command("listremotes", "--json"))
    return [row["name"] + ":" for row in rows if row["type"] == "drive" and remote(row["name"] + ":")]


def connect_drive(name):
    if not name:
        # Never reconfigure an existing account, even if its name is a familiar default.
        name = "flow-" + uuid.uuid4().hex[:10] + ":"
        if name in drive_command("listremotes").splitlines():
            raise FlowError("Это имя уже используется. Обновите список.")
        drive_command("config", "create", name[:-1], "drive", "scope=drive",
                      "config_is_local=true", "--no-output", timeout=180)
    if name not in drive_names():
        raise FlowError("Google Диск не найден. Обновите список подключений.")
    drive_command("lsf", name, "--dirs-only", "--max-depth", "1", "--retries", "1",
                  "--low-level-retries", "1", "--timeout", "10s", timeout=30)
    return name


def local_tools():
    groups = [("Видео с сайтов", ("yt-dlp", "ffmpeg", "ffprobe")),
              ("Google Диск", ("rclone",)), ("Торренты", ("transmission-daemon",))]
    lines = ["✓  Ссылки на файлы и копирование доступны сразу"]
    for label, names in groups:
        missing = []
        for name in names:
            try:
                tool(name)
            except RuntimeError:
                missing.append(name)
        lines.append(("·  " + label + " · нужен " + ", ".join(missing)) if missing else "✓  " + label)
    return "\n".join(lines)


class QuickSetup(ModalScreen):
    BINDINGS = [("escape", "skip", "Позже")]
    titles = ("Куда сохранять файлы?", "Подключим Google Диск?", "Можно начинать")

    def __init__(self):
        super().__init__()
        self.cfg = config()
        self.folder = self.cfg["destination"]
        self.drive = ""
        self.step = 0
        self.busy = False

    def compose(self):
        with Vertical(id="setup-panel"):
            yield Static("", id="setup-step")
            yield Static("", id="setup-title", classes="section")
            with VerticalScroll(id="setup-content"):
                with Vertical(classes="setup-page", id="setup-page-0"):
                    yield Static("Сюда попадёт первая загрузка. Для каждого файла папку можно менять.")
                    yield Static("", id="setup-location")
                    yield Button("Выбрать папку в Finder…", id="setup-folder")
                    yield Static("Свободное место в верхней строке", classes="section")
                    yield Select([("Только Mac и подключённое облако", "off")], allow_blank=False, id="setup-volume")
                    yield Static("Индикатор не меняет папку загрузки. Внешний или сетевой диск должен быть подключён к Mac.")
                    yield Button("Обновить список дисков", id="setup-rescan", classes="text-action")
                with Vertical(classes="setup-page", id="setup-page-1"):
                    yield Static("Для скачивания из облака и просмотра. Можно пропустить и вернуться из настроек.")
                    yield Select([], prompt="Уже подключённые аккаунты", id="setup-drives")
                    yield Button("Проверить и выбрать", id="setup-verify", disabled=True)
                    yield Button("Подключить через Google…", id="setup-login", disabled=True)
                    yield Static("Вход откроется в браузере. Для чтения и записи rclone запросит доступ к Диску и сохранит подключение на Mac.")
                    yield Static("", id="setup-drive-note")
                    yield Button("Сохранять в «Мой диск»", id="setup-use-drive", disabled=True)
                with Vertical(classes="setup-page", id="setup-page-2"):
                    yield Static("", id="setup-result")
                    yield Static("На этом Mac", classes="section")
                    yield Static(Text(local_tools()))
                    yield Static("В «Добавить» вставьте ссылку и нажмите «Начать загрузку». Прогресс появится в «Очереди».", classes="muted")
            yield Static("", id="setup-status")
            with Horizontal(id="setup-actions"):
                yield Button("Позже", id="setup-cancel")
                yield Button("Назад", id="setup-back")
                yield Button("Далее", id="setup-next", variant="primary")

    def on_mount(self):
        self.show_step()
        self.scan()
        self.query_one("#setup-next").focus()

    def show_step(self):
        from .ui import destination_label

        self.query_one("#setup-step", Static).update(f"Flow   ·   Шаг {self.step + 1} из 3")
        self.query_one("#setup-title", Static).update(self.titles[self.step])
        for i, page in enumerate(self.query(".setup-page")):
            page.display = self.step == i
        self.query_one("#setup-back").display = self.step != 0
        self.query_one("#setup-next", Button).label = ("Далее", "Далее", "Готово")[self.step]
        self.query_one("#setup-location", Static).update(Text(destination_label(self.folder)))
        self.query_one("#setup-result", Static).update(Text(
            "Сохранение  ·  " + destination_label(self.folder) +
            "\nВидео  ·  только оригинал, сжатие выключено" +
            ("\nПросмотр  ·  " + self.drive if self.drive else "")))
        self.query_one("#setup-content").scroll_home(animate=False)
        self.status("")

    def status(self, message):
        self.query_one("#setup-status", Static).update(Text(message))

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
        if not self.is_mounted:
            return
        box = self.query_one("#setup-volume", Select)
        selected = box.value if getattr(self, "volumes_loaded", False) else self.cfg["header_volume"] or "off"
        items = [("Только Mac и подключённое облако", "off")]
        items.extend((Text(Path(p).name), p) for p in volumes)
        if selected != "off" and selected not in volumes:
            items.append((Text(Path(selected).name + " · отключён"), selected))
        box.set_options(items)
        box.value = selected
        self.volumes_loaded = True

    def show_drives(self, names):
        if not self.is_mounted or self.drive:
            return
        box = self.query_one("#setup-drives", Select)
        box.display = self.query_one("#setup-verify").display = bool(names)
        self.query_one("#setup-login").disabled = names is None
        if names:
            box.set_options([(Text(n[:-1]), n) for n in names])
            current = self.cfg["watch_root"].split(":", 1)[0] + ":"
            box.value = current if current in names else names[0]
            self.query_one("#setup-verify").disabled = False
        self.query_one("#setup-drive-note", Static).update(
            "Для Диска установите rclone командой brew install rclone или проверьте его настройки." if names is None else "")

    def action_skip(self):
        if not self.busy:
            Database().set_setting("setup_done", True)
            self.dismiss(None)

    @on(Button.Pressed)
    def click_action(self, event):
        event.stop()
        if self.busy:
            return
        action = event.button.id
        if action == "setup-cancel":
            self.action_skip()
        elif action == "setup-rescan":
            self.scan()
        elif action in ("setup-folder", "setup-login", "setup-verify"):
            drive = self.query_one("#setup-drives", Select).value if action == "setup-verify" else ""
            if drive == Select.BLANK:
                return
            self.busy = True
            self.query_one("#setup-actions").disabled = True
            self.status({"setup-login": "Подтвердите вход в браузере. Ждём до трёх минут.",
                         "setup-folder": "Выберите папку в Finder.", "setup-verify": "Проверяем чтение Диска…"}[action])
            self.choose(action, drive)
        elif action == "setup-use-drive" and self.drive:
            self.folder = self.drive
            self.step = 2
            self.show_step()
        elif action == "setup-next" and self.step == 2:
            self.finish()
        elif action in ("setup-back", "setup-next"):
            self.step += 1 if action == "setup-next" else -1
            self.show_step()

    @work(thread=True, group="setup-choice")
    def choose(self, action, drive):
        try:
            if action == "setup-folder":
                result = choose_folder(self.folder if not remote(self.folder) else str(Path.home() / "Downloads"))
            else:
                result = connect_drive(drive)
        except Exception:
            self.app.call_from_thread(self.chosen, action, None, True)
        else:
            self.app.call_from_thread(self.chosen, action, result, False)

    def chosen(self, action, result, failed):
        if not self.is_mounted:
            return
        self.busy = False
        self.query_one("#setup-actions").disabled = False
        self.status("")
        if failed:
            self.status("Проверьте доступ к папке." if action == "setup-folder" else
                        "Нет доступа к Диску. Повторите вход или нажмите «Далее» для работы без облака.")
        elif action == "setup-folder":
            if result:
                self.folder = result
                self.show_step()
        else:
            self.drive = result
            self.query_one("#setup-use-drive").disabled = False
            self.query_one("#setup-drive-note", Static).update(Text(
                "✓  " + result[:-1] + " · для просмотра. «Далее» сохранит текущую папку загрузки."))

    def finish(self):
        selected = self.query_one("#setup-volume", Select).value
        values = {}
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
        self.dismiss(values)
