"""Flow's terminal wordmark, palettes and presentation modes."""
from typing import NamedTuple

from rich.text import Text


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
    "flow-dark": Palette("Хвоя", "#bada98", "#c9b99a", "#e8ebe2", "#141915", "#202720", "#252e25", True),
    "flow-light": Palette("Лён", "#486d35", "#826644", "#253020", "#f5f6ef", "#ffffff", "#e9eedf", False),
    "flow-fjord": Palette("Фьорд", "#77d5e9", "#99abfa", "#e0ecf6", "#0c1622", "#152536", "#203649", True),
    "flow-iris": Palette("Ирис", "#c7afff", "#faabca", "#f0eafa", "#191624", "#282337", "#342e47", True),
    "flow-amber": Palette("Янтарь", "#ffbf76", "#f49b86", "#f8ece0", "#1c1716", "#2a2220", "#392e29", True),
    "flow-porcelain": Palette("Фарфор", "#235db2", "#6043a0", "#162c49", "#edf3fa", "#ffffff", "#dee9f6", False),
}
LAYOUTS = {
    "classic": ("Обычный", "Привычные отступы и подсказки."),
    "compact": ("Компактный", "Меньше отступов, больше места для файлов и графиков."),
    "focus": ("Фокус", "Скрыты общие подсказки. Предупреждения и ошибки остаются."),
}

# Two flowing ribbons and a mixed-case wordmark on a half-cell grid.
_MARK = (
    ("    ▄██████▀", ""),
    ("  ▄████▀▀▀  ", ""),
    ("▄███▀", " ▄████▀"),
    ("▀▀", " ▄████▀  "),
    ("", " ▀▀▀▀      "),
)
_WORD = (
    "████████  ██                       ",
    "██        ██   ▄████▄   ██      ██ ",
    "██████    ██  ██    ██  ██  ██  ██ ",
    "██        ██  ██    ██  ▀█▄████▄█▀ ",
    "██        ██   ▀████▀    ▀██▀▀██▀  ",
)
_SMALL_MARK = (("  ▄████▀", ""), ("▄██▀", "▄██▀"), ("▀", " ▀▀▀"))
_SMALL_WORD = ("█▀▀▀ █           ", "█▀   █ █▀█ █ █ █ ", "█    █ ▀▀▀ ▀▀▀▀▀ ")


def wordmark(palette, small=False):
    result = Text(no_wrap=True)
    mark, title, offset = (_SMALL_MARK, _SMALL_WORD, 10) if small else (_MARK, _WORD, 15)
    for i, ((first, second), word) in enumerate(zip(mark, title, strict=True)):
        if i:
            result.append("\n")
        result.append(first, palette.primary)
        result.append(second, palette.secondary)
        result.append(" " * (offset - len(first) - len(second)) + word, palette.foreground)
    return result


def text_theme(name):
    from textual.theme import Theme

    p = PALETTES[name]
    return Theme(name=name, primary=p.primary, secondary=p.secondary, accent=p.primary,
                 foreground=p.foreground, background=p.background, surface=p.surface,
                 panel=p.panel, dark=p.dark)
