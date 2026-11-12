from __future__ import annotations

import shutil
from pathlib import Path

from rich.text import Text
from textual import on
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Select, Static

from .config import GIB, config, pretty_bytes
from .safety import remote


class TorrentPicker(ModalScreen[dict | None]):
    """Review real torrent contents without exposing numeric file indices."""

    BINDINGS = [("escape", "cancel", "Отмена"), ("space", "toggle", "Выбрать файл")]

    def __init__(self, info, destination, *, selected=None, policy=None, launch=False):
        super().__init__()
        self.info = info
        self.destination = destination
        self.files = info.get("files", [])
        self.preview_only = info.get("preview_only", False)
        self.selected = set(range(len(self.files))) if selected is None else set(selected)
        self.cloud = remote(destination)
        self.policy = policy or ("cleanup" if self.cloud else "seed")
        self.launch = launch

    def compose(self):
        with VerticalScroll(id="large-dialog"):
            yield Static("Файлы торрента · " + self.info.get("name", "Торрент"), classes="section")
            yield Static(Text("Сохранить в: " + self.destination), classes="muted")
            yield Static(
                "Локальный просмотр. Загрузка заблокирована до настройки прямого маршрута."
                if self.preview_only else "Enter или пробел — выбрать файл. Можно скачать только нужные файлы.",
                classes="muted",
            )
            with Horizontal(classes="buttons"):
                yield Button("Выбрать всё", id="tp-all")
                yield Button("Снять выбор", id="tp-none")
            yield DataTable(id="tp-files", cursor_type="row", zebra_stripes=True)
            yield Static("", id="tp-size")
            choices = (
                [
                    ("Передать в Drive и очистить временную копию", "cleanup"),
                    ("Передать, оставить копию на Mac и раздавать", "seed"),
                    ("Передать, оставить копию на Mac без раздачи", "keep"),
                ]
                if self.cloud
                else [
                    ("После скачивания продолжать раздачу", "seed"),
                    ("После скачивания остановить раздачу", "keep"),
                ]
            )
            if not self.preview_only:
                yield Static("После загрузки", classes="section")
                yield Select(choices, value=self.policy, allow_blank=False, id="tp-policy")
                yield Static("", id="tp-policy-help", classes="muted")
            with Horizontal(classes="buttons"):
                label = "Начать загрузку" if self.launch and not self.preview_only else "Готово"
                yield Button(label, id="tp-accept", variant="primary")
                yield Button("Отмена", id="tp-cancel")

    def on_mount(self):
        self.query_one("#tp-files", DataTable).add_columns("Выбор", "Файл", "Размер")
        self.refresh_files()
        self.query_one("#tp-files").focus()

    def refresh_files(self):
        table = self.query_one("#tp-files", DataTable)
        cursor = table.cursor_row
        table.clear()
        for index, file in enumerate(self.files):
            table.add_row("✓" if index in self.selected else "—", Text(file["name"]), pretty_bytes(file["length"]))
        if table.row_count:
            table.move_cursor(row=min(cursor, table.row_count - 1))
        total = sum(f["length"] for i, f in enumerate(self.files) if i in self.selected)
        cfg = config()
        warning = ""
        if self.cloud and not self.preview_only:
            if total > float(cfg["temp_limit_gib"]) * GIB:
                warning = f" Превышен лимит временной области {cfg['temp_limit_gib'] * 1024**3 / 10**9:g} ГБ: выберите часть файлов или измените лимит в настройках."
            elif total + float(cfg["min_free_gib"]) * GIB > shutil.disk_usage(self.disk_path(cfg["temp_dir"])).free:
                warning = " На Mac не хватает временного места с учётом защитного резерва. Выберите меньше файлов или сохранение на внешний диск."
        self.query_one("#tp-size", Static).update(
            Text(f"Выбрано {len(self.selected)} из {len(self.files)} · {pretty_bytes(total)}." + warning)
        )
        self.query_one("#tp-accept", Button).disabled = not self.selected or bool(warning)
        self.policy_help()

    @staticmethod
    def disk_path(path):
        parent = Path(path).expanduser()
        while not parent.exists():
            parent = parent.parent
        return parent

    @on(Select.Changed, "#tp-policy")
    def changed_policy(self):
        if self.is_mounted:
            self.policy_help()

    def policy_help(self):
        if not self.query("#tp-policy-help"):
            return
        value = self.query_one("#tp-policy", Select).value
        message = {
            "cleanup": "Торрент сначала скачивается на Mac целиком в пределах выбранных файлов. После проверки Drive раздача остановится, временные данные Flow будут удалены.",
            "seed": "Загрузка завершится, а раздача продолжится отдельно и не задержит очередь. Локальные данные сохранятся для раздачи.",
            "keep": "Раздача остановится. Локальные данные сохранятся; автоматического удаления нет.",
        }[value]
        self.query_one("#tp-policy-help", Static).update(message)

    @on(DataTable.RowSelected, "#tp-files")
    def toggle_row(self):
        self.action_toggle()

    def action_toggle(self):
        table = self.query_one("#tp-files", DataTable)
        if table.row_count:
            index = table.cursor_row
            self.selected.symmetric_difference_update({index})
            self.refresh_files()

    @on(Button.Pressed)
    def button(self, event):
        event.stop()
        action = event.button.id
        if action == "tp-all":
            self.selected = set(range(len(self.files)))
            self.refresh_files()
        elif action == "tp-none":
            self.selected.clear()
            self.refresh_files()
        elif action == "tp-accept":
            policy = "keep" if self.preview_only else self.query_one("#tp-policy", Select).value
            self.dismiss({"indices": sorted(self.selected), "policy": policy})
        elif action == "tp-cancel":
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)
