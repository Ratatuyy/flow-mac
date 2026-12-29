"""Read-only playback presentation; no media probing or player commands."""
from collections import deque
import time

from rich.text import Text
from textual.widgets import Static

from .config import pretty_bytes
from .playback_stats import number
from .queue_view import remaining_label
from .transfer_graph import line_chart
from .i18n import translate as _t


def rate(value):
    return '—' if number(value) is None else pretty_bytes(value) + _t('/с')


def span(value):
    return '—' if number(value) is None else '≈ ' + remaining_label(value)


def presentation(data, entry):
    p, transfer = data.get('player', {}), data.get('transfer', {})
    local = transfer.get('source') == 'local'
    fresh = p.get('fresh', False)
    reserve = p.get('reserve') if fresh else None
    speed = transfer.get('speed')
    info = entry.get('Info') or {}
    duration = p.get('duration') or info.get('duration')
    size = transfer.get('size') or entry.get('Size')
    needed = size / duration if number(size) and number(duration) else None
    width, height = p.get('width') or info.get('width'), p.get('height') or info.get('height')
    quality = _t('уточняется')
    if number(width) and number(height):
        label = '4K' if width >= 3800 else '2K' if width > 1920 else 'Full HD' if width > 1280 else '720p' if width >= 1280 else ''
        quality = (label + ' · ' if label else '') + f'{int(width)}×{int(height)}'
    state = _t('Подключаем статистику IINA…')
    if fresh:
        if p.get('state') == 'inactive':
            state = _t('В IINA сейчас нет открытого фильма')
        elif p.get('state') == 'loading':
            state = _t('IINA открывает файл и подготавливает видео')
        elif p.get('buffering'):
            state = _t('IINA набирает запас видео') if not p.get('has_played') else _t('Буферизация · IINA ждёт данные')
        elif p.get('paused'):
            state = _t('Пауза в IINA · подгрузка может продолжаться')
        elif local:
            state = _t('Подготовленная копия на Mac · скорость Google Drive больше не влияет на просмотр')
        elif p.get('remaining_cached'):
            state = _t('Оставшаяся часть фильма уже в буфере IINA')
        elif p.get('idle'):
            state = _t('Запас набран · IINA временно не запрашивает новые данные')
        elif reserve is not None and reserve < 10 and needed and speed is not None and speed < needed:
            state = _t('Запас небольшой · текущее чтение медленнее среднего потока фильма')
        elif reserve is not None and needed and speed is not None and speed < needed:
            state = _t('Запас есть · чтение из облака сейчас ниже среднего потока фильма')
        elif reserve is not None and reserve >= 30:
            state = _t('Есть запас видео · просмотр продолжается')
        elif reserve is None:
            state = _t('Видео в IINA · сведения о запасе пока недоступны')
        elif needed and speed is not None and speed >= needed:
            state = _t('Текущее чтение покрывает средний поток фильма')
        else:
            state = _t('Видео подгружается в IINA')
    elif p.get('state') != 'waiting':
        state = _t('Нет свежего ответа IINA · воспроизведение работает независимо от этого окна')
    heading = (_t('Чтение с Mac → IINA') if local else _t('Облачный поток → IINA') if transfer.get('source') == 'relay'
               else 'YouTube → IINA' if transfer.get('source') == 'youtube' else 'Google Drive → Flow')
    displayed = p.get('input_speed') if local and fresh else speed if not local else None
    left = (_t('Запас вперёд: {}\nМакс. наблюдаемый запас: {}\nВ буфере IINA: {}\nПоступает в IINA: {}').format(span(reserve), span(p.get("reserve_peak")), pretty_bytes(p["buffer_bytes"]) if fresh and number(p.get("buffer_bytes")) is not None else "—", rate(p.get("input_speed") if fresh else None)))
    right = (_t('Средняя из облака за сеанс: {}\nПик замеров из облака: {}\nПолучено из облака: {}\nБуферизаций после начала: {}').format(rate(transfer.get("average")) if not local else _t("не требуется"), rate(transfer.get("peak")) if not local else _t("не требуется"), pretty_bytes(transfer.get("received", 0)) if not local else _t("подготовлено заранее"), p.get("stalls") if p.get("stalls") is not None else "—"))
    detail = (_t('Качество: {} · {} · позиция: {}').format(quality, entry["Name"].rsplit(".", 1)[-1].upper(), remaining_label(p["position"]) if fresh and number(p.get("position")) is not None else "—")
              + (f' / {remaining_label(duration)}' if number(duration) else ''))
    note = (_t('Средний поток файла: ≈ ') + rate(needed) + _t(' ({:.1f} Мбит/с). Это ориентир, не гарантированный минимум.').format(needed * 8 / 10**6)
            if needed else _t('Ориентир скорости появится, когда будут известны размер и длительность.'))
    return {'state': state, 'heading': heading + _t(' · сейчас ') + rate(displayed), 'left': left,
            'right': right, 'detail': detail, 'note': note, 'local': local, 'speed': displayed}


def add_local_sample(samples, player):
    if player.get('fresh') and number(player.get('input_speed')) is not None:
        at = player.get('sampled', time.monotonic())
        if samples and at - samples[-1][0] > 5:
            samples.clear()
        if not samples or at > samples[-1][0]:
            samples.append((at, player['input_speed']))


class PlaybackGraph(Static):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.points = []
        self.local = deque(maxlen=120)

    def show(self, data, local=False):
        if local:
            player = data.get('player', {})
            add_local_sample(self.local, player)
            self.points = list(self.local)
        else:
            self.points = data.get('transfer', {}).get('samples', [])
        self.refresh()

    def render(self):
        if not self.points:
            return Text(_t('График появится после новых замеров.\nОжидание статистики не задерживает открытие фильма.'), style='dim')
        width, height = max(2, self.content_size.width), max(2, self.content_size.height)
        values = [point[1] for point in self.points][-width:]
        return Text('\n'.join(line_chart(values, width, height, max(values, default=0))),
                    style=self.app.current_theme.primary, no_wrap=True)

    def on_mouse_move(self, event):
        points = self.points[-max(2, self.content_size.width):]
        index = int(event.x - self.gutter.left)
        if 0 <= index < len(points):
            from datetime import datetime
            at, speed = points[index]
            wall = time.time() - time.monotonic() + at
            self.tooltip = datetime.fromtimestamp(wall).strftime('%H:%M:%S') + ' · ≈ ' + rate(speed)
        else:
            self.tooltip = None
