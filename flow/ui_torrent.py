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
from .torrent_preferences import sharing_notice
from .i18n import translate as _t


class TorrentPicker(ModalScreen[dict | None]):
    """Review real torrent contents without exposing numeric file indices."""

    BINDINGS = [("escape", "cancel", _t("Отмена")), ("space", "toggle", _t("Выбрать файл"))]

    def __init__(self, info, destination, *, selected=None, policy=None, launch=False):
        super().__init__()
        self.info = info
        self.destination = destination
        self.files = info.get("files", [])
        self.selected = set(range(len(self.files))) if selected is None else set(selected)
        self.cloud = remote(destination)
        self.policy = policy if self.cloud and policy in ("cleanup", "keep") else (
            "cleanup" if self.cloud and policy is None else "keep"
        )
        self.launch = launch

    def compose(self):
        with VerticalScroll(id="large-dialog"):
            yield Static(Text(_t("Файлы торрента · ") + self.info.get("name", _t("Торрент"))), classes="section", id="tp-name")
            yield Static(Text(_t("Сохранить в: ") + self.destination), classes="muted", id="tp-folder")
            yield Static(_t("Enter или пробел — выбрать файл. Можно скачать только нужные файлы."), classes="muted", id="tp-hint")
            with Horizontal(classes="buttons"):
                yield Button(_t("Выбрать всё"), id="tp-all")
                yield Button(_t("Снять выбор"), id="tp-none")
            yield DataTable(id="tp-files", cursor_type="row", zebra_stripes=True)
            yield Static("", id="tp-size")
            choices = (
                [
                    (_t("Передать в Drive и очистить временную копию"), "cleanup"),
                    (_t("Передать, оставить копию на Mac без раздачи"), "keep"),
                ]
                if self.cloud
                else [
                    (_t("После скачивания остановить раздачу"), "keep"),
                ]
            )
            yield Static(_t("После загрузки") if self.cloud else _t("Обмен данными"), classes="section")
            yield Select(choices, value=self.policy, allow_blank=False, id="tp-policy")
            yield Static("", id="tp-policy-help", classes="muted")
            with Horizontal(classes="buttons"):
                label = _t("Начать загрузку") if self.launch else _t("Готово")
                yield Button(label, id="tp-accept", variant="primary")
                yield Button(_t("Отмена"), id="tp-cancel")

    def on_mount(self):
        self.query_one("#tp-files", DataTable).add_columns(_t("Выбор"), _t("Файл"), _t("Размер"))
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
        if self.cloud:
            if float(cfg["temp_limit_gib"]) and total > float(cfg["temp_limit_gib"]) * GIB:
                warning = _t(' Превышен лимит временной области {:g} ГБ: выберите часть файлов или измените лимит в настройках.').format(cfg['temp_limit_gib'] * 1024**3 / 10**9)
            elif total + float(cfg["min_free_gib"]) * GIB > shutil.disk_usage(self.disk_path(cfg["temp_dir"])).free:
                warning = _t(" На Mac не хватает временного места с учётом защитного резерва. Выберите меньше файлов или сохранение на внешний диск.")
        self.query_one("#tp-size", Static).update(
            Text(_t('Выбрано {} из {} · {}.').format(len(self.selected), len(self.files), pretty_bytes(total)) + warning)
        )
        self.query_one("#tp-accept", Button).disabled = not self.selected or bool(warning)
        self.policy_help(cfg)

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

    def policy_help(self, cfg=None):
        if not self.query("#tp-policy-help"):
            return
        value = self.query_one("#tp-policy", Select).value
        message = sharing_notice((cfg or config())["torrent_upload_kbps"])
        if self.cloud:
            message += " " + (_t("После проверки копии на Drive Flow удалит временные файлы.")
                              if value == "cleanup" else _t("Копия останется на Mac."))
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
            policy = self.query_one("#tp-policy", Select).value
            self.dismiss({"indices": sorted(self.selected), "policy": policy})
        elif action == "tp-cancel":
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)
