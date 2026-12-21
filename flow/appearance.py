"""Flow's terminal wordmark, palettes and presentation modes."""
from typing import NamedTuple

from rich.text import Text
from .i18n import translate as _t


DOWNLOAD_ICON = "⬇"
UPLOAD_ICON = "⬆"


class Palette(NamedTuple):
    label: str
    primary: str
    secondary: str
    foreground: str
    background: str
    surface: str
    panel: str
    dark: bool


PALETTES = {
    "flow-dark": Palette(_t("Хвоя"), "#bada98", "#c9b99a", "#e8ebe2", "#141915", "#202720", "#252e25", True),
    "flow-light": Palette(_t("Лён"), "#486d35", "#826644", "#253020", "#f5f6ef", "#ffffff", "#e9eedf", False),
    "flow-fjord": Palette(_t("Фьорд"), "#77d5e9", "#99abfa", "#e0ecf6", "#0c1622", "#152536", "#203649", True),
    "flow-iris": Palette(_t("Ирис"), "#c7afff", "#faabca", "#f0eafa", "#191624", "#282337", "#342e47", True),
    "flow-amber": Palette(_t("Янтарь"), "#ffbf76", "#f49b86", "#f8ece0", "#1c1716", "#2a2220", "#392e29", True),
    "flow-porcelain": Palette(_t("Фарфор"), "#235db2", "#6043a0", "#162c49", "#edf3fa", "#ffffff", "#dee9f6", False),
}
LAYOUTS = {
    "classic": (_t("Обычный"), _t("Привычные отступы и подсказки.")),
    "compact": (_t("Компактный"), _t("Меньше отступов, больше места для файлов и графиков.")),
    "focus": (_t("Фокус"), _t("Скрыты общие подсказки. Предупреждения и ошибки остаются.")),
}


def wordmark(palette, version=None):
    """Five upright leaves, reduced to five cells for a one-line terminal header."""
    mark = Text("▪▮┃▮▪", no_wrap=True)
    mark.stylize(palette.primary)
    mark.stylize("dim", 0, 1)
    mark.stylize("dim", 4, 5)
    mark.append("  Flow", "bold " + palette.foreground)
    if version:
        mark.append("  " + version, "dim")
    return mark


def text_theme(name):
    from textual.theme import Theme

    p = PALETTES[name]
    return Theme(name=name, primary=p.primary, secondary=p.secondary, accent=p.primary,
                 foreground=p.foreground, background=p.background, surface=p.surface,
                 panel=p.panel, dark=p.dark)
