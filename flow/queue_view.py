"""Queue rendering: full-width inline graphs and an aligned group footer."""

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.widgets import DataTable, Static
from .config import pretty_bytes


def column_layout(width):
    compact = width < 114
    if not compact:
        columns = [("Задание", max(18, width - 96)), ("Состояние", 18), ("Готово", 10),
                   ("Получено / всего", 20), ("Скорость", 12), ("Осталось", 8), ("Прошло", 8)]
    elif width >= 80:
        columns = [("Задание", width - 64), ("Состояние", 16), ("Готово / размер", 16),
                   ("Осталось", 8), ("Прошло", 8)]
    else:
        columns = [("Задание", max(10, width - 48)), ("Состояние", 13), ("Прогресс", 15), ("Прошло", 7)]
    return compact, columns


class QueueTable(DataTable):
    """Only graph lines span columns; each file keeps its one real row key.

    Textual 6's row-line hook lets the graph live immediately below the file,
    scroll with it, and keep normal keyboard and mouse selection semantics.
    """
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.inline_graphs = {}

    def _render_line_in_row(self, row_key, line_no, base_style, cursor_location, hover_location):
        lines = self.inline_graphs.get(row_key.value)
        if not lines or line_no == 0:
            return super()._render_line_in_row(row_key, line_no, base_style, cursor_location, hover_location)
        row_index = self._row_locations.get(row_key)
        style = self._get_row_style(row_index, base_style)
        # Selection changes the data line softly; the graph retains its own
        # quiet background and colors. Clicking it still selects this file.
        style += Style.from_meta({"row": row_index, "column": 0})
        line = lines[min(line_no - 1, len(lines) - 1)]
        options = self.app.console_options.update_width(self.content_size.width)
        segments = [Segment(segment.text, style + (segment.style or Style()))
                    for segment in self.app.console.render_lines(line, options.update(height=1))[0]]
        return [], [segments]


def compact_bytes(value):
    return pretty_bytes(value).replace(" ", "")


def remaining_label(seconds):
    if seconds is None:
        return "—"
    seconds = max(0, int(seconds))
    if seconds >= 86400:
        return f"{seconds // 86400}д{seconds % 86400 // 3600:02}ч"
    if seconds >= 3600:
        return f"{seconds // 3600}ч{seconds % 3600 // 60:02}м"
    return f"{seconds // 60}м{seconds % 60:02}с"


class QueueTotals(Static):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.totals = None
        self.layout_width = 120

    def set_totals(self, totals, width):
        self.totals, self.layout_width = totals, width
        self.tooltip = ('Примерное время до конца текущей отправки. Подготовка следующих версий не включена.'
                        if totals and totals.get('eta_scope') == 'Отправка' else
                        'Примерное время до конца текущего сжатия. Отправка и следующие версии не включены.'
                        if totals and totals.get('eta_scope') == 'Сжатие' else None)
        self.refresh()

    def render(self):
        t = self.totals
        if not t:
            return Text("Итого: очередь пуста", style="dim")
        fraction = "—" if t["fraction"] is None else f"{int(t['fraction'] * 100)}%"
        amount = compact_bytes(t["received"]) + " / " + ("≥" if t["unknown"] else "≈" if t["approximate"] else "") + compact_bytes(t["total"])
        speed = compact_bytes(t["average"]) + "/с" if t["average"] else "—"
        eta = ("≈" if t["eta"] else "") + remaining_label(t["eta"])
        elapsed = remaining_label(t["elapsed"])
        compact, columns = column_layout(self.layout_width)
        scope = t.get("eta_scope", "Осталось")
        if compact:
            return Text(f"ИТОГО {t['ready']}/{t['count']} · {t['target']} · {fraction} · {amount}\n"
                        f"Средняя {speed} · {scope} {eta} · Прошло {elapsed}")
        headings = ["ИТОГО", "Состояние", "Готово", "Получено / всего", "Средняя", "Осталось", "Прошло"]
        values = [f"{t['ready']} из {t['count']} файлов", t["target"], fraction, amount, speed, eta, elapsed]
        if scope in ("Скачать", "Отправка", "Сжатие"):
            headings[5] = scope
        if t.get("torrent"):
            values[0] = f"{t['ready']} из {t['count']} торрентов"
        result = Text(no_wrap=True)
        for row_index, row in enumerate((headings, values)):
            if row_index:
                result.append("\n")
            for value, (_, width) in zip(row, columns, strict=True):
                cell = Text(value, style="dim" if row_index == 0 else "bold", no_wrap=True)
                cell.truncate(width, overflow="ellipsis", pad=True)
                result.append(" ")
                result.append_text(cell)
                result.append(" ")
        return result
