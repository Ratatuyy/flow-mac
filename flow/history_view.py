"""Large proportional time chart with real-sample hover values."""
from datetime import datetime
from rich.text import Text
from textual.widgets import Static
from .config import pretty_bytes
from .db import Database
from .history import ceiling, observed_point, trend_rate
from .encoding_status import rate_label
from .i18n import translate as _t


def clock(at, dated=False):
    return datetime.fromtimestamp(at).astimezone().strftime('%d.%m %H:%M' if dated else '%H:%M:%S')


class HistoryGraph(Static):
    DEFAULT_CSS = 'HistoryGraph { height: 16; min-height: 8; padding: 0; }'
    AXIS = 0

    def __init__(self, jid, phase, **kwargs):
        super().__init__(**kwargs)
        self.jid, self.phase, self.window = jid, phase, None
        self.scale = 1
        self.hover_position = None

    def set_window(self, window, phase):
        if self.phase != phase:
            self.hover_position = None
        self.window, self.phase = window, phase
        self.scale = ceiling(window['peak']) if window else 1
        if self.hover_position is not None:
            self.update_hover(*self.hover_position)
        else:
            self.tooltip = None
        self.refresh()

    def render(self):
        w = self.window
        if not w:
            return Text(_t('Для этого этапа нет записанных замеров.\nИстория скорости начнёт сохраняться с этого обновления.\nПрежний график восстановить достоверно невозможно.'), style='dim')
        if not w['count']:
            return Text(_t('За выбранный период нет замеров.\nОтсутствие данных не означает нулевую скорость.\nВыберите более длинный период или «Всё время».'), style='dim')
        width = max(2, self.content_size.width - self.AXIS)
        height = max(2, self.content_size.height - 2)
        canvas = [[0] * width for _ in range(height)]
        extrema = [[0] * width for _ in range(height)]
        dots = ((0, 3), (1, 4), (2, 5), (6, 7))

        def pixel(x, y, layer=canvas):
            if 0 <= x < width * 2 and 0 <= y < height * 4:
                layer[y // 4][x // 2] |= 1 << dots[y % 4][x % 2]

        def y(value):
            return round((1 - min(1, max(0, value / self.scale))) * (height * 4 - 1))

        def line(x0, y0, x1, y1):
            steps = max(abs(x1 - x0), abs(y1 - y0), 1)
            for n in range(steps + 1):
                pixel(round(x0 + (x1 - x0) * n / steps), round(y0 + (y1 - y0) * n / steps))

        previous = None
        previous_bucket = None
        soft = w.get('seconds') != 60
        for index, b in enumerate(w['buckets']):
            points = sorted({(b['low_at'], b['low']), (b['high_at'], b['high'])})
            if b['low'] == b['high']:
                points.append((b['last_at'], b['low']))
            if soft:
                for at, rate in points:
                    x = min(width * 2 - 1, round((at - w['start']) / (w['plot_end'] - w['start']) * (width * 2 - 1)))
                    pixel(x, y(rate), extrema)
                points = [((b['first_at'] + b['last_at']) / 2, trend_rate(w['buckets'], index))]
            continuous = (previous_bucket and b['first_at'] - previous_bucket['last_at'] <= 4)
            if not continuous:
                previous = None
            for at, rate in points:
                x = min(width * 2 - 1, round((at - w['start']) / (w['plot_end'] - w['start']) * (width * 2 - 1)))
                point = (x, y(rate))
                if previous:
                    line(*previous, *point)
                pixel(*point)
                previous = point
            previous_bucket = b
        result = Text(no_wrap=True)
        color = self.app.current_theme.primary
        pauses = {round((at - w['start']) / (w['plot_end'] - w['start']) * (width - 1))
                  for at in w['pauses']}
        for row, cells in enumerate(canvas):
            for col, value in enumerate(cells):
                if row == height - 1 and col in pauses:
                    result.append('Ⅱ', style=color + ' bold')
                    continue
                faint = extrema[row][col]
                result.append(chr(0x2800 + (value or faint)) if value or faint else ' ',
                              style=color if value else color + ' dim')
            result.append('\n')
        dated = w['plot_end'] - w['start'] >= 86400
        left, right = clock(w['start'], dated), clock(w['plot_end'], dated)
        result.append(' ' * self.AXIS + left + ' ' * max(1, width - len(left) - len(right)) + right, style='dim')
        return result

    def on_mouse_move(self, event):
        self.hover_position = (event.x, event.y)
        self.update_hover(event.x, event.y)

    def update_hover(self, mouse_x, mouse_y):
        x = mouse_x - self.AXIS - self.styles.padding.left
        height = max(2, self.content_size.height - 2)
        if not self.window or not 0 <= x < self.window['columns'] or not 0 <= mouse_y < height:
            self.tooltip = None
            return
        speed = self.scale * max(0, 1 - mouse_y / max(1, height - 1))
        with Database().connect() as c:
            point = observed_point(c, self.jid, self.phase, self.window, x, speed)
        if point:
            at = datetime.fromtimestamp(point['at']).astimezone()
            count = next((b['count'] for b in self.window['buckets'] if b['x'] == x), 0)
            detail = _t('{} замеров в столбце').format(count) if count else _t("Ближайший реальный замер")
            value = rate_label(point['speed']) if self.phase == 'encoding' else pretty_bytes(point['speed']) + _t('/с')
            unit = _t('с/с') if self.phase == 'encoding' else _t('Б/с')
            self.tooltip = Text(_t('{:%d.%m.%Y %H:%M:%S}.{:03d} · {}\nЗамер: {} {} · {}').format(at, at.microsecond // 1000, value, point['speed'], unit, detail))
        else:
            self.tooltip = None

    def on_leave(self):
        self.hover_position = None
        self.tooltip = None
