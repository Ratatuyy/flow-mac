"""On-demand storage breakdown shared by the terminal and the menu."""
from __future__ import annotations

from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Static

from . import i18n
from .config import pretty_bytes
from .i18n import translate as _t


CATEGORIES = {
    "strips": (_t("Миниатюры"), _t("Кадры на шкале загрузятся заново.")),
    "browser": (_t("Браузер и YouTube"), _t("Сохранённые фрагменты видео удалятся. При следующем просмотре Flow загрузит их снова.")),
    "offline": (_t("Копии Google Диска"), _t("Для просмотра без сети подготовьте копии заново.")),
    "protected": (_t("Защищено"), _t("Занятые и неопознанные данные остаются на Mac.")),
}
SELECTABLE = ("strips", "browser", "offline")


def size_label(size):
    if not size:
        return _t("0 Б")
    value = pretty_bytes(size)
    return value.replace(".", ",") if i18n.LANGUAGE == "ru" else value


class CachePanel(Vertical):
    def __init__(self):
        super().__init__(id="cache-panel")
        self.snapshot = None
        self.phase = ""
        self.generation = 0
        self.selection = {"strips", "browser"}
        self.menu_info = {}

    def compose(self):
        yield Static(_t("Считаем размер…"), id="cache-chart")
        for key, (title, hint) in CATEGORIES.items():
            if key in SELECTABLE:
                yield Checkbox(title, id="cache-" + key, classes="cache-choice", disabled=True)
            else:
                yield Static(title, id="cache-protected")
            yield Static(hint, classes="cache-hint", id="cache-hint-" + key)
        yield Static("", id="cache-notice", classes="muted", markup=False)
        with Horizontal(classes="buttons"):
            yield Button(_t("Выбрать всё"), id="cache-all", disabled=True)
            yield Button(_t("Обновить"), id="cache-refresh")
        yield Button(_t("Очистить выбранное"), id="cache-clear", variant="primary", disabled=True)

    def selected(self):
        return {k for k in SELECTABLE if self.snapshot and self.snapshot.sizes[k] and k in self.selection}

    def scan(self):
        if self.is_mounted and not self.phase:
            # A new inventory can include new offline movies. Never apply an
            # earlier opt-in to different copies.
            self.selection.discard("offline")
            self._start()

    def _start(self, selected=None):
        self.phase = "clear" if selected else "scan"
        self.generation += 1
        self.render_sizes(_t("Очищаем…") if selected else _t("Считаем размер…"))
        self._measure(self.snapshot, selected)

    @work(thread=True, group="cache-storage")
    def _measure(self, previous, selected):
        from . import cache_storage

        try:
            if selected:
                result, removed = cache_storage.clear(previous, selected)
            else:
                result, removed = cache_storage.scan(), 0
        except Exception:
            # Keep paths, filenames and cloud diagnostics out of the UI.
            result, removed = None, 0
        if self.is_mounted and self.app.is_running:
            self.call_later(self._finished, result, removed, selected)

    def _finished(self, result, removed, selected):
        if not self.is_mounted or not self.is_attached:
            return
        previous, self.snapshot = self.snapshot, result
        self.phase = ""
        if result is None:
            self.render_sizes(_t("Не удалось проверить кэш. Обновите список."))
            return
        if selected:
            self.selection.discard("offline")
            amount = sum(previous.sizes[k] for k in selected)
            note = _t("Удалено {}.").format(size_label(removed))
            if removed < amount:
                note += " " + _t("Занятые, изменённые и непроверенные файлы сохранены.")
        elif not result.total:
            note = "" if result.incomplete else _t("Кэш пуст. Скачанные файлы хранятся отдельно.")
        elif not any(result.sizes[k] for k in SELECTABLE):
            note = _t("Сейчас нет данных для очистки.")
        elif not result.sizes["browser"] and not result.sizes["strips"]:
            note = _t("Оставьте копии, если планируете смотреть без сети.")
        elif not result.sizes["offline"]:
            note = _t("После очистки первый предпросмотр может занять больше времени.")
        else:
            note = _t("Начните с миниатюр и фрагментов. Офлайн-копии можно оставить.")
        if result.incomplete:
            note = (note + " " + _t("Часть данных недоступна. Размер может быть неполным.")).strip()
        self.render_sizes(note)

    def render_sizes(self, note):
        sizes = self.snapshot.sizes if self.snapshot else dict.fromkeys(CATEGORIES, 0)
        total = size_label(sum(sizes.values())) if self.snapshot else "—"
        available = size_label(sum(sizes[k] for k in SELECTABLE)) if self.snapshot else "—"
        self.menu_info = {"cache-chart": dict(total=total, available=available, phase=self.phase,
                                              **{k: str(sizes[k]) for k in CATEGORIES})}
        self.query_one("#cache-chart", Static).update(_t("Всего {}   ·   Можно очистить {}").format(total, available))
        for key, (title, hint) in CATEGORIES.items():
            name = "cache-" + key
            size = size_label(sizes[key]) if self.snapshot else "—"
            if key == "protected":
                if self.snapshot and self.snapshot.preparing:
                    hint = _t("Из них {} занимает незавершённая подготовка видео.").format(size_label(self.snapshot.preparing))
                self.query_one("#cache-hint-protected", Static).update(hint)
            self.menu_info[name] = dict(title=title, hint=hint, size=size)
            if key in SELECTABLE:
                choice = self.query_one("#" + name, Checkbox)
                with choice.prevent(Checkbox.Changed):
                    choice.value = key in self.selected()
                choice.disabled = bool(self.phase) or not sizes[key]
                choice.label = f"{title}   {size}"
            else:
                self.query_one("#cache-protected", Static).update(f"{title}   {size}")
        self.query_one("#cache-notice", Static).update(note)
        self.query_one("#cache-refresh").disabled = bool(self.phase)
        self._buttons()

    def _buttons(self):
        selected = self.selected()
        available = {k for k in SELECTABLE if self.snapshot and self.snapshot.sizes[k]}
        all_button = self.query_one("#cache-all", Button)
        all_button.disabled = bool(self.phase) or not available
        all_button.label = _t("Снять выбор") if selected and selected == available else _t("Выбрать всё")
        clear_button = self.query_one("#cache-clear", Button)
        clear_button.disabled = bool(self.phase) or not selected
        if self.phase == "clear":
            clear_button.label = _t("Очищаем…")
        elif selected:
            size = size_label(sum(self.snapshot.sizes[k] for k in selected))
            clear_button.label = _t("Очистить · {}").format(size)
        else:
            clear_button.label = _t("Очистить выбранное")

    @on(Checkbox.Changed, ".cache-choice")
    def choose(self, event):
        event.stop()
        if self.phase or event.checkbox.disabled or event.value != event.checkbox.value:
            return
        key = event.checkbox.id.removeprefix("cache-")
        if event.value:
            self.selection.add(key)
        else:
            self.selection.discard(key)
        self._buttons()

    @on(Button.Pressed)
    def action(self, event):
        from .ui import Confirm

        event.stop()
        if self.phase or event.button.disabled:
            return
        if event.button.id == "cache-refresh":
            self.scan()
            return
        selected = self.selected()
        if event.button.id == "cache-all":
            available = {k for k in SELECTABLE if self.snapshot.sizes[k]}
            self.selection = set() if available == selected else available
            for k in SELECTABLE:
                box = self.query_one("#cache-" + k, Checkbox)
                with box.prevent(Checkbox.Changed):
                    box.value = k in self.selection
            self._buttons()
            return
        if event.button.id != "cache-clear" or not selected:
            return
        previous = self.snapshot
        size = size_label(sum(previous.sizes[k] for k in selected))
        titles = "\n".join("• " + CATEGORIES[k][0] for k in SELECTABLE if k in selected)
        message = _t("Очистить до {}?").format(size) + "\n" + titles + "\n\n"
        if "offline" in selected:
            message += _t("После проверки оригиналов на Диске удалим локальные копии. Для просмотра без сети их придётся подготовить заново.") + " "
        message += _t("Загрузки, оригиналы, история и настройки сохранятся.")

        def confirmed(yes):
            if (yes and self.is_mounted and self.is_attached and not self.phase
                    and previous is self.snapshot and selected == self.selected()):
                self._start(selected)

        self.app.push_screen(Confirm(message, destructive=True), confirmed)
