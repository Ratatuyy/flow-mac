"""First run and re-openable setup. No account access until the user requests it."""
from __future__ import annotations

import json
import subprocess
import uuid
import webbrowser
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Collapsible, Select, Static

from .capacity import mounted_volumes
from .components import BREW_RELEASE, IINA_SITE, PACKAGES, brew_page, check_tools, install_tools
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


class PackageChoice(Checkbox):
    BUTTON_INNER = "✓"


class QuickSetup(ModalScreen):
    BINDINGS = [("escape", "skip", "Позже")]
    titles = ("Добро пожаловать в Flow", "Куда сохранять файлы?", "Подключим Google Диск?", "Ваши настройки")

    def __init__(self):
        super().__init__()
        self.cfg = config()
        self.folder = self.cfg["destination"]
        self.drive = ""
        self.step = 0
        self.busy = False
        self.tools = {}
        self.checking = False

    def compose(self):
        with Vertical(id="setup-panel"):
            yield Static("", id="setup-step")
            yield Static("", id="setup-title", classes="section")
            with VerticalScroll(id="setup-content"):
                with Vertical(classes="setup-page", id="setup-tools"):
                    yield Static("Прямые ссылки и копирование уже доступны.", id="setup-basic")
                    yield Static("Проверяем программы на Mac…", id="setup-tools-note")
                    with Vertical(id="setup-programs"):
                        for package in PACKAGES:
                            yield Static("", id="state-" + package, classes="pkg-state")
                            yield PackageChoice(id="pkg-" + package, classes="pkg")
                    with Horizontal(id="setup-brew-actions"):
                        yield Button("Установить выбранное", id="setup-install", variant="primary")
                        yield Button("Открыть Homebrew ↗", id="setup-brew")
                        yield Button("Проверить снова", id="setup-recheck")
                    yield Button("Скачать IINA с сайта ↗", id="setup-iina", classes="text-action")
                    with Collapsible(title="Что выбрать и зачем нужен Homebrew?"):
                        yield Static("Homebrew устанавливает программы на Mac. Для видео отметьте yt-dlp, Deno и FFmpeg. "
                                     "Для Google Диска нужен rclone, для просмотра в отдельном окне — IINA. "
                                     "Торренты требуют Transmission и сети, где разрешён P2P. "
                                     "«Далее» пропускает установку. Вернуться можно из «Помощи».")
                    with Collapsible(title="Как закончить установку вручную?"):
                        yield Static("После установки Homebrew или IINA нажмите «Проверить снова». "
                                     "Перенесите IINA в «Программы». Если macOS предлагает установить инструменты "
                                     "разработчика, подтвердите в системном окне.")
                        yield Static("", id="setup-manual")
                with Vertical(classes="setup-page", id="setup-page-0"):
                    yield Static("Сюда попадёт первая загрузка. Для каждого файла папку можно менять.")
                    yield Static("", id="setup-location")
                    yield Button("Выбрать папку в Finder…", id="setup-folder")
                    yield Static("Свободное место в верхней строке", classes="section")
                    yield Select([("Только Mac и подключённое облако", "off")], allow_blank=False, id="setup-volume")
                    with Collapsible(title="Как выбрать флешку или сетевой диск?"):
                        yield Static("Подключите диск и выберите на нём папку в Finder. Список ниже пути меняет только индикатор свободного места.")
                    yield Button("Обновить список дисков", id="setup-rescan", classes="text-action")
                with Vertical(classes="setup-page", id="setup-page-1"):
                    yield Static("Для загрузки и просмотра из облака. Без Диска просто нажмите «Далее».")
                    yield Select([], prompt="Уже подключённые аккаунты", id="setup-drives")
                    yield Button("Проверить и выбрать", id="setup-verify", disabled=True)
                    yield Button("Подключить через Google…", id="setup-login", disabled=True)
                    yield Static("Вход откроется в браузере. Для чтения и записи rclone запросит доступ к Диску и сохранит подключение на Mac.")
                    yield Static("", id="setup-drive-note")
                    yield Button("← К программам", id="setup-to-tools", classes="text-action")
                    yield Button("Сохранять в «Мой диск»", id="setup-use-drive", disabled=True)
                    with Collapsible(title="Зачем давать доступ и что делать при ошибке?"):
                        yield Static("Доступ позволяет открыть ваши папки и проверить загруженные копии. "
                                     "Завершите вход в браузере и вернитесь в Flow. Если подключение уже есть, "
                                     "выберите его и нажмите «Проверить и выбрать».")
                with Vertical(classes="setup-page", id="setup-page-2"):
                    yield Static("", id="setup-result")
                    yield Static("На этом Mac", classes="section")
                    yield Static("Проверяем программы…", id="setup-summary")
                    yield Button("Проверить программы", id="setup-return", classes="text-action")
                    yield Static("Добавить  →  Размер и сведения  →  Начать загрузку\nПрогресс появится в «Очереди». Помощь — F1.", classes="muted")
            yield Static("", id="setup-status")
            with Horizontal(id="setup-actions"):
                yield Button("Позже", id="setup-cancel")
                yield Button("Назад", id="setup-back")
                yield Button("Далее", id="setup-next", variant="primary")

    def on_mount(self):
        self.show_step()
        self.inspect_tools()
        self.call_after_refresh(self.scan)
        self.query_one("#setup-next").focus()

    def on_resize(self, event):
        self.set_class(event.size.height < 31, "compact-setup")

    def show_step(self):
        from .ui import destination_label

        self.query_one("#setup-step", Static).update(f"Flow   ·   Шаг {self.step + 1} из 4")
        self.query_one("#setup-title", Static).update(self.titles[self.step])
        for i, page in enumerate(self.query(".setup-page")):
            page.display = self.step == i
        self.query_one("#setup-back").display = self.step != 0
        self.query_one("#setup-next", Button).label = "Готово" if self.step == 3 else "Далее"
        self.query_one("#setup-location", Static).update(Text(destination_label(self.folder)))
        self.query_one("#setup-result", Static).update(Text(
            "Сохранение  ·  " + destination_label(self.folder) +
            "\nВидео  ·  только оригинал, сжатие выключено" +
            ("\n✓  Диск проверен  ·  " + self.drive if self.drive else "\nGoogle Диск  ·  подключение не проверялось")))
        self.query_one("#setup-content").scroll_home(animate=False)
        self.status("")

    def status(self, message):
        self.query_one("#setup-status", Static).update(Text(message))

    def inspect_tools(self, selected=()):
        self.checking = True
        if not self.tools:
            for selector in ("#setup-programs", "#setup-brew-actions", "#setup-iina"):
                self.query_one(selector).display = False
        self.query_one("#setup-programs").disabled = True
        self.query_one("#setup-brew-actions").disabled = True
        self.query_one("#setup-tools-note", Static).update("Проверяем программы на Mac…")
        if selected:
            self.busy = True
            self.query_one("#setup-actions").disabled = True
        # A fast probe may finish before Textual marks the new screen mounted.
        self.call_after_refresh(self.check_packages, selected)

    @work(thread=True, group="setup-tools")
    def check_packages(self, selected):
        if selected:
            try:
                install_tools(selected, lambda name: self.app.call_from_thread(
                    self.status, f"Устанавливаем {name}… Это может занять несколько минут."))
            except (OSError, RuntimeError, ValueError):
                pass  # Recheck each tool, including when a previous package succeeded.
            self.app.call_from_thread(self.status, "Проверяем результат…")
        tools = check_tools()
        if self.is_mounted:
            self.app.call_from_thread(self.show_packages, tools, selected)

    def show_packages(self, tools, selected):
        if not self.is_mounted:
            return
        self.checking = False
        if selected:
            self.busy = False
            self.query_one("#setup-actions").disabled = False
            failed = [p for p in selected if tools[p] != "ok"]
            self.status("Готово. Программы проверены." if not failed else
                        "Не удалось установить " + ", ".join(failed) + ". Откройте подсказку о ручной установке.")
        brew = tools["brew"] == "ok"
        missing = [p for p in PACKAGES if tools[p] != "ok"]
        self.query_one("#setup-programs").disabled = False
        self.query_one("#setup-programs").display = True
        self.query_one("#setup-brew-actions").display = True
        self.query_one("#setup-brew-actions").disabled = False
        self.query_one("#setup-install").display = bool(missing and brew)
        self.query_one("#setup-brew").display = not brew
        self.query_one("#setup-iina").display = "iina" in missing
        for package, (task, _) in PACKAGES.items():
            box = self.query_one("#pkg-" + package, Checkbox)
            ok = tools[package] == "ok"
            box.display = not ok and brew
            box.value = tools[package] == "missing" and (
                box.value if self.tools.get(package) == "missing" else package != "transmission-cli")
            label = task if package == "iina" else task + "  ·  " + package
            if tools[package] == "broken":
                label += "  ·  ошибка запуска"
            box.label = label
            state = self.query_one("#state-" + package, Static)
            state.display = not box.display
            state.update(Text(("✓  " + label + "  ·  готово") if ok else "·  " + label))
            state.set_class(ok, "pkg-ready")
        self.tools = tools
        if not brew:
            note = ("Homebrew не найден." if tools["brew"] == "missing" else "Homebrew не запускается.")
            note += (" Скачайте и откройте .pkg, затем повторите проверку." if brew_page() == BREW_RELEASE
                     else " Выполните инструкцию на brew.sh и повторите проверку.")
        elif missing:
            note = "Homebrew готов. Отметьте программы для установки."
        else:
            note = "✓  Homebrew и все программы на месте. Можно идти дальше."
        self.query_one("#setup-tools-note", Static).update(note)
        manual = ["brew install " + ("--cask " if p == "iina" else "") + p for p in missing]
        self.query_one("#setup-manual", Static).update(Text(
            "Команды для Терминала после установки Homebrew\n" + "\n".join(manual) if manual else ""))
        self.query_one("#setup-summary", Static).update(Text(
            "✓  Все программы найдены" if not missing else
            "Пока недоступно\n" + "\n".join("·  " + PACKAGES[p][0] + " — " + p for p in missing)))
        self.query_one("#setup-return").display = bool(missing)
        if tools["rclone"] == "ok" and (selected or getattr(self, "drive_error", False)):
            self.scan()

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
            "Нужен rclone. Вернитесь к программам, установите его или проверьте настройки." if names is None else "")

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
        elif action in ("setup-brew", "setup-iina"):
            url = brew_page() if action == "setup-brew" else IINA_SITE
            try:
                opened = webbrowser.open(url)
            except (OSError, webbrowser.Error):
                opened = False
            self.status("После установки нажмите «Проверить снова»." if opened else "Откройте " + url)
        elif action in ("setup-recheck", "setup-install") and not self.checking:
            self.status("")
            selected = [p for p in PACKAGES if self.tools[p] != "ok" and self.query_one("#pkg-" + p, Checkbox).value]
            if action == "setup-install" and (not selected or self.tools["brew"] != "ok"):
                self.status("Отметьте нужные программы или нажмите «Далее».")
                return
            self.inspect_tools(selected if action == "setup-install" else ())
        elif action in ("setup-to-tools", "setup-return"):
            self.step = 0
            self.show_step()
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
